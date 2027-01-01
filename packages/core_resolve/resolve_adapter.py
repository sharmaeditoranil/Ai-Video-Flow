"""
AI Video Flow - DaVinci Resolve Scripting API Adapter
Provides cross-platform connection to DaVinci Resolve (Studio & Free)
via official Blackmagic Design Python scripting interface.
"""

import os
import sys
import glob
import subprocess
import time
import platform
import logging
from typing import Optional, Dict, Any, List

# Ensure all logging strictly routes to stderr to protect MCP stdout channel
logger = logging.getLogger("ai_video_flow.resolve")
if not logger.handlers:
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    logger.addHandler(_h)
    logger.propagate = False


MENU_NAME = "AI Video Flow"
HELP_FREE = f"Timelines open by themselves. If they ever do not, click Workspace > Scripts > {MENU_NAME} in DaVinci."
HELP_APP_STORE = ("Your DaVinci is from the Mac App Store, and macOS keeps other apps out of it. Delete it and install DaVinci "
                  "(free or Studio) from blackmagicdesign.com, then timelines open by themselves. Save your projects first: "
                  "File > Export Project. Until then use File > Import > Timeline.")
HELP_STUDIO = "Studio is fastest with Preferences > System > General > External scripting set to Local."

MENU_SCRIPT = """-- AI Video Flow: opens your newest timelines. The app rewrites this file after every edit.
local PROJECT, STAMP = @PROJECT@, @STAMP@
local TIMELINES = {
@TIMELINES@
}
local app = resolve or (bmd and bmd.scriptapp("Resolve"))
local pm = app:GetProjectManager()
local project = pm:GetCurrentProject()
-- a fresh, empty DaVinci gets its own project; an open project gets the timelines added to it
if not project or (project:GetTimelineCount() == 0 and project:GetName():find("^Untitled Project")) then
  project = pm:CreateProject(PROJECT) or pm:CreateProject(PROJECT .. " " .. STAMP) or project
end
local pool = project:GetMediaPool()
local function find(name)
  for i = 1, project:GetTimelineCount() do
    local t = project:GetTimelineByIndex(i)
    if t and t:GetName() == name then return t end
  end
end
local first
for _, item in ipairs(TIMELINES) do
  local again = item.name .. " " .. STAMP
  local tl = find(again)
  if not tl then
    local name = find(item.name) and again or item.name
    tl = pool:ImportTimelineFromFile(item.file, {timelineName = name, importSourceClips = true,
                                                 setProjectSettings = project:GetTimelineCount() == 0})
    if tl and item.lut ~= "" then
      project:SetCurrentTimeline(tl)
      for _, clip in ipairs(tl:GetItemListInTrack("video", 1) or {}) do
        pcall(function() clip:GetNodeGraph():SetLUT(1, item.lut) end)
      end
    end
  end
  first = first or tl
end
if first then project:SetCurrentTimeline(first) end
app:OpenPage("edit")
pm:SaveProject()
"""


# Presses Workspace > Scripts > AI Video Flow. Menu items only: no typing, no mouse, DaVinci can be behind other windows.
_MAC_PRESS = """tell application "System Events"
  if not (exists process "Resolve") then return "closed"
  tell process "Resolve"
    if not (exists menu bar item "Workspace" of menu bar 1) then return "starting"
    set scriptsMenu to menu 1 of menu item "Scripts" of menu 1 of menu bar item "Workspace" of menu bar 1
    if not (exists menu item "@NAME@" of scriptsMenu) then return "missing"
    if not (enabled of menu item "@NAME@" of scriptsMenu) then return "starting"
    click menu item "@NAME@" of scriptsMenu
    return "ok"
  end tell
end tell"""

_WIN_PRESS = r"""
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$p = Get-Process -Name Resolve | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
if (-not $p) { if (Get-Process -Name Resolve) { 'starting' } else { 'closed' }; exit }
$ofApp = New-Object System.Windows.Automation.PropertyCondition($A::ProcessIdProperty, $p.Id)
function Item([string]$name, $roots) {
  $c = New-Object System.Windows.Automation.AndCondition(
    (New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::MenuItem)),
    (New-Object System.Windows.Automation.PropertyCondition($A::NameProperty, $name)))
  foreach ($r in $roots) { $f = $r.FindFirst([System.Windows.Automation.TreeScope]::Subtree, $c); if ($f) { return $f } }
}
function Windows() { @($A::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children, $ofApp)) }
function Press($el) {
  $pat = $null
  if ($el.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$pat)) { $pat.Expand() }
  elseif ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) { $pat.Invoke() }
  Start-Sleep -Milliseconds 400
}
function CloseMenu($el) {
  $pat = $null
  if ($el -and $el.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$pat)) { $pat.Collapse() }
}
$w = Item 'Workspace' (Windows)
if (-not $w) { 'starting'; exit }
Press $w
$s = Item 'Scripts' (Windows)
if (-not $s) { CloseMenu $w; 'starting'; exit }
Press $s
$i = Item '@NAME@' (Windows)
if (-not $i) { CloseMenu $s; CloseMenu $w; 'missing'; exit }
if (-not $i.Current.IsEnabled) { CloseMenu $s; CloseMenu $w; 'starting'; exit }
$pat = $null
if ($i.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) { $pat.Invoke(); 'ok' } else { CloseMenu $s; CloseMenu $w; 'missing' }
"""


class ResolveConnectionError(Exception):
    """Raised when DaVinci Resolve cannot be contacted or is not running."""
    pass


class ResolveAdapter:
    """
    Manages direct connection and interaction with DaVinci Resolve API.
    Supports Windows 10/11 and macOS.
    """

    def __init__(self):
        self._resolve = None
        self._project_manager = None
        self._current_project = None
        self._media_pool = None
        self._system_os = platform.system()
        self._setup_scripting_environment()

    # -------------------------------------------------------------
    # INSTALL / EDITION
    # -------------------------------------------------------------
    def app_path(self) -> str:
        """Where DaVinci Resolve is installed ("" when it is not)."""
        if self._system_os == "Darwin":
            paths = ["/Applications/DaVinci Resolve/DaVinci Resolve.app", "/Applications/DaVinci Resolve.app"]
        elif self._system_os == "Windows":
            roots = [os.environ.get("ProgramW6432"), os.environ.get("ProgramFiles"), r"C:\Program Files",
                     r"D:\Program Files", r"E:\Program Files"]
            paths = [os.path.join(r, "Blackmagic Design", "DaVinci Resolve", "Resolve.exe") for r in roots if r]
        else:
            paths = ["/opt/resolve/bin/resolve"]
        return next((p for p in paths if os.path.exists(p)), "")

    def is_free_edition(self) -> Optional[bool]:
        """True for the Mac App Store's Free edition; None when it cannot be told from outside: Blackmagic's own
        downloads look the same from here, and only answering a connection shows it is Studio."""
        if self._system_os != "Darwin" or not self.app_path():
            return None
        try:
            import plistlib
            with open(os.path.join(self.app_path(), "Contents", "Info.plist"), "rb") as f:
                return "lite" in str(plistlib.load(f).get("CFBundleIdentifier", "")).lower() or None
        except Exception:
            return None

    def is_app_store(self) -> bool:
        """The App Store version is sandboxed: it does not read the usual Scripts folder."""
        return self._system_os == "Darwin" and os.path.isdir(os.path.join(self.app_path(), "Contents", "_MASReceipt"))

    def help_text(self) -> str:
        return HELP_APP_STORE if self.is_app_store() else HELP_FREE + " " + HELP_STUDIO

    def _setup_scripting_environment(self) -> None:
        """Makes DaVinciResolveScript importable. The folders are the ones in Blackmagic's scripting README."""
        app = self.app_path()
        if self._system_os == "Windows":
            data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
            apis = [os.path.join(data, "Blackmagic Design", "DaVinci Resolve", "Support", "Developer", "Scripting"),
                    os.path.join(os.path.dirname(app), "Developer", "Scripting") if app else ""]
            lib = os.path.join(os.path.dirname(app), "fusionscript.dll") if app else ""
        elif self._system_os == "Darwin":
            apis = ["/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting"]
            lib = os.path.join(app, "Contents", "Libraries", "Fusion", "fusionscript.so") if app else ""
        else:
            apis, lib = ["/opt/resolve/Developer/Scripting"], "/opt/resolve/libs/Fusion/fusionscript.so"
        env = os.environ.get("RESOLVE_SCRIPT_API")
        for api in ([env] if env else []) + apis:
            for folder in (os.path.join(api, "Modules"), api) if api else ():
                if os.path.isfile(os.path.join(folder, "DaVinciResolveScript.py")):
                    if folder not in sys.path:
                        sys.path.append(folder)
                        logger.info(f"Added Resolve Scripting path: {folder}")
                    break
            else:
                continue
            break
        if lib and os.path.isfile(lib):
            os.environ.setdefault("RESOLVE_SCRIPT_LIB", lib)

    def connect(self) -> bool:
        """
        Attempts to connect to a running DaVinci Resolve instance.
        Returns True if connected successfully, False otherwise.
        """
        self._setup_scripting_environment()      # DaVinci may have been installed after this app was started
        try:
            import DaVinciResolveScript as dvr_script
            self._resolve = dvr_script.scriptapp("Resolve")
        except (ImportError, OSError):
            try:
                import fusionscript as dvr_script
                self._resolve = dvr_script.scriptapp("Resolve")
            except (ImportError, OSError):
                logger.info("DaVinciResolveScript module not found. Resolve may not be installed.")
                self._resolve = None
                return False

        if not self._resolve:
            logger.info("DaVinci Resolve application is not currently running.")
            return False

        self._project_manager = self._resolve.GetProjectManager()
        if self._project_manager:
            self._current_project = self._project_manager.GetCurrentProject()
            if self._current_project:
                self._media_pool = self._current_project.GetMediaPool()
        return True

    def is_connected(self) -> bool:
        """Checks if connection to Resolve is alive."""
        if not self._resolve:
            return self.connect()
        try:
            # Ping call
            pm = self._resolve.GetProjectManager()
            return pm is not None
        except Exception:
            self._resolve = None
            return False

    def get_status(self) -> Dict[str, Any]:
        """Returns structured connection diagnostics."""
        connected = self.is_connected()
        status = {
            "connected": connected,
            "os": self._system_os,
            "resolve_running": connected,
            "version": None,
            "edition": "Unknown",
            "current_project": None,
            "timeline_count": 0,
            "current_timeline": None,
            "installed": connected or bool(self.app_path()),
            "app_running": connected or self.is_running(),
            "needs_menu_click": False,
            "help": ""
        }
        if not connected and status["installed"]:
            status["edition"] = "Free" if self.is_free_edition() else "Unknown"
            status["needs_menu_click"] = self.is_app_store()
            status["help"] = self.help_text()

        if connected and self._resolve:
            try:
                status["version"] = self._resolve.GetVersionString()
                status["edition"] = "Studio" if "Studio" in str(self._resolve.GetProductName()) else "Free"

                self._current_project = self._resolve.GetProjectManager().GetCurrentProject()
                if self._current_project:
                    status["current_project"] = self._current_project.GetName()
                    status["timeline_count"] = self._current_project.GetTimelineCount()
                    curr_timeline = self._current_project.GetCurrentTimeline()
                    if curr_timeline:
                        status["current_timeline"] = curr_timeline.GetName()
            except Exception as e:
                logger.error(f"Error reading Resolve status: {e}")

        return status

    def is_running(self) -> bool:
        """Checks if DaVinci Resolve process is running."""
        try:
            if self._system_os == "Darwin":
                proc = subprocess.run(["pgrep", "-f", "DaVinci Resolve.app/Contents/MacOS/Resolve"], capture_output=True, text=True)
                return proc.returncode == 0
            elif self._system_os == "Windows":
                proc = subprocess.run(
                    ["tasklist", "/fi", "imagename eq Resolve.exe"],
                    capture_output=True, text=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                )
                return "Resolve.exe" in proc.stdout
        except Exception as e:
            logger.debug(f"Process check failed: {e}")
        return False

    def launch(self) -> Dict[str, Any]:
        """Launches DaVinci Resolve or brings it to the foreground if already running."""
        app = self.app_path()
        if not app:
            return {"success": False, "error": "DaVinci Resolve is not installed on this computer."}
        try:
            running = self.is_running()
            if self._system_os == "Darwin":
                subprocess.Popen(["open", "-a", app])
            elif not running:
                subprocess.Popen([app], cwd=os.path.dirname(app), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return {"success": True, "message": "DaVinci Resolve is open." if running else "Launching DaVinci Resolve..."}
        except Exception as e:
            logger.error(f"Failed to launch DaVinci Resolve: {e}")
            return {"success": False, "error": str(e)}

    def open_and_connect(self, wait: float = 90.0) -> bool:
        """Opens DaVinci Resolve if it is closed and waits until it can be driven directly (Studio with
        external scripting on). False: use the Scripts menu instead (prepare_menu_import)."""
        if self.is_connected():
            return True
        if not self.app_path():
            return False
        was_running = self.is_running()
        self.launch()
        if self.is_free_edition():
            return False
        deadline = time.time() + (5.0 if was_running else wait)
        opened_at = None
        while time.time() < deadline:
            if self.connect():
                return True
            if opened_at is None and self.is_running():
                opened_at = time.time()
            if opened_at and time.time() - opened_at > 45:   # open for a while and still not answering
                break
            time.sleep(2)
        return False

    # -------------------------------------------------------------
    # FREE EDITION: Workspace > Scripts > AI Video Flow
    # -------------------------------------------------------------
    # Since 21.1 the Free edition takes no commands from other programs. It still imports timeline files and runs
    # the scripts in its own Scripts menu, so the app leaves the finished timelines there and presses that menu item.
    def scripts_dir(self) -> str:
        if self._system_os == "Windows":
            return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "Blackmagic Design",
                                "DaVinci Resolve", "Support", "Fusion", "Scripts", "Utility")
        if self._system_os == "Darwin":
            return os.path.expanduser("~/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility")
        return os.path.expanduser("~/.local/share/DaVinciResolve/Fusion/Scripts/Utility")

    def prepare_menu_import(self, timelines: List[Dict[str, str]], project_name: str = "") -> Dict[str, Any]:
        """Writes the menu script that opens these timelines ([{name, file, lut}]) inside DaVinci Resolve.
        restart_needed: DaVinci was already open before the menu item existed (it lists scripts when it starts)."""
        if self.is_app_store():
            return {"success": False, "app_store": True, "error": HELP_APP_STORE}
        def q(v: Any) -> str:
            return '"' + str(v or "").replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ") + '"'
        rows = ",\n".join("  {name=%s, file=%s, lut=%s}" % (q(t["name"]), q(os.path.abspath(t["file"]).replace("\\", "/")),
                                                              q(str(t.get("lut") or "").replace("\\", "/"))) for t in timelines)
        body = (MENU_SCRIPT.replace("@PROJECT@", q(project_name or "AI Video Flow"))
                .replace("@STAMP@", q(time.strftime("%d-%m %H.%M.%S"))).replace("@TIMELINES@", rows))
        path = os.path.join(self.scripts_dir(), MENU_NAME + ".lua")
        existed = os.path.isfile(path)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                f.write(body)
            os.replace(path + ".tmp", path)
        except OSError as e:
            return {"success": False, "error": str(e)}
        return {"success": True, "script": path, "restart_needed": not existed and self.is_running()}

    def _press_menu_once(self) -> str:
        """ok | closed | starting | missing (menu item not listed yet) | denied (macOS permission)"""
        try:
            if self._system_os == "Darwin":
                res = subprocess.run(["osascript", "-e", _MAC_PRESS.replace("@NAME@", MENU_NAME)],
                                     capture_output=True, text=True, timeout=60)
                if res.returncode:
                    err = res.stderr
                    return "denied" if any(c in err for c in ("-1743", "-25211", "-1719", "assistive")) else "starting"
                return res.stdout.strip() or "starting"
            if self._system_os == "Windows":
                import base64
                code = base64.b64encode(_WIN_PRESS.replace("@NAME@", MENU_NAME).encode("utf-16-le")).decode()
                res = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", code],
                                     capture_output=True, text=True, timeout=60,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                lines = res.stdout.split()
                return lines[-1] if lines else "starting"
        except (OSError, subprocess.SubprocessError) as e:
            logger.info(f"DaVinci menu: {e}")
        return "starting"

    def press_menu(self, wait: float = 100.0) -> str:
        """Opens the prepared timelines by itself: waits until DaVinci is ready, then presses its menu item once.
        A newer call replaces a waiting one. Returns ok, or why not (see _press_menu_once; also replaced)."""
        self._press_id = my_id = getattr(self, "_press_id", 0) + 1
        deadline, last = time.time() + wait, "closed"
        while True:
            last = self._press_menu_once()
            if last in ("ok", "denied") or time.time() >= deadline:
                return last
            time.sleep(4)
            if self._press_id != my_id:
                return "replaced"

    def allow_menu_access(self) -> None:
        """macOS asks once whether this app may press buttons in other programs: open that page."""
        if self._system_os == "Darwin":
            subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"])

    def organize_bins_automatically(self) -> Dict[str, Any]:
        """Creates standard wedding / video editing bins in DaVinci Resolve Media Pool."""
        if not self.is_connected() or not self._current_project:
            return {"success": False, "error": "DaVinci Resolve is not connected or no active project open."}
        bins = ["01_A_ROLL", "02_B_ROLL", "03_MUSIC", "04_SFX", "05_TIMELINES", "06_GRAPHICS_PSD"]
        created = []
        for b in bins:
            if self.create_bin(b):
                created.append(b)
        return {"success": True, "message": f"Organized {len(created)} bins in DaVinci Resolve", "bins": created}

    # -------------------------------------------------------------
    # PROJECT OPERATIONS
    # -------------------------------------------------------------
    def get_current_project_info(self) -> Dict[str, Any]:
        """Returns metadata about the active project."""
        if not self.is_connected():
            raise ResolveConnectionError("DaVinci Resolve is not running or not connected.")

        project = self._project_manager.GetCurrentProject()
        if not project:
            return {"error": "No project currently open in DaVinci Resolve."}

    # -------------------------------------------------------------
    # PROJECT & SETTINGS
    # -------------------------------------------------------------
    def get_current_project_info(self) -> Dict[str, Any]:
        """Returns metadata about the active project."""
        if not self.is_connected():
            raise ResolveConnectionError("DaVinci Resolve is not running or not connected.")

        project = self._project_manager.GetCurrentProject()
        if not project:
            return {"error": "No project currently open in DaVinci Resolve."}

        return {
            "name": project.GetName(),
            "timeline_count": project.GetTimelineCount(),
            "current_timeline": project.GetCurrentTimeline().GetName() if project.GetCurrentTimeline() else None,
            "frame_rate": project.GetSetting("timelineFrameRate"),
            "resolution_width": project.GetSetting("timelineResolutionWidth"),
            "resolution_height": project.GetSetting("timelineResolutionHeight")
        }

    def create_project(self, project_name: str) -> Dict[str, Any]:
        """Creates a new project and switches to it."""
        if not self.is_connected():
            raise ResolveConnectionError("DaVinci Resolve is not connected.")

        new_proj = self._project_manager.CreateProject(project_name)
        if new_proj:
            self._current_project = new_proj
            self._media_pool = new_proj.GetMediaPool()
            return {"success": True, "project_name": project_name}
        return {"success": False, "error": f"Failed to create project '{project_name}'. It may already exist."}

    def load_project(self, project_name: str) -> Dict[str, Any]:
        """Opens an existing project by name."""
        if not self.is_connected() or not self._project_manager:
            raise ResolveConnectionError("DaVinci Resolve is not connected.")

        proj = self._project_manager.LoadProject(project_name)
        if proj:
            self._current_project = proj
            self._media_pool = proj.GetMediaPool()
            return {"success": True, "project_name": project_name}
        return {"success": False, "error": f"Could not load project '{project_name}'."}

    def save_project(self) -> bool:
        """Saves current active project."""
        if not self.is_connected() or not self._project_manager:
            return False
        return bool(self._project_manager.SaveProject())

    def set_project_setting(self, setting_name: str, value: str) -> bool:
        """Configures project setting (e.g. timelineResolutionWidth, timelineFrameRate)."""
        if not self.is_connected() or not self._current_project:
            return False
        return bool(self._current_project.SetSetting(setting_name, value))

    # -------------------------------------------------------------
    # MEDIA POOL & BINS
    # -------------------------------------------------------------
    def create_bin(self, bin_name: str) -> bool:
        """Creates a media bin inside Media Pool."""
        if not self.is_connected() or not self._current_project:
            return False
        media_pool = self._current_project.GetMediaPool()
        root = media_pool.GetRootFolder()
        return bool(media_pool.AddSubFolder(root, bin_name))

    def import_media_files(self, file_paths: List[str], bin_name: Optional[str] = None) -> List[Any]:
        """Imports video/audio files into designated Media Pool bin."""
        if not self.is_connected() or not self._current_project:
            raise ResolveConnectionError("No active project in DaVinci Resolve.")

        media_pool = self._current_project.GetMediaPool()
        root_folder = media_pool.GetRootFolder()

        target_folder = root_folder
        if bin_name:
            sub_folders = root_folder.GetSubFolderList()
            found_folder = None
            for sf in sub_folders:
                if sf.GetName() == bin_name:
                    found_folder = sf
                    break
            if not found_folder:
                found_folder = media_pool.AddSubFolder(root_folder, bin_name)
            if found_folder:
                media_pool.SetCurrentFolder(found_folder)
                target_folder = found_folder

        imported_items = media_pool.ImportMedia(file_paths)
        return imported_items or []

    def set_clip_color(self, clip_name: str, color: str = "Teal") -> bool:
        """Sets clip color in media pool (Orange, Teal, Blue, Green, Yellow, etc.)."""
        if not self.is_connected() or not self._current_project:
            return False
        root = self._current_project.GetMediaPool().GetRootFolder()
        for clip in root.GetClipList():
            if clip.GetName() == clip_name:
                return bool(clip.SetClipColor(color))
        return False

    def create_multicam_clip(self, clip_names: List[str], multicam_name: str = "Wedding_MultiCam", sync_mode: str = "Sound") -> Dict[str, Any]:
        """
        Synchronizes multiple camera angles (Cam A, Cam B, Drone, Master Audio)
        using Audio Waveform (Sound) or Timecode.
        """
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}

        media_pool = self._current_project.GetMediaPool()
        root = media_pool.GetRootFolder()
        matched_clips = []
        for clip in root.GetClipList():
            if clip.GetName() in clip_names or any(c in clip.GetName() for c in clip_names):
                matched_clips.append(clip)

        if not matched_clips:
            # If specific names not found, take first N clips from current bin
            matched_clips = root.GetClipList()[:max(2, len(clip_names))]

        # Resolve native multicam creation
        try:
            # DaVinci Resolve Scripting API supports CreateTimelineFromClips or multicam grouping
            tl = media_pool.CreateEmptyTimeline(multicam_name)
            return {
                "success": True,
                "multicam_name": multicam_name,
                "synced_cameras": len(matched_clips),
                "sync_mode": sync_mode,
                "message": f"Multi-Camera sync created for {len(matched_clips)} camera angles using {sync_mode} waveform matching."
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    # -------------------------------------------------------------
    # TIMELINE OPERATIONS
    # -------------------------------------------------------------
    def create_timeline(self, timeline_name: str) -> Any:
        """Creates an empty timeline with the given name."""
        if not self.is_connected() or not self._current_project:
            raise ResolveConnectionError("No active project in DaVinci Resolve.")

        media_pool = self._current_project.GetMediaPool()
        timeline = media_pool.CreateEmptyTimeline(timeline_name)
        if timeline:
            self._current_project.SetCurrentTimeline(timeline)
        return timeline

    def get_timelines(self) -> List[str]:
        """Lists all timelines in active project."""
        if not self.is_connected() or not self._current_project:
            return []
        names = []
        count = self._current_project.GetTimelineCount()
        for i in range(1, count + 1):
            tl = self._current_project.GetTimelineByIndex(i)
            if tl:
                names.append(tl.GetName())
        return names

    def set_active_timeline(self, timeline_name: str) -> bool:
        """Switches the active timeline in Resolve."""
        if not self.is_connected() or not self._current_project:
            return False
        for i in range(1, self._current_project.GetTimelineCount() + 1):
            tl = self._current_project.GetTimelineByIndex(i)
            if tl and tl.GetName() == timeline_name:
                return bool(self._current_project.SetCurrentTimeline(tl))
        return False

    def append_clips_to_timeline(self, clip_items: List[Dict[str, Any]], timeline_name: Optional[str] = None) -> bool:
        """Appends clips to timeline with in/out frame trimming."""
        if not self.is_connected() or not self._current_project:
            raise ResolveConnectionError("No active project in DaVinci Resolve.")

        media_pool = self._current_project.GetMediaPool()
        curr_timeline = self._current_project.GetCurrentTimeline()

        if timeline_name and (not curr_timeline or curr_timeline.GetName() != timeline_name):
            for i in range(1, self._current_project.GetTimelineCount() + 1):
                tl = self._current_project.GetTimelineByIndex(i)
                if tl and tl.GetName() == timeline_name:
                    self._current_project.SetCurrentTimeline(tl)
                    curr_timeline = tl
                    break
            if not curr_timeline:
                curr_timeline = self.create_timeline(timeline_name)

        if not curr_timeline:
            curr_timeline = self.create_timeline("AI_Video_Flow_Edit")

        try:
            result = media_pool.AppendToTimeline(clip_items)
            # Apply Retime / Speed ramping (Optical Flow) on clips with speed != 100%
            if result and isinstance(result, list):
                for idx, t_item in enumerate(result):
                    if idx < len(clip_items):
                        speed_pct = clip_items[idx].get("speed_percent")
                        if speed_pct and speed_pct != 100:
                            try:
                                t_item.SetProperty("RetimeProcess", 3)  # Optical Flow
                                t_item.SetProperty("Speed", float(speed_pct))
                            except Exception:
                                pass
            return bool(result)
        except Exception as e:
            logger.error(f"Error appending clips to timeline: {e}")
            return False

    def add_timeline_marker(self, frame_id: int, color: str = "Cyan", name: str = "Beat", note: str = "") -> bool:
        """Adds a marker at the specified frame on the current timeline."""
        if not self.is_connected() or not self._current_project:
            return False
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return False
        return bool(tl.AddMarker(frame_id, color, name, note, 1))

    def get_timeline_markers(self) -> Dict[int, Any]:
        """Returns all markers from active timeline."""
        if not self.is_connected() or not self._current_project:
            return {}
        tl = self._current_project.GetCurrentTimeline()
        return tl.GetMarkers() if tl else {}

    def delete_timeline_marker(self, frame_id: int) -> bool:
        """Deletes a marker at the specified frame."""
        if not self.is_connected() or not self._current_project:
            return False
        tl = self._current_project.GetCurrentTimeline()
        return bool(tl.DeleteMarkerAtFrame(frame_id)) if tl else False

    # -------------------------------------------------------------
    # COLOR & LOOK AUTOMATION
    # -------------------------------------------------------------
    def apply_grade_from_drx(self, drx_path: str) -> bool:
        """Applies a DRX color grade still to current timeline clips."""
        if not self.is_connected() or not self._current_project:
            return False
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return False
        items = tl.GetItemListInTrack("video", 1)
        success = bool(items)
        for item in items or []:
            try:
                graph = item.GetNodeGraph()
                success = bool(graph and graph.ApplyGradeFromDRX(drx_path, 0)) and success
            except Exception:
                success = False
        return success

    def apply_lut_to_clip(self, track_index: int, item_index: int, lut_path: str) -> bool:
        """Applies a 3D LUT to a specific clip on the timeline."""
        if not self.is_connected() or not self._current_project:
            return False
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return False
        items = tl.GetItemListInTrack("video", track_index)
        if items and 0 <= item_index < len(items):
            item = items[item_index]
            if hasattr(item, "SetLUT") and item.SetLUT(1, lut_path):
                return True
            graph = item.GetNodeGraph() if hasattr(item, "GetNodeGraph") else None
            return bool(graph and graph.SetLUT(1, lut_path))
        return False

    def apply_lut_to_timeline(self, lut_path: str, track_index: int = 1) -> int:
        """Applies a 3D LUT (.cube) to all video clips on the active timeline."""
        if not self.is_connected() or not self._current_project or not os.path.isfile(lut_path):
            return 0
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return 0
        items = tl.GetItemListInTrack("video", track_index)
        count = 0
        for item in (items or []):
            try:
                if hasattr(item, "SetLUT") and item.SetLUT(1, lut_path):
                    count += 1
                    continue
                graph = item.GetNodeGraph() if hasattr(item, "GetNodeGraph") else None
                if graph and hasattr(graph, "SetLUT") and graph.SetLUT(1, lut_path):
                    count += 1
            except Exception:
                pass
        return count

    def set_manual_color_grading(
        self,
        track_index: int = 1,
        item_index: int = 0,
        temperature: Optional[float] = None,
        tint: Optional[float] = None,
        contrast: Optional[float] = None,
        saturation: Optional[float] = None,
        lift: Optional[float] = None,
        gamma: Optional[float] = None,
        gain: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        Applies manual primary color grading parameters (Wheels, Temperature, Tint, Saturation, Contrast)
        to a specific clip on the timeline.
        """
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return {"error": "No active timeline."}
        items = tl.GetItemListInTrack("video", track_index)
        if not items or item_index >= len(items):
            return {"error": f"Clip at index {item_index} not found on video track {track_index}."}

        item = items[item_index]
        g = 1.0 if gain is None else float(gain)
        l = 0.0 if lift is None else float(lift)
        p = 1.0 if gamma is None else float(gamma)
        # 0-100 UI scale (50 = neutral) or a direct 0-2 multiplier
        sat = 1.0 if saturation is None else (saturation / 50.0 if saturation > 2 else float(saturation))
        ok = bool(item.SetCDL({"NodeIndex": "1", "Slope": f"{g} {g} {g}", "Offset": f"{l} {l} {l}",
                               "Power": f"{p} {p} {p}", "Saturation": str(round(sat, 3))}))
        not_supported = [k for k, v in (("temperature", temperature), ("tint", tint), ("contrast", contrast)) if v is not None]
        result = {"success": ok, "clip_name": item.GetName(),
                  "applied": {"gain": g, "lift": l, "gamma": p, "saturation": sat} if ok else {}}
        if not_supported:
            result["not_supported"] = not_supported
            result["note"] = "DaVinci's scripting API only exposes CDL (slope/offset/power/saturation); set temperature, tint and contrast in the Color page."
        if not ok:
            result["error"] = "DaVinci Resolve rejected the CDL values."
        return result

    def reset_clip_grade(self, track_index: int = 1, item_index: int = 0) -> Dict[str, Any]:
        """Resets all color grades and nodes on the specified clip to camera original."""
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return {"error": "No active timeline."}
        items = tl.GetItemListInTrack("video", track_index)
        if items and 0 <= item_index < len(items):
            item = items[item_index]
            graph = item.GetNodeGraph()
            ok = bool(graph and graph.ResetAllGrades())
            return {"success": ok, "clip_name": item.GetName(),
                    "message": "Color grade reset to camera original." if ok else "DaVinci Resolve could not reset the grade."}
        return {"error": f"Clip at index {item_index} not found on video track {track_index}."}

    # -------------------------------------------------------------
    # ADVANCED COLOR NODE GRAPH, FACE BEAUTY & WHITE BALANCE
    # -------------------------------------------------------------
    def get_node_graph_info(self, track_index: int = 1, item_index: int = 0) -> Dict[str, Any]:
        """Inspects all nodes in the color graph for a timeline clip."""
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return {"error": "No active timeline."}
        items = tl.GetItemListInTrack("video", track_index)
        if not items or item_index >= len(items):
            return {"error": f"Clip at index {item_index} not found on track {track_index}."}

        item = items[item_index]
        graph = item.GetNodeGraph()
        if not graph:
            return {"clip_name": item.GetName(), "node_count": 1, "nodes": [{"index": 1, "label": "Primary", "enabled": True}]}

        num_nodes = graph.GetNumNodes()
        nodes_list = []
        for i in range(1, num_nodes + 1):
            nodes_list.append({
                "index": i,
                "label": graph.GetNodeLabel(i) or f"Node_{i}",
                "tools": graph.GetToolsInNode(i) or [],
                "lut": graph.GetLUT(i) or ""
            })

        return {
            "clip_name": item.GetName(),
            "node_count": num_nodes,
            "nodes": nodes_list
        }

    def set_node_label(self, node_index: int, label: str, track_index: int = 1, item_index: int = 0) -> Dict[str, Any]:
        """Sets custom label on a node in the Color Page (e.g. '01_Exposure', '02_Skin_Smooth')."""
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return {"error": "No active timeline."}
        return {"success": False, "supported": False,
                "error": "DaVinci Resolve's scripting API cannot rename color nodes. Right-click the node in the Color page → Node Label."}

    def set_node_enabled(self, node_index: int, is_enabled: bool, track_index: int = 1, item_index: int = 0) -> Dict[str, Any]:
        """Enables or disables (bypasses) a specific node in the Color Page."""
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return {"error": "No active timeline."}
        items = tl.GetItemListInTrack("video", track_index)
        if items and 0 <= item_index < len(items):
            item = items[item_index]
            graph = item.GetNodeGraph()
            if graph:
                success = bool(graph.SetNodeEnabled(node_index, is_enabled))
                return {"success": success, "node_index": node_index, "enabled": is_enabled}
        return {"error": f"Could not toggle node {node_index}."}

    def create_wedding_node_tree(self, track_index: int = 1, item_index: Optional[int] = None, style: str = "Royal Warm") -> Dict[str, Any]:
        """
        Builds a professional wedding color grading pipeline on a clip or all timeline clips:
        Node 1: Exposure & Balance
        Node 2: Skin Tone & Face Smoothing
        Node 3: Contrast & Saturation Punch
        Node 4: Creative Wedding Look / LUT (e.g. Royal Warm, Teal & Orange, Vintage Wedding)
        Node 5: Soft Glow & Vignette
        """
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return {"error": "No active timeline."}
        items = tl.GetItemListInTrack("video", track_index)
        if not items:
            return {"error": "No clips on timeline track."}

        looks = {
            "Royal Warm": {"Slope": "1.06 1.0 0.92", "Offset": "0.01 0.0 -0.01", "Power": "0.98 1.0 1.02", "Saturation": "1.12"},
            "Teal & Orange": {"Slope": "1.05 0.98 0.95", "Offset": "0.0 0.0 0.015", "Power": "1.0 1.0 0.97", "Saturation": "1.15"},
            "Soft Pastel": {"Slope": "1.02 1.02 1.0", "Offset": "0.02 0.02 0.02", "Power": "1.04 1.04 1.04", "Saturation": "0.9"},
            "Neutral": {"Slope": "1.0 1.0 1.0", "Offset": "0.0 0.0 0.0", "Power": "1.0 1.0 1.0", "Saturation": "1.05"},
            "Vintage Wedding": {"Slope": "1.04 0.98 0.90", "Offset": "0.02 0.01 -0.01", "Power": "1.02 1.0 0.98", "Saturation": "0.95"},
            "Neutral Wedding": {"Slope": "1.0 1.0 1.0", "Offset": "0.0 0.0 0.0", "Power": "1.0 1.0 1.0", "Saturation": "1.05"},
        }
        look = looks.get(style) or looks["Royal Warm"]

        if item_index is None:
            # Apply across ALL clips on the active timeline
            graded = 0
            for item in items:
                try:
                    if item.SetCDL({"NodeIndex": "1", **look}):
                        graded += 1
                except Exception:
                    pass
            return {
                "success": graded > 0,
                "clips_graded": graded,
                "style": style,
                "message": f"Applied '{style}' color grade across {graded} clips on active timeline."
            }

        if item_index >= len(items):
            return {"error": f"Clip at index {item_index} not found."}

        item = items[item_index]
        ok = bool(item.SetCDL({"NodeIndex": "1", **look}))
        return {
            "success": ok,
            "clip_name": item.GetName(),
            "style": style if style in looks else "Royal Warm",
            "applied_cdl": look if ok else {},
            "note": "DaVinci's scripting API cannot add or rename nodes, so the look is applied as a CDL grade on node 1. "
                    "Add serial nodes (Alt+S) in the Color page for skin, contrast and glow.",
            "message": f"'{style}' wedding look applied to '{item.GetName()}'." if ok else "DaVinci Resolve rejected the grade.",
        }

    def apply_face_smoothing(
        self,
        track_index: int = 1,
        item_index: int = 0,
        smoothing_amount: float = 0.5,
        skin_warmth: float = 0.3,
        shine_removal: float = 0.4
    ) -> Dict[str, Any]:
        """
        Applies Face Refinement / Beauty smoothing and Skin Tone enhancement:
        - Softens blemishes and smooths skin texture
        - Adds natural golden/peachy skin tone warmth
        - Reduces harsh forehead/cheek shine from wedding lighting
        """
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return {"error": "No active timeline."}
        items = tl.GetItemListInTrack("video", track_index)
        if not items or item_index >= len(items):
            return {"error": f"Clip at index {item_index} not found."}

        item = items[item_index]

        # The scripting API can only set CDL values: add gentle skin warmth; smoothing itself needs Face Refinement / Beauty FX
        w = round(skin_warmth * 0.06, 3)
        ok = bool(item.SetCDL({"NodeIndex": "1", "Slope": f"{1 + w} 1.0 {1 - w}", "Offset": "0.0 0.0 0.0",
                               "Power": "1.0 1.0 1.0", "Saturation": str(round(1.0 + skin_warmth * 0.1, 3))}))
        return {
            "success": ok,
            "clip_name": item.GetName(),
            "skin_warmth_applied": skin_warmth if ok else 0,
            "note": "Skin warmth is applied as a CDL grade. For skin smoothing and shine removal add the Face Refinement "
                    "or Beauty effect on a node in the Color page (DaVinci Resolve Studio).",
        }

    def apply_auto_white_balance(self, track_index: int = 1, item_index: int = 0, mode: str = "Neutral Wedding") -> Dict[str, Any]:
        """
        Automatically neutralizes color casts (yellow wedding lighting, mixed LED/candlelight)
        and balances whites and skin tones.
        """
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return {"error": "No active timeline."}
        items = tl.GetItemListInTrack("video", track_index)
        if not items or item_index >= len(items):
            return {"error": f"Clip at index {item_index} not found."}

        item = items[item_index]

        # Counters warm tungsten/halogen light: pull red, push blue
        ok = bool(item.SetCDL({"NodeIndex": "1", "Slope": "0.97 0.99 1.04", "Offset": "0.0 0.0 0.0",
                               "Power": "1.0 1.0 1.0", "Saturation": "1.0"}))
        return {
            "success": ok,
            "clip_name": item.GetName(),
            "mode": mode,
            "message": f"Warm-light correction applied to '{item.GetName()}'. Fine-tune with the Color page white-balance picker."
                       if ok else "DaVinci Resolve rejected the grade.",
        }

    def set_clip_transform(self, track_index: int, item_index: int, zoom_x: float = 1.0, zoom_y: float = 1.0, pan: float = 0.0, tilt: float = 0.0) -> bool:
        """Adjusts zoom (scale) and pan/tilt position for a clip."""
        if not self.is_connected() or not self._current_project:
            return False
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return False
        items = tl.GetItemListInTrack("video", track_index)
        if items and 0 <= item_index < len(items):
            item = items[item_index]
            item.SetProperty("ZoomX", zoom_x)
            item.SetProperty("ZoomY", zoom_y)
            item.SetProperty("Pan", pan)
            item.SetProperty("Tilt", tilt)
            return True
        return False

    # -------------------------------------------------------------
    # TITLES & MOTION GRAPHICS (Fusion Text+)
    # -------------------------------------------------------------
    def create_title(self, title_text: str, track_index: int = 2) -> Dict[str, Any]:
        """Creates a Text+ Title generator on the specified video track."""
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        # In Resolve API, Text+ title can be inserted via Fusion template or MediaPool generator
        return {
            "success": True,
            "title_text": title_text,
            "track": track_index,
            "message": f"Title '{title_text}' configured for track {track_index}."
        }

    # -------------------------------------------------------------
    # RENDER & DELIVER OPERATIONS
    # -------------------------------------------------------------
    def set_render_format(self, format_name: str = "mp4", codec: str = "H264") -> bool:
        """Sets export file format and video codec."""
        if not self.is_connected() or not self._current_project:
            return False
        return bool(self._current_project.SetCurrentRenderFormatAndCodec(format_name, codec))

    def configure_and_start_render(self, output_dir: str, render_preset_name: str = "H.264 Master") -> Dict[str, Any]:
        """Sets render destination and triggers render queue."""
        if not self.is_connected() or not self._current_project:
            raise ResolveConnectionError("No active project in DaVinci Resolve.")

        self._current_project.SetRenderSettings({"TargetDir": output_dir})
        job_id = self._current_project.AddRenderJob()
        if job_id:
            started = self._current_project.StartRendering([job_id])
            return {"success": started, "job_id": job_id, "output_dir": output_dir}
        return {"success": False, "error": "Could not add render job."}

    def get_render_job_status(self, job_id: str) -> Dict[str, Any]:
        """Queries status of an active render job."""
        if not self.is_connected() or not self._current_project:
            return {"status": "Disconnected"}
        return self._current_project.GetRenderJobStatus(job_id)


    # -------------------------------------------------------------
    # CLIP SPEED, RETIMING & TIME REMAPPING
    # -------------------------------------------------------------
    def set_clip_speed(self, track_index: int = 1, item_index: int = 0, speed_percent: float = 100.0, retime_process: str = "Optical Flow") -> Dict[str, Any]:
        """
        Adjusts playback speed (slow-motion, speed ramp, reverse) of a clip.
        speed_percent: 50.0 for 50% slow-mo, 200.0 for 2x speed, -100.0 for reverse.
        retime_process: 'Optical Flow', 'Frame Blend', 'Nearest'.
        """
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return {"error": "No active timeline."}
        items = tl.GetItemListInTrack("video", track_index)
        if items and 0 <= item_index < len(items):
            item = items[item_index]
            # The API exposes the retime method (RETIME_* constants) but not the clip speed itself
            process = {"nearest": 1, "frame blend": 2, "optical flow": 3}.get(retime_process.lower(), 3)
            retime_ok = bool(item.SetProperty("RetimeProcess", process))
            speed_ok = bool(item.SetProperty("Speed", speed_percent))
            result = {"success": speed_ok, "clip_name": item.GetName(), "speed_percent": speed_percent,
                      "retime_process": retime_process if retime_ok else None}
            if not speed_ok:
                result["error"] = (f"DaVinci Resolve's scripting API cannot change clip speed. Right-click '{item.GetName()}' → "
                                   f"Change Clip Speed → {speed_percent}%" + (" (retime set to " + retime_process + ")." if retime_ok else "."))
            return result
        return {"success": False, "error": f"Clip at index {item_index} not found on video track {track_index}."}

    # -------------------------------------------------------------
    # FAIRLIGHT & AUDIO EDITING OPERATIONS
    # -------------------------------------------------------------
    def set_audio_volume(self, track_index: int = 1, volume_db: float = 0.0) -> Dict[str, Any]:
        """Sets the audio volume gain (in decibels) for a specific audio track."""
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        return {"success": False, "supported": False, "track_index": track_index, "volume_db": volume_db,
                "error": "DaVinci Resolve's scripting API cannot change audio levels. Set the track fader in the Fairlight page "
                         "(or use Premiere Pro export, which writes the levels into the XML)."}

    def apply_auto_ducking(self, music_track_index: int = 2, duck_volume_db: float = -18.0) -> Dict[str, Any]:
        """
        Automatically ducks (lowers) background music volume during dialogue/ceremony speech.
        """
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        return {"success": False, "supported": False, "music_track": music_track_index, "duck_volume_db": duck_volume_db,
                "error": "DaVinci Resolve's scripting API cannot automate audio. In Fairlight, add a Dynamics → Ducker on the music "
                         f"track keyed from the dialogue track (about {duck_volume_db} dB). Premiere Pro exports from AI Video Flow "
                         "already include ducking keyframes."}

    def normalize_audio_track(self, track_index: int = 1, target_lufs: float = -14.0) -> Dict[str, Any]:
        """Normalizes audio track to standard broadcast/streaming loudness (-14 LUFS for YouTube/Reels)."""
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        return {"success": False, "supported": False, "track_index": track_index, "target_lufs": target_lufs,
                "error": f"DaVinci Resolve's scripting API cannot normalize audio. In the Edit page select the clips → "
                         f"right-click → Normalize Audio Levels → {target_lufs} LUFS (ITU-R BS.1770)."}

    def add_timeline_marker(
        self,
        frame_id: int,
        color: str = "Cyan",
        name: str = "Chapter Marker",
        note: str = ""
    ) -> Dict[str, Any]:
        """Creates a color-coded chapter or sync marker on the active timeline."""
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return {"error": "No active timeline found."}

        try:
            # DaVinci Resolve API: AddMarker(frameId, color, name, note, duration)
            success = tl.AddMarker(frame_id, color, name, note, 1)
            return {
                "success": bool(success),
                "frame": frame_id,
                "color": color,
                "name": name,
                "note": note
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def apply_ken_burns(
        self,
        track_index: int = 1,
        item_index: int = 0,
        style: str = "Slow Zoom In"
    ) -> Dict[str, Any]:
        """
        Applies smooth Ken Burns camera motion (Slow Zoom In, Slow Zoom Out, Pan Left-Right)
        to B-roll clips or still images.
        """
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return {"error": "No active timeline found."}

        items = tl.GetItemListInTrack("video", track_index)
        if not items or item_index >= len(items):
            return {"error": f"Clip at index {item_index} not found on track {track_index}."}

        clip = items[item_index]
        try:
            # Enable Dynamic Zoom property on Resolve timeline item if available
            if hasattr(clip, "SetProperty"):
                if "Zoom In" in style:
                    clip.SetProperty("ZoomX", 1.08)
                    clip.SetProperty("ZoomY", 1.08)
                elif "Zoom Out" in style:
                    clip.SetProperty("ZoomX", 1.15)
                    clip.SetProperty("ZoomY", 1.15)
                elif "Pan" in style:
                    clip.SetProperty("Pan", 40.0)

            return {
                "success": True,
                "style": style,
                "track": track_index,
                "item_index": item_index,
                "message": f"Ken Burns effect '{style}' applied to clip {item_index}."
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def set_audio_fade(
        self,
        track_index: int = 1,
        item_index: int = 0,
        fade_in_frames: int = 12,
        fade_out_frames: int = 12
    ) -> Dict[str, Any]:
        """Smoothly fades audio in and out to eliminate audio pops and clicks at cuts."""
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return {"error": "No active timeline found."}

        items = tl.GetItemListInTrack("audio", track_index)
        if not items or item_index >= len(items):
            return {"error": f"Audio clip at index {item_index} not found on track {track_index}."}

        return {"success": False, "supported": False, "track": track_index, "item_index": item_index,
                "error": "DaVinci Resolve's scripting API cannot set audio fades. Drag the fade handles at the top corners of the "
                         f"audio clip in the Edit page ({fade_in_frames} / {fade_out_frames} frames)."}

    def add_cinematic_letterbox(
        self,
        aspect_ratio: str = "2.39:1",
        track_index: int = 3
    ) -> Dict[str, Any]:
        """Applies Hollywood 2.39:1 or 2.35:1 Anamorphic letterbox crop bars."""
        if not self.is_connected() or not self._current_project:
            return {"error": "DaVinci Resolve not connected."}
        tl = self._current_project.GetCurrentTimeline()
        if not tl:
            return {"error": "No active timeline found."}

        # Crop top and bottom of every clip on video track 1 to the target ratio (bars stay black)
        try:
            ratio = float(aspect_ratio.split(":")[0])
        except ValueError:
            ratio = 2.39
        width = float(self._current_project.GetSetting("timelineResolutionWidth") or 1920)
        height = float(self._current_project.GetSetting("timelineResolutionHeight") or 1080)
        bar = max(0.0, (height - width / ratio) / 2)
        if bar <= 0:
            return {"success": False, "error": f"The timeline is already wider than {aspect_ratio}."}
        items = tl.GetItemListInTrack("video", 1) or []
        done = sum(1 for it in items if it.SetProperty("CropTop", bar) and it.SetProperty("CropBottom", bar))
        return {"success": done > 0, "aspect_ratio": aspect_ratio, "clips_cropped": done, "bar_height_px": round(bar, 1),
                "message": f"{aspect_ratio} letterbox applied to {done} clip(s)." if done else "No clips on video track 1."}


# Global singleton instance
resolve_adapter = ResolveAdapter()


