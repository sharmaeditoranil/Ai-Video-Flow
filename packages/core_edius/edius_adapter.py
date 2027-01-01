"""
AI Video Flow - Grass Valley EDIUS Adapter (Smart Dongle/Project Detection + Direct-Open Bridge)
Provides:
  1. Smart pre-flight detection of connected hardware/wedding dongles (Sentinel/HASP/SafeNet,
     CodeMeter/WIBU, Feitian/Rockey, SmartCut, Monarch, MediaPoint, SongMaster, MagicCut, RDX, Soni, etc.)
  2. Live detection of running EDIUS (v7, v8, v9, X, 11) + active open project name & .ezp path
  3. 3-Tier Direct-Open Bridge that opens timelines directly inside EDIUS just like Premiere Pro
     and DaVinci Resolve:
       - Tier 1: Native Win32 HMENU command (classic menu EDIUS builds)
       - Tier 2: Windows UI Automation (UIA) + Alt+F MN_GETHMENU (0x01E1) hybrid bridge
                 (works on EDIUS 8/9/X/11 custom dark menus + auto-elevates via UAC when
                  Dongle EDIUS is running as Administrator!)
       - Tier 3: Auto-launch EDIUS (with recent .ezp if available) when closed, wait until
                 ready, then direct-import the timeline!
  4. 100% EDIUS-compatible FCP 7 XML (xmeml v4) with URL-encoded paths, guaranteed file durations,
     linked V1/A1 clipitems, audio format block, auto-detected FPS/NTSC, + companion CMX 3600 EDL.
"""

import os
import re
import sys
import glob
import json
import time
import uuid
import logging
import tempfile
import platform
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET
from xml.dom import minidom
from typing import Dict, Any, List, Optional, Tuple, Callable

logger = logging.getLogger("ai_video_flow.edius")
if not logger.handlers:
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    logger.addHandler(_h)
    logger.propagate = False


# Processes whose window titles might mention "EDIUS" (browser tabs, editors, our own app)
_IGNORED_PROCESS_NAMES = {
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe",
    "explorer.exe", "code.exe", "notepad.exe", "notepad++.exe",
    "cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe",
    "ai video flow.exe", "python.exe", "pythonw.exe",
}

# Known USB hardware dongle keywords (licensing keys — standard EDIUS.exe works with these)
_HARDWARE_DONGLE_SIGNATURES = [
    ("sentinel", "Sentinel / SafeNet Dongle"),
    ("safenet", "SafeNet / Sentinel Dongle"),
    ("hasp", "Aladdin / SafeNet HASP Dongle"),
    ("aladdin", "Aladdin HASP Dongle"),
    ("thales", "Thales Sentinel Dongle"),
    ("codemeter", "WIBU CodeMeter Dongle"),
    ("wibu", "WIBU-KEY Dongle"),
    ("feitian", "Feitian USB Dongle"),
    ("rockey", "Rockey USB Dongle"),
    ("senselock", "SenseLock USB Dongle"),
    ("canopus", "Grass Valley / Canopus Dongle"),
]

# Known third-party Indian wedding project dongle suites (custom launchers / protected .ezp)
_PROJECT_DONGLE_SIGNATURES = [
    ("smartcut", "SmartCut Wedding Dongle"),
    ("monarch", "Monarch Wedding Dongle"),
    ("mediapoint", "MediaPoint Wedding Dongle"),
    ("songmaster", "SongMaster Wedding Dongle"),
    ("magiccut", "MagicCut Wedding Dongle"),
    ("soni", "Soni Wedding Dongle"),
    ("rdx", "RDX Wedding Dongle"),
    ("royalcut", "RoyalCut Wedding Dongle"),
    ("ediusdongle", "EDIUS Project Dongle"),
    ("weddingdongle", "Wedding Project Dongle"),
]

_STANDARD_FPS = (23.976, 24.0, 25.0, 29.97, 30.0, 50.0, 59.94, 60.0)


def _normalize_fps(raw_fps: float) -> Tuple[float, int, bool]:
    """Maps a measured FPS to the nearest broadcast EDIUS frame rate.
    Returns (exact_fps, xml_timebase_int, is_ntsc)."""
    try:
        val = float(raw_fps)
    except (TypeError, ValueError):
        val = 25.0
    if val <= 0 or val > 120:
        val = 25.0
    best = min(_STANDARD_FPS, key=lambda s: abs(s - val))
    if abs(best - val) > 1.5:
        best = 25.0
    is_ntsc = best in (23.976, 29.97, 59.94)
    timebase = int(round(best))
    return best, timebase, is_ntsc


def _edius_pathurl(path: str) -> str:
    """Builds a properly URL-encoded file://localhost/ URI that EDIUS parses cleanly
    even when folders or filenames contain spaces, '&', '#', or Unicode characters."""
    norm_p = os.path.abspath(path).replace("\\", "/").lstrip("/")
    return "file://localhost/" + urllib.parse.quote(norm_p, safe="/:")


def _frames_to_tc(frames: int, fps_int: int) -> str:
    """Formats frame count into non-drop HH:MM:SS:FF timecode for CMX 3600 EDL."""
    fps_i = max(int(fps_int), 1)
    f = max(int(frames), 0)
    ff = f % fps_i
    total_sec = f // fps_i
    ss = total_sec % 60
    mm = (total_sec // 60) % 60
    hh = total_sec // 3600
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def _edl_reel_name(path: str, idx: int) -> str:
    """Produces a clean 8-char CMX 3600 reel identifier."""
    stem = os.path.splitext(os.path.basename(path))[0]
    cleaned = re.sub(r"[^A-Za-z0-9]", "", stem).upper()
    if not cleaned:
        return f"CLIP{idx:04d}"
    return cleaned[:8].ljust(3, "X")


def _edius_version(version: str) -> float:
    """Newest first: 11 > X (10) > 9 > 8.5 > 7; an unknown one ("Pro", "Dongle") comes last."""
    text = str(version or "").strip().lower()
    m = re.search(r"\d+(?:\.\d+)?", text)
    if m:
        return float(m.group(0))
    return 10.0 if re.search(r"(^|\s)x(\s|$)", text) else 0.0


def _parse_edius_window_title(title: str) -> Dict[str, Any]:
    """Extracts EDIUS version and active project name from a Grass Valley EDIUS window title.
    Examples:
      'EDIUS X - [Wedding_Rohit_Priya]'      -> version='X', project='Wedding_Rohit_Priya'
      'EDIUS 9 - Wedding_Rohit_Priya.ezp'    -> version='9', project='Wedding_Rohit_Priya'
      'EDIUS Pro 8 - [My Project]'           -> version='8', project='My Project'
      'EDIUS 11'                             -> version='11', project=''
    """
    t = (title or "").strip()
    ver = ""
    project = ""

    vm = re.search(r"\bEDIUS\s*(?:Pro|Workgroup|WG)?\s*([0-9]+(?:\.[0-9]+)?|X)\b", t, re.IGNORECASE)
    if vm:
        ver = vm.group(1).upper()

    # Bracketed project name: EDIUS X - [Project Name]
    bm = re.search(r"\[([^\]]+)\]", t)
    if bm:
        project = bm.group(1).strip()
    else:
        # Dash-separated project name: EDIUS 9 - Project Name
        dm = re.search(r"\bEDIUS[^\-]*-\s*(.+)$", t, re.IGNORECASE)
        if dm:
            cand = dm.group(1).strip()
            if cand.lower() not in ("player", "recorder", "bin", "timeline", "effect", "source browser"):
                project = cand

    if project.lower().endswith(".ezp"):
        project = project[:-4].strip()

    return {
        "version": ver,
        "project_name": project,
        "has_project_in_title": bool(project),
    }


def _detect_plan_fps(plan: Dict[str, Any], default_fps: float = 25.0) -> float:
    """Auto-detects the most common source FPS in a plan so the exported EDIUS
    sequence matches the user's footage / dongle project settings."""
    if plan.get("fps"):
        try:
            f = float(plan["fps"])
            if 10.0 <= f <= 120.0:
                return _normalize_fps(f)[0]
        except (TypeError, ValueError):
            pass

    counts: Dict[float, int] = {}
    clips = plan.get("clips") or []
    if not clips and plan.get("tracks"):
        clips = [c for t in plan["tracks"] for c in t]

    for c in clips[:20]:
        nf = c.get("native_fps") or c.get("fps")
        if not nf:
            fp = c.get("file_path") or c.get("path") or ""
            if fp and os.path.isfile(fp):
                try:
                    from packages.ai_engine.fcp_xml import media_info
                    nf = media_info(fp).get("fps")
                except Exception:
                    nf = None
        if nf:
            try:
                std = _normalize_fps(float(nf))[0]
                counts[std] = counts.get(std, 0) + 1
            except (TypeError, ValueError):
                pass

    if not counts:
        return default_fps
    return max(counts.items(), key=lambda kv: kv[1])[0]


# ----------------------------------------------------------------------
# Self-Contained Windows PowerShell UIA + Win32 Hybrid Direct-Open Bridge
# Runs cleanly on EDIUS 7, 8, 9, X, 11 (including custom dark menus & Admin dongles!)
# ----------------------------------------------------------------------
_PS_EDIUS_BRIDGE = r'''
param(
    [Parameter(Mandatory=$true)][int]$TargetPid,
    [Parameter(Mandatory=$true)][long]$TargetHwnd,
    [Parameter(Mandatory=$true)][string]$FilesJsonPath,
    [Parameter(Mandatory=$true)][string]$ResultJsonPath,
    [switch]$PreferEdl
)

$ErrorActionPreference = "SilentlyContinue"
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Windows.Forms

Add-Type @"
using System;
using System.Text;
using System.Runtime.InteropServices;

public class EdiusWin32 {
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc cb, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
    [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);
    [DllImport("user32.dll")] public static extern IntPtr FindWindow(string lpClassName, string lpWindowName);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern IntPtr FindWindowEx(IntPtr parent, IntPtr childAfter, string cls, string title);
    [DllImport("user32.dll")] public static extern IntPtr GetDlgItem(IntPtr hDlg, int nIDDlgItem);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern IntPtr SendMessage(IntPtr hWnd, uint Msg, IntPtr wParam, string lParam);
    [DllImport("user32.dll", EntryPoint="SendMessageW")] public static extern IntPtr SendMessageInt(IntPtr hWnd, uint Msg, IntPtr wParam, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr hWnd, uint Msg, IntPtr wParam, IntPtr lParam);
    [DllImport("user32.dll")] public static extern IntPtr GetMenu(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern int GetMenuItemCount(IntPtr hMenu);
    [DllImport("user32.dll")] public static extern IntPtr GetSubMenu(IntPtr hMenu, int nPos);
    [DllImport("user32.dll")] public static extern uint GetMenuItemID(IntPtr hMenu, int nPos);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetMenuString(IntPtr hMenu, uint uIDItem, StringBuilder lpString, int nMaxCount, uint uFlag);
    [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);

    public const uint WM_SETTEXT = 0x000C;
    public const uint WM_COMMAND = 0x0111;
    public const uint BM_CLICK   = 0x00F5;
    public const uint MN_GETHMENU = 0x01E1;
    public const uint MF_BYPOSITION = 0x0400;
    public const byte VK_MENU = 0x12;
    public const uint KEYEVENTF_KEYUP = 0x0002;

    public static void ForceForeground(IntPtr hwnd) {
        if (hwnd == IntPtr.Zero) return;
        if (IsIconic(hwnd)) ShowWindow(hwnd, 9);
        IntPtr fg = GetForegroundWindow();
        uint curTid = GetCurrentThreadId();
        uint dummy;
        uint fgTid = fg != IntPtr.Zero ? GetWindowThreadProcessId(fg, out dummy) : 0;
        uint tgtTid = GetWindowThreadProcessId(hwnd, out dummy);
        if (fgTid != 0 && fgTid != curTid) AttachThreadInput(curTid, fgTid, true);
        if (tgtTid != 0 && tgtTid != curTid) AttachThreadInput(curTid, tgtTid, true);
        // Brief Alt tap unlocks SetForegroundWindow restrictions on Windows 10/11
        keybd_event(VK_MENU, 0, 0, UIntPtr.Zero);
        keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
        BringWindowToTop(hwnd);
        SetForegroundWindow(hwnd);
        if (fgTid != 0 && fgTid != curTid) AttachThreadInput(curTid, fgTid, false);
        if (tgtTid != 0 && tgtTid != curTid) AttachThreadInput(curTid, tgtTid, false);
    }

    public static uint WalkMenuForImport(IntPtr hMenu, string prefix, int depth, bool preferEdl, ref string matchedPath) {
        if (hMenu == IntPtr.Zero || depth > 5) return 0;
        int count = GetMenuItemCount(hMenu);
        uint edlFallback = 0;
        string edlPath = "";
        for (int i = 0; i < count; i++) {
            StringBuilder sb = new StringBuilder(256);
            GetMenuString(hMenu, (uint)i, sb, 256, MF_BYPOSITION);
            string lbl = sb.ToString().Replace("&", "").Split('\t')[0].Trim();
            string full = string.IsNullOrEmpty(prefix) ? lbl : (prefix + " -> " + lbl);
            IntPtr sub = GetSubMenu(hMenu, i);
            if (sub != IntPtr.Zero) {
                string subMatch = "";
                uint subId = WalkMenuForImport(sub, full, depth + 1, preferEdl, ref subMatch);
                if (subId != 0) { matchedPath = subMatch; return subId; }
            } else {
                uint cid = GetMenuItemID(hMenu, i);
                if (cid != 0 && cid != 0xFFFFFFFF) {
                    string lowFull = full.ToLowerInvariant();
                    string lowLbl = lbl.ToLowerInvariant();
                    if (lowFull.Contains("export")) continue;
                    if (!preferEdl && ((lowLbl.Contains("fcp") && lowLbl.Contains("xml")) || (lowFull.Contains("import") && lowLbl.Contains("xml")))) {
                        matchedPath = full;
                        return cid;
                    }
                    if (lowFull.Contains("import") && lowLbl.Contains("edl")) {
                        if (preferEdl) { matchedPath = full; return cid; }
                        if (edlFallback == 0) { edlFallback = cid; edlPath = full; }
                    }
                }
            }
        }
        if (edlFallback != 0) { matchedPath = edlPath; return edlFallback; }
        return 0;
    }

    public static System.Collections.Generic.List<IntPtr> ListVisibleWindowsForPid(uint targetPid) {
        var list = new System.Collections.Generic.List<IntPtr>();
        EnumWindows((h, lp) => {
            if (!IsWindowVisible(h)) return true;
            uint p;
            GetWindowThreadProcessId(h, out p);
            if (p != targetPid) return true;
            StringBuilder cls = new StringBuilder(128);
            GetClassName(h, cls, 128);
            if (cls.ToString() == "#32770") return true;
            list.Add(h);
            return true;
        }, IntPtr.Zero);
        return list;
    }

    public static IntPtr FindDialogForPid(uint targetPid, string mustContainTitle) {
        IntPtr found = IntPtr.Zero;
        EnumWindows((h, lp) => {
            if (!IsWindowVisible(h)) return true;
            uint p;
            GetWindowThreadProcessId(h, out p);
            if (p != targetPid) return true;
            StringBuilder cls = new StringBuilder(128);
            GetClassName(h, cls, 128);
            if (cls.ToString() != "#32770") return true;
            if (!string.IsNullOrEmpty(mustContainTitle)) {
                StringBuilder tt = new StringBuilder(256);
                GetWindowText(h, tt, 256);
                if (!tt.ToString().ToLowerInvariant().Contains(mustContainTitle.ToLowerInvariant())) return true;
            }
            found = h;
            return false;
        }, IntPtr.Zero);
        return found;
    }

    public static bool FillOpenDialog(IntPtr dlg, string filePath) {
        if (dlg == IntPtr.Zero) return false;
        IntPtr edit = IntPtr.Zero;
        IntPtr cbEx = FindWindowEx(dlg, IntPtr.Zero, "ComboBoxEx32", null);
        if (cbEx != IntPtr.Zero) {
            IntPtr cb = FindWindowEx(cbEx, IntPtr.Zero, "ComboBox", null);
            if (cb != IntPtr.Zero) edit = FindWindowEx(cb, IntPtr.Zero, "Edit", null);
        }
        if (edit == IntPtr.Zero) edit = FindWindowEx(dlg, IntPtr.Zero, "Edit", null);
        if (edit == IntPtr.Zero) edit = GetDlgItem(dlg, 1148);
        if (edit == IntPtr.Zero) return false;

        SendMessage(edit, WM_SETTEXT, IntPtr.Zero, filePath);
        System.Threading.Thread.Sleep(180);
        IntPtr okBtn = GetDlgItem(dlg, 1);
        if (okBtn != IntPtr.Zero) {
            PostMessage(okBtn, BM_CLICK, IntPtr.Zero, IntPtr.Zero);
        } else {
            PostMessage(dlg, WM_COMMAND, (IntPtr)1, IntPtr.Zero);
        }
        return true;
    }
}
"@

function Invoke-UiaElement($el) {
    if ($null -eq $el) { return $false }
    try {
        $ec = $el.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern)
        if ($ec) { $ec.Expand(); return $true }
    } catch {}
    try {
        $inv = $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
        if ($inv) { $inv.Invoke(); return $true }
    } catch {}
    return $false
}

function Find-UiaMenuItem($root, [string[]]$patterns) {
    if ($null -eq $root) { return $null }
    try {
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::MenuItem
        )
        $items = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
        foreach ($pat in $patterns) {
            foreach ($it in $items) {
                $n = ($it.Current.Name -replace '&','').Trim()
                if ($n -and $n.ToLowerInvariant() -like $pat.ToLowerInvariant()) {
                    return $it
                }
            }
        }
    } catch {}
    return $null
}

function Trigger-EdiusFcpXmlDialog([IntPtr]$hwnd, [uint32]$ediusPid, [bool]$preferEdl) {
    $method = ""

    # Tier 1: Direct Win32 HMENU (classic EDIUS menu bar)
    $hMenu = [EdiusWin32]::GetMenu($hwnd)
    if ($hMenu -ne [IntPtr]::Zero) {
        $mp = ""
        $cid = [EdiusWin32]::WalkMenuForImport($hMenu, "", 0, $preferEdl, [ref]$mp)
        if ($cid -ne 0) {
            [EdiusWin32]::PostMessage($hwnd, [EdiusWin32]::WM_COMMAND, [IntPtr]$cid, [IntPtr]::Zero) | Out-Null
            return "Win32 HMENU ($mp)"
        }
    }

    # Tier 2: UI Automation on EDIUS Window MenuBar (EDIUS 8/9/X/11 custom menus)
    try {
        $ae = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
        $fileItem = Find-UiaMenuItem $ae @("File", "File*")
        if ($fileItem) {
            Invoke-UiaElement $fileItem | Out-Null
            Start-Sleep -Milliseconds 300
            $rootAll = [System.Windows.Automation.AutomationElement]::RootElement
            $impProj = Find-UiaMenuItem $ae @("*Import Project*", "*Import Sequence*")
            if (-not $impProj) { $impProj = Find-UiaMenuItem $rootAll @("*Import Project*") }
            if ($impProj) {
                Invoke-UiaElement $impProj | Out-Null
                Start-Sleep -Milliseconds 300
                $pats = if ($preferEdl) { @("*EDL*", "*FCP XML*") } else { @("*FCP XML*", "*XML*", "*EDL*") }
                $leaf = Find-UiaMenuItem $impProj $pats
                if (-not $leaf) { $leaf = Find-UiaMenuItem $ae $pats }
                if (-not $leaf) { $leaf = Find-UiaMenuItem $rootAll $pats }
                if ($leaf) {
                    Invoke-UiaElement $leaf | Out-Null
                    return "UI Automation ($($leaf.Current.Name))"
                }
            }
        }
    } catch {}

    # Tier 3: Open File menu via Alt+F, then inspect live #32768 popup menu via MN_GETHMENU (0x01E1)
    [EdiusWin32]::ForceForeground($hwnd)
    Start-Sleep -Milliseconds 200
    [System.Windows.Forms.SendKeys]::SendWait("%f")
    Start-Sleep -Milliseconds 350

    $popup = [EdiusWin32]::FindWindow("#32768", $null)
    if ($popup -ne [IntPtr]::Zero) {
        $liveMenu = [EdiusWin32]::SendMessageInt($popup, [EdiusWin32]::MN_GETHMENU, [IntPtr]::Zero, [IntPtr]::Zero)
        if ($liveMenu -ne [IntPtr]::Zero) {
            $mp2 = ""
            $cid2 = [EdiusWin32]::WalkMenuForImport($liveMenu, "File", 0, $preferEdl, [ref]$mp2)
            if ($cid2 -ne 0) {
                [System.Windows.Forms.SendKeys]::SendWait("{ESC}")
                Start-Sleep -Milliseconds 120
                [EdiusWin32]::PostMessage($hwnd, [EdiusWin32]::WM_COMMAND, [IntPtr]$cid2, [IntPtr]::Zero) | Out-Null
                return "Live Popup MN_GETHMENU ($mp2)"
            }
        }
    }

    # Tier 3b: If popup is open, try UIA on the open popup across RootElement
    try {
        $rootAll = [System.Windows.Automation.AutomationElement]::RootElement
        $impProj = Find-UiaMenuItem $rootAll @("*Import Project*")
        if ($impProj) {
            Invoke-UiaElement $impProj | Out-Null
            Start-Sleep -Milliseconds 300
            $pats = if ($preferEdl) { @("*EDL*", "*FCP XML*") } else { @("*FCP XML*", "*XML*", "*EDL*") }
            $leaf = Find-UiaMenuItem $rootAll $pats
            if ($leaf) {
                Invoke-UiaElement $leaf | Out-Null
                return "Alt+F UIA Popup ($($leaf.Current.Name))"
            }
        }
    } catch {}

    [System.Windows.Forms.SendKeys]::SendWait("{ESC}")
    return ""
}

$files = @(Get-Content -Raw -Encoding UTF8 $FilesJsonPath | ConvertFrom-Json)
$hwnd = [IntPtr]$TargetHwnd
$imported = @()
$methodUsed = ""
$errMsg = ""

try {
    [EdiusWin32]::ForceForeground($hwnd)
    Start-Sleep -Milliseconds 250

    foreach ($fpath in $files) {
        if (-not (Test-Path -LiteralPath $fpath)) { continue }
        if ($imported.Count -gt 0) {
            Start-Sleep -Milliseconds 1100
            [EdiusWin32]::ForceForeground($hwnd)
            Start-Sleep -Milliseconds 200
        }

        $m = Trigger-EdiusFcpXmlDialog $hwnd ([uint32]$TargetPid) ([bool]$PreferEdl)
        if (-not $m) {
            # Dual-monitor / multi-window Dongle EDIUS fallback: try other visible top-level windows of the same EDIUS PID
            foreach ($altHwnd in [EdiusWin32]::ListVisibleWindowsForPid([uint32]$TargetPid)) {
                if ($altHwnd -eq $hwnd) { continue }
                [EdiusWin32]::ForceForeground($altHwnd)
                Start-Sleep -Milliseconds 150
                $m = Trigger-EdiusFcpXmlDialog $altHwnd ([uint32]$TargetPid) ([bool]$PreferEdl)
                if ($m) { $hwnd = $altHwnd; break }
            }
        }
        if (-not $m) {
            $errMsg = "Could not locate File -> Import Project -> FCP XML menu in EDIUS."
            break
        }
        $methodUsed = $m

        # Wait up to 6 seconds for EDIUS's Project Importer (#32770) Open dialog
        $dlg = [IntPtr]::Zero
        $deadline = (Get-Date).AddSeconds(6)
        while ((Get-Date) -lt $deadline) {
            $dlg = [EdiusWin32]::FindDialogForPid([uint32]$TargetPid, "")
            if ($dlg -ne [IntPtr]::Zero) { break }
            Start-Sleep -Milliseconds 150
        }

        if ($dlg -eq [IntPtr]::Zero) {
            $errMsg = "EDIUS Open File dialog did not appear after triggering $m."
            break
        }

        if ([EdiusWin32]::FillOpenDialog($dlg, $fpath)) {
            # EDIUS closes the Open dialog when it accepts the file; if it stays open, nothing was imported
            $closeBy = (Get-Date).AddSeconds(10)
            while (((Get-Date) -lt $closeBy) -and [EdiusWin32]::IsWindowVisible($dlg)) {
                Start-Sleep -Milliseconds 150
            }
            if ([EdiusWin32]::IsWindowVisible($dlg)) {
                $errMsg = "EDIUS did not accept the file in its Open dialog."
                break
            }
            $imported += [System.IO.Path]::GetFileName($fpath)
            # Wait briefly in case EDIUS shows a safe 'Project Importer (FCP XML)' confirmation OK dialog
            Start-Sleep -Milliseconds 900
            $conf = [EdiusWin32]::FindDialogForPid([uint32]$TargetPid, "FCP XML")
            if ($conf -ne [IntPtr]::Zero -and $conf -ne $dlg) {
                $ok = [EdiusWin32]::GetDlgItem($conf, 1)
                if ($ok -ne [IntPtr]::Zero) {
                    [EdiusWin32]::PostMessage($ok, [EdiusWin32]::BM_CLICK, [IntPtr]::Zero, [IntPtr]::Zero) | Out-Null
                }
            }
        } else {
            $errMsg = "Could not fill filename inside EDIUS Open dialog."
            break
        }
    }
} catch {
    $errMsg = $_.Exception.Message
}

$out = @{
    sent = ($imported.Count -gt 0)
    imported = $imported
    method = $methodUsed
    error = $errMsg
} | ConvertTo-Json -Depth 4
Set-Content -Path $ResultJsonPath -Value $out -Encoding UTF8
'''


class EdiusAdapter:
    """
    Smart Grass Valley EDIUS Adapter:
      - Automatically detects Hardware & Wedding Dongles + Active EDIUS Project
      - Opens timelines directly inside running Dongle/Standard EDIUS (3-tier Win32/UIA bridge
        with automatic UAC elevation when Dongle EDIUS runs as Administrator)
      - Auto-launches EDIUS when closed (just like Premiere Pro & DaVinci Resolve)
      - Exports bulletproof FCP 7 XML (xmeml v4) + CMX 3600 EDL matched to footage FPS
    """

    def __init__(self):
        self._system_os = platform.system()
        self._installed_apps: List[Dict[str, str]] = []
        self._active_app: Optional[Dict[str, str]] = None
        self._dongle_cache: Optional[Dict[str, Any]] = None
        self._dongle_cache_ts: float = 0.0
        self.refresh()

    # ------------------------------------------------------------------
    # Smart Dongle Detector (USB Hardware + Wedding Project Suites + Drives)
    # ------------------------------------------------------------------

    def detect_dongles(self, force: bool = False) -> Dict[str, Any]:
        """Smartly detects whether a hardware USB dongle or third-party wedding project
        dongle (SmartCut, Monarch, MediaPoint, SongMaster, Sentinel/HASP, etc.) is active."""
        empty = {"present": False, "vendor": "", "kind": "none", "details": []}
        if self._system_os != "Windows":
            return empty

        now = time.time()
        if not force and self._dongle_cache is not None and (now - self._dongle_cache_ts) < 10.0:
            return self._dongle_cache

        details: List[str] = []
        project_vendor = ""
        hw_vendor = ""

        # 1. Running processes (fast, catches SmartCut/Monarch/HASP/CodeMeter daemons)
        try:
            proc = subprocess.run(
                ["tasklist", "/fo", "csv", "/nh"],
                capture_output=True, text=True, timeout=4,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            low_out = proc.stdout.lower()
            for key, label in _PROJECT_DONGLE_SIGNATURES:
                if key in low_out:
                    if not project_vendor:
                        project_vendor = label
                    details.append(f"Process: {label}")
            for key, label in _HARDWARE_DONGLE_SIGNATURES:
                if key in low_out:
                    if not hw_vendor:
                        hw_vendor = label
                    details.append(f"Service: {label}")
        except Exception as e:
            logger.debug(f"Dongle process scan note: {e}")

        # 2. USB PnP devices + Logical Disk volume labels (PowerShell CIM, fast 1-liner)
        try:
            ps_cmd = (
                "$out=@();"
                "Get-CimInstance Win32_PnPEntity -ErrorAction SilentlyContinue | "
                "Where-Object { $_.Name -match 'Sentinel|SafeNet|HASP|Aladdin|Thales|CodeMeter|WIBU|Feitian|Rockey|SenseLock|Canopus|Dongle|SmartCut|Monarch|MediaPoint' } | "
                "ForEach-Object { $out += ('USB:' + $_.Name) };"
                "Get-CimInstance Win32_LogicalDisk -ErrorAction SilentlyContinue | "
                "Where-Object { $_.VolumeName -match 'SmartCut|Monarch|MediaPoint|SongMaster|MagicCut|Dongle|EDIUS|Wedding|RDX|Soni|Royal' } | "
                "ForEach-Object { $out += ('DRV:' + $_.DeviceID + ' ' + $_.VolumeName) };"
                "$out -join \"`n\""
            )
            p2 = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
                capture_output=True, text=True, timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            for line in p2.stdout.splitlines():
                line = line.strip()
                if not line:
                    continue
                low = line.lower()
                details.append(line)
                for key, label in _PROJECT_DONGLE_SIGNATURES:
                    if key in low and not project_vendor:
                        project_vendor = label
                for key, label in _HARDWARE_DONGLE_SIGNATURES:
                    if key in low and not hw_vendor:
                        hw_vendor = label
        except Exception as e:
            logger.debug(f"Dongle USB/drive scan note: {e}")

        if project_vendor:
            res = {"present": True, "vendor": project_vendor, "kind": "project_dongle", "details": details[:8]}
        elif hw_vendor:
            res = {"present": True, "vendor": hw_vendor, "kind": "hardware_key", "details": details[:8]}
        elif details:
            res = {"present": True, "vendor": "EDIUS USB Dongle", "kind": "hardware_key", "details": details[:8]}
        else:
            res = empty

        self._dongle_cache = res
        self._dongle_cache_ts = now
        return res

    # ------------------------------------------------------------------
    # Windows Win32 Helpers (Dongle-Safe Process, Window & Project Detection)
    # ------------------------------------------------------------------

    def is_current_process_elevated(self) -> bool:
        """Returns True if AI Video Flow itself is running as Administrator on Windows."""
        if self._system_os != "Windows":
            return False
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    def _is_pid_elevated(self, pid: int) -> Optional[bool]:
        """Checks if target Windows PID is running elevated (Administrator)."""
        if self._system_os != "Windows" or not pid:
            return None
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            TOKEN_QUERY = 0x0008
            TokenElevation = 20

            kernel32 = ctypes.windll.kernel32
            advapi32 = ctypes.windll.advapi32

            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
            advapi32.OpenProcessToken.restype = wintypes.BOOL
            advapi32.GetTokenInformation.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
            ]
            advapi32.GetTokenInformation.restype = wintypes.BOOL

            h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not h_proc:
                return True
            try:
                h_tok = wintypes.HANDLE()
                if not advapi32.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(h_tok)):
                    return True
                try:
                    elevation = wintypes.DWORD(0)
                    ret_len = wintypes.DWORD(0)
                    if advapi32.GetTokenInformation(
                        h_tok, TokenElevation, ctypes.byref(elevation),
                        ctypes.sizeof(elevation), ctypes.byref(ret_len)
                    ):
                        return bool(elevation.value)
                finally:
                    kernel32.CloseHandle(h_tok)
            finally:
                kernel32.CloseHandle(h_proc)
        except Exception:
            pass
        return None

    def _get_pid_exe_path(self, pid: int) -> str:
        """Gets the full executable path for a PID using PROCESS_QUERY_LIMITED_INFORMATION
        (succeeds even when the target EDIUS was launched as Admin by a dongle)."""
        if self._system_os != "Windows" or not pid:
            return ""
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            kernel32 = ctypes.windll.kernel32
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
            ]
            kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

            h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not h_proc:
                return ""
            try:
                buf_len = wintypes.DWORD(1024)
                buf = ctypes.create_unicode_buffer(1024)
                if kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(buf_len)):
                    return buf.value
            finally:
                kernel32.CloseHandle(h_proc)
        except Exception:
            pass
        return ""

    def find_recent_projects(self, limit: int = 8) -> List[str]:
        """Finds recent EDIUS .ezp project files from Grass Valley settings, registry,
        and standard EDIUS project directories."""
        if self._system_os != "Windows":
            return []

        found: List[str] = []
        seen = set()

        def _add(p: str):
            if not p:
                return
            norm = os.path.abspath(p.strip().strip('"'))
            low = norm.lower()
            if low.endswith(".ezp") and low not in seen and os.path.isfile(norm):
                seen.add(low)
                found.append(norm)

        # 1. Scan Grass Valley AppData XML/INI config files for .ezp references
        for env_key in ("APPDATA", "LOCALAPPDATA"):
            base = os.environ.get(env_key, "")
            if not base:
                continue
            gv_dir = os.path.join(base, "Grass Valley")
            if not os.path.isdir(gv_dir):
                continue
            for root_d, _, files in os.walk(gv_dir):
                for fn in files:
                    if not fn.lower().endswith((".xml", ".ini", ".cfg", ".txt", ".json")):
                        continue
                    fp = os.path.join(root_d, fn)
                    try:
                        if os.path.getsize(fp) > 2_000_000:
                            continue
                        with open(fp, "r", encoding="utf-8", errors="ignore") as fh:
                            txt = fh.read()
                        for m in re.findall(r"[A-Za-z]:\\[^<>\"'\r\n]+?\.ezp", txt, re.IGNORECASE):
                            _add(m)
                    except OSError:
                        pass

        # 2. Check Windows Registry MRU for EDIUS
        try:
            import winreg
            for sub in (r"Software\Grass Valley", r"Software\Canopus"):
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as k:
                        idx = 0
                        while idx < 50:
                            try:
                                child = winreg.EnumKey(k, idx)
                                idx += 1
                                with winreg.OpenKey(k, child) as ck:
                                    v_idx = 0
                                    while v_idx < 50:
                                        try:
                                            _, val, _ = winreg.EnumValue(ck, v_idx)
                                            v_idx += 1
                                            if isinstance(val, str) and ".ezp" in val.lower():
                                                _add(val)
                                        except OSError:
                                            break
                            except OSError:
                                break
                except OSError:
                    pass
        except Exception:
            pass

        found.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return found[:limit]

    def detect_running_windows(self) -> List[Dict[str, Any]]:
        """Universally detects ANY running Grass Valley EDIUS window on Windows —
        including active open project name, Timeline/Bin presence, version, Admin status,
        and whether it was launched via a dongle."""
        if self._system_os != "Windows":
            return []

        found: List[Dict[str, Any]] = []
        pid_aux_windows: Dict[int, List[str]] = {}
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            user32.IsWindowVisible.argtypes = [wintypes.HWND]
            user32.IsWindowVisible.restype = wintypes.BOOL
            user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
            user32.GetWindowTextLengthW.restype = ctypes.c_int
            user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            user32.GetWindowTextW.restype = ctypes.c_int
            user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            user32.GetClassNameW.restype = ctypes.c_int
            user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            user32.GetWindowThreadProcessId.restype = wintypes.DWORD
            user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
            user32.GetWindow.restype = wintypes.HWND

            GW_OWNER = 4
            WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

            def _cb(hwnd, _lparam):
                try:
                    if not user32.IsWindowVisible(hwnd):
                        return True
                    owner = user32.GetWindow(hwnd, GW_OWNER)
                    t_len = user32.GetWindowTextLengthW(hwnd)
                    title = ""
                    if t_len > 0:
                        t_buf = ctypes.create_unicode_buffer(t_len + 1)
                        user32.GetWindowTextW(hwnd, t_buf, t_len + 1)
                        title = t_buf.value.strip()

                    c_buf = ctypes.create_unicode_buffer(256)
                    user32.GetClassNameW(hwnd, c_buf, 256)
                    cls_name = c_buf.value.strip()

                    pid = wintypes.DWORD(0)
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    pid_val = int(pid.value)
                    if not pid_val:
                        return True

                    exe_path = self._get_pid_exe_path(pid_val)
                    exe_base = os.path.basename(exe_path).lower() if exe_path else ""
                    title_low = title.lower()
                    cls_low = cls_name.lower()

                    if exe_base in _IGNORED_PROCESS_NAMES:
                        return True
                    if "ai video flow" in title_low:
                        return True

                    is_edius_exe = ("edius" in exe_base) or ("grass valley" in exe_path.lower())
                    is_edius_title = bool(re.search(r"\bedius\b", title_low))
                    is_edius_class = cls_low.startswith("edius")

                    if is_edius_exe or is_edius_title or is_edius_class:
                        if title:
                            pid_aux_windows.setdefault(pid_val, []).append(title_low)
                        # Skip floating palettes ("Timeline", "Bin", "Information") as primary menu target
                        if title_low in ("timeline", "bin", "information", "effect", "marker", "source browser"):
                            return True
                        if owner and not title:
                            return True
                        elevated = self._is_pid_elevated(pid_val)
                        std_install = exe_path.lower().startswith((
                            r"c:\program files\grass valley",
                            r"c:\program files (x86)\grass valley",
                        ))
                        parsed = _parse_edius_window_title(title)
                        is_dongle_suspected = bool(
                            (exe_path and not std_install)
                            or bool(elevated)
                            or ("dongle" in title_low)
                        )
                        found.append({
                            "hwnd": int(hwnd),
                            "pid": pid_val,
                            "title": title or "EDIUS",
                            "class_name": cls_name,
                            "exe_path": exe_path,
                            "exe_name": os.path.basename(exe_path) if exe_path else "",
                            "version": parsed["version"],
                            "project_name": parsed["project_name"],
                            "has_open_project": parsed["has_project_in_title"],
                            "elevated": bool(elevated),
                            "is_dongle_suspected": is_dongle_suspected,
                            "has_owner": bool(owner),
                        })
                except Exception:
                    pass
                return True

            cb_func = WNDENUMPROC(_cb)
            user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
            user32.EnumWindows.restype = wintypes.BOOL
            user32.EnumWindows(cb_func, 0)
        except Exception as e:
            logger.debug(f"EnumWindows EDIUS detection failed: {e}")

        # Enrich has_open_project using sibling Timeline/Bin windows of the same EDIUS PID
        for w in found:
            sibs = pid_aux_windows.get(w["pid"], [])
            if any(s in ("timeline", "bin") or "timeline" in s for s in sibs):
                w["has_open_project"] = True

        # Sort: primary unowned main EDIUS window with open project first
        found.sort(key=lambda w: (
            w["has_owner"],
            0 if w["has_open_project"] else 1,
            0 if "edius" in w["exe_name"].lower() else 1,
            0 if w["title"] else 1,
        ))
        return found

    def _copy_to_clipboard(self, text: str) -> bool:
        """Copies a file path to the Windows clipboard (zero external dependencies)."""
        if self._system_os != "Windows" or not text:
            return False
        try:
            import ctypes
            from ctypes import wintypes

            CF_UNICODETEXT = 13
            GMEM_MOVEABLE = 0x0002

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32

            user32.OpenClipboard.argtypes = [wintypes.HWND]
            user32.OpenClipboard.restype = wintypes.BOOL
            user32.EmptyClipboard.restype = wintypes.BOOL
            user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
            user32.SetClipboardData.restype = wintypes.HANDLE
            user32.CloseClipboard.restype = wintypes.BOOL

            kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
            kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
            kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
            kernel32.GlobalUnlock.restype = wintypes.BOOL

            data = (text + "\0").encode("utf-16-le")
            h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not h_mem:
                return False
            ptr = kernel32.GlobalLock(h_mem)
            if not ptr:
                return False
            ctypes.memmove(ptr, data, len(data))
            kernel32.GlobalUnlock(h_mem)

            if user32.OpenClipboard(None):
                try:
                    user32.EmptyClipboard()
                    user32.SetClipboardData(CF_UNICODETEXT, h_mem)
                    return True
                finally:
                    user32.CloseClipboard()
        except Exception as e:
            logger.debug(f"Win32 clipboard copy failed: {e}")
        try:
            subprocess.run(
                ["clip"], input=text.encode("utf-16-le"), check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return True
        except Exception:
            return False

    def _run_ps_direct_import(
        self,
        pid: int,
        hwnd: int,
        files_to_send: List[str],
        prefer_edl: bool = False,
        elevate: bool = False,
        timeout: float = 28.0,
    ) -> Dict[str, Any]:
        """Executes the self-contained Windows PowerShell UIA + Win32 hybrid bridge script.
        When `elevate=True` (Dongle EDIUS is running as Administrator), uses ShellExecuteEx 'runas'
        so Windows grants UIPI access cleanly with a single UAC confirmation."""
        if self._system_os != "Windows":
            return {"sent": False, "error": "Windows only"}

        tmp_dir = tempfile.mkdtemp(prefix="avf_edius_")
        ps_path = os.path.join(tmp_dir, "edius_bridge.ps1")
        files_json = os.path.join(tmp_dir, "files.json")
        res_json = os.path.join(tmp_dir, "result.json")

        try:
            with open(ps_path, "w", encoding="utf-8") as f:
                f.write(_PS_EDIUS_BRIDGE)
            win_files = [os.path.abspath(p).replace("/", "\\") for p in files_to_send]
            with open(files_json, "w", encoding="utf-8") as f:
                json.dump(win_files, f)

            ps_args = [
                "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
                "-File", ps_path,
                "-TargetPid", str(int(pid)),
                "-TargetHwnd", str(int(hwnd)),
                "-FilesJsonPath", files_json,
                "-ResultJsonPath", res_json,
            ]
            if prefer_edl:
                ps_args.append("-PreferEdl")

            if elevate:
                # Elevated launch via Win32 ShellExecuteW("runas") for Admin-mode Dongle EDIUS
                import ctypes
                from ctypes import wintypes

                param_str = " ".join(f'"{a}"' if (" " in a or "\\" in a) else a for a in ps_args)
                shell32 = ctypes.windll.shell32
                shell32.ShellExecuteW.argtypes = [
                    wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                    wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int,
                ]
                shell32.ShellExecuteW.restype = wintypes.HINSTANCE
                rc = shell32.ShellExecuteW(None, "runas", "powershell.exe", param_str, tmp_dir, 0)
                if int(rc) <= 32:
                    return {"sent": False, "uac_cancelled": True, "error": "Admin UAC confirmation cancelled."}
                deadline = time.time() + timeout
                while time.time() < deadline:
                    if os.path.isfile(res_json) and os.path.getsize(res_json) > 2:
                        time.sleep(0.15)
                        break
                    time.sleep(0.25)
            else:
                subprocess.run(
                    ["powershell.exe"] + ps_args,
                    capture_output=True, text=True, timeout=timeout,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )

            if os.path.isfile(res_json):
                with open(res_json, "r", encoding="utf-8-sig") as f:
                    return json.load(f)
            return {"sent": False, "error": "EDIUS bridge timed out waiting for response."}
        except Exception as e:
            return {"sent": False, "error": str(e)}
        finally:
            try:
                import shutil
                shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Discovery & Environment Intelligence
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """Detects installed EDIUS versions on Windows (all drives + registry + live dongle process)."""
        self._installed_apps = []
        seen_paths = set()

        if self._system_os == "Windows":
            search_patterns = []
            for drive in "CDEFGH":
                if os.path.exists(f"{drive}:\\"):
                    search_patterns.append(rf"{drive}:\Program Files\Grass Valley\EDIUS*\EDIUS*.exe")
                    search_patterns.append(rf"{drive}:\Program Files (x86)\Grass Valley\EDIUS*\EDIUS*.exe")

            for pat in search_patterns:
                for exe in glob.glob(pat):
                    low = exe.lower()
                    # EDIUS.exe / EDIUS_X.exe is the editor; the folder also holds tools (EDIUSWatch, EDIUS Setup ...)
                    main = re.fullmatch(r"edius[ _]?(\d+|x|pro|neo|broadcast|workgroup|elite)?\.exe", os.path.basename(low.replace("\\", "/")))
                    if os.path.isfile(exe) and low not in seen_paths and main:
                        seen_paths.add(low)
                        ver = os.path.basename(os.path.dirname(exe)).replace("EDIUS", "").strip() or "Pro"
                        self._installed_apps.append({
                            "name": f"Grass Valley EDIUS {ver}".strip(),
                            "version": ver,
                            "path": exe,
                            "executable": exe,
                        })

            try:
                import winreg
                for root_key in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                    for base_sub in (r"SOFTWARE\Grass Valley", r"SOFTWARE\WOW6432Node\Grass Valley"):
                        try:
                            with winreg.OpenKey(root_key, base_sub) as k:
                                idx = 0
                                while True:
                                    try:
                                        sub_name = winreg.EnumKey(k, idx)
                                        idx += 1
                                        if "edius" not in sub_name.lower():
                                            continue
                                        with winreg.OpenKey(k, sub_name) as sk:
                                            for val_name in ("InstallDir", "Path", "AppPath", ""):
                                                try:
                                                    val, _ = winreg.QueryValueEx(sk, val_name)
                                                    if not isinstance(val, str):
                                                        continue
                                                    cand = val if val.lower().endswith(".exe") else os.path.join(val, "EDIUS.exe")
                                                    if os.path.isfile(cand) and cand.lower() not in seen_paths:
                                                        seen_paths.add(cand.lower())
                                                        ver = sub_name.replace("EDIUS", "").strip() or "Pro"
                                                        self._installed_apps.append({
                                                            "name": f"Grass Valley EDIUS {ver}".strip(),
                                                            "version": ver,
                                                            "path": cand,
                                                            "executable": cand,
                                                        })
                                                except OSError:
                                                    pass
                                    except OSError:
                                        break
                        except OSError:
                            pass
            except Exception:
                pass

            for win in self.detect_running_windows():
                ep = win.get("exe_path") or ""
                if ep and ep.lower() not in seen_paths:
                    seen_paths.add(ep.lower())
                    ver = win.get("version") or "Dongle"
                    self._installed_apps.append({
                        "name": f"Grass Valley EDIUS {ver}".strip(),
                        "version": ver,
                        "path": ep,
                        "executable": ep,
                    })

            if self._installed_apps:
                self._installed_apps.sort(key=lambda x: _edius_version(x["version"]), reverse=True)
                self._active_app = self._installed_apps[0]
            else:
                self._active_app = None
        else:
            self._active_app = None

    def is_running(self) -> bool:
        """Checks if ANY EDIUS window or process is running on Windows (normal OR dongle)."""
        if self._system_os != "Windows":
            return False
        if self.detect_running_windows():
            return True
        try:
            proc = subprocess.run(
                ["tasklist", "/fo", "csv", "/nh"],
                capture_output=True, text=True, timeout=4,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            for line in proc.stdout.splitlines():
                img = line.split(",")[0].strip('"').lower()
                if "edius" in img and img.endswith(".exe"):
                    return True
        except Exception as e:
            logger.debug(f"Process check failed: {e}")
        return False

    def get_status(self) -> Dict[str, Any]:
        """Returns comprehensive smart EDIUS + Dongle + Active Project diagnostics."""
        self.refresh()
        dongle = self.detect_dongles()
        windows = self.detect_running_windows() if self._system_os == "Windows" else []
        running = bool(windows) or self.is_running()
        installed = len(self._installed_apps) > 0 or running
        primary_win = windows[0] if windows else None

        target_elevated = bool(primary_win["elevated"]) if primary_win else False
        self_elevated = self.is_current_process_elevated()
        dongle_detected = bool(dongle["present"]) or bool(primary_win and primary_win["is_dongle_suspected"])
        dongle_vendor = dongle["vendor"] or ("Dongle EDIUS" if (primary_win and primary_win["is_dongle_suspected"]) else "")
        active_project_name = primary_win["project_name"] if primary_win else ""
        has_open_project = bool(primary_win and primary_win["has_open_project"])

        recent_ezps = self.find_recent_projects(limit=5) if self._system_os == "Windows" else []
        active_project_path = ""
        if active_project_name and recent_ezps:
            low_pn = active_project_name.lower()
            for ep in recent_ezps:
                if low_pn in os.path.basename(ep).lower():
                    active_project_path = ep
                    break

        if self._system_os != "Windows":
            ready_mode = "export_only"
        elif running and has_open_project:
            ready_mode = "direct_into_dongle_project" if dongle_detected else "direct_into_open_project"
        elif running:
            ready_mode = "edius_needs_project"
        elif installed and dongle.get("kind") == "project_dongle":
            ready_mode = "dongle_wait_launch"
        elif installed:
            ready_mode = "can_auto_launch"
        else:
            ready_mode = "not_installed"

        return {
            "installed": installed,
            "running": running,
            "has_open_project": has_open_project,
            "active_project_name": active_project_name,
            "active_project_path": active_project_path,
            "recent_projects": recent_ezps[:3],
            "dongle_detected": dongle_detected,
            "dongle_vendor": dongle_vendor,
            "dongle_kind": dongle.get("kind", "none"),
            "window_title": primary_win["title"] if primary_win else "",
            "target_elevated": target_elevated,
            "self_elevated": self_elevated,
            "uipi_blocked": bool(running and target_elevated and not self_elevated),
            "ready_mode": ready_mode,
            "version": (primary_win["version"] if primary_win and primary_win.get("version") else (self._active_app["version"] if self._active_app else None)),
            "app_name": self._active_app["name"] if self._active_app else "Grass Valley EDIUS",
            "app_path": (primary_win["exe_path"] if primary_win and primary_win.get("exe_path") else (self._active_app["path"] if self._active_app else None)),
            "system_os": self._system_os,
            "xml_export_supported": True,
            "edl_export_supported": True,
            "note": (
                f"Active EDIUS connected ({dongle_vendor or 'Standard'})"
                + (f" · Project: {active_project_name}" if active_project_name else "")
                if running else
                "EDIUS auto-opens timelines directly on Windows (Standard & any Dongle supported)."
            ),
        }

    def launch(self, project_path: Optional[str] = None) -> Dict[str, Any]:
        """Launches Grass Valley EDIUS on Windows (never starts a duplicate if already running via dongle).
        Optionally opens a specific .ezp project file directly."""
        self.refresh()
        if self._system_os != "Windows":
            return {
                "success": False,
                "error": "Grass Valley EDIUS runs on Windows. You can still export EDIUS FCP XML & EDL files and transfer them to your Windows EDIUS machine."
            }

        if self.is_running():
            return {
                "success": True,
                "message": "EDIUS is already running (active session preserved — no duplicate launch)."
            }

        if not self._active_app:
            return {
                "success": False,
                "error": "Grass Valley EDIUS not found automatically. Agar aap Dongle use karte hain to pehle apne Dongle se EDIUS open karein — AI Video Flow use turant detect kar lega."
            }

        try:
            cmd = [self._active_app["executable"]]
            if project_path and os.path.isfile(project_path):
                cmd.append(project_path)
            subprocess.Popen(cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return {
                "success": True,
                "message": f"Launching {self._active_app['name']}" + (f" with {os.path.basename(project_path)}" if project_path else "") + "...",
                "app_path": self._active_app["path"],
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to launch EDIUS: {e}"}

    # ------------------------------------------------------------------
    # Smart Direct-Open Bridge (Auto-Detect Dongle + Project -> Direct Open!)
    # ------------------------------------------------------------------

    def send_to_running_edius(
        self,
        xml_paths: List[str],
        edl_paths: Optional[List[str]] = None,
        prefer_edl: bool = False,
        auto_launch: bool = True,
        on_wait: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        """Smartly detects connected Dongle + open EDIUS project, launches EDIUS if closed
        (like Premiere Pro & Resolve), and directly imports the timeline(s) into EDIUS using
        our 3-Tier Win32 + UI Automation bridge (with automatic UAC elevation for Admin dongles)."""
        valid_xmls = [os.path.abspath(p) for p in (xml_paths or []) if p and os.path.isfile(p)]
        valid_edls = [os.path.abspath(p) for p in (edl_paths or []) if p and os.path.isfile(p)]
        target_files = valid_edls if (prefer_edl and valid_edls) else (valid_xmls or valid_edls)

        if not target_files:
            return {"success": False, "sent": False, "error": "Koi EDIUS XML/EDL timeline file nahi mili."}

        output_dir = os.path.dirname(target_files[0])
        notify = on_wait or (lambda _msg: None)

        if self._system_os != "Windows":
            return {
                "success": True,
                "sent": False,
                "manual_needed": True,
                "edius_dir": output_dir,
                "files": target_files,
                "message": (f"{len(target_files)} EDIUS timeline(s) taiyaar hain: {output_dir}. EDIUS sirf Windows par chalta hai, isliye yeh folder "
                            "aur footage wali drive EDIUS wale PC par le jaiye. Wahan File > Import Project > FCP XML se kholiye. "
                            "Clip offline dikhe to Restore Offline Clip me footage ka folder chuniye."),
            }

        # Always copy first file path to clipboard as instant zero-friction backup
        clipboard_ok = self._copy_to_clipboard(target_files[0].replace("/", "\\"))

        # Step 1: Smart Pre-Flight Scan (Dongle + Running EDIUS + Active Project)
        dongle = self.detect_dongles(force=True)
        windows = self.detect_running_windows()

        if dongle["present"]:
            notify(f"🔐 Dongle detected: {dongle['vendor']} ({dongle['kind'].replace('_', ' ')})")

        # Step 2: If EDIUS is closed -> smartly auto-launch (just like Premiere Pro!)
        if not windows and auto_launch:
            self.refresh()
            if self._active_app:
                recent = self.find_recent_projects(limit=3)
                proj_to_open = recent[0] if (recent and dongle.get("kind") != "project_dongle") else None
                if dongle.get("kind") == "project_dongle":
                    notify(f"⏳ {dongle['vendor']} active hai lekin EDIUS abhi band hai — EDIUS launch kar rahe hain (ya apna Dongle project open karein)…")
                else:
                    notify(
                        f"🚀 Launching {self._active_app['name']}"
                        + (f" ({os.path.basename(proj_to_open)})" if proj_to_open else "")
                        + "…"
                    )
                self.launch(project_path=proj_to_open)
                # Poll up to 35 seconds for EDIUS window + open project
                deadline = time.time() + 35.0
                while time.time() < deadline:
                    time.sleep(1.5)
                    windows = self.detect_running_windows()
                    if windows and windows[0].get("has_open_project"):
                        break
                    if windows and (time.time() + 10.0 >= deadline):
                        break

        if not windows:
            return {
                "success": True,
                "sent": False,
                "running": False,
                "dongle_detected": bool(dongle["present"]),
                "dongle_vendor": dongle.get("vendor", ""),
                "clipboard_copied": clipboard_ok,
                "needs_project": True,
                "edius_dir": output_dir,
                "files": target_files,
                "message": (
                    f"{len(target_files)} EDIUS timeline(s) ready! "
                    + (f"({dongle['vendor']} detected) " if dongle["present"] else "")
                    + "Pehle apne Dongle (ya normal EDIUS) me project open karein, phir 'Open again in editor' dabayein "
                    "(XML path clipboard me copy ho chuka hai)."
                ),
            }

        win = windows[0]
        hwnd = win["hwnd"]
        pid = win["pid"]
        proj_label = win.get("project_name") or win.get("title") or "EDIUS"
        dongle_label = dongle["vendor"] if dongle["present"] else ("Dongle EDIUS" if win.get("is_dongle_suspected") else "Standard EDIUS")

        # If EDIUS just opened to its Startup Project screen, wait briefly for user to pick/open project
        if not win.get("has_open_project"):
            notify(f"⏳ EDIUS ({dongle_label}) khul gaya hai — please project open karein (15s wait)…")
            wait_end = time.time() + 15.0
            while time.time() < wait_end:
                time.sleep(1.2)
                refreshed = self.detect_running_windows()
                if refreshed and refreshed[0].get("has_open_project"):
                    win = refreshed[0]
                    hwnd = win["hwnd"]
                    pid = win["pid"]
                    proj_label = win.get("project_name") or win.get("title") or "EDIUS"
                    break

        project_open = bool(win.get("has_open_project"))
        target_elevated = bool(win.get("elevated"))
        self_elevated = self.is_current_process_elevated()
        need_elevate = bool(target_elevated and not self_elevated)

        notify(
            f"🎯 Target EDIUS: {dongle_label} · Project: '{proj_label}'"
            + (" (Admin UAC bridge)" if need_elevate else " (Direct UIA bridge)")
        )

        # Step 3: Run 3-Tier Direct-Open Bridge (auto-elevates cleanly if Dongle EDIUS is Admin!)
        bridge_res = self._run_ps_direct_import(
            pid=pid,
            hwnd=hwnd,
            files_to_send=target_files,
            prefer_edl=prefer_edl,
            elevate=need_elevate,
            timeout=30.0,
        )

        if bridge_res.get("sent"):
            imported = bridge_res.get("imported") or [os.path.basename(target_files[0])]
            method = bridge_res.get("method") or "Direct Bridge"
            return {
                "success": True,
                "sent": True,
                "running": True,
                "dongle_detected": bool(dongle["present"] or win.get("is_dongle_suspected")),
                "dongle_vendor": dongle_label,
                "active_project": proj_label,
                "window_title": win["title"],
                "menu_used": method,
                "imported": imported,
                "edius_dir": output_dir,
                "files": target_files,
                "message": (
                    f"{len(imported)} timeline(s) direct EDIUS ({dongle_label} · '{proj_label}') me open kar di gayi! "
                    f"[{', '.join(imported)}] via {method}."
                ),
            }

        # Clean fallback if UAC was cancelled or a modal popup was blocking EDIUS
        err_detail = bridge_res.get("error") or ""
        if bridge_res.get("uac_cancelled") or need_elevate:
            return {
                "success": True,
                "sent": False,
                "running": True,
                "needs_admin": True,
                "dongle_detected": bool(dongle["present"] or win.get("is_dongle_suspected")),
                "dongle_vendor": dongle_label,
                "active_project": proj_label,
                "clipboard_copied": clipboard_ok,
                "window_title": win["title"],
                "edius_dir": output_dir,
                "files": target_files,
                "message": (
                    f"{dongle_label} ('{proj_label}') Administrator mode me chal raha hai. "
                    "UAC prompt par 'Yes' dabayein (ya AI Video Flow ko 'Run as Administrator' se open karein) — "
                    "YA abhi EDIUS me File -> Import Project -> FCP XML -> Ctrl+V + Enter karein (path clipboard me ready hai)!"
                ),
            }

        return {
            "success": True,
            "sent": False,
            "running": True,
            "dongle_detected": bool(dongle["present"] or win.get("is_dongle_suspected")),
            "dongle_vendor": dongle_label,
            "active_project": proj_label,
            "clipboard_copied": clipboard_ok,
            "needs_project": not project_open,
            "window_title": win["title"],
            "edius_dir": output_dir,
            "files": target_files,
            "message": (
                f"EDIUS ({dongle_label} · '{proj_label}') me auto-import complete nahi ho saka"
                + (f" ({err_detail})" if err_detail else "")
                + ". XML path clipboard me copy hai: EDIUS me File -> Import Project -> FCP XML -> Ctrl+V karein."
            ),
        }

    def send_when_ready(
        self,
        xml_paths: List[str],
        edl_paths: Optional[List[str]] = None,
        wait_seconds: float = 900.0,
        poll_seconds: float = 3.0,
        on_wait: Optional[Callable[[str], None]] = None,
        on_done: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """Waits until an EDIUS window with an open project shows up (a dongle user opens EDIUS from their own
        dongle launcher, a normal user from the Start menu) and then sends the timelines by itself - nobody has
        to come back and press 'Send again'. Only one such wait runs at a time: a newer one replaces it."""
        self._watch_id = getattr(self, "_watch_id", 0) + 1
        my_id = self._watch_id
        deadline = time.time() + max(float(wait_seconds), 0.0)
        result: Dict[str, Any] = {"success": True, "sent": False, "timed_out": True,
                                  "message": "EDIUS me project nahi khula - 'Open again in editor' dabayein jab EDIUS taiyaar ho."}
        while self._system_os == "Windows" and time.time() < deadline:
            if getattr(self, "_watch_id", 0) != my_id:
                result = {"success": True, "sent": False, "replaced": True, "message": ""}
                break
            wins = self.detect_running_windows()
            if wins and wins[0].get("has_open_project"):
                time.sleep(min(2.0, poll_seconds))        # let the project finish loading
                result = self.send_to_running_edius(xml_paths, edl_paths, auto_launch=False, on_wait=on_wait)
                break
            time.sleep(poll_seconds)
        if on_done and not result.get("replaced"):
            try:
                on_done(result)
            except Exception:
                pass
        return result

    def cancel_waiting(self) -> None:
        self._watch_id = getattr(self, "_watch_id", 0) + 1

    # ------------------------------------------------------------------
    # Universal FCP XML (xmeml v4) + CMX 3600 EDL Export
    # ------------------------------------------------------------------

    def export_plan_to_edius_xml(
        self,
        plan: Dict[str, Any],
        output_xml_path: str,
        audio_file_path: Optional[str] = None,
        sequence_name: Optional[str] = None,
        fps: Optional[float] = None,
        aspect_ratio: str = "16:9",
        broll_clips: Optional[List[Dict[str, Any]]] = None,
        also_export_edl: bool = True,
    ) -> Dict[str, Any]:
        """
        Generates an authentic Apple Final Cut Pro XML (xmeml v4) specifically formatted
        for Grass Valley EDIUS (v7, v8, v9, X, 11) with URL-encoded paths, guaranteed file
        durations, linked V1/A1 clipitems, auto-detected FPS, and companion CMX 3600 .edl.
        """
        try:
            clips = plan.get("clips", [])
            tracks = plan.get("tracks") or []
            if not clips and not tracks:
                return {"success": False, "error": "No clips present in plan to export."}

            resolved_fps = _normalize_fps(fps)[0] if fps else _detect_plan_fps(plan, default_fps=25.0)
            os.makedirs(os.path.dirname(os.path.abspath(output_xml_path)), exist_ok=True)
            edl_path = os.path.splitext(output_xml_path)[0] + ".edl"

            if tracks:
                from packages.ai_engine.fcp_xml import write_track_sequence
                seq_name = sequence_name or plan.get("sequence_name") or "EDIUS_Multicam"
                n = write_track_sequence(
                    output_xml_path, seq_name, tracks, fps=resolved_fps,
                    music_path=audio_file_path or plan.get("audio") or "",
                    music_seconds=float(plan.get("audio_duration") or 0),
                )
                edl_out = None
                if also_export_edl and tracks[0]:
                    edl_res = self.export_plan_to_edius_edl(
                        {"clips": tracks[0], "sequence_name": seq_name},
                        edl_path, sequence_name=seq_name, fps=resolved_fps,
                    )
                    if edl_res.get("success"):
                        edl_out = edl_path
                self.write_edius_instructions(os.path.dirname(os.path.abspath(output_xml_path)))
                return {
                    "success": True, "xml_path": output_xml_path, "edl_path": edl_out,
                    "sequence_name": seq_name, "clip_count": n, "tracks": len(tracks),
                    "fps": resolved_fps, "target_nle": "edius",
                }

            broll = broll_clips or plan.get("broll_clips") or []
            seq_name = sequence_name or plan.get("sequence_name") or "EDIUS_Wedding_Timeline"

            xml_content = self._build_edius_xml(
                clips=clips,
                broll_clips=broll,
                sequence_name=seq_name,
                audio_file_path=audio_file_path or plan.get("audio"),
                fps=resolved_fps,
                aspect_ratio=aspect_ratio,
            )

            with open(output_xml_path, "w", encoding="utf-8") as f:
                f.write(xml_content)

            edl_out = None
            if also_export_edl:
                edl_res = self.export_plan_to_edius_edl(
                    plan, edl_path, sequence_name=seq_name, fps=resolved_fps,
                )
                if edl_res.get("success"):
                    edl_out = edl_path

            self.write_edius_instructions(os.path.dirname(os.path.abspath(output_xml_path)))

            logger.info(f"Exported EDIUS XML+EDL to {output_xml_path} ({len(clips)} A-roll, {len(broll)} B-roll, {resolved_fps} fps)")
            return {
                "success": True,
                "xml_path": output_xml_path,
                "edl_path": edl_out,
                "sequence_name": seq_name,
                "clip_count": len(clips),
                "broll_count": len(broll),
                "fps": resolved_fps,
                "target_nle": "edius",
                "message": f"EDIUS {resolved_fps:g} fps XML & EDL exported ({len(clips)} clips) — ready for Standard & Dongle EDIUS!",
            }
        except Exception as e:
            logger.error(f"Failed to export EDIUS XML: {e}")
            return {"success": False, "error": str(e)}

    def export_plan_to_edius_edl(
        self,
        plan: Dict[str, Any],
        output_edl_path: str,
        sequence_name: Optional[str] = None,
        fps: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Generates a clean CMX 3600 .edl file that imports into ANY open Dongle EDIUS
        project via File -> Import Project -> EDL without closing the dongle project."""
        try:
            clips = plan.get("clips") or []
            if not clips:
                return {"success": False, "error": "No clips present for EDL export."}

            resolved_fps = _normalize_fps(fps)[0] if fps else _detect_plan_fps(plan, default_fps=25.0)
            _, fps_int, _ = _normalize_fps(resolved_fps)
            from packages.ai_engine.fcp_xml import at_timebase
            seq_clips = at_timebase(clips, resolved_fps, sequential=True)

            title = (sequence_name or plan.get("sequence_name") or "AI_VIDEO_FLOW").upper()
            lines = [
                f"TITLE: {title}",
                "FCM: NON-DROP FRAME",
                "",
            ]

            rec_cursor = 0
            written = 0
            for idx, clip in enumerate(seq_clips, 1):
                file_path = clip.get("file_path") or clip.get("path") or ""
                if not file_path:
                    continue
                if clip.get("in_frame") is not None and clip.get("out_frame") is not None:
                    src_in = max(int(clip["in_frame"]), 0)
                    src_out = max(int(clip["out_frame"]), src_in + 1)
                else:
                    src_in = max(int(round(float(clip.get("in_seconds", 0.0)) * fps_int)), 0)
                    src_out = max(int(round(float(clip.get("out_seconds", 3.0)) * fps_int)), src_in + 1)

                dur = max(src_out - src_in, 1)
                rec_in = rec_cursor
                rec_out = rec_cursor + dur
                rec_cursor = rec_out

                reel = _edl_reel_name(file_path, idx)
                lines.append(
                    f"{idx:03d}  {reel:<8s} AA/V  C        "
                    f"{_frames_to_tc(src_in, fps_int)} {_frames_to_tc(src_out, fps_int)} "
                    f"{_frames_to_tc(rec_in, fps_int)} {_frames_to_tc(rec_out, fps_int)}"
                )
                lines.append(f"* FROM CLIP NAME: {os.path.basename(file_path)}")
                lines.append(f"* SOURCE FILE: {os.path.abspath(file_path)}")
                lines.append("")
                written += 1

            os.makedirs(os.path.dirname(os.path.abspath(output_edl_path)), exist_ok=True)
            with open(output_edl_path, "w", encoding="utf-8", newline="\r\n") as f:
                f.write("\n".join(lines))

            return {"success": True, "edl_path": output_edl_path, "clip_count": written, "fps": resolved_fps}
        except Exception as e:
            logger.error(f"Failed to export EDIUS EDL: {e}")
            return {"success": False, "error": str(e)}

    def write_edius_instructions(self, output_dir: str) -> str:
        """Writes a clear guide covering both Standard EDIUS and ANY Dongle EDIUS setup."""
        guide_path = os.path.join(output_dir, "HOW_TO_OPEN_IN_EDIUS_EZP.txt")
        try:
            content = (
                "==================================================================\n"
                "   GRASS VALLEY EDIUS — STANDARD & DONGLE PROJECT GUIDE (.XML/.EDL)\n"
                "==================================================================\n"
                "Yeh exported timelines (FCP XML + CMX 3600 EDL) EDIUS 7, 8, 9, X\n"
                "aur EDIUS 11 ke saath 100% compatible hain — chahe aap direct EDIUS\n"
                "chala rahe hon YA kisi bhi company ka Wedding Dongle!\n\n"
                "DIRECT AUTO-OPEN (Standard & Dongle EDIUS):\n"
                "1. Agar aap Dongle use karte hain to pehle Dongle se EDIUS project\n"
                "   open rakhein — AI Video Flow dongle aur project dono detect karke\n"
                "   seedhe usi project me timeline open kar deta hai!\n"
                "2. Agar Admin UAC popup aaye (Dongle Admin mode ke liye), 'Yes' dabayein.\n\n"
                "MANUAL BACKUP (2-Second Import):\n"
                "   - EDIUS me jayein: File -> Import Project -> FCP XML...\n"
                "   - Ctrl+V + Enter dabayein (XML path clipboard me ready hota hai)\n"
                "   - Purane EDIUS/Dongle ke liye File -> Import Project -> EDL... bhi ready hai.\n"
                "==================================================================\n"
            )
            with open(guide_path, "w", encoding="utf-8") as f:
                f.write(content)
            return guide_path
        except Exception as e:
            logger.debug(f"Failed to write EDIUS guide: {e}")
            return guide_path

    def _build_edius_xml(
        self,
        clips: List[Dict[str, Any]],
        broll_clips: List[Dict[str, Any]],
        sequence_name: str,
        audio_file_path: Optional[str],
        fps: float = 25.0,
        aspect_ratio: str = "16:9",
    ) -> str:
        """Constructs FCP 7 XML (xmeml v4) cleanly structured for EDIUS Pro 7/8/9/X/11
        with URL-encoded file URIs, guaranteed file durations, audio format block,
        linked V1/A1 clipitems, NTSC/PAL flag, and DOCTYPE."""
        from packages.ai_engine.fcp_xml import at_timebase, describe_files, append_transition_item

        exact_fps, fps_int, is_ntsc = _normalize_fps(fps)
        ntsc_str = "TRUE" if is_ntsc else "FALSE"

        clips = at_timebase(clips, exact_fps, sequential=True)
        broll_clips = at_timebase(broll_clips or [], exact_fps)
        is_vertical = "9:16" in aspect_ratio or "vertical" in aspect_ratio.lower()
        is_square = "1:1" in aspect_ratio
        width = 1080 if (is_vertical or is_square) else 1920
        height = 1080 if is_square else (1920 if is_vertical else 1080)

        root = ET.Element("xmeml", version="4")
        project = ET.SubElement(root, "project")
        ET.SubElement(project, "name").text = sequence_name

        children = ET.SubElement(project, "children")
        sequence = ET.SubElement(children, "sequence", id="sequence-edius-1")
        ET.SubElement(sequence, "uuid").text = str(uuid.uuid4()).upper()
        ET.SubElement(sequence, "name").text = sequence_name
        seq_dur_el = ET.SubElement(sequence, "duration")

        rate = ET.SubElement(sequence, "rate")
        ET.SubElement(rate, "timebase").text = str(fps_int)
        ET.SubElement(rate, "ntsc").text = ntsc_str

        tc = ET.SubElement(sequence, "timecode")
        tc_rate = ET.SubElement(tc, "rate")
        ET.SubElement(tc_rate, "timebase").text = str(fps_int)
        ET.SubElement(tc_rate, "ntsc").text = ntsc_str
        ET.SubElement(tc, "string").text = "00:00:00:00"
        ET.SubElement(tc, "frame").text = "0"
        ET.SubElement(tc, "displayformat").text = "NDF"

        media = ET.SubElement(sequence, "media")
        video = ET.SubElement(media, "video")

        vformat = ET.SubElement(video, "format")
        sample_char = ET.SubElement(vformat, "samplecharacteristics")
        v_rate = ET.SubElement(sample_char, "rate")
        ET.SubElement(v_rate, "timebase").text = str(fps_int)
        ET.SubElement(v_rate, "ntsc").text = ntsc_str
        ET.SubElement(sample_char, "width").text = str(width)
        ET.SubElement(sample_char, "height").text = str(height)
        ET.SubElement(sample_char, "anamorphic").text = "FALSE"
        ET.SubElement(sample_char, "pixelaspectratio").text = "square"
        ET.SubElement(sample_char, "fielddominance").text = "none"

        files_defined: Dict[str, str] = {}

        def _attach_file(parent_item: ET.Element, file_path: str) -> None:
            abs_p = os.path.abspath(file_path)
            if abs_p in files_defined:
                ET.SubElement(parent_item, "file", id=files_defined[abs_p])
                return
            fid = f"file-edius-{len(files_defined) + 1}"
            files_defined[abs_p] = fid
            file_elem = ET.SubElement(parent_item, "file", id=fid)
            ET.SubElement(file_elem, "name").text = os.path.basename(abs_p)
            ET.SubElement(file_elem, "pathurl").text = _edius_pathurl(abs_p)
            frate = ET.SubElement(file_elem, "rate")
            ET.SubElement(frate, "timebase").text = str(fps_int)
            ET.SubElement(frate, "ntsc").text = ntsc_str

        def _add_link(clipitem: ET.Element, v_id: str, a_id: str) -> None:
            lv = ET.SubElement(clipitem, "link")
            ET.SubElement(lv, "linkclipref").text = v_id
            ET.SubElement(lv, "mediatype").text = "video"
            ET.SubElement(lv, "trackindex").text = "1"
            ET.SubElement(lv, "clipindex").text = v_id.rsplit("-", 1)[-1]
            la = ET.SubElement(clipitem, "link")
            ET.SubElement(la, "linkclipref").text = a_id
            ET.SubElement(la, "mediatype").text = "audio"
            ET.SubElement(la, "trackindex").text = "1"
            ET.SubElement(la, "clipindex").text = a_id.rsplit("-", 1)[-1]

        # -------------------------------------------------------------
        # Video Track 1: Primary A-Roll Story Cuts
        # -------------------------------------------------------------
        vtrack1 = ET.SubElement(video, "track")
        ET.SubElement(vtrack1, "enabled").text = "TRUE"
        ET.SubElement(vtrack1, "locked").text = "FALSE"
        curr_frame = 0
        placed_clips: List[Tuple[int, str, int, int, int, int]] = []

        for idx, clip in enumerate(clips, 1):
            file_path = clip.get("file_path") or clip.get("path") or ""
            if not file_path:
                continue

            in_frame = max(int(clip.get("in_frame", 0)), 0)
            out_frame = max(int(clip.get("out_frame", in_frame + int(fps_int * 3))), in_frame + 1)
            dur_frames = max(out_frame - in_frame, 1)

            # Native FCP7 XML transition entering this clip (natively parsed by EDIUS 7/8/9/X/11 & Dongles!)
            trans_kind = str(clip.get("transition") or "cut").strip().lower()
            if idx > 1 and trans_kind not in ("", "cut", "none"):
                trans_sec = float(clip.get("transition_duration") or 0.4)
                trans_f = max(4, min(int(round(trans_sec * exact_fps)), dur_frames // 2))
                append_transition_item(vtrack1, trans_kind, curr_frame, trans_f, fps_int, ntsc_str)

            v_id = f"clipitem-v1-{idx}"
            a_id = f"clipitem-a1-{idx}"
            clipitem = ET.SubElement(vtrack1, "clipitem", id=v_id)
            ET.SubElement(clipitem, "name").text = os.path.basename(file_path)
            ET.SubElement(clipitem, "enabled").text = "TRUE"
            ET.SubElement(clipitem, "duration").text = str(dur_frames)

            crate = ET.SubElement(clipitem, "rate")
            ET.SubElement(crate, "timebase").text = str(fps_int)
            ET.SubElement(crate, "ntsc").text = ntsc_str

            ET.SubElement(clipitem, "start").text = str(curr_frame)
            ET.SubElement(clipitem, "end").text = str(curr_frame + dur_frames)
            ET.SubElement(clipitem, "in").text = str(in_frame)
            ET.SubElement(clipitem, "out").text = str(out_frame)
            ET.SubElement(clipitem, "anamorphic").text = "FALSE"
            ET.SubElement(clipitem, "pixelaspectratio").text = "square"
            _attach_file(clipitem, file_path)
            _add_link(clipitem, v_id, a_id)

            placed_clips.append((idx, file_path, curr_frame, dur_frames, in_frame, out_frame))
            curr_frame += dur_frames

        # -------------------------------------------------------------
        # Video Track 2: B-Roll Cutaways
        # -------------------------------------------------------------
        if broll_clips:
            vtrack2 = ET.SubElement(video, "track")
            ET.SubElement(vtrack2, "enabled").text = "TRUE"
            ET.SubElement(vtrack2, "locked").text = "FALSE"
            for b_idx, bclip in enumerate(broll_clips, 1):
                b_path = bclip.get("file_path") or ""
                if not b_path:
                    continue
                b_start = max(int(round(float(bclip.get("timeline_start", 0.0)) * exact_fps)), 0)
                b_in = max(int(bclip.get("in_frame", 0)), 0)
                b_dur = max(int(round(float(bclip.get("duration", 2.4)) * exact_fps)), 1)
                b_out = b_in + b_dur

                b_item = ET.SubElement(vtrack2, "clipitem", id=f"clipitem-v2-{b_idx}")
                ET.SubElement(b_item, "name").text = os.path.basename(b_path)
                ET.SubElement(b_item, "enabled").text = "TRUE"
                ET.SubElement(b_item, "duration").text = str(b_dur)

                bcrate = ET.SubElement(b_item, "rate")
                ET.SubElement(bcrate, "timebase").text = str(fps_int)
                ET.SubElement(bcrate, "ntsc").text = ntsc_str

                ET.SubElement(b_item, "start").text = str(b_start)
                ET.SubElement(b_item, "end").text = str(b_start + b_dur)
                ET.SubElement(b_item, "in").text = str(b_in)
                ET.SubElement(b_item, "out").text = str(b_out)
                _attach_file(b_item, b_path)

        # -------------------------------------------------------------
        # Audio Tracks: Format + A1 (Dialogue / Ambient) + A2 (BGM Music)
        # -------------------------------------------------------------
        audio_elem = ET.SubElement(media, "audio")
        aformat = ET.SubElement(audio_elem, "format")
        asc = ET.SubElement(aformat, "samplecharacteristics")
        ET.SubElement(asc, "depth").text = "16"
        ET.SubElement(asc, "samplerate").text = "48000"

        # Track A1: Camera sync audio
        atrack1 = ET.SubElement(audio_elem, "track")
        ET.SubElement(atrack1, "enabled").text = "TRUE"
        ET.SubElement(atrack1, "locked").text = "FALSE"
        for idx, file_path, start_f, dur_frames, in_frame, out_frame in placed_clips:
            v_id = f"clipitem-v1-{idx}"
            a_id = f"clipitem-a1-{idx}"
            aclipitem = ET.SubElement(atrack1, "clipitem", id=a_id)
            ET.SubElement(aclipitem, "name").text = os.path.basename(file_path)
            ET.SubElement(aclipitem, "enabled").text = "TRUE"
            ET.SubElement(aclipitem, "duration").text = str(dur_frames)

            arate = ET.SubElement(aclipitem, "rate")
            ET.SubElement(arate, "timebase").text = str(fps_int)
            ET.SubElement(arate, "ntsc").text = ntsc_str

            ET.SubElement(aclipitem, "start").text = str(start_f)
            ET.SubElement(aclipitem, "end").text = str(start_f + dur_frames)
            ET.SubElement(aclipitem, "in").text = str(in_frame)
            ET.SubElement(aclipitem, "out").text = str(out_frame)
            _attach_file(aclipitem, file_path)

            st = ET.SubElement(aclipitem, "sourcetrack")
            ET.SubElement(st, "mediatype").text = "audio"
            ET.SubElement(st, "trackindex").text = "1"
            _add_link(aclipitem, v_id, a_id)

        # Track A2: Background Music Bed
        if audio_file_path and os.path.isfile(audio_file_path):
            atrack2 = ET.SubElement(audio_elem, "track")
            ET.SubElement(atrack2, "enabled").text = "TRUE"
            ET.SubElement(atrack2, "locked").text = "FALSE"
            total_dur = max(curr_frame, int(fps_int * 30))

            mclipitem = ET.SubElement(atrack2, "clipitem", id="clipitem-bgm-1")
            ET.SubElement(mclipitem, "name").text = os.path.basename(audio_file_path)
            ET.SubElement(mclipitem, "enabled").text = "TRUE"
            ET.SubElement(mclipitem, "duration").text = str(total_dur)

            mrate = ET.SubElement(mclipitem, "rate")
            ET.SubElement(mrate, "timebase").text = str(fps_int)
            ET.SubElement(mrate, "ntsc").text = ntsc_str

            ET.SubElement(mclipitem, "start").text = "0"
            ET.SubElement(mclipitem, "end").text = str(total_dur)
            ET.SubElement(mclipitem, "in").text = "0"
            ET.SubElement(mclipitem, "out").text = str(total_dur)
            _attach_file(mclipitem, audio_file_path)

            mst = ET.SubElement(mclipitem, "sourcetrack")
            ET.SubElement(mst, "mediatype").text = "audio"
            ET.SubElement(mst, "trackindex").text = "1"

        seq_dur_el.text = str(max(curr_frame, 1))

        # Populate full <media> + guaranteed <duration> metadata on <file> nodes
        try:
            describe_files(root)
        except Exception as e:
            logger.debug(f"describe_files note: {e}")

        rough = ET.tostring(root, encoding="utf-8")
        parsed = minidom.parseString(rough)
        pretty = parsed.toprettyxml(indent="  ", encoding="UTF-8").decode("utf-8")
        if "<!DOCTYPE xmeml>" not in pretty:
            pretty = pretty.replace("?>", "?>\n<!DOCTYPE xmeml>", 1)
        return pretty


# Global instance
edius_adapter = EdiusAdapter()
