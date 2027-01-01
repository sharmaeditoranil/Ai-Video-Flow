"""
AI Video Flow - Local Desktop App Backend Server
Serves static dashboard files and exposes REST API endpoints for:
- Live DaVinci Resolve status
- 1-Click "CONNECT ALL" configuration
- HyperFrames engine status
- Native Browse dialogs (folder / audio / image / video)
- Raw footage folder scanning
- Live footage analysis & timeline generation (background job with live log)
- Generic runner for every MCP tool (same functions Claude Desktop uses)
- AI Smart Premium: Claude shot review + AI assistant (via the license server's relay)

Every /api/ call must carry the per-launch session token (X-AVF-Token) and a localhost Host header,
so web pages open in the user's browser cannot drive this server.
"""

import os
import re
import sys
import json
import time
import uuid
import platform
import threading
import subprocess
import traceback
import logging
import hmac
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from typing import Callable, Dict, Any, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

# Ensure project root is in sys.path
root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)

from packages.core_resolve.resolve_adapter import resolve_adapter
from packages.core_premiere.premiere_adapter import premiere_adapter
from packages.core_edius.edius_adapter import edius_adapter
from packages.core_fcp.fcp_adapter import fcp_adapter
from packages.licensing.updater import updater
from packages.hyperframes_engine.hyperframes_service import hyperframes_service
from packages.licensing.license_manager import license_manager
from packages.ai_engine import own_ai
from packages.ai_engine.cloud_ai_client import cloud_ai_client
from installer.connect_all_engine import ConnectAllEngine

logger = logging.getLogger("ai_video_flow.desktop_backend")

VIDEO_EXTS = {".mp4", ".mov", ".mxf", ".mts", ".m2ts", ".avi", ".mkv", ".m4v", ".braw", ".r3d", ".webm", ".mpg", ".mpeg", ".3gp"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".aif", ".aiff", ".ogg"}
PSD_EXTS = {".psd", ".psb"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp", ".svg"} | PSD_EXTS
STILL_EXTS = IMAGE_EXTS
OUTPUT_DIR = os.path.join(os.path.expanduser("~"), "AI-Video-Flow-Output")
APP_VERSION = "1.1.31"  # launcher only reuses an already-running server with the same version

SESSION_TOKEN = os.environ.get("AVF_SESSION_TOKEN", "")
ALLOWED_HOSTS: set = set()

# Free plan: projects per day (any paid plan removes the limit). The admin portal can change it;
# the last plan list from the server is cached so prices and the limit also show offline.
FREE_DAILY_PROJECTS = 1
PLANS_CACHE = os.path.join(os.path.expanduser("~"), ".ai-video-flow", "plans.json")


def _cached_plans() -> Dict[str, Any]:
    try:
        with open(PLANS_CACHE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def fetch_plans() -> Dict[str, Any]:
    data = license_manager.plans()
    if data.get("success"):
        try:
            os.makedirs(os.path.dirname(PLANS_CACHE), exist_ok=True)
            with open(PLANS_CACHE, "w", encoding="utf-8") as f:
                json.dump(data, f)
        except OSError:
            pass
    return data


def free_daily_limit() -> int:
    try:
        return max(0, int(_cached_plans().get("free_daily_projects", FREE_DAILY_PROJECTS)))
    except (TypeError, ValueError):
        return FREE_DAILY_PROJECTS


def price_from() -> Dict[str, int]:
    """Cheapest monthly AI Editing plan and cheapest Smart AI pack, for the hints in the app."""
    plans = _cached_plans().get("plans") or []
    local = [int(p["price_inr"]) for p in plans if p.get("kind") == "local" and int(p.get("validity_days", 0)) <= 31]
    ai = [int(p["price_inr"]) for p in plans if p.get("kind") == "ai"]
    return {"local": min(local) if local else 399, "ai": min(ai) if ai else 999}


def license_status() -> Dict[str, Any]:
    fs = free_status()
    st = license_manager.get_status()
    # length of the plan that was bought, for "212 of 365 days"; 0 when the price list does not have it any more
    days = next((int(p.get("validity_days") or 0) for p in _cached_plans().get("plans") or [] if p.get("name") == st["plan_name"]), 0)
    return {**st, "plan_days": days,
            "free_left_today": int(fs["left"]) if fs and fs.get("success") else None,
            "free_limit": int(fs["limit"]) if fs and fs.get("success") else free_daily_limit(),
            "free_offline": bool(fs and not fs.get("success")), "price_from": price_from()}


def my_work(recent: int = 5) -> Dict[str, Any]:
    """My Profile: what was made on this computer, counted from the output folder. Nothing is sent anywhere."""
    import glob
    edits = sorted(((os.path.getmtime(p), p) for p in glob.glob(os.path.join(OUTPUT_DIR, "*_plan_*.json"))), reverse=True)
    month = time.strftime("%Y%m")
    videos = glob.glob(os.path.join(glob.escape(os.path.join(OUTPUT_DIR, FINAL_VIDEO_DIR)), "**", "*.mp4"), recursive=True)
    rows = []
    for t, p in edits[:recent]:
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            rows.append({"name": str(d.get("project_name") or os.path.basename(str(d.get("folder") or "").rstrip("/\\")) or "Project")[:80],
                         "mode": str(d.get("mode") or "wedding"), "timelines": len(d.get("plans") or {}), "at": int(t)})
        except (OSError, ValueError, AttributeError):
            continue
    return {"success": True, "edits": len(edits), "videos": len(videos), "recent": rows,
            "this_month": sum(time.strftime("%Y%m", time.localtime(t)) == month for t, _ in edits)}


PROFILE_FIELDS = {"name": 60, "studio": 80, "email": 120, "phone": 20, "city": 60}


def _profile_file() -> str:
    from packages.ai_engine import own_ai
    return os.path.join(own_ai.DATA_DIR, "profile.json")


def load_profile() -> Dict[str, str]:
    """What the editor wrote about themself. Kept on this computer only; the license keeps the details of the purchase."""
    try:
        with open(_profile_file(), encoding="utf-8") as f:
            d = json.load(f)
        return {k: str(d.get(k) or "") for k in (*PROFILE_FIELDS, "photo")}
    except (OSError, ValueError, AttributeError):
        return {k: "" for k in (*PROFILE_FIELDS, "photo")}


def save_profile(data: Dict[str, Any]) -> Dict[str, Any]:
    me = load_profile()
    for k, size in PROFILE_FIELDS.items():
        if k in data:
            me[k] = " ".join(str(data[k] or "").split())
            if len(me[k]) > size:
                return {"success": False, "field": k, "error": f"Please use at most {size} characters."}
    if me["email"] and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s.]{2,}", me["email"]):
        return {"success": False, "field": "email", "error": "This email address is not complete."}
    if me["phone"] and not (re.fullmatch(r"\+?[\d ()-]+", me["phone"]) and 7 <= len(re.sub(r"\D", "", me["phone"])) <= 15):
        return {"success": False, "field": "phone", "error": "Please check the mobile number."}
    if "photo" in data:
        photo = str(data["photo"] or "")
        if photo and not (len(photo) < 400_000 and re.fullmatch(r"data:image/(?:png|jpeg);base64,[A-Za-z0-9+/=]+", photo)):
            return {"success": False, "field": "photo", "error": "This picture cannot be used. Please choose a JPG or PNG."}
        me["photo"] = photo
    path = _profile_file()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(me, f, ensure_ascii=False)
        os.replace(path + ".tmp", path)
    except OSError as e:
        return {"success": False, "error": f"Your profile could not be saved: {e}"}
    return {"success": True, "me": me}


_FREE_CACHE: Dict[str, Any] = {"t": 0.0, "data": None}


def free_status(force: bool = False) -> Optional[Dict[str, Any]]:
    """Today's free projects for this computer, as counted by the server. None = paid plan (no limit)."""
    if license_manager.get_status().get("local_unlimited"):
        return None
    if force or not _FREE_CACHE["data"] or time.time() - _FREE_CACHE["t"] > 30:
        _FREE_CACHE.update(t=time.time(), data=license_manager.free_status())
    return _FREE_CACHE["data"]


def free_projects_left() -> Optional[int]:
    """None = unlimited (paid plan) or unknown (offline)."""
    st = free_status()
    return int(st["left"]) if st and st.get("success") else None


def _claim_free_project(job_id: str, job_name: str) -> None:
    """Free plan: the server must sign off one of today's projects before any timeline is made."""
    if license_manager.get_status().get("local_unlimited"):
        return
    r = license_manager.free_claim(job_name)
    _FREE_CACHE["data"] = None
    if not r.get("success"):
        raise RuntimeError(r.get("error"))
    _log(job_id, f"Free plan: project counted · {r['left']} left today.", "info")


# AI assistant conversation (one chat per app session)
ASSISTANT_HISTORY: List[Dict[str, Any]] = []
ASSISTANT_LOCK = threading.Lock()

# Background jobs: job_id -> {"status", "logs", "result", "error"}
JOBS: Dict[str, Dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()


# ----------------------------------------------------------------------
# Native file / folder dialogs
# ----------------------------------------------------------------------
def _browse_mac(kind: str, prompt: str) -> Optional[str]:
    if kind == "folder":
        script = f'POSIX path of (choose folder with prompt "{prompt}")'
    else:
        exts = {"audio": AUDIO_EXTS, "image": IMAGE_EXTS, "video": VIDEO_EXTS}.get(kind)
        if exts:
            types = ", ".join(f'"{e.lstrip(".")}"' for e in sorted(exts))
            script = f'POSIX path of (choose file with prompt "{prompt}" of type {{{types}}})'
        else:
            script = f'POSIX path of (choose file with prompt "{prompt}")'
    # "activate" brings the dialog in front of the app window
    proc = subprocess.run(["osascript", "-e", "activate", "-e", script], capture_output=True, text=True)
    if proc.returncode != 0:
        return None  # user cancelled
    path = proc.stdout.strip()
    return path.rstrip("/") if kind == "folder" and len(path) > 1 else path


def _browse_windows(kind: str, prompt: str) -> Optional[str]:
    if kind == "folder":
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
            f"$d.Description = '{prompt}'; $d.ShowNewFolderButton = $false;"
            "$t = New-Object System.Windows.Forms.Form -Property @{TopMost=$true};"
            "if ($d.ShowDialog($t) -eq 'OK') { Write-Output $d.SelectedPath }"
        )
    else:
        exts = {"audio": AUDIO_EXTS, "image": IMAGE_EXTS, "video": VIDEO_EXTS}.get(kind)
        flt = "All files (*.*)|*.*"
        if exts:
            pattern = ";".join(f"*{e}" for e in sorted(exts))
            flt = f"{kind.title()} files ({pattern})|{pattern}|All files (*.*)|*.*"
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d = New-Object System.Windows.Forms.OpenFileDialog;"
            f"$d.Title = '{prompt}'; $d.Filter = '{flt}';"
            "$t = New-Object System.Windows.Forms.Form -Property @{TopMost=$true};"
            "if ($d.ShowDialog($t) -eq 'OK') { Write-Output $d.FileName }"
        )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-Command", ps],
        capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
    )
    path = proc.stdout.strip()
    return path or None


def _browse_tk(kind: str, prompt: str) -> Optional[str]:
    import tkinter
    from tkinter import filedialog
    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        if kind == "folder":
            path = filedialog.askdirectory(title=prompt)
        else:
            path = filedialog.askopenfilename(title=prompt)
    finally:
        root.destroy()
    return path or None


def browse(kind: str = "folder", prompt: str = "Select") -> Dict[str, Any]:
    prompt = prompt.replace('"', "").replace("'", "")
    system = platform.system()
    try:
        if system == "Darwin":
            path = _browse_mac(kind, prompt)
        elif system == "Windows":
            path = _browse_windows(kind, prompt)
        else:
            path = _browse_tk(kind, prompt)
    except Exception as e:
        logger.warning(f"Native dialog failed, trying Tk fallback: {e}")
        try:
            path = _browse_tk(kind, prompt)
        except Exception as e2:
            return {"success": False, "path": None, "error": f"Could not open file dialog: {e2}. Please paste the path manually."}
    return {"success": bool(path), "path": path, "cancelled": not path}


# ----------------------------------------------------------------------
# Folder scanning
# ----------------------------------------------------------------------
def scan_folder(folder: str, recursive: bool = True) -> Dict[str, Any]:
    folder = os.path.expanduser((folder or "").strip().strip('"'))
    if not folder:
        return {"success": False, "error": "Please select a footage folder first."}
    if not os.path.isdir(folder):
        return {"success": False, "error": f"Folder not found: {folder}"}

    videos: List[str] = []
    audios: List[str] = []
    images: List[str] = []
    psds: List[str] = []
    total_bytes = 0
    try:
        walker = os.walk(folder) if recursive else [(folder, [], os.listdir(folder))]
        for dirpath, dirnames, filenames in walker:
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for fn in sorted(filenames):
                if fn.startswith("."):
                    continue
                ext = os.path.splitext(fn)[1].lower()
                full = os.path.join(dirpath, fn)
                if ext in VIDEO_EXTS:
                    videos.append(full)
                elif ext in PSD_EXTS:
                    psds.append(full)
                    images.append(full)
                elif ext in IMAGE_EXTS:
                    images.append(full)
                elif ext in AUDIO_EXTS:
                    audios.append(full)
                else:
                    continue
                try:
                    total_bytes += os.path.getsize(full)
                except OSError:
                    pass
    except PermissionError:
        return {
            "success": False,
            "error": "Permission denied reading this folder. On macOS open System Settings → Privacy & Security → "
                     "Files and Folders (or Full Disk Access) and allow Python / Terminal, then try again."
        }

    return {
        "success": True,
        "folder": folder,
        "video_count": len(videos),
        "audio_count": len(audios),
        "image_count": len(images),
        "psd_count": len(psds),
        "media_count": len(videos) + len(images),
        "total_gb": round(total_bytes / (1024 ** 3), 2),
        "videos": videos,
        "audios": audios,
        "images": images,
        "psds": psds
    }


# ----------------------------------------------------------------------
# MCP tool bridge (lazy so missing AI libs don't stop the dashboard from loading)
# ----------------------------------------------------------------------
def _mcp():
    from packages.mcp_server import server
    return server


def list_tools() -> Dict[str, Any]:
    try:
        return {"success": True, "tools": _mcp().MCP_TOOLS}
    except ImportError as e:
        return {"success": False, "tools": [], "error": f"AI libraries missing ({e}). Run the installer again."}


def run_tool(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    try:
        result = _mcp().handle_tool_call(name, arguments or {})
        return {"success": True, "tool": name, "result": result}
    except Exception as e:
        logger.error(f"Tool '{name}' failed: {e}", exc_info=True)
        return {"success": False, "tool": name, "error": str(e)}


def dependency_report() -> Dict[str, Any]:
    deps = {}
    for mod in ["numpy", "cv2", "librosa", "soundfile", "scipy", "opentimelineio", "scenedetect"]:
        try:
            m = __import__(mod)
            deps[mod] = getattr(m, "__version__", "installed")
        except Exception:
            deps[mod] = None
    return {
        "python": sys.version.split()[0],
        "python_path": sys.executable,
        "app_root": root_dir,
        "os": f"{platform.system()} {platform.release()}",
        "output_dir": OUTPUT_DIR,
        "dependencies": deps
    }


# ----------------------------------------------------------------------
# Background jobs
# ----------------------------------------------------------------------
def _new_job() -> str:
    job_id = uuid.uuid4().hex[:12]
    with JOBS_LOCK:
        JOBS[job_id] = {"status": "running", "logs": [], "result": None, "error": None, "progress": 0}
    return job_id


class JobStopped(BaseException):
    """The editor pressed Stop. Not an Exception, so no "skip this clip and go on" on the way swallows it."""


_STOP: Dict[str, threading.Event] = {}


def _stop_event(job_id: str) -> threading.Event:
    with JOBS_LOCK:
        return _STOP.setdefault(job_id, threading.Event())


def _check_stop(job_id: str) -> None:
    stop = _STOP.get(job_id)
    if stop is not None and stop.is_set():
        raise JobStopped("Stopped.")


def _stoppable(job_id: str, fn: Callable[..., Any], *args: Any) -> Any:
    """Runs one long piece of analysis so that Stop is noticed at once; an abandoned analysis only reads
    files and ends by itself."""
    box: Dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = fn(*args)
        except Exception as e:
            box["error"] = e

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    while worker.is_alive():
        worker.join(0.2)
        _check_stop(job_id)
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _look_ahead(fn: Callable[[str], Any], items: List[str]) -> Callable[[int], Any]:
    """get(i) = fn(items[i]). On a strong computer the next clip is already being worked on meanwhile; the order
    of the results stays the same, and nothing further is started when nobody asks any more (Stop)."""
    from packages.ai_engine import machine
    ahead = machine.analysis_workers() - 1
    if ahead < 1:
        return lambda i: fn(items[i])
    boxes: Dict[int, Tuple[threading.Thread, Dict[str, Any]]] = {}

    def start(i: int) -> None:
        if i in boxes or i >= len(items):
            return
        box: Dict[str, Any] = {}

        def run() -> None:
            try:
                box["value"] = fn(items[i])
            except Exception as e:
                box["error"] = e
        t = threading.Thread(target=run, daemon=True)
        boxes[i] = (t, box)
        t.start()

    def get(i: int) -> Any:
        for k in range(i, i + ahead + 1):
            start(k)
        t, box = boxes[i]
        t.join()
        boxes[i] = (t, {})          # results can be large
        if "error" in box:
            raise box["error"]
        return box["value"]
    return get


def stop_job(job_id: str) -> Dict[str, Any]:
    """Stop button: the AI program ends at once, everything else at its next step. Nothing already made is removed."""
    with JOBS_LOCK:
        if job_id not in JOBS or JOBS[job_id]["status"] != "running":
            return {"success": False, "error": "This work is already finished."}
    _stop_event(job_id).set()
    return {"success": True}


def _log(job_id: str, msg: str, level: str = "normal", **extra: Any) -> None:
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id]["logs"].append({"t": time.strftime("%H:%M:%S"), "msg": msg, "level": level, **extra})
        else:
            logger.info(f"[{level.upper()}] {msg}")


def _progress(job_id: str, pct: int) -> None:
    _check_stop(job_id)
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id]["progress"] = pct


def _plan_files(plans: Dict[str, Dict[str, Any]]) -> List[str]:
    """Every source file of these timelines, multi-camera tracks included."""
    return sorted({c["file_path"] for p in plans.values()
                   for c in (p.get("clips") or []) + [c for t in p.get("tracks") or [] for c in t] if c.get("file_path")})


def _resolve_media(paths: List[str]) -> Dict[str, Any]:
    """Path -> Media Pool item. The pool is read once and only missing files are imported: DaVinci may give
    nothing back for a file that is already there, and a second send of the same wedding would come out empty."""
    found: Dict[str, Any] = {}

    def add(items: Any) -> None:
        for it in items or []:
            try:
                found.setdefault(os.path.normpath(it.GetClipProperty("File Path")), it)
            except Exception:
                pass

    def walk(folder: Any) -> None:
        add(folder.GetClipList())
        for sub in folder.GetSubFolderList() or []:
            walk(sub)

    try:
        walk(resolve_adapter._current_project.GetMediaPool().GetRootFolder())
    except Exception as e:
        logger.info(f"Media Pool not readable: {e}")
    missing = [p for p in paths if os.path.normpath(p) not in found]
    if missing:
        add(resolve_adapter.import_media_files(missing, bin_name="AI_Raw_Footage"))
    return found


def _append_tracks_to_resolve(plan: Dict[str, Any], items_by_path: Dict[str, Any]) -> int:
    """Multi-camera plan: camera N goes on video track N at its synced position."""
    project = resolve_adapter._current_project
    tl = project.GetCurrentTimeline() if project else None
    if not tl:
        return 0
    while tl.GetTrackCount("video") < len(plan["tracks"]):
        tl.AddTrack("video")
    need_audio = len(plan["tracks"]) + (1 if plan.get("audio") else 0)
    while tl.GetTrackCount("audio") < need_audio:
        tl.AddTrack("audio", "stereo")
    tl_fps = float(project.GetSetting("timelineFrameRate") or 25.0)
    start = int(tl.GetStartFrame() or 0)
    entries = []
    for t_index, track in enumerate(plan["tracks"], 1):
        for c in track:
            item = items_by_path.get(os.path.normpath(c["file_path"]))
            if not item:
                continue
            entries.append({"mediaPoolItem": item, "startFrame": int(c["in_frame"]), "endFrame": max(int(c["in_frame"]) + 1, int(c["out_frame"]) - 1),
                            "trackIndex": t_index, "recordFrame": start + int(round(c["timeline_start"] * tl_fps))})
    song = plan.get("audio")
    if song and plan.get("audio_duration"):
        items = resolve_adapter.import_media_files([song], bin_name="03_MUSIC")
        if items:
            entries.append({"mediaPoolItem": items[0], "startFrame": 0, "endFrame": int(float(plan["audio_duration"]) * tl_fps) - 1,
                            "trackIndex": len(plan["tracks"]) + 1, "recordFrame": start, "mediaType": 2})
    if not entries:
        return 0
    try:
        placed = resolve_adapter._current_project.GetMediaPool().AppendToTimeline(entries)
        return len(placed or [])
    except Exception as e:
        logger.error(f"Multicam append failed: {e}")
        return 0


def _append_plan_to_resolve(plan: Dict[str, Any], items_by_path: Dict[str, Any]) -> int:
    """Builds trimmed AppendToTimeline entries for a plan and appends them. Returns clips placed."""
    if plan.get("tracks"):
        return _append_tracks_to_resolve(plan, items_by_path)
    entries = []
    try:
        tl_fps = float(resolve_adapter._current_project.GetSetting("timelineFrameRate") or 0)
    except Exception:
        tl_fps = 0.0
    for c in plan.get("clips", []):
        item = items_by_path.get(os.path.normpath(c.get("file_path") or ""))
        if not item:
            continue
        start = int(c.get("in_frame", 0))
        end = max(start + 1, int(c.get("out_frame", start + 1)) - 1)
        # Place by the plan's clock: this cut is exactly as long on the timeline as the plan says, so later
        # cuts, beats and markers never drift (only for cuts at normal speed; retimed cuts arrive pre-rendered)
        if tl_fps and "timeline_start" in c and "timeline_end" in c and int(c.get("speed_percent", 100) or 100) == 100 and not c.get("is_still"):
            frames_tl = int(round(float(c["timeline_end"]) * tl_fps)) - int(round(float(c["timeline_start"]) * tl_fps))
            src_fps = float(c.get("native_fps") or 0) or ((int(c.get("out_frame", 0)) - start) / max(0.001, float(c.get("duration") or 0) or 0.001))
            want = int(round(frames_tl * src_fps / tl_fps))
            if want >= 1 and abs(want - (end + 1 - start)) <= 3:
                end = start + want - 1
        entries.append({"mediaPoolItem": item, "startFrame": start, "endFrame": end, "speed_percent": c.get("speed_percent", 100)})
    if not entries:
        return 0
    if not resolve_adapter.append_clips_to_timeline(entries, plan.get("sequence_name")):
        return 0
    # Music bed from 0:00, Transition/Beat SFX track from 0:00, and AI voiceover from 1 s (each on its own audio track)
    end = float(plan.get("total_duration") or 0)
    if plan.get("audio") and os.path.isfile(plan["audio"]) and end > 0:
        _append_audio_to_resolve(plan["audio"], end, 0.0, bin_name="03_MUSIC")
    if plan.get("sfx_track") and os.path.isfile(plan["sfx_track"]) and end > 0:
        _append_audio_to_resolve(plan["sfx_track"], end + 0.5, 0.0, bin_name="04_SFX")
    if plan.get("voiceover") and os.path.isfile(plan["voiceover"]):
        _append_audio_to_resolve(plan["voiceover"], float(plan.get("voiceover_duration") or 0), 1.0, bin_name="04_AUDIO_VO")
    return len(entries)


def _append_audio_to_resolve(path: str, seconds: float, at_seconds: float, bin_name: str = "03_MUSIC") -> bool:
    """Puts an audio file on a new audio track of the current Resolve timeline."""
    project = resolve_adapter._current_project
    tl = project.GetCurrentTimeline() if project else None
    items = resolve_adapter.import_media_files([path], bin_name=bin_name) if tl else None
    if not items or seconds <= 0:
        return False
    try:
        tl.AddTrack("audio", "stereo")
        fps = float(project.GetSetting("timelineFrameRate") or 25.0)
        start = int(tl.GetStartFrame() or 0)
        placed = project.GetMediaPool().AppendToTimeline([{
            "mediaPoolItem": items[0], "startFrame": 0, "endFrame": max(1, int(seconds * fps) - 1), "mediaType": 2,
            "trackIndex": tl.GetTrackCount("audio"), "recordFrame": start + int(round(at_seconds * fps))}])
        return bool(placed)
    except Exception as e:
        logger.error(f"Audio append failed: {e}")
        return False


def send_to_resolve(plan_path: Optional[str] = None) -> Dict[str, Any]:
    """Sends the latest or specified edit plan directly into DaVinci Resolve."""
    try:
        # 1. Locate plan
        if not plan_path or not os.path.isfile(plan_path):
            import glob
            plans = glob.glob(os.path.join(OUTPUT_DIR, "*_plan_*.json"))
            if not plans:
                return {"success": False, "error": "Koi edit plan nahi mila. Pehle 'Start AI In-Clip Trimming' run karein."}
            plans.sort(key=os.path.getmtime, reverse=True)
            plan_path = plans[0]

        with open(plan_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        # 2. Open DaVinci Resolve; when it takes no commands (Free edition), its own menu opens the timelines
        project_name = data.get("project_name") or f"AI_Video_Flow_{data.get('mode', 'Edit').capitalize()}"
        by_menu = _resolve_by_menu(data.get("plans") or {}, project_name, data.get("ref_lut_path") or "") \
            if not resolve_adapter.is_connected() else {}
        if not resolve_adapter.app_path() and not resolve_adapter.is_connected():
            return {"success": False, "error": by_menu.get("message") or "DaVinci Resolve is not installed on this computer."}
        if not resolve_adapter.open_and_connect():
            return _resolve_press(by_menu or _resolve_by_menu(data.get("plans") or {}, project_name),
                                  lambda m, lv: logger.info(m))
        _resolve_new_project(project_name)

        # 3. Ensure an active project exists
        proj = resolve_adapter._current_project
        if not proj:
            resolve_adapter.create_project(project_name)
            proj = resolve_adapter._current_project
            if not proj:
                return {"success": False, "error": "DaVinci Resolve me project create/open nahi ho saka."}

        plans_dict = data.get("plans", {})
        if not plans_dict:
            return {"success": False, "error": "Plan file me koi sequence nahi mili."}

        created_timelines = []
        total_placed = 0
        items_by_path = _resolve_media(_plan_files(plans_dict))

        for p_key, p in plans_dict.items():
            name = p.get("sequence_name") or f"01_AI_{data.get('mode', 'Edit')}_Timeline"
            # Create or select timeline
            tl = resolve_adapter.create_timeline(name)
            placed = _append_plan_to_resolve(p, items_by_path)
            total_placed += placed
            created_timelines.append(name)

            # Add Smart AI Director & Scene Markers to Resolve timeline
            try:
                if p.get("director_note"):
                    resolve_adapter.add_timeline_marker(0, "Yellow", "Claude AI Director", p["director_note"][:100])
                for c in p.get("clips", []):
                    if c.get("text_hook") or c.get("role"):
                        f = int(float(c.get("timeline_start", 0)) * 25.0)
                        resolve_adapter.add_timeline_marker(f, "Cyan", c.get("role", "Hook")[:30], c.get("text_hook", "")[:80])
            except Exception:
                pass

            # Import audio if exists
            audio_file = data.get("audio")
            if audio_file and os.path.isfile(audio_file):
                try:
                    resolve_adapter.import_media_files([audio_file], bin_name="03_MUSIC")
                except Exception:
                    pass

        # Focus DaVinci window
        if platform.system() == "Darwin":
            subprocess.run(["osascript", "-e", 'tell application "DaVinci Resolve" to activate'], check=False)

        resolve_adapter.save_project()
        return {
            "success": True,
            "message": f"DaVinci Resolve me {len(created_timelines)} timeline(s) load ho gayi ({total_placed} clips trimmed & placed)!",
            "timelines": created_timelines,
            "clip_count": total_placed
        }
    except Exception as e:
        logger.error(f"Error in send_to_resolve: {e}")
        return {"success": False, "error": str(e)}


FINAL_VIDEO_DIR = "Final Videos"
FINAL_VIDEO_MAX_SECONDS = 45 * 60      # longer films (a 2-hour full film) are made for the editing program


def final_video_dir(project_name: str) -> str:
    safe = re.sub(r"[^\w\- ]+", "_", project_name or "Project").strip() or "Project"
    return os.path.join(OUTPUT_DIR, FINAL_VIDEO_DIR, safe)


def render_plans_to_video(job_id: str, plans: Dict[str, Dict[str, Any]], data: Dict[str, Any],
                          quality: str = "final", keys: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """"Finish it here": renders each timeline to a finished MP4 in the output folder (cuts, speed, colour,
    transitions, effects, song with ducking, vows, SFX). The footage is only read."""
    from packages.ai_engine import final_render
    out_dir = final_video_dir(data.get("project_name") or os.path.basename(str(data.get("folder") or "").rstrip("/\\")))
    todo = [(k, p) for k, p in plans.items() if isinstance(p, dict) and (keys is None or k in keys)]
    results: List[Dict[str, Any]] = []
    for n, (key, plan) in enumerate(todo, 1):
        name = plan.get("sequence_name") or key
        if plan.get("tracks") and not plan.get("film_clips"):
            _log(job_id, f"  {name}: a multi-camera track layout is for the editing program — no finished video.", "info")
            continue
        if float(plan.get("total_duration") or 0) > FINAL_VIDEO_MAX_SECONDS:
            _log(job_id, f"  {name} is {float(plan['total_duration']) / 60:.0f} min long — open it in your editing program to export.", "warning")
            continue
        if not plan.get("clips"):
            continue
        out = os.path.join(out_dir, re.sub(r"[^\w\- ]+", "_", name) + ("_preview" if quality == "preview" else "") + ".mp4")
        _log(job_id, f"🎬 Rendering the finished video {n}/{len(todo)}: {name} ({float(plan.get('total_duration') or 0):.0f}s)…", "info")
        last = [0]

        def progress(pct: int, msg: str, _last=last) -> None:
            _check_stop(job_id)
            if pct - _last[0] >= 20 or pct >= 100:
                _last[0] = pct
                _log(job_id, f"   {msg} · {pct}%", "info")

        try:
            res = final_render.render_plan(plan, out, os.path.join(code_work_dir(), "final"), clips=data.get("analyzed") or [],
                                           quality=quality, on_progress=progress,
                                           lut_path=data.get("ref_lut_path") if data.get("ref_video") else None)
        except Exception as e:
            _log(job_id, f"  Could not render {name}: {e}", "error")
            results.append({"key": key, "name": name, "error": str(e)})
            continue
        if quality != "preview":
            plan["final_video"] = out
            if plan.get("captions_srt") and os.path.isfile(plan["captions_srt"]):
                try:
                    import shutil
                    shutil.copyfile(plan["captions_srt"], os.path.splitext(out)[0] + ".srt")
                except OSError:
                    pass
        res["key"], res["name"] = key, name
        results.append(res)
        _log(job_id, f"  ✅ {os.path.basename(out)} · {res['width']}x{res['height']} · {res['duration']}s", "info")
    if any("path" in r for r in results) and quality != "preview":
        _log(job_id, f"📁 Finished videos are in: {out_dir}", "info")
    return results


def _render_progress(job_id: str) -> Optional[Callable[[int, int], None]]:
    """Says how far the clip rendering is (at most every 8 seconds) and lets Stop end it."""
    if not job_id:
        return None
    last = [time.time()]

    def say(done: int, total: int) -> None:
        _check_stop(job_id)
        if done < total and time.time() - last[0] >= 8:
            last[0] = time.time()
            _log(job_id, f"     … {done} of {total} clips ready", "info")
    return say


def prepare_plan_for_editors(plan: Dict[str, Any], out_dir: Optional[str] = None, job_id: str = "") -> int:
    """Editors lay a clip down at its source length, so a retimed cut (50% slow motion, 130% fast) would come
    out at the wrong length and push every later cut off the beat, the markers and the music ducking.
    Retimed cuts are therefore rendered at their final speed first (original resolution, never touching the
    footage); the cut keeps its planned place and length. Returns how many cuts were rendered."""
    if plan.get("tracks"):
        return 0
    entries = plan.get("clips") or []
    todo = []
    for e in entries:
        spd = int(e.get("speed_percent") or round(float(e.get("speed", 1.0) or 1.0) * 100) or 100)
        if spd == 100 or e.get("is_still") or e.get("fx_rendered") or not e.get("file_path"):
            continue
        dur = float(e.get("duration") or 0)
        if dur <= 0:
            continue
        fps = float(e.get("native_fps") or 0) or (int(e.get("out_frame", 0)) - int(e.get("in_frame", 0))) / (dur * spd / 100.0)
        e.setdefault("native_fps", round(fps, 3))
        e.setdefault("in_seconds", round(int(e.get("in_frame", 0)) / fps, 3))
        e["out_seconds"] = round(float(e["in_seconds"]) + dur * spd / 100.0, 3)
        e["speed_percent"] = spd
        todo.append(e)
    if not todo:
        return 0
    planned = [(e.get("timeline_start"), e.get("timeline_end"), e.get("duration")) for e in entries]
    from packages.ai_engine import cinematic_fx
    if job_id:
        _log(job_id, f"  🎞 Rendering {len(todo)} slow / fast motion cuts at their final speed…", "info")
    saved_fx = [(e, e.get("fx")) for e in todo]
    for e in todo:
        e["fx"] = "none"                     # only the speed is baked here
    done = cinematic_fx.render_timeline_fx_batch(todo, out_dir or os.path.join(code_work_dir(), "retimed"), color_preset="none",
                                                 aspect=str(plan.get("aspect_ratio") or "16:9"), fps=float(plan.get("fps") or 25.0),
                                                 keep_source_size=True, on_progress=_render_progress(job_id))
    if job_id and done < len(todo):
        _log(job_id, f"  {len(todo) - done} slow / fast motion cuts could not be rendered; set their speed in the editing program.", "warning")
    for e, fx in saved_fx:
        if fx is not None:
            e["fx"] = fx
    # keep the plan's clock: same place and length as planned (the render is within a frame of it)
    for e, (a, b, d) in zip(entries, planned):
        e["timeline_start"], e["timeline_end"], e["duration"] = a, b, d
        if e.get("fx_rendered") and e in todo:
            e["baked"] = "speed"
            fps = float(e.get("native_fps") or 25.0)
            e["out_frame"] = max(1, min(int(e.get("out_frame", 1)), int(round(float(d) * fps))))
            e["out_seconds"] = round(e["out_frame"] / fps, 3)
    return done


RESOLVE_DIR = "davinci_timelines"
LAST_RESOLVE = "last_resolve.json"


def _resolve_new_project(project_name: str) -> None:
    """DaVinci just opened on an empty "Untitled Project": the wedding gets a project with its own name."""
    try:
        project = resolve_adapter._current_project
        if project and (project.GetTimelineCount() or not project.GetName().startswith("Untitled Project")):
            return
        name = re.sub(r"[^\w\- ]+", "_", project_name or "").strip() or "AI Video Flow"
        for n in (name, f"{name} {time.strftime('%d-%m %H.%M')}"):
            if resolve_adapter.create_project(n).get("success"):
                return
    except Exception as e:
        logger.info(f"New DaVinci project: {e}")


def _resolve_by_menu(plans: Dict[str, Dict[str, Any]], project_name: str = "", lut: str = "") -> Dict[str, Any]:
    """DaVinci Resolve that takes no commands from other programs (the Free edition, or Studio with external
    scripting off): timeline files plus one item in its own menu, Workspace > Scripts > AI Video Flow."""
    out_dir = os.path.join(OUTPUT_DIR, RESOLVE_DIR)
    os.makedirs(out_dir, exist_ok=True)
    timelines = []
    for plan in plans.values():
        if not isinstance(plan, dict) or not (plan.get("clips") or plan.get("tracks")):
            continue
        res = premiere_adapter.export_plan_to_premiere_xml(plan, output_dir=out_dir)     # FCP 7 XML: DaVinci reads the same file
        if not res.get("success"):
            continue
        _add_voiceover_xml("", plan, res["xml_path"])
        path = res["xml_path"].replace("_Premiere.xml", ".xml")
        os.replace(res["xml_path"], path)
        look = lut or str(plan.get("color_lut_path") or "")
        timelines.append({"name": plan.get("sequence_name") or os.path.splitext(os.path.basename(path))[0], "file": path,
                          "lut": look if look and os.path.isfile(look) else ""})
    if not timelines:
        return {"success": False, "files": [], "message": "No timeline could be written for DaVinci Resolve."}
    try:
        with open(os.path.join(OUTPUT_DIR, LAST_RESOLVE), "w", encoding="utf-8") as f:
            json.dump({"timelines": timelines, "project_name": project_name}, f)
    except OSError:
        pass
    return _resolve_menu_ready(timelines, project_name)


def _resolve_menu_ready(timelines: List[Dict[str, str]], project_name: str) -> Dict[str, Any]:
    n = len(timelines)
    what = f"{n} timeline{'s' if n != 1 else ''} ready"
    out = {"success": True, "files": [t["file"] for t in timelines], "needs_menu_click": True, "sent": False}
    by_hand = f"File > Import > Timeline, folder {os.path.dirname(timelines[0]['file'])}"
    if not resolve_adapter.app_path():
        out["message"] = f"DaVinci Resolve is not installed on this computer. {what}: {by_hand}."
        return out
    menu = resolve_adapter.prepare_menu_import(timelines, project_name)
    if not menu.get("success"):
        out["message"] = f"DaVinci Resolve: {what}. In DaVinci, open a project, then {by_hand}. " + menu.get("error", "")
        if menu.get("app_store"):
            subprocess.Popen(["open", "-R", timelines[0]["file"]])
    elif menu.get("restart_needed"):
        out["message"] = (f"DaVinci Resolve: {what}. Only this first time, close DaVinci and open it again. "
                          "Then open a project and click Workspace > Scripts > AI Video Flow.")
        out["can_press"] = True
    else:
        out["message"] = f"DaVinci Resolve: {what}. Open a project and click Workspace > Scripts > AI Video Flow."
        out["can_press"] = True
    return out


RESOLVE_WAIT_SECONDS = 15 * 60


def _resolve_press(ready: Dict[str, Any], log: Callable[[str, str], None], wait: float = 100.0) -> Dict[str, Any]:
    """Opens the prepared timelines in DaVinci without anybody importing anything; if DaVinci is not ready in time
    (still loading, or it must be reopened once), keeps watching in the background."""
    if not ready.get("can_press"):
        return ready
    opened = f"{len(ready['files'])} timeline{'s' if len(ready['files']) != 1 else ''} opened in DaVinci Resolve."

    def finish(state: str) -> Dict[str, Any]:
        if state == "ok":
            return {**ready, "sent": True, "needs_menu_click": False, "message": opened}
        if state == "denied":
            resolve_adapter.allow_menu_access()
            return {**ready, "message": "Turn on AI Video Flow in System Settings > Privacy & Security > Accessibility (only once), "
                                        "then press 'Open again in editor'. Or in DaVinci click Workspace > Scripts > AI Video Flow."}
        return ready

    state = resolve_adapter.press_menu(5 if "close DaVinci" in ready["message"] else wait)
    res = finish(state)
    if not res.get("sent") and state not in ("denied", "replaced"):
        res["message"] += " The timelines then open by themselves."

        def later() -> None:
            late = resolve_adapter.press_menu(RESOLVE_WAIT_SECONDS)
            if late in ("ok", "denied"):
                log(finish(late)["message"], "info" if late == "ok" else "warning")
        threading.Thread(target=later, daemon=True).start()
    return res


def _export_plans(job_id: str, plans: Dict[str, Dict[str, Any]], target_nle: str, audio_path: str = "",
                  markers: Optional[Dict[str, List[Dict[str, Any]]]] = None, project_name: str = "",
                  look: str = "") -> Dict[str, Any]:
    """Builds every plan in the chosen editor(s). `markers` maps plan key -> [{"seconds", "name"}]."""
    for _plan in plans.values():
        try:
            if isinstance(_plan, dict):
                prepare_plan_for_editors(_plan, job_id=job_id)
        except Exception as e:
            _log(job_id, f"Slow / fast motion could not be pre-rendered ({e}); those cuts play at normal speed.", "warning")
    next_step = ""      # what is left for the editor to do when the timelines did not open by themselves
    # DaVinci Resolve: live Media Pool import + timelines
    created_resolve = []
    resolve_by_menu: Dict[str, Any] = {}
    if target_nle in ("resolve", "both"):
        if target_nle == "resolve" and resolve_adapter.app_path() and not resolve_adapter.is_connected():
            _log(job_id, "Opening DaVinci Resolve…", "info")
            resolve_by_menu = _resolve_by_menu(plans, project_name, look)     # ready in its Scripts menu before it starts
            if resolve_adapter.open_and_connect():
                _resolve_new_project(project_name)
        if resolve_adapter.is_connected():
            resolve_by_menu = {}
            _log(job_id, "Importing footage into DaVinci Resolve Media Pool (bin: AI_Raw_Footage)...", "info")
            used = _plan_files(plans)
            items_by_path = _resolve_media(used)
            ready = sum(os.path.normpath(p) in items_by_path for p in used)
            _log(job_id, f"{ready} of {len(used)} clips are in the DaVinci Resolve project.", "normal" if ready == len(used) else "warning")
            for key, p in plans.items():
                name = p.get("sequence_name")
                if resolve_adapter.create_timeline(name):
                    placed = _append_plan_to_resolve(p, items_by_path)
                    created_resolve.append(name)
                    _log(job_id, f"  ✨ DaVinci Resolve: {name} created with {placed} clips", "info")
                    fps = float(p.get("fps") or 25.0)
                    for m in (markers or {}).get(key, []):
                        resolve_adapter.add_timeline_marker(int(m["seconds"] * fps), "Blue", m["name"], m.get("note", ""))
                    if p.get("color_lut_path") and os.path.isfile(str(p.get("color_lut_path"))):
                        resolve_adapter.apply_lut_to_timeline(p["color_lut_path"])
            resolve_adapter.save_project()
        else:
            resolve_by_menu = resolve_by_menu or _resolve_by_menu(plans, project_name, look)
            if target_nle == "resolve" or resolve_adapter.is_running():
                resolve_by_menu = _resolve_press(resolve_by_menu, lambda m, lv: _log(job_id, "  " + m, lv))
            _log(job_id, "  " + resolve_by_menu["message"], "info" if resolve_by_menu.get("success") else "warning")
            if target_nle == "resolve" and not resolve_by_menu.get("sent"):
                next_step = ("In DaVinci use Workspace > Scripts > AI Video Flow." if resolve_by_menu.get("can_press")
                             else "In DaVinci use File > Import > Timeline.")

    # Adobe Premiere Pro: FCP XML
    created_premiere = []
    if target_nle in ("premiere", "both"):
        _log(job_id, "Generating FCP XML sequences for Adobe Premiere Pro...", "info")
        for p in plans.values():
            res = premiere_adapter.export_plan_to_premiere_xml(p)
            if res.get("success"):
                xml_path = res["xml_path"]
                created_premiere.append(xml_path)
                _add_voiceover_xml(job_id, p, xml_path)
                _log(job_id, f"  🟣 Premiere Pro XML: {os.path.basename(xml_path)} ({res.get('clip_count', 0)} clips)", "info")
        if created_premiere:
            _save_last_premiere(created_premiere, project_name)
        if created_premiere and (target_nle == "premiere" or premiere_adapter.is_running()):
            _log(job_id, "Creating the Premiere Pro project (Premiere opens if it is closed - this can take a minute)…", "info")
            opened = premiere_adapter.open_timelines(created_premiere, project_name=project_name or "AI_Video_Flow",
                                                     on_wait=lambda msg: _log(job_id, "  ⏳ " + msg, "warning"))
            if opened.get("success"):
                _log(job_id, f"  🚀 {opened['message']}", "info")
            else:
                next_step = f"Premiere Pro: {opened.get('error')}" if target_nle == "premiere" else ""
                _log(job_id, f"  Premiere Pro: {opened.get('error')} The XML files are in {os.path.dirname(created_premiere[0])}.", "warning")

    # Grass Valley EDIUS: FCP XML + CMX 3600 EDL + Live Dongle-Safe Auto-Import
    created_edius = []
    created_edius_edls = []
    if target_nle in ("edius", "both"):
        _log(job_id, "Generating EDIUS-compatible FCP XML & EDL sequences (Standard + Dongle safe)...", "info")
        edius_dir = os.path.join(OUTPUT_DIR, "edius_timelines")
        os.makedirs(edius_dir, exist_ok=True)
        for p_key, p in plans.items():
            seq_name = p.get("sequence_name") or f"EDIUS_{p_key}"
            xml_out = os.path.join(edius_dir, f"{seq_name}_EDIUS.xml")
            res = edius_adapter.export_plan_to_edius_xml(
                plan=p, output_xml_path=xml_out, audio_file_path=p.get("audio") or audio_path, sequence_name=seq_name,
                aspect_ratio=p.get("aspect_ratio", "16:9"), broll_clips=p.get("broll_clips"),
            )
            if res.get("success"):
                created_edius.append(xml_out)
                if res.get("edl_path"):
                    created_edius_edls.append(res["edl_path"])
                _add_voiceover_xml(job_id, p, xml_out)
                _log(job_id, f"  🟡 EDIUS timeline: {os.path.basename(xml_out)} ({res.get('clip_count', 0)} clips · {res.get('fps', 25):g} fps)", "info")
        if created_edius:
            _save_last_edius(created_edius, created_edius_edls, project_name)
            if target_nle == "edius" or edius_adapter.is_running():
                _log(job_id, "Detecting EDIUS Dongle & Active Project and opening timeline directly in EDIUS…", "info")
                sent = edius_adapter.send_to_running_edius(
                    created_edius, created_edius_edls,
                    auto_launch=(target_nle == "edius"),
                    on_wait=lambda msg: _log(job_id, "  " + msg, "info"),
                )
                if sent.get("sent"):
                    _log(job_id, f"  🚀 {sent['message']}", "info")
                elif sent.get("message"):
                    _log(job_id, f"  🟡 EDIUS: {sent['message']}", "warning" if sent.get("needs_admin") else "info")
                if target_nle == "edius" and not sent.get("sent"):
                    next_step = ("EDIUS runs on Windows: take the folder there and use File > Import Project > FCP XML."
                                 if platform.system() != "Windows" else "Open your project in EDIUS and they come in."
                                 if sent.get("needs_project") else "Open Details to see what EDIUS needs.")
                if sent.get("needs_project"):
                    _edius_send_when_ready(job_id, created_edius, created_edius_edls)
                if sent.get("manual_needed") and target_nle == "edius" and platform.system() == "Darwin":
                    subprocess.Popen(["open", "-R", created_edius[0]])   # EDIUS runs on Windows: show the files to take along

    # Final Cut Pro (Mac): one FCPXML with every timeline, opened straight into its own library
    created_fcp: List[str] = []
    if target_nle == "fcp" or (target_nle == "both" and fcp_adapter.app_path()):
        _log(job_id, "Preparing the timelines for Final Cut Pro…", "info")
        made = _write_fcp(job_id, plans, project_name)
        if made.get("success"):
            created_fcp = [made["path"]]
            if target_nle == "fcp" or fcp_adapter.is_running():
                _log(job_id, "Opening Final Cut Pro…", "info")
                made = fcp_adapter.open_timelines(made)
        if target_nle == "fcp" and not made.get("success"):
            next_step = f"Final Cut Pro: {made.get('error')}"
        _log(job_id, "  " + (made.get("message") or made.get("error") or f"Final Cut Pro file ready: {made.get('path')}"),
             "info" if made.get("success") else "warning")

    _progress(job_id, 100)
    summary = []
    if created_fcp:
        summary.append("a Final Cut Pro library")
    if created_resolve:
        summary.append(f"{len(created_resolve)} in DaVinci Resolve")
    elif resolve_by_menu.get("files"):
        summary.append(f"{len(resolve_by_menu['files'])} for DaVinci Resolve")
    if created_premiere:
        summary.append(f"{len(created_premiere)} XMLs in Adobe Premiere Pro")
    if created_edius:
        summary.append(f"{len(created_edius)} XML/EDLs for Grass Valley EDIUS")
    _log(job_id, f"Done! Created {' & '.join(summary)}." if summary else "Analysis complete. Plan file is ready.", "info")
    return {"timelines_created": created_resolve, "resolve_files": resolve_by_menu.get("files") or [], "premiere_xmls": created_premiere, "edius_xmls": created_edius, "edius_edls": created_edius_edls,
            "fcp_files": created_fcp, "next_step": next_step, "plans": plans}


LAST_PREMIERE = "last_premiere.json"
LAST_EDIUS = "last_edius.json"
LAST_FCP = "last_fcp.json"
FCP_DIR = "final_cut"
EDIUS_WAIT_SECONDS = 15 * 60


def _edius_send_when_ready(job_id: str, xmls: List[str], edls: List[str]) -> None:
    """EDIUS is closed or has no project open yet (usual with a dongle: the editor opens EDIUS from the dongle's own
    launcher). Keep watching in the background and send the timelines the moment a project is open."""
    _log(job_id, "  ⏳ EDIUS me project kholiye (Dongle se ya seedha) - khulte hi timeline apne aap aa jayegi. "
                 f"{EDIUS_WAIT_SECONDS // 60} minute tak intezaar rahega.", "info")

    def done(res: Dict[str, Any]) -> None:
        if res.get("sent"):
            _log(job_id, f"  🚀 {res.get('message', 'EDIUS me timeline khul gayi.')}", "info")
        elif res.get("message"):
            _log(job_id, f"  🟡 EDIUS: {res['message']}", "warning")

    threading.Thread(target=edius_adapter.send_when_ready, args=(xmls, edls),
                     kwargs={"wait_seconds": EDIUS_WAIT_SECONDS, "on_done": done,
                             "on_wait": lambda m: _log(job_id, "  " + m, "info")}, daemon=True).start()


def _save_last_premiere(xmls: List[str], project_name: str) -> None:
    try:
        with open(os.path.join(OUTPUT_DIR, LAST_PREMIERE), "w", encoding="utf-8") as f:
            json.dump({"xmls": xmls, "project_name": project_name}, f)
    except OSError:
        pass


def _save_last_edius(xmls: List[str], edls: List[str], project_name: str) -> None:
    try:
        with open(os.path.join(OUTPUT_DIR, LAST_EDIUS), "w", encoding="utf-8") as f:
            json.dump({
                "xmls": xmls,
                "edls": edls,
                "edius_dir": os.path.dirname(xmls[0]) if xmls else os.path.join(OUTPUT_DIR, "edius_timelines"),
                "project_name": project_name,
            }, f)
    except OSError:
        pass


def send_to_premiere() -> Dict[str, Any]:
    """'Send again': the last job's timelines as a new Premiere Pro project."""
    try:
        with open(os.path.join(OUTPUT_DIR, LAST_PREMIERE), encoding="utf-8") as f:
            last = json.load(f)
    except (OSError, ValueError):
        return {"success": False, "error": "No Premiere Pro timelines yet. Choose Premiere Pro and press Make my edit first."}
    return premiere_adapter.open_timelines(last.get("xmls") or [], project_name=last.get("project_name") or "AI_Video_Flow")


def _write_fcp(job_id: str, plans: Dict[str, Dict[str, Any]], project_name: str) -> Dict[str, Any]:
    """The timelines as one FCPXML. Built from the same XML Premiere Pro gets, so both programs show the same edit."""
    out_dir = os.path.join(OUTPUT_DIR, FCP_DIR)
    parts = os.path.join(out_dir, "xml")
    xmls = []
    for plan in plans.values():
        if not isinstance(plan, dict) or not (plan.get("clips") or plan.get("tracks")):
            continue
        res = premiere_adapter.export_plan_to_premiere_xml(plan, output_dir=parts)
        if res.get("success"):
            _add_voiceover_xml(job_id, plan, res["xml_path"])
            xmls.append(res["xml_path"])
    if not xmls:
        return {"success": False, "error": "No timeline could be written for Final Cut Pro."}
    try:
        made = fcp_adapter.export(xmls, out_dir, project_name)
    except Exception as e:
        logger.exception("Final Cut Pro export")
        return {"success": False, "error": f"Final Cut Pro timelines could not be written: {e}"}
    if made.get("success"):
        try:
            with open(os.path.join(OUTPUT_DIR, LAST_FCP), "w", encoding="utf-8") as f:
                json.dump(made, f)
        except OSError:
            pass
    return made


def send_to_fcp() -> Dict[str, Any]:
    """'Open again': the last job's timelines in Final Cut Pro."""
    try:
        with open(os.path.join(OUTPUT_DIR, LAST_FCP), encoding="utf-8") as f:
            last = json.load(f)
    except (OSError, ValueError):
        return {"success": False, "error": "No Final Cut Pro timelines yet. Choose Final Cut Pro and make the edit first."}
    return fcp_adapter.open_timelines(last)


def send_to_edius(prefer_edl: bool = False) -> Dict[str, Any]:
    """'Send again': sends the last exported EDIUS XML/EDL directly into any open EDIUS window (normal or ANY dongle)."""
    xmls: List[str] = []
    edls: List[str] = []
    try:
        with open(os.path.join(OUTPUT_DIR, LAST_EDIUS), encoding="utf-8") as f:
            last = json.load(f)
            xmls = [p for p in (last.get("xmls") or []) if os.path.isfile(p)]
            edls = [p for p in (last.get("edls") or []) if os.path.isfile(p)]
    except (OSError, ValueError):
        pass

    if not xmls:
        import glob
        plans_found = glob.glob(os.path.join(OUTPUT_DIR, "*_plan_*.json"))
        if not plans_found:
            return {"success": False, "error": "Koi EDIUS timeline nahi mili. Pehle EDIUS select karke 'Make my edit' dabayein."}
        plans_found.sort(key=os.path.getmtime, reverse=True)
        with open(plans_found[0], "r", encoding="utf-8") as f:
            pdata = json.load(f)
        edius_dir = os.path.join(OUTPUT_DIR, "edius_timelines")
        os.makedirs(edius_dir, exist_ok=True)
        for pk, pv in pdata.get("plans", {}).items():
            sname = pv.get("sequence_name") or f"EDIUS_{pk}"
            xout = os.path.join(edius_dir, f"{sname}_EDIUS.xml")
            r = edius_adapter.export_plan_to_edius_xml(
                plan=pv, output_xml_path=xout, audio_file_path=pv.get("audio") or pdata.get("audio"),
                sequence_name=sname, aspect_ratio=pv.get("aspect_ratio", "16:9"),
                broll_clips=pv.get("broll_clips"),
            )
            if r.get("success"):
                xmls.append(xout)
                if r.get("edl_path"):
                    edls.append(r["edl_path"])
        if xmls:
            _save_last_edius(xmls, edls, pdata.get("project_name") or "AI_Video_Flow")

    edius_adapter.cancel_waiting()
    return edius_adapter.send_to_running_edius(xmls, edls, prefer_edl=prefer_edl)


def _add_voiceover_xml(job_id: str, plan: Dict[str, Any], xml_path: str) -> None:
    """Attaches extra synced audio tracks (AI voiceover + Transition/Beat SFX track) to an FCP7 XML sequence."""
    from packages.ai_engine.fcp_xml import add_audio_track
    if plan.get("sfx_track") and os.path.isfile(plan["sfx_track"]):
        try:
            dur = max(1.0, float(plan.get("total_duration") or 0) + 0.5)
            add_audio_track(xml_path, plan["sfx_track"], dur, 0.0, tag="sfx-design")
        except Exception as e:
            _log(job_id, f"Could not add the SFX track to {os.path.basename(xml_path)}: {e}", "warning")
    if plan.get("voiceover") and os.path.isfile(plan["voiceover"]):
        try:
            add_audio_track(xml_path, plan["voiceover"], float(plan.get("voiceover_duration") or 0), 1.0, tag="voiceover")
        except Exception as e:
            _log(job_id, f"Could not add the voiceover to {os.path.basename(xml_path)}: {e}", "warning")


def _fmt_ts(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60:02d}:{sec % 60:02d}"


def _keep_speaker_in_frame(clips: List[Dict[str, Any]]) -> None:
    """An upright short cut from a wide recording keeps the speaker in the picture: the crop follows the
    biggest face of each cut and holds still while the face stays about where it was."""
    try:
        import cv2
        from packages.ai_engine.in_clip_trimmer import detect_faces
    except Exception:
        return
    x = None
    for c in clips:
        cap = cv2.VideoCapture(c["file_path"])
        try:
            cap.set(cv2.CAP_PROP_POS_MSEC, (c["in_seconds"] + c["duration"] / 2) * 1000)
            ok, frame = cap.read()
            faces = detect_faces(frame) if ok and frame is not None else []
        except Exception:
            faces = []
        finally:
            cap.release()
        if faces:
            bx, _by, bw, bh = max((f["box"] for f in faces), key=lambda b: b[2] * b[3])
            seen = min(1.0, max(0.0, bx + bw / 2))
            if x is None or abs(seen - x) > 0.08:
                x = seen
        if x is not None:
            c["reframe"] = {"x": round(x, 4), "y": 0.5}


def _switch_angles(main: List[Dict[str, Any]], others: List[List[Dict[str, Any]]], hold: float = 7.0) -> List[Dict[str, Any]]:
    """One film out of several cameras: the angle changes at a cut once it was held for `hold` seconds and
    another camera has the whole moment. The sound always stays the main camera's."""
    out: List[Dict[str, Any]] = []
    cam, held = 0, 0.0
    for c in main:
        def shot(k: int) -> Optional[Dict[str, Any]]:
            if k == 0:
                return c
            return next((o for o in others[k - 1] if o["timeline_start"] <= c["timeline_start"] + 0.04
                         and o["timeline_end"] >= c["timeline_end"] - 0.04), None)
        if held >= hold:
            turn = [(cam + i) % (len(others) + 1) for i in range(1, len(others) + 1)]
            nxt = next((k for k in turn if shot(k)), cam)
            cam, held = nxt, 0.0 if nxt != cam else held
        pick = shot(cam)
        if pick is None:
            cam, held, pick = 0, 0.0, c
        out.append(c if pick is c else {**pick, "timeline_start": c["timeline_start"], "timeline_end": c["timeline_end"],
                                        "duration": c["duration"], "sound_file": c["file_path"], "sound_in": c["in_seconds"]})
        held += c["duration"]
    return out


def longform_job(job_id: str, folder: str, formats: List[str], target_nle: str, mode: str, cut_level: str = "normal", ref_video: str = "", instructions: str = "",
                 deliver: str = "editor") -> None:
    """Podcasts, tutorials and classes: removes silences/dead air, builds a clean edit, shorts or chapters.
    `deliver`: "editor" = timelines in the editing program, "video" = finished MP4s only, "both"."""
    deliver = deliver if deliver in ("editor", "video", "both") else "editor"
    if deliver == "video":
        target_nle = "none"
    try:
        import cv2
        import numpy as np
        import librosa
        from packages.ai_engine.audio_io import load_audio

        # Normal keeps natural breathing room; Tight cuts every hesitation
        top_db, min_gap, pad = (30.0, 0.45, 0.20) if cut_level != "tight" else (25.0, 0.25, 0.10)
        label = "Podcast" if mode == "podcast" else "Tutorial"

        # Resolve reference video and color look
        from packages.ai_engine.story_planner import parse_prompt_directives
        p_directives = parse_prompt_directives(instructions)
        ref_cand = ref_video or p_directives.get("ref_video")
        if ref_cand:
            resolved_ref = resolve_reference_video_source(ref_cand, job_id)
            if resolved_ref:
                ref_video = resolved_ref
                _log(job_id, f"🎯 Reference Video active: {os.path.basename(ref_video)}", "info")
        ref_lut_path = extract_and_apply_reference_look(job_id, ref_video, target_nle)

        scan = scan_folder(folder)
        if not scan["success"]:
            raise RuntimeError(scan["error"])
        videos = sorted(scan["videos"])
        images = sorted(scan.get("images", []))
        raw_clips = videos + images
        if not raw_clips:
            raise RuntimeError("No video, PSD, or image files found in this folder (mp4, mov, psd, png, jpg...).")
        _log(job_id, f"{label} mode · {len(videos)} recording(s), {len(images)} graphic/image asset(s) · silence cutting: {'Tight' if cut_level == 'tight' else 'Normal'}", "info")

        # 2-3 cameras (sub-folders or camera models): the camera that recorded longest decides the cuts,
        # the others are lined up to it by their audio
        from packages.ai_engine import multicam_sync

        def _dur_fps(path: str):
            cap = cv2.VideoCapture(path)
            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
            cap.release()
            return frames / fps, fps

        groups: Dict[str, List[str]] = {}
        for v in videos:
            groups.setdefault(multicam_sync.camera_of(v, folder), []).append(v)
        other_cams: Dict[str, List[str]] = {}
        ref_cam = None
        if len(groups) > 1:
            totals = {cam: sum(_dur_fps(v)[0] for v in vs) for cam, vs in groups.items()}
            ref_cam = max(totals, key=totals.get)
            other_cams = {cam: vs for cam, vs in groups.items() if cam != ref_cam}
            videos = groups[ref_cam]
            _log(job_id, f"{len(groups)} cameras found: {', '.join(groups)}. {ref_cam} decides the cuts; "
                         "the others are synced to it by audio.", "info")

        env_ref: List[Any] = []
        stream_pos = 0.0
        clean_clips: List[Dict[str, Any]] = []
        pauses: List[float] = []          # edited-timeline seconds where a long pause was removed
        energy: List[tuple] = []          # (edited_start_sec, rms) per kept second, for picking short clips
        timeline_pos = 0.0
        total_src = 0.0

        for i, vp in enumerate(videos, 1):
            cap = cv2.VideoCapture(vp)
            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            cap.release()
            _log(job_id, f"[{i}/{len(videos)}] Listening to {os.path.basename(vp)}…")
            try:
                y, sr = _stoppable(job_id, load_audio, vp, 16000)
            except Exception as e:
                _log(job_id, f"  Skipped (no readable audio): {e}", "warning")
                continue
            dur = len(y) / sr
            total_src += dur
            if other_cams:
                env_ref.append(multicam_sync.audio_envelope(y, sr))
            intervals = librosa.effects.split(y, top_db=top_db, frame_length=2048, hop_length=512)

            # Merge speech parts separated by very short gaps so words are never clipped
            merged: List[List[float]] = []
            for a, b in intervals:
                s0, s1 = a / sr, b / sr
                if merged and s0 - merged[-1][1] < min_gap:
                    merged[-1][1] = s1
                else:
                    if merged and s0 - merged[-1][1] >= 2.0:
                        pauses.append(timeline_pos + sum(m[1] - m[0] for m in merged))
                    merged.append([s0, s1])

            for s0, s1 in merged:
                s0, s1 = max(0.0, s0 - pad), min(dur, s1 + pad)
                if s1 - s0 < 0.4:
                    continue
                seg = y[int(s0 * sr):int(s1 * sr)]
                for k in range(0, len(seg) // sr):
                    energy.append((timeline_pos + k, float(np.sqrt(np.mean(seg[k * sr:(k + 1) * sr] ** 2)))))
                clean_clips.append({
                    "clip_name": os.path.basename(vp), "file_path": vp,
                    "timeline_start": round(timeline_pos, 2), "timeline_end": round(timeline_pos + s1 - s0, 2),
                    "in_frame": int(s0 * fps), "out_frame": int(s1 * fps), "duration": round(s1 - s0, 2),
                    "in_seconds": round(s0, 2), "out_seconds": round(s1, 2), "has_dialogue": True,
                    "stream_start": stream_pos + s0, "camera": ref_cam or "",
                })
                timeline_pos += s1 - s0
            stream_pos += dur
            _progress(job_id, int(i / len(videos) * 70))

        if not clean_clips:
            raise RuntimeError("No speech was found. Check that the recordings have audio.")
        removed = total_src - timeline_pos
        _log(job_id, f"Clean edit: {_fmt_ts(total_src)} → {_fmt_ts(timeline_pos)} "
                     f"({removed / 60:.1f} min of silence removed, {len(clean_clips)} cuts)", "info")

        fps0 = cv2.VideoCapture(videos[0]).get(cv2.CAP_PROP_FPS) or 25.0
        plans: Dict[str, Dict[str, Any]] = {}
        markers: Dict[str, List[Dict[str, Any]]] = {}

        # Other cameras: same cuts, lined up by audio, each on its own track
        extra_tracks: List[List[Dict[str, Any]]] = []
        sure_tracks: List[List[Dict[str, Any]]] = []      # lined up with certainty: usable as angles in a finished video
        if other_cams:
            ref_env = np.concatenate(env_ref) if env_ref else np.zeros(0)
            for cam, vs in other_cams.items():
                files, envs, pos = [], [], 0.0
                for v in vs:
                    try:
                        yv, srv = load_audio(v, 16000)
                    except Exception as e:
                        _log(job_id, f"  {cam}: skipped {os.path.basename(v)} (no audio): {e}", "warning")
                        continue
                    _, fpsv = _dur_fps(v)
                    files.append((v, pos, len(yv) / srv, fpsv))
                    envs.append(multicam_sync.audio_envelope(yv, srv))
                    pos += len(yv) / srv
                if not files or not len(ref_env):
                    continue
                lag, conf = multicam_sync.audio_lag(ref_env, np.concatenate(envs))
                track = []
                for c in clean_clips:
                    o0 = c["stream_start"] - lag
                    for path, src_in, src_out, off, fpsv in multicam_sync.map_segment(o0, o0 + c["duration"], files):
                        track.append({
                            "clip_name": os.path.basename(path), "file_path": path, "camera": cam,
                            "timeline_start": round(c["timeline_start"] + off, 3),
                            "timeline_end": round(c["timeline_start"] + off + src_out - src_in, 3),
                            "in_seconds": round(src_in, 3), "out_seconds": round(src_out, 3),
                            "in_frame": int(src_in * fpsv), "out_frame": int(src_out * fpsv),
                            "duration": round(src_out - src_in, 2),
                        })
                extra_tracks.append(track)
                if conf >= 8:
                    sure_tracks.append(track)
                sure = "" if conf >= 8 else " · low confidence, please check"
                _log(job_id, f"  {cam}: synced by audio ({lag:+.2f} s){sure}", "info" if not sure else "warning")
        multicam_tracks = [clean_clips] + extra_tracks if extra_tracks else None
        if "clean" in formats:
            plans["clean"] = {"sequence_name": f"01_{label}_Clean_Edit", "format": f"{label} clean edit",
                              "aspect_ratio": "16:9", "fps": fps0, "total_duration": round(timeline_pos, 2),
                              "clip_count": len(clean_clips), "clips": clean_clips}
            if multicam_tracks:
                plans["clean"].update(tracks=multicam_tracks, multicam=True, film_clips=_switch_angles(clean_clips, sure_tracks))
                _log(job_id, f"  Clean edit: every camera on its own track (V1–V{len(multicam_tracks)}), cut at the same moments.", "info")

        _claim_free_project(job_id, f"{label}: {os.path.basename(folder)}")

        # Chapters: split at long pauses, at least 2 minutes apart
        chapters = [0.0]
        for t in pauses:
            if t - chapters[-1] >= 120 and timeline_pos - t >= 60:
                chapters.append(t)
        if "chapters" in formats:
            lines = [f"{_fmt_ts(t)} Chapter {n}" for n, t in enumerate(chapters, 1)]
            os.makedirs(OUTPUT_DIR, exist_ok=True)
            ch_file = os.path.join(OUTPUT_DIR, f"{mode}_youtube_chapters_{time.strftime('%Y%m%d_%H%M%S')}.txt")
            with open(ch_file, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            markers["clean"] = [{"seconds": t, "name": f"Chapter {n}"} for n, t in enumerate(chapters, 1)]
            _log(job_id, f"{len(chapters)} YouTube chapters saved: {ch_file} (rename the titles before publishing)", "info")

        # Shorts: the most energetic 45 s stretches of the clean edit, as separate vertical timelines
        if "shorts" in formats and timeline_pos >= 60:
            win = 45
            per_sec = dict(energy)
            scores = [(t, sum(per_sec.get(t + k, 0.0) for k in range(win))) for t in range(0, int(timeline_pos) - win, 5)]
            picked: List[int] = []
            for t, _ in sorted(scores, key=lambda x: x[1], reverse=True):
                if all(abs(t - p) >= win for p in picked):
                    picked.append(t)
                if len(picked) == 3:
                    break
            for n, start in enumerate(sorted(picked), 1):
                end = start + win
                clips = []
                for c in clean_clips:
                    a, b = max(start, c["timeline_start"]), min(end, c["timeline_end"])
                    if b - a < 0.4:
                        continue
                    off_a, off_b = a - c["timeline_start"], b - c["timeline_start"]
                    f = c["out_frame"] - c["in_frame"]
                    scale = f / max(0.01, c["duration"])
                    clips.append({**c, "in_frame": c["in_frame"] + int(off_a * scale), "out_frame": c["in_frame"] + int(off_b * scale),
                                  "in_seconds": round(c["in_seconds"] + off_a, 3), "out_seconds": round(c["in_seconds"] + off_b, 3),
                                  "timeline_start": round(sum(x["duration"] for x in clips), 3), "duration": round(b - a, 3)})
                    clips[-1]["timeline_end"] = round(clips[-1]["timeline_start"] + clips[-1]["duration"], 3)
                if not clips:
                    continue
                _keep_speaker_in_frame(clips)
                plans[f"short{n}"] = {"sequence_name": f"0{n + 1}_{label}_Short_{n}_9x16", "aspect_ratio": "9:16 (1080x1920)",
                                      "fps": fps0, "total_duration": clips[-1]["timeline_end"], "clip_count": len(clips), "clips": clips}
                _log(job_id, f"Short {n}: {_fmt_ts(start)} – {_fmt_ts(end)} of the clean edit", "info")
        elif "shorts" in formats:
            _log(job_id, "Recording is too short for separate shorts.", "warning")

        if not plans:
            raise RuntimeError("Tick at least one timeline to build.")
        for p in plans.values():
            p["color_balance"] = "none"       # a talk keeps its natural picture from cut to cut
        _progress(job_id, 80)

        os.makedirs(OUTPUT_DIR, exist_ok=True)
        plan_file = os.path.join(OUTPUT_DIR, f"{mode}_plan_{time.strftime('%Y%m%d_%H%M%S')}.json")
        last_file = os.path.join(OUTPUT_DIR, "last_plan.json")
        plan_payload = {
            "folder": folder,
            "mode": mode,
            "plans": plans,
            "target_nle": target_nle,
            "deliver": deliver,
            "audio": "",
            "ref_video": ref_video,
            "ref_lut_path": ref_lut_path,
            "instructions": instructions,
            "project_name": os.path.basename(folder.rstrip("/\\")),
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S")
        }
        with open(plan_file, "w", encoding="utf-8") as f:
            json.dump(plan_payload, f, indent=2, default=str)
        with open(last_file, "w", encoding="utf-8") as f:
            json.dump(plan_payload, f, indent=2, default=str)
        _log(job_id, f"Edit plan saved: {plan_file}", "info")

        result = _export_plans(job_id, plans, target_nle, "", markers, project_name=os.path.basename(folder.rstrip("/\\")))
        result["plan_file"] = plan_file

        if deliver in ("video", "both"):      # finished MP4s: the natural picture, the speaker's own sound
            _progress(job_id, 85)
            done_videos = render_plans_to_video(job_id, plans, plan_payload)
            result["final_videos"] = [v["path"] for v in done_videos if v.get("path")]
            result["final_video_dir"] = final_video_dir(plan_payload["project_name"])
            for _pf in (plan_file, last_file):
                with open(_pf, "w", encoding="utf-8") as f:
                    json.dump(plan_payload, f, indent=2, default=str)
            _progress(job_id, 100)
        with JOBS_LOCK:
            JOBS[job_id].update(status="done", result=result)
    except Exception as e:
        logger.error(traceback.format_exc())
        _log(job_id, f"ERROR: {e}", "error")
        with JOBS_LOCK:
            JOBS[job_id].update(status="error", error=str(e))


def resolve_reference_video_source(ref_input: str, job_id: str = "") -> Optional[str]:
    """
    Resolves reference video from either:
    1. Local file path (.mp4, .mov, .mxf, etc.)
    2. Online URL (YouTube, YouTube Shorts, Instagram Reels, Vimeo, etc.)
    If URL is provided, downloads or retrieves from ref_cache, returning local file path.
    """
    if not ref_input or not isinstance(ref_input, str):
        return None
    ref_input = ref_input.strip()
    if not ref_input:
        return None

    # 1. Direct local file
    if os.path.isfile(ref_input):
        return ref_input

    # 2. Check for URL
    url_m = re.search(r'(https?://[^\s\"\'<>]+)', ref_input)
    if not url_m:
        return None

    url = url_m.group(1).strip()
    try:
        import hashlib
        import glob
        import yt_dlp

        cache_dir = os.path.join(OUTPUT_DIR, "ref_cache")
        os.makedirs(cache_dir, exist_ok=True)

        url_hash = hashlib.md5(url.encode("utf-8")).hexdigest()[:12]
        existing = glob.glob(os.path.join(cache_dir, f"ref_{url_hash}.*"))
        for ef in existing:
            if os.path.isfile(ef) and os.path.getsize(ef) > 1024:
                _log(job_id, f"⚡ Using cached reference video for link: {url}", "info")
                return ef

        _log(job_id, f"📥 Downloading reference reel from link: {url}...", "info")
        out_tmpl = os.path.join(cache_dir, f"ref_{url_hash}.%(ext)s")
        ydl_opts = {
            'format': 'bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best[ext=mp4]/best',
            'outtmpl': out_tmpl,
            'quiet': True,
            'no_warnings': True,
            'max_filesize': 150 * 1024 * 1024,
            'socket_timeout': 35,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([url])

        downloaded = glob.glob(os.path.join(cache_dir, f"ref_{url_hash}.*"))
        for df in downloaded:
            if os.path.isfile(df) and os.path.getsize(df) > 1024:
                _log(job_id, f"✅ Reference video ready: {os.path.basename(df)}", "info")
                return df

        _log(job_id, "⚠️ Reference video download did not produce a valid file.", "warning")
        return None
    except Exception as e:
        _log(job_id, f"⚠️ Note on Reference Link ({url}): {e}. Continuing with standard edit.", "warning")
        logger.warning(f"Error fetching reference URL {url}: {e}")
        return None


def extract_and_apply_reference_look(job_id: str, ref_video_path: str, target_nle: str = "resolve") -> Optional[str]:
    """
    Analyzes a reference video/reel, extracts color signature, generates a high-precision 33x33x33 .cube 3D LUT,
    and applies the exact look across the timeline clips in DaVinci Resolve.
    """
    if not ref_video_path:
        return None
    ref_video_path = resolve_reference_video_source(ref_video_path, job_id)
    if not ref_video_path or not os.path.isfile(ref_video_path):
        return None
    try:
        import cv2
        from packages.ai_engine.color_transfer_engine import ColorTransferEngine

        ref_name = os.path.splitext(os.path.basename(ref_video_path))[0]
        _log(job_id, f"🎯 Analyzing Reference Reel / Video: {os.path.basename(ref_video_path)}", "info")

        cap = cv2.VideoCapture(ref_video_path)
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        ref_lut_path = None

        if total_frames > 0:
            mid_frame = int(total_frames * 0.35)
            cap.set(cv2.CAP_PROP_POS_FRAMES, mid_frame)
            ret, frame = cap.read()
            if ret and frame is not None:
                os.makedirs(OUTPUT_DIR, exist_ok=True)
                luts_dir = os.path.join(OUTPUT_DIR, "luts")
                os.makedirs(luts_dir, exist_ok=True)
                ref_frame_path = os.path.join(OUTPUT_DIR, f"ref_extracted_frame_{time.strftime('%Y%m%d_%H%M%S')}.jpg")
                cv2.imwrite(ref_frame_path, frame)

                cte = ColorTransferEngine(luts_dir=luts_dir)
                safe_lut_name = f"AI_Ref_Look_{ref_name[:24]}"
                lut_res = cte.generate_3d_lut(ref_frame_path, lut_name=safe_lut_name)
                if lut_res.get("success"):
                    ref_lut_path = lut_res.get("lut_path")
                    _log(job_id, f"  🎨 Generated Reference 3D LUT: {os.path.basename(ref_lut_path)}", "info")
        cap.release()
        return ref_lut_path
    except Exception as e:
        _log(job_id, f"Reference color look note: {e}", "warning")
        return None


FILM_SECONDS = {"teaser": 60.0, "highlight": 240.0, "reel": 30.0, "same_day": 150.0}


def plan_with_song(fmt: str, analyzed: List[Dict[str, Any]], audio_path: str, music_info: Optional[Dict[str, Any]], seconds: float,
                   beat_times: Optional[List[float]] = None, instructions: str = "", ref_video_path: Optional[str] = None,
                   edit_plan: Optional[Dict[str, Any]] = None, story_mode: Optional[str] = "wedding", **extra: Any) -> Dict[str, Any]:
    """One film (teaser / highlight / reel / same_day) on the part of the song that suits its length: a teaser gets the
    strongest minute, a long film gets the chorus again instead of silence."""
    from packages.ai_engine.song_fit import fit_song
    from packages.ai_engine.story_planner import asked_seconds, edit_check, story_planner
    seconds = float(asked_seconds(instructions, fmt) or seconds)
    if fmt == "reel":
        seconds = min(90.0, seconds)
    song = audio_path if audio_path and os.path.isfile(audio_path) else ""
    if song and music_info:
        song, music_info = fit_song(song, music_info, seconds, os.path.join(OUTPUT_DIR, "songs"))
        beat_times = music_info.get("beat_times") or beat_times
    kw = dict(beat_times=beat_times, music_info=music_info, target_duration=seconds, instructions=instructions,
              ref_video_path=ref_video_path, edit_plan=edit_plan, **extra)
    if fmt == "highlight":
        plan = story_planner.plan_highlight(analyzed, story_mode=story_mode, **kw)
    elif fmt == "reel":
        plan = story_planner.plan_reel(analyzed, **kw)
    elif fmt == "same_day":
        plan = story_planner.plan_same_day_edit(analyzed, **kw)
    else:
        plan = story_planner.plan_teaser(analyzed, story_mode=story_mode, **kw)
    if song:
        plan["audio"] = song
    plan["edit_check"] = edit_check(plan.get("clips") or [], analyzed, seconds, beat_times)
    return plan


def song_key(mode: str, fmt: str) -> str:
    """The plan a ticked film becomes: the second film of YouTube and music video is planned as a teaser."""
    return "teaser" if fmt == "full_film" and mode in ("youtube", "music_video") else fmt


def songs_for_films(job_id: str, source: str, only_for: str, mode: str, formats: List[str]) -> Dict[str, Tuple[str, Dict[str, Any]]]:
    """{film: (song, its beats)} for a folder of songs, or for one song that is meant for one film only."""
    from packages.ai_engine import song_picker
    from packages.ai_engine.beat_analyzer import beat_analyzer
    cache = os.path.join(OUTPUT_DIR, "songs")
    films = [k for k in dict.fromkeys(song_key(mode, f) for f in formats) if k != "full_film"]   # the full film keeps its own sound
    if os.path.isfile(source):
        key = song_key(mode, only_for)
        _log(job_id, f"Analysing music beats: {os.path.basename(source)} (only for the {key.replace('_', ' ')})", "info")
        return {key: (source, _stoppable(job_id, song_picker.listen, source, beat_analyzer.analyze_audio, cache))}
    films = films or ["teaser", "highlight", "reel"]
    found = song_picker.list_songs(source)
    if not found:
        _log(job_id, "There is no song in the chosen song folder; the edit is made without one.", "warning")
        return {}
    if len(found) > song_picker.MAX_SONGS:
        _log(job_id, f"The song folder has {len(found)} songs; the first {song_picker.MAX_SONGS} are used.", "warning")
        found = found[:song_picker.MAX_SONGS]
    _log(job_id, f"🎼 Listening to {len(found)} song{'s' if len(found) != 1 else ''} to find the right one for each film…", "info")
    heard = []
    for path in found:
        try:
            heard.append((path, _stoppable(job_id, song_picker.listen, path, beat_analyzer.analyze_audio, cache)))
        except JobStopped:
            raise
        except Exception as e:
            _log(job_id, f"{os.path.basename(path)} cannot be played and is left out.", "warning")
    if not heard:
        return {}
    info = dict(heard)
    kinds = {"teaser": "reel", "highlight": "reel"} if mode == "reels" else {"teaser": "reel"} if mode == "youtube" else {}
    picked = song_picker.choose(heard, films, source, kinds)
    for film, path in picked.items():
        _log(job_id, f"  🎵 {film.replace('_', ' ').title()}: {os.path.basename(path)} ({info[path].get('bpm', '?')} BPM)", "info")
    return {film: (path, info[path]) for film, path in picked.items()}


# length of the films outside the wedding, to find the part of the song for them
SONG_PART = {"event": {"highlight": 180.0, "reel": 30.0}, "reels": {"teaser": 45.0, "highlight": 30.0},
             "youtube": {"highlight": 360.0, "teaser": 60.0}, "music_video": {"teaser": 60.0}}


def song_part(mode: str, key: str, song: str, info: Optional[Dict[str, Any]], seconds: float = 0.0) -> Tuple[str, Dict[str, Any]]:
    """The strongest part of the song at the length of this film, so a reel does not play only the quiet intro.
    The wedding films do this themselves (plan_with_song); a music video keeps the whole song its takes were shot to."""
    seconds = seconds or SONG_PART.get(mode, {}).get(key, 0.0)
    if not (seconds and song and info and os.path.isfile(song)):
        return song, info or {}
    from packages.ai_engine.song_fit import fit_song
    return fit_song(song, info, seconds, os.path.join(OUTPUT_DIR, "songs"))


def _edit_report(plan: Dict[str, Any], analyzed: List[Dict[str, Any]]) -> str:
    c = plan.get("edit_check") or {}
    text = f"✅ {plan.get('sequence_name')}: {c.get('seconds')}s · {c.get('shots')} shots from {c.get('angles')} different angles"
    if c.get("on_beat") is not None:
        text += f" · {c['on_beat']}% of the cuts on the beat"
    if c.get("seconds") and c["seconds"] < 0.9 * float(c.get("target") or 0):
        text += f" (these {len(analyzed)} clips are good for this length; more would repeat the same shots)"
    return text


def wedding_job(job_id: str, folder: str, audio_path: str, formats: List[str], target_nle: str = "resolve", mode: str = "wedding",
                ref_video: str = "", instructions: str = "", tier: str = "free", ai_music: bool = False, voiceover: str = "",
                same_day: bool = False, deliver: str = "editor", audio_for: str = "") -> None:
    """`voiceover`: "" = none, "auto" = Smart AI writes the script, anything else = the script to speak.
    `same_day` (wedding): Same-Day mode — quick analysis, no Smart AI shot review, plus the 05 Same-Day Edit.
    `deliver`: "editor" = timelines in the editing program (as before), "video" = finished MP4s in the output
    folder only, "both".
    `audio_path`: one song, or a folder of songs (every film gets the one that suits it).
    `audio_for`: "" = the song is for every film, else the one film it is for ("highlight")."""
    deliver = deliver if deliver in ("editor", "video", "both") else "editor"
    if deliver == "video":
        target_nle = "none"
    try:
        from packages.ai_engine.in_clip_trimmer import in_clip_trimmer
        from packages.ai_engine.beat_analyzer import beat_analyzer
        from packages.ai_engine.story_planner import story_planner

        is_premium = (tier == "premium")
        if is_premium:
            if cloud_ai_client.route() == "relay":
                license_manager.refresh()
            ai = cloud_ai_client.get_status()
            is_premium = ai["available"]
            if is_premium:
                _log(job_id, f"🧠 Smart AI is on ({ai['provider']}): it looks at your shots after the local analysis.", "info")
            else:
                _log(job_id, "Smart AI is not connected, so the built-in offline AI makes this edit. "
                             "Connect your AI in Settings → Your AI.", "warning")
        if not is_premium:
            _log(job_id, "Local mode: everything runs on this computer.", "info")

        _log(job_id, f"Scanning footage folder: {folder} (Workflow: {mode.upper()})", "info")
        if instructions:
            _log(job_id, f"✍️ Custom AI Correction / Prompt: \"{instructions}\"", "info")
        scan = scan_folder(folder)
        if not scan["success"]:
            raise RuntimeError(scan["error"])
        videos = scan["videos"]
        images = scan.get("images", [])
        psds = scan.get("psds", [])
        raw_clips = videos + images
        if not raw_clips:
            raise RuntimeError("No video, PSD, or image files found in this folder (mp4, mov, psd, png, jpg...).")

        is_motion_graphics = len(videos) == 0 and len(images) > 0
        if is_motion_graphics:
            _log(job_id, f"🎨 Motion Graphics Mode: {len(images)} graphic asset(s) ({len(psds)} PSD) found. Beat-syncing to audio...", "info")
        else:
            _log(job_id, f"Found {len(videos)} video clip(s) and {len(images)} graphic/PSD asset(s) ({scan['total_gb']} GB).")

        # A folder of songs, or one song for one film only: then every film has its own song (or none)
        songs: Dict[str, Tuple[str, Dict[str, Any]]] = {}
        parts: Dict[str, Tuple[str, Any, Any]] = {}
        music_info: Optional[Dict[str, Any]] = None
        beat_times: Optional[List[float]] = None
        audio_path = os.path.expanduser((audio_path or "").strip().strip('"'))
        if os.path.isdir(audio_path) and (mode == "custom" or is_motion_graphics):
            from packages.ai_engine.song_picker import list_songs
            audio_path = next(iter(list_songs(audio_path)), "")          # a photo ad has one voice
        elif os.path.isdir(audio_path) or (audio_for and os.path.isfile(audio_path) and mode != "custom"):
            songs = songs_for_films(job_id, audio_path, audio_for, mode, formats)
            audio_path = ""

        def tune(key: str) -> Tuple[str, Optional[Dict[str, Any]], Optional[List[float]]]:
            """(song, its structure, its beats) of one film"""
            if key in parts:
                return parts[key]
            path, heard = songs.get(key) or (audio_path, music_info)
            beats = heard.get("beat_times") if key in songs else beat_times
            if path and heard and (mode == "event" or (key in songs and not audio_for)):
                path, heard = song_part(mode, key, path, heard)
                beats = heard.get("beat_times") or beats
                parts[key] = (path, heard, beats)
            return path, heard, beats

        # 1. Analyse every clip (Same-Day mode: quick analysis, fewer frames sampled)
        quick = mode == "wedding" and (same_day or "same_day" in formats)
        if quick and "same_day" not in formats:
            formats = list(formats) + ["same_day"]
        trimmer = in_clip_trimmer
        if quick:
            from packages.ai_engine.in_clip_trimmer import InClipTrimmer
            trimmer = InClipTrimmer(sample_fps=4, cache_dir=in_clip_trimmer.cache_dir)
            _log(job_id, "⚡ Same-Day mode: quick analysis, every timeline ready faster", "info")
        analyzed = []
        looked_at = _look_ahead(trimmer.analyze_clip, raw_clips)
        for i, vp in enumerate(raw_clips, 1):
            try:
                res = _stoppable(job_id, looked_at, i - 1)
                analyzed.append(res)
                if res.get("is_still") or res.get("is_psd"):
                    _log(job_id, f"[{i}/{len(raw_clips)}] 🎨 {os.path.basename(vp)} → Graphic Layer ({'PSD' if res.get('is_psd') else 'Image'}) · Ready for Motion Graphics")
                else:
                    full_kept = res.get('full_duration', res.get('duration', 0))
                    total_dur = res.get('duration', 0)
                    faces = (res.get("faces") or {}).get("count", 0)
                    seen = " · ".join(x for x in [
                        (res.get("moment") or "").replace("_", " ").title() if mode == "wedding" else "", res.get("shot_type", "").replace("_", " "),
                        res.get("camera_move", "").replace("_", " "), f"{faces} face{'s' if faces != 1 else ''}" if "faces" in res else "",
                        res.get("audio_type", ""), f"wedding score {res['wedding_score']:.0f}" if "wedding_score" in res else ""] if x)
                    _log(job_id, f"[{i}/{len(raw_clips)}] {os.path.basename(vp)} ({total_dur:.1f}s){' ⚡cached' if res.get('from_cache') else ''} → "
                                 f"Full Film: {full_kept:.1f}s kept (action starts at {res.get('action_start_seconds', 0):.1f}s) | "
                                 f"Highlight: {res.get('trimmed_duration', 0):.1f}s (score {res.get('quality_score', 0):.0f})"
                                 + (f"\n      {seen}" if seen else ""))
            except Exception as e:
                _log(job_id, f"[{i}/{len(raw_clips)}] Skipped {os.path.basename(vp)}: {e}", "warning")
            _progress(job_id, int(i / len(raw_clips) * 65))

        if not analyzed:
            raise RuntimeError("None of the clips could be analysed.")

        # Wedding and event: put every camera's footage in real shoot-time order (other modes follow the music)
        from packages.ai_engine import multicam_sync
        multicam = False
        if mode in ("wedding", "event") and videos:
            from packages.ai_engine import shot_prep
            try:
                analyzed, old_edits = shot_prep.prepare(analyzed, os.path.join(in_clip_trimmer.cache_dir, "looks"))
                for c in old_edits:
                    _log(job_id, f"✋ {os.path.basename(c['file_path'])} is a finished video, not raw footage - left out of the edit.", "info")
            except Exception as e:
                _log(job_id, f"Angle check skipped: {e}", "warning")
            sync_report = multicam_sync.sync(analyzed, folder)
            multicam = len(sync_report["cameras"]) > 1
            if multicam:
                _log(job_id, "Matching the cameras by their sound (songs, speeches, crowd)…", "info")
                _stoppable(job_id, multicam_sync.audio_place_wedding, analyzed, sync_report)
            reordered = 0 if multicam else shot_prep.fix_shoot_order(analyzed)
            if reordered:
                _log(job_id, f"🔢 {reordered} clips carry the date of the copy, not of the shoot - their file numbers give the order.", "info")
            analyzed.sort(key=lambda c: c.get("abs_start", 0))
            if mode == "wedding":
                from packages.ai_engine.in_clip_trimmer import label_moments
                relabelled = label_moments(analyzed)
                counts: Dict[str, int] = {}
                for c in analyzed:
                    if c.get("moment"):
                        counts[c["moment"]] = counts.get(c["moment"], 0) + 1
                if counts:
                    _log(job_id, "🎬 Moments found: " + ", ".join(f"{k.replace('_', ' ').title()} {v}" for k, v in
                                                               sorted(counts.items(), key=lambda kv: -kv[1]))
                         + (f" ({relabelled} clips placed by shoot time)" if relabelled else ""), "info")
                # People: only when the editor turned recognition on for this project (stays on this computer)
                try:
                    from packages.ai_engine import people
                    prev = people.load_store(folder)
                    if prev and prev.get("consent"):
                        _log(job_id, "👥 Recognising the bride, groom and family (on this computer)…", "info")
                        store = people.scan_project(analyzed, folder, people.ensure_model())
                        roles = sorted({p["role"] for p in store["persons"] if p.get("role")})
                        _log(job_id, f"   {len(store['persons'])} people" + (f" · {', '.join(roles)}" if roles else ""), "info")
                except Exception as e:
                    _log(job_id, f"People recognition skipped: {e}", "warning")
        audio_synced_plan = None
        if (mode in ("youtube", "music_video") or is_motion_graphics) and videos:
            playback = tune("highlight")[0] if mode == "music_video" else ""
            song = playback if playback and os.path.isfile(playback) else None
            _log(job_id, "Syncing clips by their sound" + (" to the song…" if song else "…"), "info")
            arep = _stoppable(job_id, multicam_sync.audio_sync_clips, analyzed, folder, song)
            if arep["mode"] == "song" and arep["synced"]:
                takes = [c for c in analyzed if c["audio_synced"]]
                audio_synced_plan = multicam_sync.plan_multicam_tracks(takes, max_gap=None, by="stack")
                audio_synced_plan.update(sequence_name="03_Music_Video_Synced_Takes", audio=song,
                                         audio_duration=arep["song_duration"])
                _log(job_id, f"  {arep['synced']} of {arep['total']} clips matched the song - placed in song time on "
                             f"{len(audio_synced_plan['tracks'])} track(s) above the song.", "info")
            elif arep["mode"] == "song":
                _log(job_id, "  No clip's sound matched the song (clips without playback audio stay in the beat edit).", "warning")
            elif len(arep.get("cameras", {})) > 1:
                audio_synced_plan = multicam_sync.plan_multicam_tracks(analyzed)
                audio_synced_plan["sequence_name"] = "03_YouTube_Multicam_Synced"
                _log(job_id, f"  {len(arep['cameras'])} cameras lined up by audio ({arep['synced']} clips moved) - "
                             "one track per camera.", "info")
        for c in analyzed:
            c.pop("luma_curve", None)  # only needed for syncing; keeps the saved plan small
        if multicam:
            _log(job_id, f"Multi-camera footage: {len(sync_report['cameras'])} cameras found.", "info")
            for cam, r in sync_report["cameras"].items():
                heard = r.get("audio_placed", 0)
                if r.get("no_clock"):
                    if r.get("placement") == "by sound":
                        how = (f"camera clock not set - kept together in recording order and placed by sound "
                               f"({heard} matching clips)")
                    else:
                        how = ("camera clock not set and no matching sound - its clips are kept together in recording "
                               "order AFTER the other cameras. Drag this block to the right ritual")
                    r["please_check"] = r.get("placement") != "by sound"
                elif cam == sync_report["reference"]:
                    how = "reference camera"
                elif r["method"] == "timecode":
                    how = "synced by timecode"
                elif r["method"] == "camera clock":
                    how = "camera clock used (no matching flashes or recording pattern)"
                else:
                    how = f"clock corrected {r['offset_sec']:+.1f} s by {r['method']}" + (
                        f" ({r['flash_matches']} flashes)" if r["flash_matches"] else "")
                if heard and not r.get("no_clock") and cam != sync_report["reference"]:
                    how += f", {heard} clips fine-tuned by sound"
                    r["please_check"] = False
                _log(job_id, f"  • {cam}: {r['clips']} clips · {how} · time from {r['time_source']}"
                             + (" · please check this camera's position" if r.get("please_check") else ""),
                     "warning" if r.get("please_check") else "normal")

        # 1.5. Analyze Reference Video (if provided by editor, URL, or in prompt)
        from packages.ai_engine.story_planner import parse_prompt_directives
        p_directives = parse_prompt_directives(instructions)
        ref_cand = ref_video or p_directives.get("ref_video")
        if ref_cand:
            resolved_ref = resolve_reference_video_source(ref_cand, job_id)
            if resolved_ref:
                ref_video = resolved_ref
                _log(job_id, f"🎯 Reference Video active: {os.path.basename(ref_video)}", "info")

        ref_lut_path = extract_and_apply_reference_look(job_id, ref_video, target_nle)

        # 2. Shot grades A/B/C: local for everyone; Smart AI reviews a contact sheet per clip (premium,
        #    1 credit only when new clips were reviewed), then AI audio
        from packages.ai_engine.in_clip_trimmer import assign_local_tiers
        local_counts = assign_local_tiers(analyzed)
        if not is_premium:
            _log(job_id, f"Shot grades (local): A {local_counts['A']} · B {local_counts['B']} · C {local_counts['C']}", "info")
        voice_path, voice_seconds = "", 0.0
        if is_premium:
            if quick:
                _log(job_id, "⚡ Same-Day mode: Smart AI shot review skipped for speed (local grades used)", "info")
                credit_used, story_note = False, ""
            else:
                credit_used, story_note = ai_review_clips(job_id, analyzed, instructions, os.path.basename(folder))
            if (ai_music or voiceover) and not license_manager.get_status().get("has_credits"):
                _log(job_id, "AI music and voiceover need a Smart AI pack - add your own song or voice file instead.", "warning")
            elif ai_music or voiceover:
                music_file, voice_path, voice_seconds = smart_audio(
                    job_id, mode, formats, analyzed, instructions, story_note,
                    ai_music and not songs and not (audio_path and os.path.isfile(audio_path)), voiceover)
                if music_file:
                    audio_path = music_file
                if (music_file or voice_path) and not credit_used:
                    _use_credit(job_id, os.path.basename(folder))
        elif ai_music or voiceover:
            _log(job_id, "AI music and voiceover need a Smart AI pack - add your own song or voice file instead.", "warning")

        # 2.4. Vows & speeches (wedding): the most emotional spoken lines, automatic
        if mode == "wedding" and not quick:
            try:
                n_vows = find_vow_lines(job_id, analyzed, is_premium, instructions)
                if n_vows:
                    _log(job_id, f"💬 {n_vows} spoken lines chosen for the films", "info")
            except Exception as e:
                _log(job_id, f"Vows skipped: {e}", "warning")

        # 2.5. Music beats (from song or reference reel)
        if audio_path and os.path.isfile(audio_path):
            _log(job_id, f"Analysing music beats: {os.path.basename(audio_path)}", "info")
            beats = _stoppable(job_id, beat_analyzer.analyze_audio, audio_path, 25.0)
            beat_times = beats.get("beat_times") or beats.get("beats")
            music_info = beats
            _log(job_id, f"Tempo: {beats.get('bpm') or beats.get('tempo', '?')} BPM, "
                         f"{len(beat_times or [])} beats detected.")
            if beats.get("sections"):
                _log(job_id, "  🎼 Song: " + " → ".join(f"{x['label']} {x['start']:.0f}s" for x in beats["sections"])
                     + (f" · {len(beats.get('instrumental_regions') or [])} instrumental parts for vows" if beats.get("instrumental_regions") else ""), "info")
        elif ref_video and os.path.isfile(ref_video):
            try:
                _log(job_id, f"🎵 Extracting beat rhythm from reference reel: {os.path.basename(ref_video)}", "info")
                ref_beats = _stoppable(job_id, beat_analyzer.analyze_audio, ref_video, 25.0)
                beat_times = ref_beats.get("beat_times") or ref_beats.get("beats")
                music_info = {"beat_times": beat_times, "downbeat_times": ref_beats.get("downbeat_times"),
                              "drop_times": ref_beats.get("drop_times")}   # rhythm only: the reference's song is not in the edit
                if beat_times:
                    _log(job_id, f"  ⚡ Locked to {len(beat_times)} audio beat transients from reference video!", "info")
            except Exception as e:
                logger.debug(f"Reference audio beat extraction note: {e}")
        elif audio_path:
            _log(job_id, f"Music file not found, continuing without beat-sync: {audio_path}", "warning")
        _progress(job_id, 75)

        is_square = p_directives.get("is_square") or p_directives.get("aspect_ratio") == "1:1 (1080x1080)"
        target_aspect = "1:1 (1080x1080)" if is_square else "9:16 (1080x1920)"

        # 3. Build timelines:
        #    When Smart AI (Premium) is ON -> BYPASS rigid rule-based templates and run the
        #    FULL Claude-Code Autonomous Director Agent (looks at real frames, studies reference,
        #    listens to song beats/drops, checks vows/people, drafts, self-critiques, refines cut-by-cut!).
        #    Local/Free mode (or any format Claude didn't build) uses the fast offline Story Director.
        plans: Dict[str, Dict[str, Any]] = {}
        director_built_keys: set = set()
        director_exported_keys: set = set()
        director_reply = ""

        # Prepare archival multi-cam / full-film / synced-takes tracks upfront (no need for Claude to cut 2-hour raw footage by hand)
        if mode in ("wedding", "event") and "full_film" in formats:
            if multicam:
                plans["full_film"] = multicam_sync.plan_multicam_tracks(analyzed)
                plans["multicam_edit"] = multicam_sync.plan_multicam_film(analyzed)
                plans["multicam_edit"]["sequence_name"] = "04_Multicam_Auto_Edit"
                _log(job_id, f"  Full Film: each camera on its own track (V1–V{len(plans['full_film']['tracks'])}), "
                             "all footage kept and lined up in time. 04_Multicam_Auto_Edit switches between them.", "info")
            else:
                plans["full_film"] = story_planner.plan_full_film(analyzed, instructions=instructions)
                if mode == "event":
                    plans["full_film"]["sequence_name"] = "03_Full_Event_Film"
        if audio_synced_plan:
            plans["audio_synced"] = audio_synced_plan

        os.makedirs(OUTPUT_DIR, exist_ok=True)
        plan_file = os.path.join(OUTPUT_DIR, f"{mode}_plan_{time.strftime('%Y%m%d_%H%M%S')}.json")
        saved_plan_data = {
            "folder": folder,
            "project_name": os.path.basename(folder.rstrip("/\\")),
            "audio": audio_path,
            "songs": {k: v[0] for k, v in songs.items()},
            "voiceover": voice_path,
            "voiceover_duration": voice_seconds,
            "mode": mode,
            "ref_video": ref_video,
            "ref_lut_path": ref_lut_path,
            "instructions": instructions,
            "analyzed": analyzed,
            "plans": plans,
            "target_nle": target_nle,
            "deliver": deliver,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

        if is_premium and not quick and cloud_ai_client.get_status().get("available"):
            # Save full analysed project so Claude-Code Director tools can read & build on it directly
            for _pf in (plan_file, os.path.join(OUTPUT_DIR, "last_plan.json")):
                with open(_pf, "w", encoding="utf-8") as f:
                    json.dump(saved_plan_data, f, indent=2, default=str)

            desired_specs = _desired_director_formats(mode, formats, is_motion_graphics, is_square, instructions)
            if desired_specs:
                if not credit_used:
                    credit_used = _use_credit(job_id, os.path.basename(folder))
                _log(job_id, f"🧠 Smart AI Director ({cloud_ai_client.get_status()['provider']}) is taking full creative control…", "info")
                director_built_keys, director_exported_keys, director_reply = _run_claude_code_director_build(
                    job_id=job_id,
                    mode=mode,
                    desired_specs=desired_specs,
                    target_nle=target_nle,
                    audio_path=audio_path,
                    music_info=music_info,
                    songs=songs,
                    ref_video=ref_video,
                    ref_lut_path=ref_lut_path,
                    voice_path=voice_path,
                    instructions=instructions,
                    is_motion_graphics=is_motion_graphics,
                )
                # Reload Claude's hand-crafted timelines from last_plan.json
                try:
                    with open(os.path.join(OUTPUT_DIR, "last_plan.json"), "r", encoding="utf-8") as f:
                        latest_data = json.load(f)
                    for k, v in (latest_data.get("plans") or {}).items():
                        if isinstance(v, dict) and (v.get("clips") or v.get("tracks")):
                            plans[k] = v
                except Exception as e:
                    _log(job_id, f"Note reading Claude Director timelines: {e}", "warning")

        # Fill in any formats not built by Claude-Code Director (also the standard path for Local/Free/Same-Day)
        if mode == "reels":
            if "teaser" in formats and "teaser" not in plans:
                p = story_planner.plan_teaser(analyzed, target_duration=45.0, is_vertical=(not is_square), instructions=instructions, ref_video_path=ref_video, beat_times=tune("teaser")[2])
                p["sequence_name"] = f"01_Ad_{'Square_1x1' if is_square else 'Reel_9x16'}"
                p["aspect_ratio"] = target_aspect
                plans["teaser"] = p
            if "highlight" in formats and "highlight" not in plans:
                p = story_planner.plan_teaser(analyzed, target_duration=30.0, is_vertical=(not is_square), instructions=instructions, ref_video_path=ref_video, beat_times=tune("highlight")[2])
                p["sequence_name"] = f"02_Ad_{'Square_30s_1x1' if is_square else 'Shorts_30s'}"
                p["aspect_ratio"] = target_aspect
                plans["highlight"] = p
        elif mode == "youtube":
            if ("teaser" in formats or "highlight" in formats) and "highlight" not in plans:
                p = story_planner.plan_highlight(analyzed, beat_times=tune("highlight")[2], target_duration=360.0, instructions=instructions, ref_video_path=ref_video)
                p["sequence_name"] = "01_YouTube_Main_Edit"
                plans["highlight"] = p
            if "full_film" in formats and "teaser" not in plans:
                p = story_planner.plan_teaser(analyzed, target_duration=60.0, is_vertical=True, instructions=instructions, ref_video_path=ref_video, beat_times=tune("teaser")[2])
                p["sequence_name"] = "02_YouTube_Shorts_Highlights"
                p["aspect_ratio"] = "9:16 (1080x1920)"
                plans["teaser"] = p
        elif mode == "music_video":
            if ("teaser" in formats or "highlight" in formats) and "highlight" not in plans:
                p = story_planner.plan_highlight(analyzed, beat_times=tune("highlight")[2], target_duration=180.0, instructions=instructions, ref_video_path=ref_video)
                p["sequence_name"] = "01_Music_Video_Cut"
                plans["highlight"] = p
            if "full_film" in formats and "teaser" not in plans:
                p = story_planner.plan_teaser(analyzed, target_duration=60.0, is_vertical=False, instructions=instructions, ref_video_path=ref_video, beat_times=tune("teaser")[2])
                p["sequence_name"] = "02_Cinematic_Mood_Montage"
                plans["teaser"] = p
        elif mode == "event":
            # birthday, engagement, company or school event: a strong opening, then the day in order
            for key, seconds, upright, name in EVENT_FILMS:
                if key in formats and key not in plans:
                    plans[key] = _event_film(analyzed, key, seconds, instructions, ref_video, tune(key)[2])
        elif mode == "custom" or is_motion_graphics:
            shape = _ad_shape(is_square, instructions)
            if ("highlight" in formats or "teaser" in formats) and "highlight" not in plans:
                p = story_planner.plan_voiceover_motion_graphics(
                    analyzed, audio_path=audio_path, instructions=instructions,
                    ref_video_path=ref_video, is_vertical=shape == "9:16"
                )
                p["sequence_name"] = f"01_Custom_Motion_Graphics_{shape.replace(':', 'x')}"
                p["aspect_ratio"] = target_aspect if shape != "16:9" else "16:9"
                plans["highlight"] = p
            if "teaser" in formats and "highlight" in formats and "teaser" not in plans:
                p2 = story_planner.plan_voiceover_motion_graphics(
                    analyzed, audio_path=audio_path, instructions=instructions,
                    ref_video_path=ref_video, is_vertical=(not is_square), target_duration=30.0
                )
                p2["sequence_name"] = f"02_Short_Ad_30s_{'1x1' if is_square else '9x16'}"
                p2["aspect_ratio"] = target_aspect
                plans["teaser"] = p2
        else:  # Default: wedding — Story Director fallback for any format not built by Claude Director
            missing_wedding = [f for f in formats if f in ("teaser", "highlight", "reel", "same_day") and f not in plans]
            edit_plans: Dict[str, Any] = {}
            if is_premium and not quick and any(f in missing_wedding for f in ("teaser", "highlight")):
                try:
                    _log(job_id, "🎬 Smart AI is planning the story of this wedding…", "info")
                    edit_plans = cloud_ai_client.plan_wedding_story(_footage_summary(analyzed), 60.0, 240.0, instructions)
                    for fmt, ep in edit_plans.items():
                        acts = " → ".join(f"{a['name']} {a['seconds']:.0f}s" for a in ep.get("acts", []))
                        _log(job_id, f"  {fmt.title()} plan: {acts}", "info")
                        if ep.get("director_note"):
                            _log(job_id, f"  📝 {ep['director_note']}", "info")
                except Exception as e:
                    _log(job_id, f"Story plan from the built-in wedding template ({e})", "warning")
            for fmt in ("teaser", "highlight", "reel", "same_day"):
                if fmt not in missing_wedding:
                    continue
                song, song_info, song_beats = tune(fmt)
                plans[fmt] = plan_with_song(fmt, analyzed, song, song_info, FILM_SECONDS[fmt],
                                            beat_times=song_beats, instructions=instructions, ref_video_path=ref_video,
                                            edit_plan=edit_plans.get(fmt))
                _log(job_id, "  " + _edit_report(plans[fmt], analyzed), "info")

        for key, p in plans.items():
            if p.get("tracks"):
                continue
            song = tune(key)[0]
            if song and os.path.isfile(song) and key in ("teaser", "highlight", "reel", "same_day") and not p.get("audio"):
                p["audio"] = song  # music bed under the edit
            if voice_path and key in ("teaser", "highlight") and not p.get("voiceover"):
                p["voiceover"], p["voiceover_duration"] = voice_path, voice_seconds

        # YouTube, Music Video and Reels: snap non-Claude rule-based cuts to beats
        if mode in ("youtube", "music_video", "reels", "event"):
            if beat_times or songs:
                for k, p in plans.items():
                    if p.get("tracks") or k in director_built_keys or not tune(k)[2]:
                        continue  # synced takes & Claude-crafted cuts keep their exact timing
                    n = _snap_to_beats(p, tune(k)[2])
                    _log(job_id, f"  🎵 {p.get('sequence_name')}: {n} cuts placed on the beat", "info")
            elif not director_built_keys:
                _log(job_id, "Add a song in AI Studio to cut this edit on the beat.", "warning")

        # 3.5. Every editor gets the same arrangement as the DaVinci Resolve timeline, which has no
        # extra B-roll overlay track - so none is added to the Premiere / EDIUS XML either
        for p in plans.values():
            p["broll_clips"] = []

        for p in plans.values():
            _log(job_id, f"Planned {p.get('sequence_name')}: {p.get('clip_count', len(p.get('clips', [])))} clips "
                         f"(+ {len(p.get('broll_clips', []))} B-roll), "
                         f"{p.get('total_duration', 0)}s ({p.get('aspect_ratio', '16:9')})")
        _progress(job_id, 88)

        # 4. Save final plan to disk (free plan: only after the server has counted the project)
        _claim_free_project(job_id, f"{mode.replace('_', ' ').title()}: {os.path.basename(folder)}")
        saved_plan_data["plans"] = plans
        saved_plan_data["created_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(plan_file, "w", encoding="utf-8") as f:
            json.dump(saved_plan_data, f, indent=2, default=str)
        try:
            with open(os.path.join(OUTPUT_DIR, "last_plan.json"), "w", encoding="utf-8") as f:
                json.dump(saved_plan_data, f, indent=2, default=str)
        except Exception:
            pass
        _log(job_id, f"Edit plan saved: {plan_file}", "info")

        for k, p in plans.items():   # captions (SRT) of the vows used in each film, e.g. for reels
            if isinstance(p, dict) and p.get("captions"):
                try:
                    from packages.ai_engine.ai_audio import write_srt
                    p["captions_srt"] = write_srt(p["captions"], os.path.join(OUTPUT_DIR, "captions", f"{p.get('sequence_name', k)}.srt"))
                    _log(job_id, f"  📝 Captions: {os.path.basename(p['captions_srt'])}", "info")
                except Exception as e:
                    _log(job_id, f"Captions not written: {e}", "warning")

        # Export any plans not already exported by Claude Director directly (prevents duplicate timelines)
        plans_to_export = {k: p for k, p in plans.items() if k not in director_exported_keys}
        why_markers = {k: p["markers"] for k, p in plans_to_export.items() if isinstance(p, dict) and p.get("markers")}
        if plans_to_export:
            result = _export_plans(job_id, plans_to_export, target_nle, audio_path, markers=why_markers or None,
                                   project_name=os.path.basename(folder.rstrip("/\\")), look=ref_lut_path or "")
        else:
            _progress(job_id, 100)
            result = {"timelines_created": list(director_exported_keys), "plans": plans}
        result["plan_file"] = plan_file
        if director_reply:
            result["director_summary"] = director_reply

        # "Finish it here": the finished MP4 of every timeline, in the output folder
        if deliver in ("video", "both"):
            _progress(job_id, 90)
            videos = render_plans_to_video(job_id, plans, saved_plan_data)
            result["final_videos"] = [v["path"] for v in videos if v.get("path")]
            result["final_video_dir"] = final_video_dir(saved_plan_data["project_name"])
            try:
                for _pf in (plan_file, os.path.join(OUTPUT_DIR, "last_plan.json")):
                    with open(_pf, "w", encoding="utf-8") as f:
                        json.dump(saved_plan_data, f, indent=2, default=str)
            except OSError:
                pass
            _progress(job_id, 100)

        # Apply Reference 3D LUT to DaVinci Resolve timeline if available
        if ref_lut_path and target_nle in ("resolve", "both") and resolve_adapter.is_connected():
            applied = resolve_adapter.apply_lut_to_timeline(ref_lut_path)
            if applied > 0:
                _log(job_id, f"  🎨 Applied Reference 3D LUT to {applied} clips on DaVinci Resolve timeline!", "info")
        with JOBS_LOCK:
            JOBS[job_id].update(status="done", result=result)
    except Exception as e:
        logger.error(traceback.format_exc())
        _log(job_id, f"ERROR: {e}", "error")
        with JOBS_LOCK:
            JOBS[job_id].update(status="error", error=str(e))


def _snap_to_beats(plan: Dict[str, Any], beat_times: List[float]) -> int:
    """Shortens each clip so every cut lands on a beat of the song (at least one beat per clip).
    Vows / speech cuts keep their full line. Markers, music-ducking regions and captions move with their
    cuts. Story Director plans that were already cut to the song (bars, drops, song end) are left alone.
    Returns how many cuts were moved onto the beat."""
    import bisect
    beats = sorted(float(b) for b in beat_times if b > 0)
    if len(beats) < 4:
        return 0
    if plan.get("story_director") and plan.get("music_out"):
        plan["beat_synced"] = True
        return 0
    t, moved, out, moves = 0.0, 0, [], []
    for c in plan.get("clips", []):
        dur = float(c.get("duration", 0))
        if dur <= 0:
            continue
        if c.get("keep_audio") or c.get("duck_music"):
            new_dur = dur                      # a spoken line is never cut short
        else:
            # last beat that still fits inside this clip, otherwise the first beat after `t`
            i = bisect.bisect_right(beats, t + dur) - 1
            if i < 0 or beats[i] <= t + 0.3:
                i = bisect.bisect_right(beats, t + 0.3)
                if i >= len(beats):
                    break  # song is over
            new_dur = beats[i] - t
            if new_dur > dur + 0.01:
                new_dur = dur  # the clip is too short to reach the next beat: keep it whole
            else:
                moved += 1
        fps = (c["out_frame"] - c["in_frame"]) / dur if dur else 25.0      # source frames per timeline second
        old_start = float(c.get("timeline_start", t))
        c = dict(c, duration=round(new_dur, 3), timeline_start=round(t, 3), timeline_end=round(t + new_dur, 3),
                 out_frame=int(round(c["in_frame"] + new_dur * fps)))
        if "in_seconds" in c:
            # source seconds = timeline seconds x speed (a 50% slow-motion cut uses half as much source)
            c["out_seconds"] = round(float(c["in_seconds"]) + new_dur * float(c.get("speed", 1.0) or 1.0), 3)
        moves.append((old_start, old_start + dur, c))
        out.append(c)
        t += new_dur
    plan["clips"] = out
    plan["clip_count"] = len(out)
    plan["total_duration"] = round(t, 2)
    plan["beat_synced"] = True

    def moved_time(x: float) -> Optional[float]:
        for a0, b0, c in moves:
            if a0 - 0.011 <= x < b0 - 0.011 or abs(x - a0) < 0.011:
                y = c["timeline_start"] + (x - a0)
                return round(y, 3) if y < c["timeline_end"] - 0.01 or abs(x - a0) < 0.011 else None
        return None

    if plan.get("markers"):
        kept = []
        for m in plan["markers"]:
            y = moved_time(float(m.get("seconds", 0)))
            if y is not None:
                kept.append(dict(m, seconds=y))
        plan["markers"] = kept
    if plan.get("captions"):
        caps = []
        for cap in plan["captions"]:
            y0 = moved_time(float(cap["start"]))
            if y0 is None:
                continue
            clip_end = next((c["timeline_end"] for a0, b0, c in moves if c["timeline_start"] <= y0 < c["timeline_end"]), t)
            caps.append(dict(cap, start=y0, end=round(min(clip_end, y0 + float(cap["end"]) - float(cap["start"])), 3)))
        plan["captions"] = caps
    if "duck_regions" in plan:
        plan["duck_regions"] = [{"start": c["timeline_start"], "end": c["timeline_end"], "db": -18.0} for c in out if c.get("duck_music")]
    return moved


def get_last_plan() -> Dict[str, Any]:
    """Returns the most recent active project edit plan metadata for re-editing."""
    try:
        last_file = os.path.join(OUTPUT_DIR, "last_plan.json")
        plan_path = None
        if os.path.isfile(last_file):
            plan_path = last_file
        else:
            import glob
            plans = glob.glob(os.path.join(OUTPUT_DIR, "*_plan_*.json"))
            if plans:
                plans.sort(key=os.path.getmtime, reverse=True)
                plan_path = plans[0]

        if not plan_path:
            return {"success": True, "has_plan": False}

        with open(plan_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        project_name = data.get("project_name") or os.path.basename((data.get("folder") or "").rstrip("/\\")) or "AI_Project"
        timelines_info = []
        for pk, pv in data.get("plans", {}).items():
            timelines_info.append({
                "key": pk,
                "name": pv.get("sequence_name") or pk,
                "clips": pv.get("clip_count", len(pv.get("clips", []))),
                "duration": pv.get("total_duration", 0.0),
                "aspect_ratio": pv.get("aspect_ratio", "16:9")
            })

        return {
            "success": True,
            "has_plan": True,
            "plan_file": plan_path,
            "project_name": project_name,
            "folder": data.get("folder", ""),
            "mode": data.get("mode", "wedding"),
            "audio": data.get("audio", ""),
            "ref_video": data.get("ref_video", ""),
            "instructions": data.get("instructions", ""),
            "created_at": data.get("created_at") or time.ctime(os.path.getmtime(plan_path)),
            "timelines": timelines_info
        }
    except Exception as e:
        logger.error(f"Error reading last plan: {e}")
        return {"success": False, "has_plan": False, "error": str(e)}


_DIRECTOR_STEP_LABELS = {
    "director_project_overview": "Project padh raha hoon", "director_list_clips": "Footage list dekh raha hoon",
    "director_view_clips": "Footage ke frames dekh raha hoon", "director_view_media": "Reference dekh raha hoon",
    "director_analyze_audio": "Gaana sun raha hoon (beats & energy)", "director_get_timeline": "Current timeline padh raha hoon",
    "director_build_timeline": "Naya cut bana raha hoon",
    "director_auto_edit": "Story Director se draft bana raha hoon", "director_people": "Dulha-dulhan aur family dekh raha hoon",
    "director_vows": "Vows aur speech ki lines dekh raha hoon", "run_code": "Apna code chala raha hoon",
    "director_render_video": "Video render kar raha hoon",
    "director_open_footage": "Footage folder khol raha hoon", "WebSearch": "Internet par dekh raha hoon",
}


def _ad_shape(is_square: bool, instructions: str, short: bool = False) -> str:
    """The shape of a photo ad: wide, unless the notes ask for a reel; its 30-second short is always upright."""
    if is_square:
        return "1:1"
    return "9:16" if short or re.search(r"reel|short|vertical|upright|9\s*[:x]\s*16", instructions or "", re.I) else "16:9"


# key, seconds, upright, timeline name
EVENT_FILMS = (("highlight", 180.0, False, "01_Event_Highlight"), ("reel", 30.0, True, "02_Event_Reel_9x16"))


def _event_film(analyzed: List[Dict[str, Any]], key: str, seconds: float, instructions: str, ref_video: str,
                beat_times: Optional[List[float]]) -> Dict[str, Any]:
    """An event has no rituals, so the wedding story is not used: hook first, then the best shots in shoot order."""
    from packages.ai_engine.story_planner import story_planner
    upright, name = next((u, n) for k, _, u, n in EVENT_FILMS if k == key)
    p = story_planner.plan_teaser(analyzed, target_duration=seconds, is_vertical=upright, instructions=instructions,
                                  ref_video_path=ref_video, beat_times=beat_times)
    p["sequence_name"] = name
    if upright:
        p["aspect_ratio"] = "9:16 (1080x1920)"
    return p


def _desired_director_formats(
    mode: str,
    formats: List[str],
    is_motion_graphics: bool,
    is_square: bool,
    instructions: str,
) -> List[Dict[str, Any]]:
    """Returns the exact creative timeline specs that the Claude-Code Director Agent should craft."""
    specs: List[Dict[str, Any]] = []
    if mode == "reels":
        asp = "1:1" if is_square else "9:16"
        if "teaser" in formats:
            specs.append({"key": "teaser", "name": f"01_Ad_{'Square_1x1' if is_square else 'Reel_9x16'}", "seconds": 45, "aspect": asp, "style": "viral_reel"})
        if "highlight" in formats:
            specs.append({"key": "highlight", "name": f"02_Ad_{'Square_30s_1x1' if is_square else 'Shorts_30s'}", "seconds": 30, "aspect": asp, "style": "viral_reel"})
    elif mode == "youtube":
        if "teaser" in formats or "highlight" in formats:
            specs.append({"key": "highlight", "name": "01_YouTube_Main_Edit", "seconds": 240, "aspect": "16:9", "style": "youtube_main"})
        if "full_film" in formats:
            specs.append({"key": "teaser", "name": "02_YouTube_Shorts_Highlights", "seconds": 60, "aspect": "9:16", "style": "youtube_short"})
    elif mode == "music_video":
        if "teaser" in formats or "highlight" in formats:
            specs.append({"key": "highlight", "name": "01_Music_Video_Cut", "seconds": 180, "aspect": "16:9", "style": "music_video"})
        if "full_film" in formats:
            specs.append({"key": "teaser", "name": "02_Cinematic_Mood_Montage", "seconds": 60, "aspect": "16:9", "style": "music_montage"})
    elif mode == "event":
        for key, seconds, upright, name in EVENT_FILMS:
            if key in formats:
                specs.append({"key": key, "name": name, "seconds": int(seconds), "aspect": "9:16" if upright else "16:9",
                              "style": "event reel, not a wedding" if upright else "event film (birthday, company or party), not a wedding"})
    elif mode == "custom" or is_motion_graphics:
        asp, short_asp = _ad_shape(is_square, instructions), _ad_shape(is_square, instructions, short=True)
        if "highlight" in formats or "teaser" in formats:
            specs.append({"key": "highlight", "name": f"01_Custom_Motion_Graphics_{asp.replace(':', 'x')}", "seconds": 60, "aspect": asp, "style": "custom_motion"})
        if "teaser" in formats and "highlight" in formats:
            specs.append({"key": "teaser", "name": f"02_Short_Ad_30s_{short_asp.replace(':', 'x')}", "seconds": 30, "aspect": short_asp, "style": "custom_motion_short"})
    else:  # wedding
        if "teaser" in formats:
            specs.append({"key": "teaser", "name": "01_Wedding_Teaser", "seconds": 60, "aspect": "16:9", "style": "wedding_teaser"})
        if "highlight" in formats:
            specs.append({"key": "highlight", "name": "02_Cinematic_Highlight", "seconds": 240, "aspect": "16:9", "style": "wedding_highlight"})
        if "reel" in formats:
            specs.append({"key": "reel", "name": "03_Wedding_Reel_9x16", "seconds": 30, "aspect": "9:16", "style": "wedding_reel"})
        if "same_day" in formats:
            specs.append({"key": "same_day", "name": "05_Same_Day_Edit", "seconds": 150, "aspect": "16:9", "style": "wedding_same_day"})
    return specs


def _run_claude_code_director_build(
    job_id: str,
    mode: str,
    desired_specs: List[Dict[str, Any]],
    target_nle: str,
    audio_path: str,
    music_info: Optional[Dict[str, Any]],
    ref_video: str,
    ref_lut_path: Optional[str],
    voice_path: str,
    instructions: str,
    is_motion_graphics: bool,
    songs: Optional[Dict[str, Tuple[str, Dict[str, Any]]]] = None,
) -> Tuple[set, set, str]:
    """Runs the FULL Claude-Code Autonomous Film Director Agent inside wedding_job() whenever Smart AI is ON.
    Bypasses rigid template rules so Claude watches real frames, studies the reference & song,
    drafts, visually self-critiques, and commits studio-grade timelines cut-by-cut."""
    built_keys: set = set()
    exported_keys: set = set()
    steps = [0]

    def on_event(kind: str, msg: str) -> None:
        if kind == "tool":
            steps[0] += 1
            _progress(job_id, min(87, 76 + steps[0]))
            _log(job_id, f"🤖 {_DIRECTOR_STEP_LABELS.get(msg, 'Running ' + msg)}…", "info")
        else:
            _log(job_id, f"💬 {msg}", "normal")

    base = _assistant_execute(job_id)

    def execute(name: str, args: Dict[str, Any]) -> Any:
        out = base(name, args)
        if name in ("director_build_timeline", "director_auto_edit"):
            k = re.sub(r"[^A-Za-z0-9_\-]", "_", str(args.get("key") or args.get("format") or "ai_edit"))[:40]
            built_keys.add(k)
            if (args.get("editor") or "project") != "none":
                exported_keys.add(k)
        return out

    fmt_lines = "\n".join(
        f"  - key='{s['key']}', sequence_name='{s['name']}', target_duration=~{s['seconds']}s, aspect='{s['aspect']}' ({s['style']})"
        for s in desired_specs
    )
    music_note = ""
    if audio_path and os.path.isfile(audio_path):
        bpm = (music_info or {}).get("bpm") or "?"
        drops = (music_info or {}).get("drop_times") or []
        music_note = (
            f"Song / Audio track: {audio_path} (BPM ~{bpm}, drops at {[round(float(d), 1) for d in drops[:8]]}). "
            "Call director_analyze_audio on it to align major cuts to bars/beats/drops and end cleanly at audible_end.\n"
        )
    if songs:
        music_note = ("Every timeline has its OWN song (already chosen; it is attached by itself when you leave `music` out):\n"
                      + "".join(f"  - key='{k}': {path} (BPM ~{info.get('bpm') or '?'}, drops at {[round(float(d), 1) for d in (info.get('drop_times') or [])[:8]]})\n"
                                for k, (path, info) in songs.items())
                      + "A timeline that is not in this list has no song: pass music='' and let the real sound carry it.\n"
                        "Call director_analyze_audio on each song before cutting its timeline.\n")
    ref_note = (
        f"Reference Video / Style to match: {ref_video}\n"
        "  -> MUST inspect it visually with director_view_media so your hook, framing, shot rhythm, and energy match the reference!\n"
        if ref_video else ""
    )
    lut_note = f"Matching Reference 3D LUT already generated: {ref_lut_path}\n" if ref_lut_path else ""
    vo_note = f"AI Voiceover audio ready (auto-attached): {voice_path}\n" if voice_path else ""

    request = (
        f"FULL SMART AI STUDIO BUILD (Claude-Code Director Mode).\n"
        f"Workflow Mode: {mode.upper()}" + (" (Photo/PSD Motion Graphics)\n" if is_motion_graphics else "\n")
        + (f"Target NLE: {target_nle}\n" if target_nle != "none" else
           "Delivery: a FINISHED VIDEO made on this computer (no editing program). Build every timeline with editor='none'; "
           "when a timeline is built, call director_render_video(key, quality='preview'), watch it with director_view_media "
           "and fix anything weak. The app renders the final 1080p MP4 itself after you finish.\n")
        + f"Timelines you MUST build:\n{fmt_lines}\n"
        + music_note + ref_note + lut_note + vo_note
        + f"Editor's Creative Prompt: {instructions or 'Create a breathtaking, studio-grade cinematic edit with an unforgettable opening hook, clean story arc, beat-locked rhythm, and emotional finale.'}\n\n"
        "EXECUTE THIS LIKE CLAUDE CODE WORKING DIRECTLY IN THE STUDIO (do NOT ask questions; complete every step):\n"
        "1. UNDERSTAND: Call director_project_overview and director_list_clips (check tier A hero shots, fps, moment, people, audio, usable windows). "
        + ("Call director_analyze_audio(transcribe=True) on the voiceover/audio. " if (mode == "custom" or is_motion_graphics) and audio_path else "Call director_analyze_audio on the song if present. ")
        + ("Call director_view_media on the reference video. " if ref_video else "")
        + "Call director_people and director_vows if this is a wedding.\n"
        "2. WATCH REAL FRAMES & FIND EXACT ACTING/MOVEMENT ONSET: Call director_view_clips on your top candidate shots (prefer tier A, sharp focus, open eyes, genuine emotion, couple/hero visibility). "
        "CRITICAL RULE — ACTIVE ACTING/MOVEMENT ONLY (ZERO WAITING FRAMES!): Look at each clip's `act` [action_start, action_end] window and `motion` curve (0-100 per second) AND visually verify the frames. "
        "ONLY cut the exact span where the actor / bride / groom / subject is actively moving or performing (turning, smiling, looking, walking, sitting, dancing, garlanding, ritual hand movement). "
        "STRICTLY CUT OUT pre-action waiting-for-cue heads and post-action dead idle tails (e.g. if a 10s clip has movement only from 2.5s to 7.5s, cut 2.5-7.5s, NEVER 0.0-5.0s!). Skip dead/static clips unless truly needed for an establishing decor shot.\n"
        "3. CRAFT & SELF-CRITIQUE EVERY TIMELINE WITH AUDIO-MATCHED TRANSITIONS, CINEMA VFX, MATCHED SFX & BALANCED COLOR:\n"
        "   - For wedding formats, you can optionally draft fast with director_auto_edit(editor='none'), then inspect the chosen cuts visually with director_view_clips, replace any weak/static/waiting/repeated/blurred shots, tighten pacing to hit the song's drops/bars, and commit the polished cut with director_build_timeline.\n"
        "   - TRANSITIONS + MATCHED AUDIO SFX: Never make a flat edit that feels like raw video pasted onto an MP3! Set purposeful `transition` per cut matched to the music (`cross_dissolve` / `light_leak` on romantic emotional swells, `whip_pan` / `zoom_punch` / `dip_white` / `film_burn` on energetic hits/chorus drops, sharp `cut` on rhythmic beats). Keep `auto_sfx: true` (default) so every transition, video effect, and song drop automatically gets frame-synced 48 kHz stereo sound design (whooshes, shimmers, risers, shutter snaps, sub-bass drops) on its own SFX audio track!\n"
        "   - AUDIO-SYNCED FILM VIDEO FX: Layer tasteful cinematic film `fx` on ~40-55% of hero shots matched to the song's emotion & rhythm: `dreamy_halation` / `warm_glow` / `slow_push_in` on romantic couple/bridal closeups, `golden_leak` on emotional swells, `speed_ramp` landing straight on major musical drops, `beat_pulse` / `shutter_flash` on energetic sangeet/baraat/engagement beat hits! Every FX automatically pairs with matched audio SFX.\n"
        "   - AUTOMATIC COLOR BALANCE: Keep `color_balance: 'auto_wedding'` (or `'golden_hour'` / `'cinematic_warm'` / `'royal_film'` to match the footage mood) so exposure, white balance, and warm skin tones stay balanced seamlessly across every camera & shot!\n"
        "   - CINEMATIC SLOW MOTION, FAST MOTION & SPEED RAMPS (AUDIO-DRIVEN): "
        "Apply silky slow motion (`speed_percent: 50` or `fx: 'cinematic_slowmo'`) on romantic/emotional hero moments (bride twirl, veil/dupatta float, groom smile, varmala lift, emotional chorus melody — especially crisp on high-fps clips >= 48 fps, and smooth-blended on key 25-30fps moments). "
        "Apply energetic fast motion (`speed_percent: 160-220` or `fx: 'fast_motion'`) on upbeat audio build-ups, baraat/sangeet hype, walking/dance bursts, and high-tempo transitions. "
        "Use `fx: 'speed_ramp'` (fast rush-in -> dramatic slow-mo) landing straight on major musical drops, and `fx: 'speed_ramp_out'` (slow-mo -> energetic fast exit) launching into upbeat cuts — every speed change automatically renders cleanly for EDIUS, Premiere & Resolve AND pairs with matched whoosh/drop/swell SFX!\n"
        "   - Maintain shot-size contrast (Wide -> Mid -> Close) and never repeat the same shot back-to-back.\n"
        "   - Weave emotional spoken vow lines (live_sound: true) over quiet/instrumental sections of the song.\n"
        "   - IMPORTANT: Pass editor='none' to director_build_timeline while building/refining — our pipeline will cleanly batch-export ALL your final timelines together to "
        f"'{target_nle}' immediately after you finish (zero duplicate sequences in the editor!).\n"
        "4. FINISH: End with a crisp 4-6 line Director's Cut Summary (in the editor's prompt language — Hindi/Hinglish/English) explaining your opening hook, acting-only cuts, transitions + SFX design, audio-synced video effects, and color balance."
    )

    try:
        reply = cloud_ai_client.assistant_turn(
            [], request, _assistant_tools(), execute,
            on_event=on_event,
            max_steps=100,
            system_extra=DIRECTOR_GUIDE,
            stop=_stop_event(job_id),
        )
        for line in (reply or "").splitlines():
            if line.strip():
                _log(job_id, f"🎬 {line.strip()}", "info")
        return built_keys, exported_keys, reply or ""
    except Exception as e:
        _check_stop(job_id)
        _log(job_id, f"Smart AI Director note: {e} — keeping built cuts & filling any remaining formats automatically.", "warning")
        return built_keys, exported_keys, ""


def reedit_timeline_job(job_id: str, prompt: str, target_timeline: str = "all", target_nle: str = "", ref_video_input: str = "",
                        deliver: str = "") -> None:
    """Smart AI re-edits like a human editor (looks at the footage, the song and the reference, then cuts).
    Without Smart AI (or if it fails before cutting) the rule-based re-edit below runs instead.
    `deliver`: what the Edit page has chosen now ("editor", "video", "both"); "" = as the project was made."""
    if deliver in ("editor", "video", "both"):
        if deliver == "video":
            target_nle = "none"
        try:
            path, project = _dir_project()
            project.update(deliver=deliver, **({"target_nle": target_nle} if target_nle else {}))
            _save_project_inplace(path, project)
        except Exception as e:
            logger.debug(f"Destination of the re-edit not saved: {e}")
    if not cloud_ai_client.get_status().get("available"):
        return _reedit_rules_job(job_id, prompt, target_timeline, target_nle, ref_video_input)
    built = []
    steps = [0]

    def on_event(kind: str, msg: str) -> None:
        if kind == "tool":
            steps[0] += 1
            _progress(job_id, min(92, 8 + steps[0] * 4))
            _log(job_id, f"🤖 {_DIRECTOR_STEP_LABELS.get(msg, 'Running ' + msg)}…", "info")
        else:
            _log(job_id, f"💬 {msg}", "normal")

    base = _assistant_execute(job_id)

    def execute(name: str, args: Dict[str, Any]) -> Any:
        out = base(name, args)
        if name == "director_build_timeline":
            built.append(out)
        return out

    request = (
        f"RE-EDIT REQUEST from the Timeline Re-Editor.\n"
        f"Timeline to change: {target_timeline or 'all'} (keys: teaser, highlight, full_film; 'all' = every timeline in the project).\n"
        f"Send to editor: {target_nle or 'project'}.\n"
        + (f"Reference to match (look at it): {ref_video_input}\n" if ref_video_input else "")
        + f"Editor's prompt: {prompt or 'Match the reference look and pacing.'}\n\n"
        "Do it yourself now like Claude Code without asking questions: read the current timeline(s), listen to the song, look at the "
        "footage (cutting ONLY active acting/movement windows — no waiting heads or dead tails!) and the reference, then rebuild the "
        f"timeline(s) with director_build_timeline using the SAME key and editor='{target_nle or 'project'}'. "
        "Apply audio-matched transitions, cinema video FX (slow-mo, fast-mo, speed ramps, golden leak, dreamy halation, beat pulse, shutter flash), "
        "matched stereo SFX, and color balance. "
        "UNLIMITED CUSTOM PROMPT RULE: If the editor's prompt asks for ANY extra effect, custom Hindi/English animated title, split-screen, "
        "vignette, reverse clip, custom color grade, custom audio mix, or anything not in built-in presets, write and run Python/FFmpeg/Pillow/OpenCV/HyperFrames "
        "code via run_code into AVF_WORK, visually check it with director_view_media, and place it onto the timeline via file_path — NEVER say 'cannot do'! "
        "Finish with a 3-5 line summary in the prompt's language."
    )
    try:
        _log(job_id, "🪄 Smart AI Director is taking over the re-edit (looks at footage, song & reference)…", "info")
        _progress(job_id, 5)
        reply = cloud_ai_client.assistant_turn([], request, _assistant_tools(), execute, on_event=on_event,
                                               max_steps=100, system_extra=DIRECTOR_GUIDE, stop=_stop_event(job_id))
    except Exception as e:
        _check_stop(job_id)
        if built:
            _log(job_id, f"Smart AI stopped after cutting: {e}", "warning")
            reply = ""
        else:
            _log(job_id, f"Smart AI could not finish ({e}) — using the standard re-edit instead.", "warning")
            return _reedit_rules_job(job_id, prompt, target_timeline, target_nle, ref_video_input)
    if not built:
        _log(job_id, "Smart AI did not build a new cut — using the standard re-edit instead.", "warning")
        if reply:
            _log(job_id, f"💬 {reply[:600]}", "normal")
        return _reedit_rules_job(job_id, prompt, target_timeline, target_nle, ref_video_input)
    for line in (reply or "").splitlines():
        if line.strip():
            _log(job_id, f"💬 {line.strip()}", "info")
    finished: List[str] = []
    try:
        _, _data = _dir_project()
        if _data.get("deliver") in ("video", "both"):
            done_keys = [k for k, p in (_data.get("plans") or {}).items() if isinstance(p, dict) and p.get("edited_by")]
            finished = [v["path"] for v in render_plans_to_video(job_id, _data.get("plans") or {}, _data, keys=done_keys or None) if v.get("path")]
            _dir_save_project(_data)
    except Exception as e:
        _log(job_id, f"Finished video not rendered: {e}", "warning")
    _progress(job_id, 100)
    _log(job_id, f"🎉 Smart AI Re-Edit Complete! {len(built)} timeline(s) cut and sent.", "info")
    with JOBS_LOCK:
        JOBS[job_id].update(status="done", result={"reply": reply, "built": built, "reedit_prompt": prompt, "final_videos": finished,
                                                    "final_video_dir": os.path.dirname(finished[0]) if finished else ""}, progress=100)


def _reedit_rules_job(job_id: str, prompt: str, target_timeline: str = "all", target_nle: str = "", ref_video_input: str = "") -> None:
    """Intelligently modifies and re-exports an existing project timeline based on user instructions and reference video."""
    try:
        from packages.ai_engine.story_planner import story_planner, asked_seconds, parse_prompt_directives
        from packages.ai_engine.beat_analyzer import beat_analyzer

        # 1. Locate the latest plan
        last_file = os.path.join(OUTPUT_DIR, "last_plan.json")
        plan_path = None
        if os.path.isfile(last_file):
            plan_path = last_file
        else:
            import glob
            plans = glob.glob(os.path.join(OUTPUT_DIR, "*_plan_*.json"))
            if plans:
                plans.sort(key=os.path.getmtime, reverse=True)
                plan_path = plans[0]

        if not plan_path:
            raise RuntimeError("There is no edit yet. Make an edit first, then change it here.")

        with open(plan_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        folder = data.get("folder", "")
        audio_path = data.get("audio", "")
        songs = {k: v for k, v in (data.get("songs") or {}).items() if os.path.isfile(str(v))}
        mode = data.get("mode", "wedding")
        analyzed = data.get("analyzed", [])
        plans = data.get("plans", {})
        ref_video = ref_video_input or data.get("ref_video", "")
        ref_lut_path = data.get("ref_lut_path")
        target_nle = target_nle or data.get("target_nle", "resolve")
        project_name = data.get("project_name") or os.path.basename(folder.rstrip("/\\")) or "AI_Project"

        _log(job_id, f"🪄 Smart AI Re-Editing Project: '{project_name}'", "info")
        if prompt:
            _log(job_id, f"✍️ Re-Edit Prompt: \"{prompt}\"", "info")
        _progress(job_id, 15)

        # 2. Parse prompt directives
        directives = parse_prompt_directives(prompt)
        pacing = directives.get("pacing", "normal")
        req_dur = directives.get("target_duration")
        priorities = directives.get("priorities", [])

        # Check if reference video was provided or embedded in prompt (file or YouTube link)
        ref_cand = ref_video_input or directives.get("ref_video") or ref_video
        if ref_cand:
            resolved_ref = resolve_reference_video_source(ref_cand, job_id)
            if resolved_ref and os.path.isfile(resolved_ref):
                ref_video = resolved_ref
                new_lut = extract_and_apply_reference_look(job_id, ref_video, target_nle)
                if new_lut:
                    ref_lut_path = new_lut

        summary_parts = []
        if pacing != "normal":
            summary_parts.append(f"Pacing: {pacing.upper()}")
        if req_dur:
            summary_parts.append(f"Duration: {req_dur}s")
        if priorities:
            summary_parts.append(f"Focus: {', '.join(priorities)}")
        if directives.get("color_style"):
            summary_parts.append(f"Color: {directives['color_style']}")
        if directives.get("letterbox"):
            summary_parts.append("2.39:1 Cinemascope")
        if ref_video and os.path.isfile(ref_video):
            summary_parts.append(f"Ref Match: {os.path.basename(ref_video)}")

        if summary_parts:
            _log(job_id, f"🎯 AI Directives Detected: {' | '.join(summary_parts)}", "info")

        # 3. Live DaVinci Resolve Adjustments if connected
        is_resolve = target_nle in ("resolve", "both")
        if is_resolve and (resolve_adapter.is_connected() or (resolve_adapter.is_running() and resolve_adapter.connect())):
            # Color Node Tree
            if any(w in prompt.lower() for w in ["color", "grade", "lut", "warm", "node tree", "look", "tree"]) or directives.get("color_style"):
                c_style = directives.get("color_style", "Royal Warm")
                try:
                    resolve_adapter.create_wedding_node_tree(track_index=1, item_index=None, style=c_style)
                    _log(job_id, f"  🎨 DaVinci Resolve: Applied {c_style} color grading tree across all timeline clips", "info")
                except Exception as e:
                    _log(job_id, f"  Color note: {e}", "warning")

            # Letterbox 2.39:1
            if any(w in prompt.lower() for w in ["letterbox", "2.35", "2.39", "cinemascope", "bars", "anamorphic"]) or directives.get("letterbox"):
                try:
                    resolve_adapter.add_cinematic_letterbox(aspect_ratio="2.39:1")
                    _log(job_id, "  🎬 DaVinci Resolve: Applied 2.39:1 Hollywood Cinemascope letterbox", "info")
                except Exception as e:
                    _log(job_id, f"  Letterbox note: {e}", "warning")

        _progress(job_id, 45)

        # 4. Beat times if song is available or from reference reel
        beat_times = None
        music_info = None
        if audio_path and os.path.isfile(audio_path):
            try:
                beats = _stoppable(job_id, beat_analyzer.analyze_audio, audio_path, 25.0)
                beat_times = beats.get("beat_times") or beats.get("beats")
                music_info = beats
            except Exception:
                pass
        elif ref_video and os.path.isfile(ref_video):
            try:
                ref_beats = _stoppable(job_id, beat_analyzer.analyze_audio, ref_video, 25.0)
                beat_times = ref_beats.get("beat_times") or ref_beats.get("beats")
                if beat_times:
                    _log(job_id, f"  🎵 Locked to {len(beat_times)} audio beats from reference reel", "info")
            except Exception:
                pass

        def tune(key: str) -> Tuple[str, Optional[Dict[str, Any]], Optional[List[float]]]:
            if key not in songs:
                return audio_path, music_info, beat_times
            from packages.ai_engine.song_picker import listen
            heard = _stoppable(job_id, listen, songs[key], beat_analyzer.analyze_audio, os.path.join(OUTPUT_DIR, "songs"))
            return songs[key], heard, heard.get("beat_times")

        # 5. Re-plan the targeted sequence(s)
        if not analyzed:
            raise RuntimeError("A podcast or class is re-edited by your own AI: connect Claude or another AI in Settings, "
                               "or make the edit again with the other silence setting." if mode in ("podcast", "tutorial") else
                               "This project has no analysed clips. Make the edit once more, then re-edit it.")

        target_key = (target_timeline or "all").lower()
        updated_plans = {}

        def new_name(key: str, wedding: str) -> str:      # an ad or a music video keeps its own name
            old = str((plans.get(key) or {}).get("sequence_name") or "")
            return wedding if mode == "wedding" or not old else re.sub(r"_v2$", "", old) + "_v2"

        # Re-cut Teaser
        if target_key in ("all", "teaser") and ("teaser" in plans or mode in ("wedding", "reels")):
            t_dur = asked_seconds(prompt, "teaser") or (30.0 if "30s" in prompt.lower() else 45.0 if "45s" in prompt.lower() else 60.0)
            is_vert = directives.get("is_vertical", mode == "reels")
            song, song_info, song_beats = tune("teaser")
            _log(job_id, f"Re-cutting Teaser ({int(t_dur)}s, Pacing: {pacing})…", "info")
            if mode == "wedding":
                new_teaser = plan_with_song("teaser", analyzed, song, song_info, t_dur, beat_times=song_beats, instructions=prompt,
                                            ref_video_path=ref_video, is_vertical=is_vert)
            else:
                new_teaser = story_planner.plan_teaser(analyzed, target_duration=t_dur, is_vertical=is_vert, instructions=prompt,
                                                       ref_video_path=ref_video, beat_times=song_beats, story_mode=None, music_info=song_info)
            new_teaser["sequence_name"] = new_name("teaser", f"01_Wedding_Teaser_v2_{int(t_dur)}s")
            if song and os.path.isfile(song) and not new_teaser.get("audio"):
                new_teaser["audio"] = song
                if song_beats:
                    moved = _snap_to_beats(new_teaser, song_beats)
                    _log(job_id, f"  🎵 {new_teaser['sequence_name']}: {moved} cuts locked to song beats", "info")
            plans["teaser"] = new_teaser
            updated_plans["teaser"] = new_teaser
            _log(job_id, f"  ✨ Teaser re-cut: {new_teaser.get('clip_count')} clips, {new_teaser.get('total_duration')}s", "info")

        # Re-cut Highlight
        if target_key in ("all", "highlight") and ("highlight" in plans or mode in ("wedding", "youtube", "music_video", "event")):
            h_dur = asked_seconds(prompt, "highlight") or (180.0 if "3 min" in prompt.lower() else 120.0 if "2 min" in prompt.lower() else 240.0)
            song, song_info, song_beats = tune("highlight")
            _log(job_id, f"Re-cutting Highlight ({round(h_dur/60, 1)}min, Pacing: {pacing})…", "info")
            if mode == "wedding":
                new_hl = plan_with_song("highlight", analyzed, song, song_info, h_dur, beat_times=song_beats, instructions=prompt,
                                        ref_video_path=ref_video)
            elif mode == "event":
                song, song_info = song_part(mode, "highlight", song, song_info, asked_seconds(prompt, "highlight") or 180.0)
                song_beats = song_info.get("beat_times") or song_beats
                new_hl = _event_film(analyzed, "highlight", asked_seconds(prompt, "highlight") or 180.0, prompt, ref_video, song_beats)
            else:
                new_hl = story_planner.plan_highlight(analyzed, beat_times=song_beats, target_duration=h_dur, ref_video_path=ref_video,
                                                      instructions=prompt, story_mode=None, music_info=song_info)
            new_hl["sequence_name"] = new_name("highlight", "02_Cinematic_Highlight_v2")
            if song and os.path.isfile(song) and not new_hl.get("audio"):
                new_hl["audio"] = song
                if song_beats:
                    moved = _snap_to_beats(new_hl, song_beats)
                    _log(job_id, f"  🎵 {new_hl['sequence_name']}: {moved} cuts locked to song beats", "info")
            plans["highlight"] = new_hl
            updated_plans["highlight"] = new_hl
            _log(job_id, f"  ✨ Highlight re-cut: {new_hl.get('clip_count')} clips, {new_hl.get('total_duration')}s", "info")

        # Re-cut Full Film
        if target_key in ("all", "full_film") and "full_film" in plans:
            _log(job_id, "Re-cutting Full Film with prompt directives…", "info")
            new_ff = story_planner.plan_full_film(analyzed, instructions=prompt)
            new_ff["sequence_name"] = new_name("full_film", "03_Full_Wedding_Film_v2")
            plans["full_film"] = new_ff
            updated_plans["full_film"] = new_ff
            _log(job_id, f"  ✨ Full Film re-cut: {new_ff.get('clip_count')} clips", "info")

        _progress(job_id, 75)

        # 6. Save updated plan file and update last_plan.json
        ts = time.strftime('%Y%m%d_%H%M%S')
        new_plan_file = os.path.join(OUTPUT_DIR, f"{mode}_plan_reedit_{ts}.json")
        saved_payload = {
            **data,
            "folder": folder,
            "project_name": project_name,
            "audio": audio_path,
            "mode": mode,
            "ref_video": ref_video,
            "ref_lut_path": ref_lut_path,
            "instructions": f"{data.get('instructions', '')} | Re-Edit: {prompt}".strip(" |"),
            "reedit_prompt": prompt,
            "analyzed": analyzed,
            "plans": plans,
            "target_nle": target_nle,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S")
        }
        with open(new_plan_file, "w", encoding="utf-8") as f:
            json.dump(saved_payload, f, indent=2, default=str)
        try:
            with open(last_file, "w", encoding="utf-8") as f:
                json.dump(saved_payload, f, indent=2, default=str)
        except Exception:
            pass

        _log(job_id, f"Updated edit plan saved: {os.path.basename(new_plan_file)}", "info")

        # 7. Export updated plans to target NLE
        export_targets = updated_plans if updated_plans else plans
        why = {k: p["markers"] for k, p in export_targets.items() if isinstance(p, dict) and p.get("markers")}
        res = _export_plans(job_id, export_targets, target_nle, audio_path, markers=why or None, project_name=f"{project_name}_v2",
                            look=ref_lut_path or "")
        res["plan_file"] = new_plan_file
        res["reedit_prompt"] = prompt
        if data.get("deliver") in ("video", "both"):
            videos = render_plans_to_video(job_id, export_targets, saved_payload)
            res["final_videos"] = [v["path"] for v in videos if v.get("path")]
            res["final_video_dir"] = final_video_dir(project_name)

        if ref_lut_path and is_resolve and resolve_adapter.is_connected():
            applied = resolve_adapter.apply_lut_to_timeline(ref_lut_path)
            if applied > 0:
                _log(job_id, f"  🎨 Applied Reference 3D LUT to {applied} clips in DaVinci Resolve!", "info")

        _progress(job_id, 100)
        _log(job_id, "🎉 Re-edit complete. " + (f"{len(res['final_videos'])} finished video(s) are in the output folder."
                                                if target_nle == "none" and res.get("final_videos") else "The new timelines are ready."), "info")
        with JOBS_LOCK:
            JOBS[job_id].update(status="done", result=res, progress=100)
    except Exception as e:
        logger.error(traceback.format_exc())
        _log(job_id, f"Re-Edit ERROR: {e}", "error")
        with JOBS_LOCK:
            JOBS[job_id].update(status="error", error=str(e))


def _thumbnail(clip: Dict[str, Any], out_dir: str, idx: int) -> Optional[str]:
    file_path = clip.get("file_path", "")
    ext = os.path.splitext(file_path)[1].lower()
    if clip.get("is_still") or clip.get("is_psd") or ext in (".psd", ".psb", ".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        try:
            from PIL import Image
            with Image.open(file_path) as img:
                img = img.convert("RGB")
                w, h = img.size
                new_h = max(1, int(h * 384 / w))
                img = img.resize((384, new_h), Image.Resampling.LANCZOS)
                path = os.path.join(out_dir, f"shot_{idx:03d}.jpg")
                img.save(path, "JPEG", quality=80)
                return path
        except Exception:
            return None
    import cv2
    cap = cv2.VideoCapture(file_path)
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        t = (float(clip.get("in_seconds", 0)) + float(clip.get("out_seconds", clip.get("duration", 0)))) / 2
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(t * fps))
        ok, frame = cap.read()
        if not ok or frame is None:
            return None
        h, w = frame.shape[:2]
        frame = cv2.resize(frame, (384, max(1, int(h * 384 / w))))
        path = os.path.join(out_dir, f"shot_{idx:03d}.jpg")
        cv2.imwrite(path, frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        return path
    finally:
        cap.release()


AI_REVIEW_MAX = 120      # clips per wedding sent to Smart AI (best local scores first)
AI_REVIEW_BATCH = 8      # contact sheets per request


def _review_cache_dir() -> str:
    from packages.ai_engine.in_clip_trimmer import in_clip_trimmer
    return os.path.join(in_clip_trimmer.cache_dir, "review")


def _apply_review(clip: Dict[str, Any], r: Dict[str, Any]) -> None:
    clip["tier"], clip["tier_source"], clip["tier_note"] = r["tier"], "ai", r.get("note", "")
    clip["ai_moment"], clip["ai_emotion"] = r.get("moment", ""), int(r.get("emotion", 0))
    clip["ai_people"], clip["ai_action"] = r.get("people", ""), r.get("action", "")
    hero = r.get("hero_frame_time")
    dur = float(clip.get("duration") or 0)
    if isinstance(hero, (int, float)) and 0 < hero < dur:
        clip.setdefault("action_peak_seconds_local", clip.get("action_peak_seconds"))
        clip["hero_frame_time"] = round(float(hero), 2)
        clip["action_peak_seconds"] = round(float(hero), 2)  # the planners centre each cut on this moment


VOW_CANDIDATES = 30      # speech clips transcribed per wedding (couple / family / best first)
VOW_LINES = 5


def find_vow_lines(job_id: str, analyzed: List[Dict[str, Any]], is_premium: bool, instructions: str = "") -> int:
    """STEP 6: transcribes the speech clips (Smart AI: license server; otherwise on this computer), splits
    them into lines and marks the most emotional line of the best clips as clip["vow_line"]. Automatic;
    cached per file. Returns how many lines were chosen."""
    from packages.ai_engine import ai_audio
    from packages.ai_engine.in_clip_trimmer import in_clip_trimmer, review_cache_key
    from packages.ai_engine.people import FAMILY
    speech = [c for c in analyzed if c.get("audio_type") == "speech" and not c.get("is_still") and c.get("tier") != "C"]
    if not speech:
        return 0

    def rank(c):
        roles = set(c.get("people_roles") or [])
        return (bool(c.get("couple_in_shot")), bool(roles & FAMILY), c.get("wedding_score", c.get("quality_score", 0)))

    speech = sorted(speech, key=rank, reverse=True)[:VOW_CANDIDATES]
    local_ok = ai_audio.local_transcription_available()
    cloud_ok = is_premium and cloud_ai_client.route() == "relay"   # speech-to-text on the server is part of the packs
    if not cloud_ok and not local_ok:
        _log(job_id, "Vows: offline transcription is not installed in this version — skipped.", "warning")
        return 0
    cache_dir = os.path.join(in_clip_trimmer.cache_dir, "transcripts")
    os.makedirs(cache_dir, exist_ok=True)
    told_download = False
    cloud_failed = False
    done = 0
    for c in speech:
        key = review_cache_key(c)
        cache = os.path.join(cache_dir, f"{key}_v2.json") if key else None
        tx = None
        if cache and os.path.isfile(cache):
            try:
                with open(cache, "r", encoding="utf-8") as f:
                    tx = json.load(f)
            except (OSError, ValueError):
                tx = None
        if tx is None:
            a = float(c.get("full_in_seconds", 0) or 0)
            b = min(float(c.get("full_out_seconds", c.get("duration", 0)) or 0), a + 90.0)
            try:
                if cloud_ok and not cloud_failed:
                    tx = ai_audio.transcribe(c["file_path"], a, b)
                    tx["engine"] = "smart_ai"
            except Exception as e:
                cloud_failed = True
                _log(job_id, f"Vows: cloud transcription unavailable ({str(e)[:120]}), using this computer.", "warning")
            if tx is None and local_ok:
                if not told_download and not ai_audio.local_model_ready():
                    _log(job_id, "Vows: downloading the speech model (about 480 MB, one time only)…", "info")
                    told_download = True
                try:
                    tx = ai_audio.transcribe_local(c["file_path"], a, b)
                except Exception as e:
                    _log(job_id, f"Vows: could not transcribe {os.path.basename(c['file_path'])}: {str(e)[:120]}", "warning")
                    tx = {"words": [], "text": "", "engine": "failed"}
            if tx is None:
                continue
            if cache and tx.get("engine") != "failed":
                try:
                    with open(cache, "w", encoding="utf-8") as f:
                        json.dump(tx, f, ensure_ascii=False)
                except OSError:
                    pass
        c["transcript"] = {"lines": ai_audio.split_lines(tx.get("words") or []), "language": tx.get("language"),
                           "engine": tx.get("engine")}
        if (c["transcript"]["lines"] or tx.get("engine") != "failed") and not any(ai_audio.clear_line(x) for x in c["transcript"]["lines"]):
            c["speech_unclear"] = True                          # song or crowd noise: never played as spoken words
        done += 1
        if done % 5 == 0:
            _log(job_id, f"  Vows: {done}/{len(speech)} speech clips transcribed", "info")

    candidates = []
    clip_of: Dict[int, Dict[str, Any]] = {}
    for c in speech:
        roles = set(c.get("people_roles") or [])
        bonus = 10.0 if c.get("couple_in_shot") else (6.0 if roles & FAMILY else 0.0)
        for ln in (c.get("transcript") or {}).get("lines", []):
            if not 1.2 <= ln["end"] - ln["start"] <= 8.0 or not ai_audio.clear_line(ln):
                continue
            i = len(candidates)
            clip_of[i] = c
            candidates.append({"id": i, "text": ln["text"], "start": ln["start"], "end": ln["end"], "bonus": bonus,
                               "seconds": round(ln["end"] - ln["start"], 1), "moment": c.get("moment") or c.get("ai_moment"),
                               "who": ", ".join(sorted(roles)) or None})
    if not candidates:
        _log(job_id, "Vows: no clear spoken lines found.", "info")
        return 0
    picked: List[Dict[str, Any]] = []
    if is_premium:
        try:
            ids = cloud_ai_client.pick_vow_lines(candidates[:200], VOW_LINES, instructions)
            seen = set()
            for i in ids:
                if id(clip_of[i]) not in seen:
                    picked.append(candidates[i])
                    seen.add(id(clip_of[i]))
        except Exception as e:
            _log(job_id, f"Vows: Smart AI could not pick lines ({str(e)[:100]}), using the local choice.", "warning")
    if not picked:
        picked = ai_audio.choose_lines_local(candidates, VOW_LINES)
    for rank_i, ln in enumerate(picked):
        c = clip_of[ln["id"]]
        c["vow_line"] = {"text": ln["text"], "start": ln["start"], "end": ln["end"], "rank": rank_i}
        _log(job_id, f"  💬 “{ln['text']}” — {os.path.basename(c['file_path'])}", "info")
    return len(picked)


def _footage_summary(analyzed: List[Dict[str, Any]]) -> Dict[str, Any]:
    """What was shot, for Smart AI's story plan: per moment the clips, A-grade shots and couple shots."""
    from packages.ai_engine.story_planner import clip_moment
    moments: Dict[str, Dict[str, int]] = {}
    for c in analyzed:
        m = clip_moment(c) or "unknown"
        d = moments.setdefault(m, {"clips": 0, "A": 0, "couple": 0})
        d["clips"] += 1
        d["A"] += 1 if c.get("tier") == "A" else 0
        d["couple"] += 1 if c.get("couple_in_shot") else 0
    return {"total_clips": len(analyzed), "moments": moments}


def ai_review_clips(job_id: str, analyzed: List[Dict[str, Any]], instructions: str, job_name: str) -> Tuple[bool, str]:
    """Smart AI grades every clip A / B / C from a contact sheet of the whole clip (STEP 3).
    Reviewed clips are cached per file, so they are never sent again. Clips it does not see keep their
    local tier. Uses 1 wedding credit only when new clips were reviewed. Returns (credit used, story note)."""
    from concurrent.futures import ThreadPoolExecutor
    from packages.ai_engine.in_clip_trimmer import assign_local_tiers, contact_sheet, recompute_scores, review_cache_key

    assign_local_tiers(analyzed)
    videos = [c for c in analyzed if not c.get("is_still")]
    candidates = sorted(videos, key=lambda c: c.get("wedding_score_base", c.get("quality_score", 0)), reverse=True)[:AI_REVIEW_MAX]
    cache_dir = _review_cache_dir()
    os.makedirs(cache_dir, exist_ok=True)

    todo, cached = [], 0
    for c in candidates:
        key = review_cache_key(c)
        c["_review_key"] = key
        hit = None
        if key:
            try:
                with open(os.path.join(cache_dir, key + ".json"), "r", encoding="utf-8") as f:
                    hit = json.load(f)
            except (OSError, ValueError):
                hit = None
        if hit:
            _apply_review(c, hit)
            cached += 1
        else:
            todo.append(c)

    story_notes: List[str] = []
    reviewed = 0
    if todo:
        _log(job_id, f"🧠 Smart AI will review {len(todo)} new shots"
                     + (f" ({cached} already reviewed earlier, reused free)" if cached else "")
                     + (" · uses 1 Smart AI wedding credit" if cloud_ai_client.route() == "relay" else ""), "info")
        sheets = []
        for c in todo:
            jpeg, times = contact_sheet(c)
            if jpeg:
                roles = ", ".join(c.get("people_roles") or [])
                hint = " · ".join(x for x in [(c.get("moment") or "").replace("_", " "), roles and f"people: {roles}",
                                               f"{float(c.get('duration') or 0):.0f}s clip"] if x)
                sheets.append((c, {"jpeg": jpeg, "times": times, "hint": hint}))
        batches = [sheets[i:i + AI_REVIEW_BATCH] for i in range(0, len(sheets), AI_REVIEW_BATCH)]
        done_batches = [0]

        def run(batch):
            segs = [dict(seg, id=i) for i, (_, seg) in enumerate(batch)]
            res = cloud_ai_client.review_segments(segs, instructions)
            done_batches[0] += 1
            _log(job_id, f"  Smart AI review {done_batches[0]}/{len(batches)} done", "info")
            return batch, res

        errors = []
        with ThreadPoolExecutor(max_workers=3) as pool:
            for fut in [pool.submit(run, b) for b in batches]:
                try:
                    batch, res = fut.result()
                except Exception as e:
                    errors.append(str(e))
                    continue
                if res.get("story_note"):
                    story_notes.append(res["story_note"])
                for i, (c, _) in enumerate(batch):
                    r = res["segments"].get(i)
                    if not r:
                        continue
                    _apply_review(c, r)
                    reviewed += 1
                    if c.get("_review_key"):
                        try:
                            with open(os.path.join(cache_dir, c["_review_key"] + ".json"), "w", encoding="utf-8") as f:
                                json.dump(r, f)
                        except OSError:
                            pass
        if errors:
            _log(job_id, f"Smart AI review: {len(errors)} batch(es) failed, those clips keep the local grade ({errors[0][:160]})", "warning")
    elif cached:
        _log(job_id, f"🧠 Smart AI review reused for all {cached} shots", "info")

    for c in analyzed:
        c.pop("_review_key", None)
        recompute_scores(c)
    counts = {t: sum(1 for c in analyzed if c.get("tier") == t) for t in "ABC"}
    _log(job_id, f"  Shot grades: A (hero) {counts['A']} · B (usable) {counts['B']} · C (reject) {counts['C']}", "info")
    heroes = sorted((c for c in analyzed if c.get("tier") == "A" and c.get("tier_source") == "ai"),
                    key=lambda c: c.get("ai_emotion", 0), reverse=True)[:5]
    for c in heroes:
        _log(job_id, f"  ★ {os.path.basename(c['file_path'])}: {c.get('ai_moment', '')} — {c.get('tier_note', '')}", "info")
    note = story_notes[0] if story_notes else ""
    if note:
        _log(job_id, f"  Story note: {note}", "info")
    if reviewed:
        return _use_credit(job_id, job_name), note
    if todo:
        _log(job_id, "Smart AI review did not finish; continuing with local grades (no credit used).", "warning")
    return False, note


def _use_credit(job_id: str, job_name: str) -> bool:
    if cloud_ai_client.route() != "relay":
        return True   # the editor's own AI: nothing to count
    credit = license_manager.consume_wedding_credit(job_name=f"Wedding: {job_name}")
    if credit.get("success"):
        left = "unlimited" if credit.get("unlimited") else credit.get("credits_remaining")
        _log(job_id, f"1 AI wedding credit used. Credits left: {left}", "info")
        return True
    _log(job_id, f"Credit note: {credit.get('error')}", "warning")
    return False


# Length of the AI music per workflow (the edit is cut to the music's beats)
MUSIC_SECONDS = {"reels": 50, "youtube": 300, "music_video": 180, "event": 190}


def smart_audio(job_id: str, mode: str, formats: List[str], analyzed: List[Dict[str, Any]], instructions: str,
                story_note: str, want_music: bool, voiceover: str) -> Tuple[str, str, float]:
    """Smart AI writes the music brief / voiceover script, ElevenLabs (via the server) makes the audio.
    Returns (music path, voiceover path, voiceover seconds); empty paths for anything that failed."""
    from packages.ai_engine import ai_audio
    music_seconds = MUSIC_SECONDS.get(mode) or (240 if "highlight" in formats else 70)
    if want_music and mode == "wedding" and not {"teaser", "highlight"} & set(formats):
        _log(job_id, "AI music is made for the teaser / highlight - the full film keeps its own sound.", "warning")
        want_music = False
    script = "" if voiceover == "auto" else voiceover
    if not want_music and not voiceover:
        return "", "", 0.0
    out_dir = os.path.join(OUTPUT_DIR, "ai_audio")
    stamp = time.strftime("%Y%m%d_%H%M%S")
    music_path = voice_path = ""
    brief = {"music_prompt": "", "voiceover_script": script}
    if want_music or not script:
        _log(job_id, "🎼 Smart AI is writing the music brief" + (" and voiceover script…" if not script and voiceover else "…"), "info")
        try:
            moments = [c["ai_moment"] for c in sorted(analyzed, key=lambda c: c.get("ai_emotion", 0), reverse=True) if c.get("ai_moment")]
            brief = cloud_ai_client.audio_brief(mode, moments, story_note, instructions, music_seconds, 25)
            brief["voiceover_script"] = script or brief["voiceover_script"]
        except Exception as e:
            _log(job_id, f"Smart AI could not write the audio brief: {e}", "warning")
            if not script:
                return "", "", 0.0
    if want_music and brief["music_prompt"]:
        _log(job_id, f"  Music brief: {brief['music_prompt'][:160]}", "normal")
        _log(job_id, f"🎵 Generating {music_seconds} s of AI music (about a minute)…", "info")
        try:
            music_path = ai_audio.generate_music(brief["music_prompt"], music_seconds, os.path.join(out_dir, f"ai_music_{stamp}.mp3"))
            _log(job_id, f"  AI music ready: {music_path} - the edit will be cut on its beats.", "info")
        except Exception as e:
            _log(job_id, f"AI music failed: {e}", "warning")
    voice_seconds = 0.0
    if voiceover and brief["voiceover_script"]:
        _log(job_id, f"🎙️ Generating the voiceover: “{brief['voiceover_script'][:120]}…”", "info")
        try:
            voice_path = ai_audio.generate_voiceover(brief["voiceover_script"], os.path.join(out_dir, f"ai_voiceover_{stamp}.mp3"))
            voice_seconds = ai_audio.duration(voice_path)
            with open(voice_path[:-4] + ".txt", "w", encoding="utf-8") as f:
                f.write(brief["voiceover_script"])
            _log(job_id, f"  Voiceover ready ({voice_seconds:.0f} s): {voice_path} - placed on its own audio track.", "info")
        except Exception as e:
            voice_path = ""
            _log(job_id, f"AI voiceover failed: {e}", "warning")
    return music_path, voice_path, voice_seconds


# ----------------------------------------------------------------------
# Smart AI Director: like Claude Code, Smart AI looks at the footage, listens to the song, studies the
# reference images / videos and then cuts the timeline itself (clip by clip), instead of keyword rules.
# ----------------------------------------------------------------------
_DIR_IMG_W = 640

DIRECTOR_TOOLS: List[Dict[str, Any]] = [
    {"name": "director_project_overview",
     "description": "Start here. The active project: footage folder, song, reference video, editing mode, the timelines "
                    "already built (key, name, clip count, duration) and how many analysed clips are available.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "director_list_clips",
     "description": "Table of the analysed footage clips (index, file, camera, length, fps, use = full usable window, "
                    "act = exact active subject-movement/acting window [start, end] with waiting heads & idle tails removed, "
                    "has_act = true when real actor/subject movement was detected vs static, motion = 1s subject-motion curve 0-100, "
                    "peak moment, shot type from face size, quality 0-100, ws = wedding score 0-100, ritual moment, camera move, "
                    "face count, audio type, people = named roles like bride / groom / couple, tier A hero / B usable / C reject, "
                    "angle = camera set-up number: clips with the same number look alike, so do not put them side by side or "
                    "repeat one often; face_visible = false means a hand or object hides the face at the peak, so avoid it for a hero shot). "
                    "Prefer A shots with has_act=true and cut strictly inside `act`! "
                    "Use the index with director_view_clips and director_build_timeline.",
     "input_schema": {"type": "object", "properties": {
         "offset": {"type": "integer", "default": 0},
         "limit": {"type": "integer", "default": 120, "description": "max 300"},
         "sort": {"type": "string", "enum": ["time", "quality"], "default": "time"},
         "camera": {"type": "string", "description": "only clips of this camera folder, e.g. 'Cam 02'"}}}},
    {"name": "director_view_clips",
     "description": "LOOK at footage: returns real frames of the given clips (up to 16 clips per call, 1-6 frames each, "
                    "spread over the clip's active acting/movement window, each labelled with its exact time in seconds). "
                    "Optional `times` lets you zoom in on exact seconds of a clip to pinpoint the exact start of actor movement.",
     "input_schema": {"type": "object", "properties": {
         "indices": {"type": "array", "items": {"type": "integer"}},
         "frames_per_clip": {"type": "integer", "default": 3},
         "times": {"type": "array", "items": {"type": "number"}, "description": "optional exact source timestamps (when inspecting 1-2 clips)"}},
         "required": ["indices"]}},
    {"name": "director_view_media",
     "description": "LOOK at any image or video the user gives (a path on this computer, or a YouTube / Shorts / Instagram "
                    "link for videos): an image is returned as is; a video returns frames at the given times or evenly "
                    "spread, plus its length / fps / size. Use it to study a reference look, framing and pacing.",
     "input_schema": {"type": "object", "properties": {
         "path": {"type": "string"},
         "times": {"type": "array", "items": {"type": "number"}, "description": "seconds to grab (video only)"},
         "count": {"type": "integer", "default": 8, "description": "frames when no times are given, max 16"}},
         "required": ["path"]}},
    {"name": "director_analyze_audio",
     "description": "LISTEN to a song / voiceover / video soundtrack: length, BPM, every beat time, the big drops and a "
                    "loudness curve per second (0-100) to find intro, build-ups and drops. transcribe=true also returns "
                    "the spoken words with timestamps (for a voiceover or dialogue).",
     "input_schema": {"type": "object", "properties": {
         "path": {"type": "string"}, "transcribe": {"type": "boolean", "default": False}}, "required": ["path"]}},
    {"name": "director_get_timeline",
     "description": "The current cut of one timeline (teaser, highlight, full_film, reel …): every shot with its clip "
                    "index, source in/out seconds, speed and position. Read it before changing an existing edit.",
     "input_schema": {"type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]}},
    {"name": "director_build_timeline",
     "description": "CUT the edit: builds a studio-grade timeline from your own shot list with acting-only trim guard, "
                    "audio-matched transitions, cinema video effects, automatic matched transition/FX stereo SFX track, and "
                    "automatic color balancing, then saves it and sends it to DaVinci Resolve / Premiere Pro / EDIUS / Final Cut Pro. "
                    "Each cut specifies EITHER clip (index from director_list_clips) OR file_path (a custom video/title/motion-graphic "
                    "rendered in AVF_WORK via run_code!), plus in / out in SOURCE seconds, optional speed_percent, transition, fx, sfx, and role.",
     "input_schema": {"type": "object", "properties": {
         "key": {"type": "string", "description": "teaser | highlight | full_film | reel | any short id"},
         "sequence_name": {"type": "string"},
         "aspect": {"type": "string", "enum": ["16:9", "9:16", "1:1", "4:5"], "default": "16:9"},
         "music": {"type": "string", "description": "song path for the music track ('' = none, omit = project song)"},
         "snap_to_beats": {"type": "boolean", "default": False, "description": "trim cuts so each lands on a beat"},
         "color_balance": {"type": "string", "enum": ["auto_wedding", "cinematic_warm", "golden_hour", "royal_film", "clean_balance", "none"],
                           "default": "auto_wedding", "description": "automatic exposure, white-balance & cinematic wedding color balance across clips"},
         "auto_sfx": {"type": "boolean", "default": True,
                      "description": "synthesize & attach a dedicated 48kHz stereo SFX track synced 1:1 to every transition, video FX, and song drop"},
         "enforce_action_window": {"type": "boolean", "default": True,
                                   "description": "automatically guard against pre-action waiting heads & idle tails when a clip has active subject movement"},
         "cuts": {"type": "array", "items": {"type": "object", "properties": {
             "clip": {"type": "integer", "description": "index from director_list_clips (omit when using file_path)"},
             "file_path": {"type": "string", "description": "absolute path to a custom rendered clip/title/graphic in AVF_WORK"},
             "in": {"type": "number"}, "out": {"type": "number"},
             "speed_percent": {"type": "integer", "default": 100}, "role": {"type": "string"},
             "transition": {"type": "string", "enum": ["cut", "cross_dissolve", "dip_white", "dip_black", "whip_pan", "light_leak", "zoom_punch", "film_burn"],
                            "default": "cut", "description": "transition entering this cut (auto-paired with matching audio SFX)"},
             "transition_duration": {"type": "number", "default": 0.4, "description": "transition length in seconds (0.2-1.0)"},
             "fx": {"type": "string", "enum": ["none", "slow_push_in", "slow_zoom_out", "beat_pulse", "golden_leak", "dreamy_halation", "warm_glow", "speed_ramp", "speed_ramp_out", "cinematic_slowmo", "fast_motion", "shutter_flash", "film_burn"],
                    "default": "none", "description": "audio-matched cinematic video effect / speed ramp / slow-mo / fast-mo rendered cleanly with zero third-party plugins"},
             "sfx": {"type": "string", "default": "auto",
                     "description": "'auto' (matches transition + fx 1:1), 'none', or explicit cue: whoosh | whip_whoosh | zoom_whoosh | flash_shimmer | golden_shimmer | dissolve_swell | shutter_snap | drop_impact | speed_ramp_drop | riser | film_burn_whoosh"},
             "allow_static": {"type": "boolean", "default": False, "description": "set true ONLY for intentional static decor/venue establishing shots"},
             "live_sound": {"type": "boolean", "description": "play this clip's own sound (vows, speech) and duck the music -18 dB"},
             "note": {"type": "string", "description": "why this shot (becomes a timeline marker)"}},
             "required": ["in", "out"]}},
         "markers": {"type": "array", "items": {"type": "object", "properties": {
             "seconds": {"type": "number"}, "name": {"type": "string"}}, "required": ["seconds", "name"]}},
         "editor": {"type": "string", "enum": ["project", "resolve", "premiere", "edius", "fcp", "both", "none"], "default": "project"}},
         "required": ["key", "cuts"]}},
    {"name": "director_auto_edit",
     "description": "FAST FIRST DRAFT with the app's wedding Story Director: builds a whole teaser / highlight / reel / "
                    "same-day edit from the analysed footage (A/B/C shot grades, bride & groom, ritual order, song bars and "
                    "drops, vows over instrumentals, why-notes) and returns every cut. Optionally give your own acts. Then "
                    "check it (director_get_timeline / director_view_clips) and refine with director_build_timeline.",
     "input_schema": {"type": "object", "properties": {
         "format": {"type": "string", "enum": ["teaser", "highlight", "reel", "same_day"]},
         "seconds": {"type": "number", "description": "length; default 60 teaser, 240 highlight, 30 reel, 150 same-day"},
         "instructions": {"type": "string", "description": "the editor's wishes in their words (pace, hook, look...)"},
         "acts": {"type": "array", "description": "optional story acts", "items": {"type": "object", "properties": {
             "name": {"type": "string"}, "seconds": {"type": "number"},
             "moments": {"type": "array", "items": {"type": "string"}},
             "mood": {"type": "string", "enum": ["hook", "calm", "energy", "emotion"]},
             "cut_min": {"type": "number"}, "cut_max": {"type": "number"}}, "required": ["name", "seconds", "mood"]}},
         "key": {"type": "string", "description": "timeline key to save as (default = format)"},
         "editor": {"type": "string", "enum": ["project", "resolve", "premiere", "edius", "fcp", "both", "none"], "default": "project"}},
         "required": ["format"]}},
    {"name": "director_render_video",
     "description": "Render a timeline to a real video file on this computer (cuts, speed, colour, transitions, effects, "
                    "song with ducking, vows, SFX) - like exporting from an editing program. quality 'preview' is small and "
                    "fast: render it, then LOOK at it with director_view_media to check your own work (pacing, weak shots, "
                    "bad transitions) and fix the timeline before the final. quality 'final' writes the finished 1080p MP4 "
                    "into the output folder for the editor.",
     "input_schema": {"type": "object", "properties": {
         "key": {"type": "string", "description": "timeline key, e.g. teaser"},
         "quality": {"type": "string", "enum": ["preview", "final", "4k"], "default": "preview"}},
         "required": ["key"]}},
    {"name": "director_people",
     "description": "The people the app recognised in this project (bride, groom, family, guests) with how many clips each "
                    "is in; set_role names one of them so every edit prefers the couple. Face data stays on this computer.",
     "input_schema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["list", "set_role"], "default": "list"},
         "id": {"type": "string"},
         "role": {"type": "string", "enum": ["bride", "groom", "bride_mother", "bride_father", "groom_mother", "groom_father",
                                             "sibling", "relative", "friend", "guest", ""]}}}},
    {"name": "director_vows",
     "description": "Spoken lines (vows, speeches, family wishes) of the speech clips: 'list' shows the transcribed lines per "
                    "clip with source times and the lines already chosen; 'find' transcribes the speech clips now and picks the "
                    "most emotional lines. Use a line's start/end as in/out with live_sound in director_build_timeline.",
     "input_schema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["list", "find"], "default": "list"},
         "clip": {"type": "integer", "description": "only this clip (list)"}}}},
]
DIRECTOR_NAMES = {t["name"] for t in DIRECTOR_TOOLS}

DIRECTOR_GUIDE = (
    "\n\nHOW YOU EDIT (exact Claude-Code senior film-editor workflow: understand, watch, act-only cut, audio-sync FX+SFX, color balance, refine):\n"
    "1. Understand: director_project_overview, director_list_clips (tier A hero / B usable / C reject, native fps, ritual moment, "
    "people, camera move, audio, `act` active movement window, `has_act`, and 1s `motion` curve 0-100). Listen to the song with "
    "director_analyze_audio (BPM, bars, sections, drops, instrumental parts, audible end). Study every reference video/image visually "
    "with director_view_media. Check director_people and director_vows for bride/groom roles and emotional spoken lines.\n"
    "2. Watch real frames FIRST & CUT ONLY ACTIVE MOVEMENT / ACTING (ZERO WAITING FRAMES!): call director_view_clips on candidate shots "
    "before locking them in. NEVER choose shots blindly from filenames or scores — verify crisp focus, open eyes, genuine emotion, and "
    "LIVE ACTOR/SUBJECT ACTION. ALWAYS cut strictly inside the active movement span where the bride, groom, actor, or subject is "
    "actually performing (turning, smiling, looking, walking, sitting, dancing, garlanding, ritual hand motion). STRICTLY EXCLUDE "
    "pre-action waiting-for-cue heads and post-action dead static tails (e.g., if a 10s clip only has movement from 2.5s to 7.5s, "
    "use in=2.5, out=7.5 — NEVER include 0-2.5s waiting or 7.5-10s dead standing!). Skip purely static/dead clips unless intentionally needed for decor.\n"
    "3. Draft & Self-Critique: for wedding edits you can build a fast structural draft with director_auto_edit (editor='none'), "
    "then inspect the draft with director_get_timeline + director_view_clips. Hunt down weak hooks, static waiting clips, repeated angles, "
    "closed eyes, wrong ritual order, or cuts that miss the musical drop.\n"
    "4. Audio-Matched Transitions, Cinema Video Effects, Matched SFX & Color Balance: NEVER deliver a plain edit that looks like raw clips "
    "pasted onto an MP3! In director_build_timeline:\n"
    "   - Set purposeful `transition` matched to the song (`cross_dissolve` / `light_leak` on romantic emotional swells; `whip_pan` / "
    "`zoom_punch` / `dip_white` / `film_burn` on energetic hits/drops; crisp `cut` on steady beat rhythms). Keep `auto_sfx: true` so every "
    "transition, video effect, and song drop gets frame-synced 48kHz stereo sound design (whooshes, golden shimmers, risers, shutter snaps, sub-bass impacts)!\n"
    "   - Layer tasteful cinematic video `fx` on ~40-55% of hero shots matched to the music (`dreamy_halation` / `warm_glow` / `slow_push_in` "
    "on romantic closeups, `golden_leak` on chorus swells, `speed_ramp` landing on major beat drops, `beat_pulse` / `shutter_flash` on high-energy beats).\n"
    "   - Keep `color_balance` ON (`auto_wedding`, `golden_hour`, `cinematic_warm`, or `royal_film`) so exposure, white balance, and skin tones stay balanced across all clips!\n"
    "   - DYNAMIC SPEED (SLOW-MO, FAST-MO & SPEED RAMPS): Use cinematic slow motion (`speed_percent: 50` or `fx: 'cinematic_slowmo'`) on emotional hero moments & melodic swells; use energetic fast motion (`speed_percent: 160-220` or `fx: 'fast_motion'`) on upbeat audio build-ups/dance bursts; use `speed_ramp` (fast->slow) on song drops and `speed_ramp_out` (slow->fast) to launch into energetic sections — all rendered cleanly for EDIUS, Premiere & Resolve with matched SFX! Maintain Wide -> Mid -> Close contrast; weave emotional vows (`live_sound=true`) over instrumental parts.\n"
    "5. Code anything custom from the Prompt Box like Claude Code (run_code): If the user writes ANY extra or custom request in the "
    "prompt box — animated Hindi/English wedding titles, name cards, split-screen, picture-in-picture, custom transitions, reverse clip, "
    "film grain, black-and-white flash, custom FFmpeg filtergraphs, custom SFX/audio mixes, or HyperFrames HTML motion graphics — NEVER "
    "say 'not supported'! Write and run a clean Python script via run_code saving output MP4/PNG/WAV files inside AVF_WORK, visually verify "
    "the render with director_view_media, iterate until it looks studio-grade, then drop it straight onto the timeline via file_path!\n"
    "6. Check the result as a video: director_render_video(quality='preview') renders the timeline the way it will play; "
    "open that file with director_view_media, judge it like a client would, and fix what is weak before you finish. When the "
    "project's `deliver` is 'video' or 'both' the editor wants a finished film: the app renders the final MP4 itself after you "
    "are done (in a chat or re-edit, call director_render_video(quality='final') yourself).\n"
    "7. Finish in the editor with balanced color/LUT, transitions, SFX track, and markers, and end with a clear studio summary in the user's language (Hindi/Hinglish/English).\n"
    "Footage paths the user writes in quotes are files on this computer - open them with your tools."
)


def _dir_project() -> Tuple[str, Dict[str, Any]]:
    info = get_last_plan()
    path = info.get("plan_file") if info.get("has_plan") else None
    if not path:
        raise RuntimeError("No project yet. Make a first edit on the Edit page, then ask again.")
    with open(path, "r", encoding="utf-8") as f:
        return path, json.load(f)


def _dir_save_project(data: Dict[str, Any]) -> str:
    ts = time.strftime('%Y%m%d_%H%M%S')
    path = os.path.join(OUTPUT_DIR, f"{data.get('mode', 'wedding')}_plan_ai_{ts}.json")
    data["created_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    for p in (path, os.path.join(OUTPUT_DIR, "last_plan.json")):
        with open(p, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, default=str)
    return path


def _dir_jpeg(img_bgr_or_pil, label: str) -> List[Dict[str, Any]]:
    """One labelled JPEG image block (frames are scaled to _DIR_IMG_W wide to keep requests small)."""
    import base64
    import io
    from PIL import Image
    img = img_bgr_or_pil
    if not isinstance(img, Image.Image):  # OpenCV BGR array
        img = Image.fromarray(img[:, :, ::-1])
    img = img.convert("RGB")
    w, h = img.size
    if w > _DIR_IMG_W:
        img = img.resize((_DIR_IMG_W, max(1, int(h * _DIR_IMG_W / w))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=78)
    return [{"type": "text", "text": label},
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.standard_b64encode(buf.getvalue()).decode("ascii")}}]


def _dir_frames(path: str, times: List[float]) -> Tuple[List[Tuple[float, Any]], Dict[str, Any]]:
    import cv2
    cap = cv2.VideoCapture(path)
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        meta = {"duration": round(n / fps, 2) if n else 0, "fps": round(fps, 3),
                "width": int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0), "height": int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)}
        out = []
        for t in times:
            if meta["duration"] and t > meta["duration"]:
                continue
            cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(t * fps)))
            ok, frame = cap.read()
            if ok and frame is not None:
                out.append((round(t, 2), frame))
        return out, meta
    finally:
        cap.release()


def _dir_is_still(clip: Dict[str, Any]) -> bool:
    return bool(clip.get("is_still") or clip.get("is_psd")) or os.path.splitext(clip.get("file_path", ""))[1].lower() in STILL_EXTS


def _dir_window(clip: Dict[str, Any]) -> Tuple[float, float]:
    dur = float(clip.get("duration") or 0)
    a = float(clip.get("full_in_seconds", clip.get("action_start_seconds", 0)) or 0)
    b = float(clip.get("full_out_seconds", clip.get("action_end_seconds", dur)) or dur)
    if b <= a:
        a, b = 0.0, dur
    return a, b


def director_call(name: str, args: Dict[str, Any], job_id: str = "") -> Any:
    if name == "director_project_overview":
        path, data = _dir_project()
        info = get_last_plan()
        return {"project": info.get("project_name"), "plan_file": path, "folder": data.get("folder"),
                "mode": data.get("mode"), "song": data.get("audio"), **({"songs": data["songs"]} if data.get("songs") else {}), "reference_video": data.get("ref_video"),
                "editor": data.get("target_nle"), "deliver": data.get("deliver", "editor"), "instructions": data.get("instructions"),
                "analysed_clips": len(data.get("analyzed", [])), "timelines": info.get("timelines", [])}

    if name == "director_list_clips":
        _, data = _dir_project()
        clips = list(enumerate(data.get("analyzed", [])))
        cam = (args.get("camera") or "").strip().lower()
        if cam:
            clips = [(i, c) for i, c in clips if cam in str(c.get("camera", "")).lower()]
        if args.get("sort") == "quality":
            clips.sort(key=lambda x: x[1].get("quality_score", 0), reverse=True)
        off, lim = max(0, int(args.get("offset") or 0)), min(300, max(1, int(args.get("limit") or 120)))
        rows = []
        for i, c in clips[off:off + lim]:
            a, b = _dir_window(c)
            act_a = round(float(c.get("action_start_seconds", a) or a), 2)
            act_b = round(float(c.get("action_end_seconds", b) or b), 2)
            if act_b <= act_a:
                act_a, act_b = round(a, 2), round(b, 2)
            rows.append({"i": i, "file": os.path.basename(c.get("file_path", "")), "cam": c.get("camera", ""),
                         "len": round(float(c.get("duration") or 0), 2), "fps": round(float(c.get("native_fps") or 25.0), 1),
                         "use": [round(a, 2), round(b, 2)],
                         "act": [act_a, act_b],
                         "has_act": bool(c.get("has_subject_action", True)),
                         "motion": (c.get("motion_curve") or [])[:24],
                         "peak": c.get("action_peak_seconds"), "shot": c.get("shot_type", ""),
                         "angle": c.get("setup"), "face_visible": c.get("face_at_peak"),
                         "q": c.get("quality_score"), "ws": c.get("wedding_score"),
                         "moment": c.get("ai_moment") or c.get("moment") or "", "move": c.get("camera_move", ""),
                         "faces": (c.get("faces") or {}).get("count"), "audio": c.get("audio_type", ""),
                         "people": c.get("people_roles") or [],
                         "tier": c.get("tier", ""), "note": c.get("tier_note", ""),
                         "still": _dir_is_still(c)})
        return {"total": len(clips), "offset": off, "clips": rows}

    if name == "director_view_clips":
        _, data = _dir_project()
        analyzed = data.get("analyzed", [])
        per = min(6, max(1, int(args.get("frames_per_clip") or 3)))
        custom_times = [float(x) for x in (args.get("times") or [])][:8]
        blocks: List[Dict[str, Any]] = []
        for i in [int(x) for x in (args.get("indices") or [])][:16]:
            if not 0 <= i < len(analyzed):
                blocks.append({"type": "text", "text": f"Clip {i}: no such clip."})
                continue
            c = analyzed[i]
            act_a = float(c.get("action_start_seconds", 0) or 0)
            act_b = float(c.get("action_end_seconds", c.get("duration") or 0) or 0)
            has_act = bool(c.get("has_subject_action", True))
            label = f"Clip {i} · {os.path.basename(c.get('file_path', ''))} · {c.get('camera', '')} · act=[{act_a:.1f}s-{act_b:.1f}s]"
            try:
                if _dir_is_still(c):
                    from PIL import Image
                    with Image.open(c["file_path"]) as img:
                        blocks += _dir_jpeg(img.copy(), label + " (still image)")
                    continue
                if custom_times:
                    times = custom_times
                else:
                    a, b = (act_a, act_b) if (has_act and act_b - act_a >= 0.8) else _dir_window(c)
                    times = [a + (b - a) * (k + 0.5) / per for k in range(per)]
                frames, _ = _dir_frames(c["file_path"], times)
                for t, fr in frames:
                    tag = "ACTION" if (has_act and act_a - 0.15 <= t <= act_b + 0.15) else "IDLE/STATIC"
                    blocks += _dir_jpeg(fr, f"{label} @ {t}s [{tag}]")
                if not frames:
                    blocks.append({"type": "text", "text": label + ": could not read frames."})
            except Exception as e:
                blocks.append({"type": "text", "text": f"{label}: {e}"})
        return {"_content": blocks or [{"type": "text", "text": "No clips given."}]}

    if name == "director_view_media":
        src = str(args.get("path") or "").strip().strip('"').strip("'")
        if src.lower().startswith(("http://", "https://")):
            _log(job_id, "  Downloading the reference video…", "info") if job_id else None
            src = resolve_reference_video_source(src, job_id) or ""
        src = os.path.expanduser(src)
        if not os.path.isfile(src):
            raise RuntimeError(f"File not found: {args.get('path')}")
        ext = os.path.splitext(src)[1].lower()
        if ext in IMAGE_EXTS:
            from PIL import Image
            with Image.open(src) as img:
                return {"_content": _dir_jpeg(img.copy(), f"Image {os.path.basename(src)} ({img.size[0]}x{img.size[1]})")}
        _, meta = _dir_frames(src, [])
        times = [float(t) for t in (args.get("times") or [])][:16]
        if not times:
            n = min(16, max(1, int(args.get("count") or 8)))
            d = meta["duration"] or 0
            times = [d * (k + 0.5) / n for k in range(n)]
        frames, meta = _dir_frames(src, times)
        blocks = [{"type": "text", "text": f"Video {os.path.basename(src)}: {json.dumps(meta)}"}]
        for t, fr in frames:
            blocks += _dir_jpeg(fr, f"@ {t}s")
        return {"_content": blocks}

    if name == "director_analyze_audio":
        src = os.path.expanduser(str(args.get("path") or "").strip().strip('"').strip("'"))
        if not os.path.isfile(src):
            raise RuntimeError(f"File not found: {args.get('path')}")
        from packages.ai_engine.beat_analyzer import beat_analyzer
        beats = beat_analyzer.analyze_audio(src, 25.0)
        out = {k: beats.get(k) for k in ("duration", "bpm", "beat_count", "drop_times", "bar_seconds", "sections",
                                         "vocal_regions", "instrumental_regions", "audible_end")}
        out["beat_times"] = (beats.get("beat_times") or [])[:600]
        out["downbeat_times"] = (beats.get("downbeat_times") or [])[:200]
        try:
            import numpy as np
            from packages.ai_engine.audio_io import load_audio
            samples, sr = load_audio(src, 8000)
            secs = len(samples) // sr
            rms = np.array([float(np.sqrt(np.mean(samples[s * sr:(s + 1) * sr] ** 2))) for s in range(secs)]) if secs else np.array([])
            if rms.size:
                out["loudness_per_second"] = [int(v) for v in np.round(100 * rms / (rms.max() or 1))]
                out["duration"] = out.get("duration") or secs
        except Exception as e:
            out["loudness_note"] = f"loudness curve unavailable: {e}"
        if args.get("transcribe"):
            from packages.ai_engine import ai_audio
            tr = ai_audio.transcribe(src)
            out["transcript"] = tr.get("text", "")
            out["words"] = [[w.get("text"), round(float(w.get("start", 0)), 2), round(float(w.get("end", 0)), 2)]
                            for w in (tr.get("words") or [])][:1500]
        return out

    if name == "director_get_timeline":
        _, data = _dir_project()
        key = str(args.get("key") or "")
        plan = (data.get("plans") or {}).get(key)
        if not plan:
            return {"error": f"No timeline '{key}'.", "available": list((data.get("plans") or {}).keys())}
        index_of = {os.path.normpath(c.get("file_path", "")): i for i, c in enumerate(data.get("analyzed", []))}
        fps_of = {os.path.normpath(c.get("file_path", "")): float(c.get("native_fps") or 25.0) for c in data.get("analyzed", [])}
        shots = []
        for c in plan.get("clips", []):
            fp = os.path.normpath(c.get("file_path") or "")
            src_fp = os.path.normpath(c.get("source_file_path") or fp)
            fps = fps_of.get(src_fp, float(c.get("native_fps") or 25.0))
            shots.append({"clip": index_of.get(src_fp, index_of.get(fp)), "file": os.path.basename(src_fp),
                          "in": round(c.get("in_frame", 0) / fps, 2), "out": round(c.get("out_frame", 0) / fps, 2),
                          "speed_percent": c.get("requested_speed_percent", c.get("speed_percent", 100)), "at": c.get("timeline_start"),
                          "len": c.get("duration"), "role": c.get("role", ""),
                          "transition": c.get("transition", "cut"), "fx": c.get("fx", "none")})
        return {"key": key, "name": plan.get("sequence_name"), "aspect": plan.get("aspect_ratio"),
                "duration": plan.get("total_duration"), "music": plan.get("audio"), "shots": shots}

    if name == "director_build_timeline":
        _, data = _dir_project()
        analyzed = data.get("analyzed", [])
        key = re.sub(r"[^A-Za-z0-9_\-]", "_", str(args.get("key") or "ai_edit"))[:40]
        enforce_action = bool(args.get("enforce_action_window", True))
        color_balance = str(args.get("color_balance") or "auto_wedding").strip().lower()
        auto_sfx = bool(args.get("auto_sfx", True))
        entries, t, problems, trimmed_to_action = [], 0.0, [], 0
        for n, cut in enumerate(args.get("cuts") or []):
            custom_fp = os.path.expanduser(str(cut.get("file_path") or "").strip().strip('"'))
            if custom_fp:
                if not os.path.isfile(custom_fp):
                    problems.append(f"cut {n}: file_path not found: {custom_fp}")
                    continue
                still = os.path.splitext(custom_fp)[1].lower() in STILL_EXTS
                try:
                    from packages.ai_engine.fcp_xml import media_info
                    mi = media_info(custom_fp)
                    fps = float(mi.get("fps") or 25.0)
                    dur = float(mi.get("duration") or 0.0)
                except Exception:
                    fps, dur = 25.0, 0.0
                c = {"file_path": os.path.abspath(custom_fp), "native_fps": fps, "duration": dur,
                     "shot_type": "graphic" if still else "custom", "is_still": still}
            else:
                i = int(cut.get("clip", -1))
                if not 0 <= i < len(analyzed):
                    problems.append(f"cut {n}: clip {i} does not exist")
                    continue
                c = analyzed[i]
                fps = float(c.get("native_fps") or 25.0)
                dur = float(c.get("duration") or 0)
                still = _dir_is_still(c)
            a, b = float(cut.get("in", 0)), float(cut.get("out", 0))
            speed = min(400, max(10, int(cut.get("speed_percent") or 100)))
            if still:
                a, b, speed = 0.0, max(0.5, b - a), 100
            else:
                if dur > 0:
                    a, b = max(0.0, min(a, dur)), max(0.0, min(b, dur))
                # Acting-only guard: strip pre-action waiting heads & idle post-action tails
                if (
                    enforce_action
                    and not custom_fp
                    and not cut.get("allow_static")
                    and not cut.get("live_sound")
                    and bool(c.get("has_subject_action"))
                ):
                    act_a = float(c.get("action_start_seconds") or 0.0)
                    act_b = float(c.get("action_end_seconds") or dur)
                    if act_b - act_a >= 1.2:
                        req_len = max(0.8, b - a)
                        shifted = False
                        if a < act_a - 0.35:
                            a = act_a
                            b = min(act_b, a + req_len)
                            shifted = True
                        if b > act_b + 0.45:
                            b = act_b
                            a = max(act_a, min(a, b - min(req_len, act_b - act_a)))
                            shifted = True
                        if shifted:
                            trimmed_to_action += 1
                if b - a < 0.2:
                    label = custom_fp or f"clip {cut.get('clip')}"
                    problems.append(f"cut {n}: {label} in/out {cut.get('in')}-{cut.get('out')} is outside its {dur}s")
                    continue
            length = round((b - a) * 100.0 / speed, 3)
            trans_kind = str(cut.get("transition") or "cut").strip().lower()
            trans_dur = round(max(0.15, min(1.5, float(cut.get("transition_duration") or 0.4))), 2)
            fx_kind = str(cut.get("fx") or "none").strip().lower()
            sfx_kind = str(cut.get("sfx") or "auto").strip().lower()
            entries.append({"clip_name": os.path.basename(c.get("file_path", "")), "file_path": c.get("file_path"),
                            "timeline_start": round(t, 3), "timeline_end": round(t + length, 3),
                            "in_frame": int(round(a * fps)), "out_frame": int(round(b * fps)),
                            "in_seconds": round(a, 3), "out_seconds": round(b, 3), "duration": length,
                            "native_fps": fps,
                            "shot_type": c.get("shot_type", "mid"), "role": cut.get("role") or "",
                            "transition": trans_kind, "transition_duration": trans_dur,
                            "fx": fx_kind, "sfx": sfx_kind,
                            "is_still": still, "speed": speed / 100.0, "speed_percent": speed,
                            "speed_label": f"{speed}%" + (" Slow-Mo (Optical Flow)" if speed < 100 else ""),
                            "retime_process": "Optical Flow" if speed != 100 else "Normal",
                            "duck_music": bool(cut.get("live_sound")), "keep_audio": bool(cut.get("live_sound")),
                            "why": str(cut.get("note") or "")[:200]})
            if cut.get("live_sound") and speed != 100:
                problems.append(f"cut {n}: live sound plays at 100% (speed ignored)")
                entries[-1].update(speed=1.0, speed_percent=100, duration=round(b - a, 3),
                                   timeline_end=round(t + b - a, 3), retime_process="Normal")
                length = round(b - a, 3)
            t += length
        if not entries:
            raise RuntimeError("No usable cuts. " + "; ".join(problems))
        aspect = args.get("aspect") or "16:9"
        plan = {"format": f"Smart_AI_{key}", "aspect_ratio": {"16:9": "16:9 (1920x1080 / 3840x2160)", "9:16": "9:16 (1080x1920)",
                                                                 "1:1": "1:1 (1080x1080)", "4:5": "4:5 (1080x1350)"}.get(aspect, aspect),
                "sequence_name": (args.get("sequence_name") or f"Smart_AI_{key}_{time.strftime('%H%M%S')}")[:80],
                "clips": entries, "clip_count": len(entries), "total_duration": round(t, 2), "edited_by": "Smart AI Director",
                "color_balance": color_balance,
                "duck_regions": [{"start": e["timeline_start"], "end": e["timeline_end"], "db": -18.0} for e in entries if e["duck_music"]]}
        music = args.get("music")
        music = ((data.get("songs") or {}).get(key) or data.get("audio", "")) if music is None else os.path.expanduser(str(music).strip().strip('"'))
        beat_times: List[float] = []
        drop_times: List[float] = []
        if music and os.path.isfile(music):
            plan["audio"] = music
            try:
                from packages.ai_engine.beat_analyzer import beat_analyzer
                binfo = beat_analyzer.analyze_audio(music, 25.0)
                beat_times = binfo.get("beat_times") or []
                drop_times = binfo.get("drop_times") or []
            except Exception:
                beat_times, drop_times = [], []
            if args.get("snap_to_beats") and beat_times:
                moved = _snap_to_beats(plan, beat_times)
                _log(job_id, f"  🎵 {moved} cuts locked to the beat", "info") if job_id else None

        # 1. Audio-Synced Video FX + Automatic Color Balance (plugin-free, works in Resolve, Premiere & EDIUS!)
        fx_rendered = 0
        try:
            from packages.ai_engine import cinematic_fx
            if color_balance != "none":
                lut_dir = os.path.join(code_work_dir(), "luts")
                plan["color_lut_path"] = data.get("ref_lut_path") or cinematic_fx.ensure_wedding_balance_lut(lut_dir, color_balance)
            has_any_fx = any(((e.get("fx") or "none") != "none") or (int(e.get("speed_percent") or 100) != 100) for e in entries)
            editor_req = args.get("editor") or "project"
            target_nle_eff = (data.get("target_nle") or "resolve") if editor_req == "project" else editor_req
            # Render styled FX clips (and on concise edits <= 24 cuts for EDIUS/Premiere, balance color across all clips!)
            render_all_color = bool(color_balance != "none" and len(entries) <= 24 and target_nle_eff in ("edius", "premiere", "fcp", "both"))
            if has_any_fx or render_all_color:
                if job_id:
                    _log(job_id, "  🎞 Rendering effects, speed and colour into the clips…", "info")
                fx_dir = os.path.join(code_work_dir(), "fx_clips")
                fx_rendered = cinematic_fx.render_timeline_fx_batch(
                    entries,
                    out_dir=fx_dir,
                    color_preset=color_balance,
                    aspect=aspect,
                    fps=float(plan.get("fps") or 25.0),
                    beat_times=beat_times,
                    render_all_color_balance=render_all_color,
                    on_progress=_render_progress(job_id),
                )
                if fx_rendered:
                    plan["total_duration"] = round(sum(float(e.get("duration") or 0.0) for e in entries), 2)
                    plan["duck_regions"] = [{"start": e["timeline_start"], "end": e["timeline_end"], "db": -18.0} for e in entries if e["duck_music"]]
                    _log(job_id, f"  ✨ Rendered {fx_rendered} audio-synced film FX & color-balanced clips", "info") if job_id else None
        except Exception as e:
            logger.debug(f"Cinematic FX pass note: {e}")

        # 2. Synthesize & Mix Frame-Synced Stereo SFX Track (1:1 matched to every transition, video FX & song drop!)
        sfx_count = 0
        if auto_sfx:
            try:
                from packages.ai_engine import cinematic_sfx
                cues = cinematic_sfx.plan_sfx_cues_from_entries(entries, drop_times=drop_times)
                if cues:
                    sfx_dir = os.path.join(code_work_dir(), "sfx")
                    sfx_path = os.path.join(sfx_dir, f"SFX_{plan['sequence_name']}.wav")
                    built_sfx = cinematic_sfx.build_sfx_track(cues, float(plan["total_duration"] or 0.0), sfx_path)
                    if built_sfx:
                        plan["sfx_track"] = built_sfx
                        plan["sfx_count"] = len(cues)
                        sfx_count = len(cues)
                        _log(job_id, f"  🔊 Mixed {sfx_count} transition & beat-matched stereo SFX cues", "info") if job_id else None
            except Exception as e:
                logger.debug(f"Cinematic SFX pass note: {e}")

        if trimmed_to_action and job_id:
            _log(job_id, f"  🎯 Trimmed {trimmed_to_action} clips strictly to active acting/movement windows (removed waiting frames)", "info")

        if data.get("voiceover") and os.path.isfile(str(data.get("voiceover"))):
            plan["voiceover"] = data["voiceover"]
            plan["voiceover_duration"] = float(data.get("voiceover_duration") or 0)
        markers = {key: [{"seconds": float(m["seconds"]), "name": str(m["name"])[:60]} for m in (args.get("markers") or [])]
                   + [{"seconds": e["timeline_start"], "name": "Smart AI", "note": e["why"]} for e in entries if e.get("why")]}
        plan["markers"] = markers[key]
        data.setdefault("plans", {})[key] = plan
        if music and os.path.isfile(music):
            if data.get("songs"):
                data["songs"][key] = music
            else:
                data["audio"] = music
        saved = _dir_save_project(data)
        editor = args.get("editor") or "project"
        target = data.get("target_nle") or "resolve" if editor == "project" else editor
        _log(job_id, f"✂️ Smart AI cut '{plan['sequence_name']}': {len(entries)} shots, {plan['total_duration']}s", "info") if job_id else None
        res: Dict[str, Any] = {}
        if target != "none":
            res = _export_plans(job_id or _new_job(), {key: plan}, target, plan.get("audio", ""), markers=markers,
                                project_name=data.get("project_name") or "AI_Project", look=data.get("ref_lut_path") or "")
            lut_to_apply = data.get("ref_lut_path") or plan.get("color_lut_path")
            if lut_to_apply and target in ("resolve", "both") and resolve_adapter.is_connected():
                resolve_adapter.apply_lut_to_timeline(lut_to_apply)
        return {"built": plan["sequence_name"], "shots": len(entries), "duration": plan["total_duration"],
                "beat_synced": bool(plan.get("beat_synced")), "fx_rendered": fx_rendered,
                "sfx_cues": sfx_count, "sfx_track": plan.get("sfx_track", ""),
                "color_balance": color_balance, "trimmed_to_action": trimmed_to_action,
                "editor": target, "plan_file": saved,
                "in_resolve": res.get("timelines_created", []), "premiere_xmls": res.get("premiere_xmls", []),
                "edius_xmls": res.get("edius_xmls", []), "skipped": problems}

    if name == "director_auto_edit":
        _, data = _dir_project()
        fmt = str(args.get("format") or "teaser")
        seconds = float(args.get("seconds") or FILM_SECONDS.get(fmt, 60.0))
        instructions = str(args.get("instructions") or "")
        music = _dir_music(data, fmt)
        beat_times = (music or {}).get("beat_times")
        acts = None
        if args.get("acts"):
            acts = {"source": "smart_ai", "acts": [{"name": a.get("name"), "seconds": a.get("seconds"), "moments": a.get("moments") or [],
                                                     "mood": a.get("mood"), "cut": [a.get("cut_min", 1.2), a.get("cut_max", 2.4)]}
                                                    for a in args["acts"]]}
        analyzed = data.get("analyzed", [])
        plan = plan_with_song(fmt if fmt in FILM_SECONDS else "teaser", analyzed, (data.get("songs") or {}).get(fmt) or data.get("audio") or "", music, seconds,
                              beat_times=beat_times, instructions=instructions, edit_plan=acts)
        key = re.sub(r"[^A-Za-z0-9_\-]", "_", str(args.get("key") or fmt))[:40]
        plan["edited_by"] = "Smart AI Director (Story Director draft)"
        data.setdefault("plans", {})[key] = plan
        saved = _dir_save_project(data)
        editor = args.get("editor") or "project"
        target = (data.get("target_nle") or "resolve") if editor == "project" else editor
        res: Dict[str, Any] = {}
        if target != "none":
            res = _export_plans(job_id or _new_job(), {key: plan}, target, plan.get("audio", ""),
                                markers={key: plan.get("markers") or []}, project_name=data.get("project_name") or "AI_Project",
                                look=data.get("ref_lut_path") or "")
        index_of = {os.path.normpath(c.get("file_path", "")): i for i, c in enumerate(analyzed)}
        _log(job_id, f"✂️ Story Director draft '{plan['sequence_name']}': {plan['clip_count']} shots, {plan['total_duration']}s", "info") if job_id else None
        return {"key": key, "built": plan["sequence_name"], "duration": plan["total_duration"], "editor": target,
                "plan_file": saved, "acts": [(a["name"], a["seconds"]) for a in (plan.get("edit_plan") or {}).get("acts", [])],
                "music": plan.get("audio"), "edit_check": plan.get("edit_check"),
                "music_out": plan.get("music_out"), "vows_used": len(plan.get("captions") or []),
                "cuts": [{"clip": index_of.get(os.path.normpath(e["file_path"] or "")), "at": e["timeline_start"],
                          "len": e["duration"], "speed": e["speed_percent"], "why": e.get("why", "")} for e in plan["clips"]],
                "in_resolve": res.get("timelines_created", []), "premiere_xmls": res.get("premiere_xmls", []),
                "edius_xmls": res.get("edius_xmls", [])}

    if name == "director_people":
        if (args.get("action") or "list") == "set_role":
            r = people_update("role", {"id": args.get("id"), "role": args.get("role") or None})
        else:
            r = people_status()
        return {k: v for k, v in r.items() if k != "persons"} | {
            "persons": [{kk: vv for kk, vv in p.items() if kk != "thumb"} for p in r.get("persons", [])]}

    if name == "director_vows":
        path, data = _dir_project()
        analyzed = data.get("analyzed", [])
        if (args.get("action") or "list") == "find":
            n = find_vow_lines(job_id or _new_job(), analyzed, bool(cloud_ai_client.get_status().get("available")))
            _save_project_inplace(path, data)
            if not n:
                return {"chosen": 0, "note": "No clear spoken lines were found (or transcription is unavailable)."}
        only = args.get("clip")
        rows = []
        for i, c in enumerate(analyzed):
            if only is not None and i != int(only):
                continue
            lines = (c.get("transcript") or {}).get("lines") or []
            if lines or c.get("vow_line"):
                rows.append({"clip": i, "file": os.path.basename(c.get("file_path", "")), "moment": c.get("moment"),
                             "people": c.get("people_roles") or [], "chosen": c.get("vow_line"), "lines": lines[:40]})
        return {"clips": rows, "note": "" if rows else "No transcripts yet - call with action 'find'."}

    if name == "director_render_video":
        _, data = _dir_project()
        key = str(args.get("key") or "")
        plan = (data.get("plans") or {}).get(key)
        if not plan:
            return {"error": f"No timeline '{key}'.", "available": list((data.get("plans") or {}).keys())}
        quality = str(args.get("quality") or "preview")
        res = render_plans_to_video(job_id or _new_job(), {key: plan}, data, quality=quality if quality in ("preview", "final", "4k") else "preview")
        if res and res[0].get("path") and quality != "preview":
            _dir_save_project(data)
        return res[0] if res else {"error": "Nothing was rendered."}

    raise RuntimeError(f"Unknown tool {name}")


_MUSIC_CACHE: Dict[str, Dict[str, Any]] = {}


def _dir_music(data: Dict[str, Any], film: str = "") -> Optional[Dict[str, Any]]:
    """The project song's beats, bars, sections and instrumental parts (analysed once per song)."""
    song = (data.get("songs") or {}).get(film) or data.get("audio") or ""
    if not song or not os.path.isfile(song):
        return None
    if song not in _MUSIC_CACHE:
        from packages.ai_engine.beat_analyzer import beat_analyzer
        _MUSIC_CACHE[song] = beat_analyzer.analyze_audio(song, 25.0)
    return _MUSIC_CACHE[song]


def _assistant_execute(job_id: str):
    def run(name: str, args: Dict[str, Any]) -> Any:
        if name == "run_code":
            if not smart_ai_settings()["allow_code"]:
                raise RuntimeError("Running code is turned off in Settings.")
            return run_code(str(args.get("code") or ""), str(args.get("purpose") or ""), int(args.get("timeout") or CODE_TIMEOUT), job_id)
        if name in DIRECTOR_NAMES:
            return director_call(name, args, job_id)
        return _mcp().handle_tool_call(name, args)
    return run


# ----------------------------------------------------------------------
# People (STEP 2): Bride / Groom / family recognition, on this computer only, after the editor opts in
# ----------------------------------------------------------------------
def _people_project() -> Tuple[str, Dict[str, Any], str]:
    path, data = _dir_project()
    return path, data, data.get("folder") or ""


def _save_project_inplace(path: str, data: Dict[str, Any]) -> None:
    targets = {path, os.path.join(OUTPUT_DIR, "last_plan.json")}
    for p in targets:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, default=str)


def people_status() -> Dict[str, Any]:
    from packages.ai_engine import people
    try:
        _, data, folder = _people_project()
    except Exception:
        return {"success": True, "has_project": False}
    view = people.public_view(people.load_store(folder))
    view.update(success=True, has_project=True, project=data.get("project_name") or os.path.basename(folder.rstrip("/\\")))
    return view


def _people_model(job_id: str) -> str:
    from packages.ai_engine import people
    if not os.path.isfile(os.path.join(people.models_dir(), people.SFACE["file"])):
        _log(job_id, "Downloading the face model (37 MB, one time only)…", "info")
    return people.ensure_model(on_progress=lambda pct: _progress(job_id, min(25, pct // 4)))


def people_scan_job(job_id: str) -> None:
    from packages.ai_engine import people
    try:
        path, data, folder = _people_project()
        model = _people_model(job_id)
        _log(job_id, "👥 Finding people in the footage (on this computer)…", "info")
        store = people.scan_project(data.get("analyzed", []), folder, model,
                                    on_progress=lambda n, t: _progress(job_id, 25 + int(70 * n / max(1, t))))
        _save_project_inplace(path, data)
        named = [p for p in store["persons"] if p.get("role")]
        _log(job_id, f"Found {len(store['persons'])} people"
                     + (f" · matched {', '.join(sorted({p['role'] for p in named}))}" if named else "")
                     + (" · couple guessed from the most-seen faces" if store.get("auto_couple") else ""), "info")
        with JOBS_LOCK:
            JOBS[job_id].update(status="done", result=people.public_view(store), progress=100)
    except Exception as e:
        _log(job_id, f"People: {e}", "error")
        with JOBS_LOCK:
            JOBS[job_id].update(status="error", error=str(e))


def people_reference_job(job_id: str, role: str, image_path: str) -> None:
    """The editor uploads a photo of the bride / groom: the best match in the footage gets that role."""
    from packages.ai_engine import people
    try:
        path, data, folder = _people_project()
        model = _people_model(job_id)
        emb, thumb = people.face_from_photo(image_path, model)
        store = people.load_store(folder) or {"version": people.STORE_VERSION, "folder": folder, "consent": True,
                                              "persons": [], "references": []}
        people.add_reference(store, role, emb, thumb)
        people.save_store(store)
        people.apply_people(data.get("analyzed", []), store)
        _save_project_inplace(path, data)
        hit = next((p for p in store["persons"] if p.get("role") == role and p.get("role_from") == "photo"), None)
        if hit:
            _log(job_id, f"✅ {role.replace('_', ' ').title()} found in {len(hit['clips'])} clips (match {hit.get('match', 0):.2f})", "info")
        elif store["persons"]:
            _log(job_id, f"Photo saved, but no one in the footage looks enough like it. Try a clearer photo.", "warning")
        else:
            _log(job_id, "Photo saved. Press “Find people” to look for this person in the footage.", "info")
        with JOBS_LOCK:
            JOBS[job_id].update(status="done", result=people.public_view(store), progress=100)
    except Exception as e:
        _log(job_id, f"People: {e}", "error")
        with JOBS_LOCK:
            JOBS[job_id].update(status="error", error=str(e))


def people_update(action: str, args: Dict[str, Any]) -> Dict[str, Any]:
    from packages.ai_engine import people
    path, data, folder = _people_project()
    if action == "delete":
        people.delete_store(folder)
        people.apply_people(data.get("analyzed", []), None)
        _save_project_inplace(path, data)
        return {"success": True, "deleted": True, **people.public_view(None)}
    store = people.load_store(folder)
    if not store:
        return {"success": False, "error": "Run “Find people” first."}
    if action == "role":
        people.set_role(store, str(args.get("id") or ""), args.get("role") or None, str(args.get("name") or ""))
    elif action == "remove_reference":
        people.remove_references(store, str(args.get("role") or ""))
    people.save_store(store)
    people.apply_people(data.get("analyzed", []), store)
    _save_project_inplace(path, data)
    return {"success": True, **people.public_view(store)}


# ----------------------------------------------------------------------
# Smart AI code runner: lets the agent write and run its own Python, like Claude Code.
# Off by default (Settings switch). On macOS every script runs in a sandbox that can only write to the
# Smart AI work folder and the output folder (never the footage) and cannot reach the internet.
# ----------------------------------------------------------------------
SMART_AI_SETTINGS = "smart_ai_settings.json"
CODE_TIMEOUT = 300
CODE_TIMEOUT_MAX = 900


def smart_ai_settings() -> Dict[str, Any]:
    try:
        with open(os.path.join(OUTPUT_DIR, ".app", SMART_AI_SETTINGS), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    # Claude-Code mode ON by default on both macOS (sandbox-exec) and Windows (footage write-guard),
    # unless the user explicitly turns it off in Settings.
    return {"allow_code": bool(data.get("allow_code", True)), "sandboxed": platform.system() == "Darwin"}


def save_smart_ai_settings(allow_code: bool) -> Dict[str, Any]:
    folder = os.path.join(OUTPUT_DIR, ".app")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, SMART_AI_SETTINGS), "w", encoding="utf-8") as f:
        json.dump({"allow_code": bool(allow_code)}, f)
    return smart_ai_settings()


def code_work_dir() -> str:
    d = os.path.join(OUTPUT_DIR, "smart-ai-work")
    os.makedirs(d, exist_ok=True)
    return d


def _sandbox_profile(writable: List[str]) -> str:
    """macOS sandbox: read anything, write only to `writable` (the script's temp folder is inside the work folder),
    no internet (local connections allowed, e.g. DaVinci Resolve's scripting)."""
    paths = "".join(f' (subpath "{os.path.realpath(p)}")' for p in writable)
    return ("(version 1)(allow default)"
            "(deny file-write*)"
            f"(allow file-write*{paths}"
            " (literal \"/dev/null\") (literal \"/dev/stdout\") (literal \"/dev/stderr\") (literal \"/dev/tty\"))"
            "(deny network-outbound)"
            "(allow network-outbound (remote ip \"localhost:*\"))"
            "(allow network-outbound (remote unix-socket))")


def _python_command(script: str) -> List[str]:
    """The app's own Python: the console helper next to the installed app, or this interpreter in development."""
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        for name in ("ai-video-flow-mcp.exe", "ai-video-flow-mcp"):
            helper = os.path.join(exe_dir, name)
            if os.path.isfile(helper):
                return [helper, "--avf-run-script", script]
        return [sys.executable, "--avf-run-script", script]
    return [sys.executable, script]


_FOOTAGE_GUARD_PREAMBLE = r"""
# --- AI Video Flow Footage Write-Protection Guard (non-destructive safety) ---
import os as _avf_os, shutil as _avf_shutil
_AVF_PROTECTED_DIR = _avf_os.path.realpath(_avf_os.environ.get("AVF_FOOTAGE", "")) if _avf_os.environ.get("AVF_FOOTAGE") else ""
def _avf_assert_not_footage(p):
    if not _AVF_PROTECTED_DIR or not p:
        return
    try:
        rp = _avf_os.path.realpath(_avf_os.fspath(p))
        if rp == _AVF_PROTECTED_DIR or rp.startswith(_AVF_PROTECTED_DIR + _avf_os.sep):
            raise PermissionError(f"Blocked modifying original footage: {p}")
    except PermissionError:
        raise
    except Exception:
        pass
if _AVF_PROTECTED_DIR:
    _orig_rm, _orig_ul, _orig_rd = _avf_os.remove, _avf_os.unlink, _avf_os.rmdir
    _orig_rn, _orig_rp = _avf_os.rename, _avf_os.replace
    _orig_rt, _orig_mv = _avf_shutil.rmtree, _avf_shutil.move
    _avf_os.remove = lambda p, *a, **k: (_avf_assert_not_footage(p), _orig_rm(p, *a, **k))[1]
    _avf_os.unlink = lambda p, *a, **k: (_avf_assert_not_footage(p), _orig_ul(p, *a, **k))[1]
    _avf_os.rmdir  = lambda p, *a, **k: (_avf_assert_not_footage(p), _orig_rd(p, *a, **k))[1]
    _avf_os.rename = lambda s, d, *a, **k: (_avf_assert_not_footage(s), _avf_assert_not_footage(d), _orig_rn(s, d, *a, **k))[2]
    _avf_os.replace = lambda s, d, *a, **k: (_avf_assert_not_footage(s), _avf_assert_not_footage(d), _orig_rp(s, d, *a, **k))[2]
    _avf_shutil.rmtree = lambda p, *a, **k: (_avf_assert_not_footage(p), _orig_rt(p, *a, **k))[1]
    _avf_shutil.move = lambda s, d, *a, **k: (_avf_assert_not_footage(s), _avf_assert_not_footage(d), _orig_mv(s, d, *a, **k))[2]
# --- End Guard ---
"""


def run_code(code: str, purpose: str = "", timeout: int = CODE_TIMEOUT, job_id: str = "",
             work_dir: Optional[str] = None, sandbox: Optional[bool] = None) -> Dict[str, Any]:
    """Runs a Python script written by Smart AI (Claude-Code mode). Environment: AVF_WORK (writable output folder),
    AVF_OUTPUT, AVF_PROJECT (project JSON), AVF_FOOTAGE (read-only raw footage folder), AVF_FFMPEG; all repo
    packages under `packages.*` are importable."""
    work = work_dir or code_work_dir()
    os.makedirs(work, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S") + f"_{uuid.uuid4().hex[:4]}"
    script = os.path.join(work, f"script_{stamp}.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(f"# Smart AI script: {purpose[:200]}\n" + _FOOTAGE_GUARD_PREAMBLE + "\n" + code)
    env = dict(os.environ)
    try:
        from packages.ai_engine.audio_io import ffmpeg_path
        env["AVF_FFMPEG"] = ffmpeg_path()
    except Exception:
        pass
    try:
        lp = os.path.join(OUTPUT_DIR, "last_plan.json")
        if os.path.isfile(lp):
            with open(lp, "r", encoding="utf-8") as lf:
                env["AVF_FOOTAGE"] = str(json.load(lf).get("folder") or "")
    except Exception:
        pass
    tmp = os.path.join(work, ".tmp")
    os.makedirs(tmp, exist_ok=True)
    env.update(TMPDIR=tmp, TEMP=tmp, TMP=tmp, NUMBA_CACHE_DIR=os.path.join(tmp, "numba"), MPLCONFIGDIR=os.path.join(tmp, "mpl"))
    env.update(AVF_WORK=work, AVF_OUTPUT=OUTPUT_DIR, AVF_PROJECT=os.path.join(OUTPUT_DIR, "last_plan.json"),
               PYTHONPATH=os.pathsep.join([root_dir, env.get("PYTHONPATH", "")]).strip(os.pathsep), PYTHONIOENCODING="utf-8")
    cmd = _python_command(script)
    use_sandbox = (platform.system() == "Darwin") if sandbox is None else sandbox
    if use_sandbox and os.path.isfile("/usr/bin/sandbox-exec"):
        cmd = ["/usr/bin/sandbox-exec", "-p", _sandbox_profile([work, OUTPUT_DIR]), *cmd]
    timeout = int(max(5, min(CODE_TIMEOUT_MAX, timeout or CODE_TIMEOUT)))
    if job_id:
        _log(job_id, f"🧪 Smart AI is running its own code: {purpose[:120] or os.path.basename(script)}", "info")
    started = time.time()
    try:
        proc = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = {"exit_code": proc.returncode, "stdout": proc.stdout[-20000:], "stderr": proc.stderr[-8000:]}
    except subprocess.TimeoutExpired as e:
        out = {"exit_code": None, "timed_out": True, "stdout": (e.stdout or "")[-8000:] if isinstance(e.stdout, str) else "",
               "stderr": f"Stopped after {timeout} s."}
    out.update(seconds=round(time.time() - started, 1), script=script, work_dir=work, sandboxed=bool(use_sandbox))
    new_files = sorted(f for f in os.listdir(work) if not f.startswith(("script_", ".tmp")))
    out["files_in_work_dir"] = new_files[-50:]
    if job_id:
        _log(job_id, f"   code finished (exit {out.get('exit_code')}, {out['seconds']} s)", "info" if out.get("exit_code") == 0 else "warning")
    return out


RUN_CODE_TOOL = {
    "name": "run_code",
    "description": "CLAUDE-CODE PYTHON RUNNER: Write and run your own Python 3 scripts directly inside the AI Video Flow "
                   "engine — just like Claude Code working inside the repo! Use it for custom animated titles, motion-graphics "
                   "scenes, HyperFrames/Pillow/FFmpeg renders, speed-ramps, audio mixing/SFX, deep footage/beat inspection, "
                   "or custom NLE scripts. Full libraries & repo packages are importable: numpy, cv2, PIL, librosa, soundfile, "
                   "packages.ai_engine (cinematic_fx, cinematic_sfx, motion_ad, image_motion, beat_analyzer, color_transfer_engine, "
                   "story_planner, ai_audio, fcp_xml), packages.hyperframes_engine.hyperframes_service, packages.core_resolve, core_premiere, core_edius. "
                   "Environment: AVF_WORK (save all new renders here — then inspect them with director_view_media and place them "
                   "on the timeline via director_build_timeline using file_path!), AVF_OUTPUT, AVF_PROJECT (last_plan.json), "
                   "AVF_FOOTAGE (read-only), AVF_FFMPEG. Never modify original footage. Print results to stdout.",
    "input_schema": {"type": "object", "properties": {
        "code": {"type": "string", "description": "a complete Python 3 script"},
        "purpose": {"type": "string", "description": "one line: what this script does (shown to the editor)"},
        "timeout": {"type": "integer", "description": f"seconds, default {CODE_TIMEOUT}, max {CODE_TIMEOUT_MAX}"}},
        "required": ["code", "purpose"]},
}


def _assistant_tools() -> List[Dict[str, Any]]:
    seen, tools = set(DIRECTOR_NAMES), list(DIRECTOR_TOOLS)
    if smart_ai_settings()["allow_code"]:
        tools.append(RUN_CODE_TOOL)
        seen.add("run_code")
    for t in _mcp().MCP_TOOLS:
        if t["name"] in seen:
            continue
        seen.add(t["name"])
        tools.append({"name": t["name"], "description": t.get("description", "")[:1000],
                      "input_schema": t.get("inputSchema") or {"type": "object", "properties": {}}})
    return tools


# AI Chat only: the chat can start a project by itself
OPEN_FOOTAGE_TOOL = {
    "name": "director_open_footage",
    "description": "Open a footage folder and make it the active project: every clip is analysed on this computer (sharpness, "
                   "faces, movement, ritual moment, cameras, sound) so that all other director tools work on it. Use it when no "
                   "project is open yet or the editor names another folder. The first time takes a while (a few seconds per "
                   "clip); an already analysed folder opens at once and keeps its timelines. The footage is only read. "
                   "mode 'podcast' or 'tutorial' (class, lecture) also makes the clean edit without silences right away.",
    "input_schema": {"type": "object", "properties": {
        "folder": {"type": "string", "description": "full path of the footage folder"},
        "song": {"type": "string", "description": "full path of the song, or of a folder of songs: then every film gets the one that suits it (optional)"},
        "reference_video": {"type": "string", "description": "path or link of a video whose style to match (optional)"},
        "mode": {"type": "string", "enum": ["wedding", "event", "reels", "youtube", "music_video", "custom", "podcast", "tutorial"],
                 "default": "wedding", "description": "event = birthday, engagement, company or school event, party; custom = photos / PSD layers with a voiceover"}},
        "required": ["folder"]},
}

CHAT_GUIDE = (
    "\n\nYOU ARE IN THE APP'S AI CHAT. The editor writes here the way they would in Claude Code and expects the finished work, not advice:\n"
    "- No project open, or another footage folder named: call director_open_footage first, then look, cut and check as described above. "
    "If no folder is known at all, ask for it in one line (the folder button under the chat puts its path into the message).\n"
    "- Before long work say in one short line what you will do. Between steps write short notes on what you see and decide "
    "(which shot opens the film and why, where the song drops): the editor watches you work and learns from it.\n"
    "- After building or changing a timeline, render a preview with director_render_video, look at it with director_view_media and fix "
    "what is weak. The last rendered video plays inside the chat, so finish with one that shows the final cut. When the edit goes to "
    "'finished video', render that one with quality 'final'.\n"
    "- A question gets a plain answer without touching the project. A small change (one shot, music lower, a title) changes only that.\n"
    "- End with a short summary: what you made, how long it is, where it is, and one idea for the next step. Light Markdown is fine."
)

CHAT_SESSION: Dict[str, str] = {}      # Claude carries on from here: it remembers the frames it has seen
_CHAT_MEDIA_MAX = 12                   # pictures shown per step


def _open_footage(args: Dict[str, Any], job_id: str, target_nle: str, deliver: str) -> Dict[str, Any]:
    clean = lambda v: os.path.expanduser(str(v or "").strip().strip('"').strip("'"))   # noqa: E731
    scan = scan_folder(clean(args.get("folder")))
    if not scan["success"]:
        raise RuntimeError(scan["error"])
    folder, song, ref = scan["folder"], clean(args.get("song")), str(args.get("reference_video") or "").strip().strip('"')
    if song and not os.path.exists(song):
        raise RuntimeError(f"Song not found: {song}")
    mode = str(args.get("mode") or "wedding")
    try:
        path, data = _dir_project()
    except Exception:
        path, data = "", {}
    known = {os.path.normpath(c.get("file_path") or "") for c in data.get("analyzed") or []}
    files = {os.path.normpath(f) for f in scan["videos"] + scan.get("images", [])}
    if known and os.path.normpath(data.get("folder") or "") == os.path.normpath(folder) and mode == data.get("mode") and not files - known:
        if os.path.isdir(song):
            data["songs"], song = {k: v[0] for k, v in songs_for_films(job_id, song, "", mode, []).items()}, ""
            data["audio"] = ""
        elif song:
            data["songs"] = {}
        data.update(audio=song or data.get("audio"), ref_video=ref or data.get("ref_video"), target_nle=target_nle, deliver=deliver)
        _save_project_inplace(path, data)
        return {**director_call("director_project_overview", {}, job_id), "note": "This folder was already open; its timelines are kept."}
    if (free_status(force=True) or {"success": True}).get("success") is False:
        raise RuntimeError(free_status()["error"] or "Could not check the free plan. Try again.")
    if free_projects_left() == 0:
        raise RuntimeError("Today's free projects are used up. They reset at midnight; the Plan page has the unlimited plan.")
    child = _new_job()
    with JOBS_LOCK:
        JOBS[child]["logs"] = JOBS[job_id]["logs"]     # the chat shows what the analysis is doing
        _STOP[child] = _STOP.setdefault(job_id, threading.Event())
    try:
        if mode in ("podcast", "tutorial"):
            longform_job(child, folder, ["clean"], "none" if deliver == "video" else target_nle, mode, "normal", ref)
        else:
            wedding_job(child, folder, song, [], target_nle, mode, ref, "", "free", deliver=deliver)
        _check_stop(job_id)
        with JOBS_LOCK:
            done = JOBS.pop(child)
    except JobStopped as e:
        JOBS.pop(child, None)
        raise RuntimeError(str(e))
    finally:
        _STOP.pop(child, None)
    if done["status"] != "done":
        raise RuntimeError(done["error"] or "The footage could not be analysed.")
    if mode not in ("podcast", "tutorial"):
        return director_call("director_project_overview", {}, job_id)
    path, data = _dir_project()
    data["deliver"] = deliver
    _save_project_inplace(path, data)
    return {**director_call("director_project_overview", {}, job_id),
            "note": "The clean edit (silences cut, other cameras synced) is ready as key 'clean'. If a finished video is wanted, "
                    "make it with director_render_video(key='clean'). Listen to the talk before you cut more."}


def _chat_media_dir() -> str:
    d = os.path.join(OUTPUT_DIR, ".app", "chat-media")
    os.makedirs(d, exist_ok=True)
    return d


def _show_in_chat(job_id: str, name: str, out: Any) -> None:
    """What the AI looks at (frames) and what it made (videos) appear in the chat."""
    if not isinstance(out, dict):
        return
    if name == "director_render_video" and out.get("path"):
        _log(job_id, str(out.get("name") or "Video"), "video", path=out["path"])
        return
    pictures = [b for b in out.get("_content") or [] if b.get("type") == "image"][:_CHAT_MEDIA_MAX]
    if not pictures:
        return
    import base64
    import io
    from PIL import Image
    paths = []
    for b in pictures:
        try:
            img = Image.open(io.BytesIO(base64.b64decode(b["source"]["data"]))).convert("RGB")
            img.thumbnail((360, 240))
            p = os.path.join(_chat_media_dir(), uuid.uuid4().hex[:16] + ".jpg")
            img.save(p, "JPEG", quality=80)
            paths.append(p)
        except Exception as e:
            logger.debug(f"Chat picture skipped: {e}")
    if paths:
        _log(job_id, "", "pictures", paths=paths)


def _chat_state(state: Dict[str, Any]) -> str:
    """What the editor has on screen, so "teaser banao" needs no paths."""
    info = get_last_plan()
    line = "none"
    if info.get("has_plan"):
        names = ", ".join(f"{t['key']} ({t['duration']:.0f}s)" for t in info.get("timelines") or []) or "no timelines yet"
        line = f"'{info.get('project_name')}' from {info.get('folder')}, {names}"
    where = {"resolve": "DaVinci Resolve", "premiere": "Premiere Pro", "edius": "EDIUS", "fcp": "Final Cut Pro",
             "both": "all editing programs"}.get(state["nle"], state["nle"])
    goes = {"video": "finished video (no editing program)", "both": f"{where} and a finished video"}.get(state["deliver"], where)
    picked = "; ".join(f"{k}: {state[k]}" for k in ("folder", "song", "reference", "mode") if state.get(k))
    return f"[App: open project: {line}. Chosen on the Edit page: {picked or 'nothing'}. Edits go to: {goes}.]"


def assistant_job(job_id: str, text: str, state: Optional[Dict[str, Any]] = None) -> None:
    state = {"nle": "", "deliver": "editor", **(state or {})}
    state["nle"] = state["nle"] if state["nle"] in ("resolve", "premiere", "edius", "fcp", "both") else "resolve"
    stop = _stop_event(job_id)
    run = _assistant_execute(job_id)

    def execute(name: str, args: Dict[str, Any]) -> Any:
        _check_stop(job_id)
        if name == OPEN_FOOTAGE_TOOL["name"]:
            return _open_footage(args, job_id, state["nle"], state["deliver"])
        out = run(name, args)
        _show_in_chat(job_id, name, out)
        return out

    def on_event(kind: str, msg: str) -> None:
        if kind == "tool":
            _log(job_id, _DIRECTOR_STEP_LABELS.get(msg) or msg.replace("_", " ").capitalize(), "step")
        else:
            _log(job_id, msg, "say")

    with ASSISTANT_LOCK:
        mark = len(ASSISTANT_HISTORY)
        try:
            _check_stop(job_id)
            reply = cloud_ai_client.assistant_turn(
                ASSISTANT_HISTORY, f"{_chat_state(state)}\n\n{text}", [OPEN_FOOTAGE_TOOL, *_assistant_tools()], execute,
                on_event=on_event,
                max_steps=100,
                system_extra=DIRECTOR_GUIDE + CHAT_GUIDE,
                stop=stop,
                session=CHAT_SESSION,
            )
            with JOBS_LOCK:
                JOBS[job_id].update(status="done", result={"reply": reply}, progress=100)
        except Exception as e:
            # Drop the partial turn so the next message starts from a valid conversation
            del ASSISTANT_HISTORY[mark:]
            if stop.is_set():
                ASSISTANT_HISTORY.extend([{"role": "user", "content": text},
                                          {"role": "assistant", "content": "(The editor stopped me here.)"}])
            with JOBS_LOCK:
                JOBS[job_id].update(status="error", error=str(e))


def reset_chat() -> None:
    """New chat: the AI starts fresh; the pictures of the old chat are removed (the videos stay in the output folder)."""
    with ASSISTANT_LOCK:
        ASSISTANT_HISTORY.clear()
        own_ai.end_session(CHAT_SESSION)
        for f in os.listdir(_chat_media_dir()):
            try:
                os.remove(os.path.join(_chat_media_dir(), f))
            except OSError:
                pass


def tool_job(job_id: str, name: str, arguments: Dict[str, Any]) -> None:
    _log(job_id, f"Running {name}...", "info")
    res = run_tool(name, arguments)
    with JOBS_LOCK:
        JOBS[job_id].update(status="done" if res["success"] else "error", result=res.get("result"),
                            error=res.get("error"), progress=100)
    _log(job_id, "Finished." if res["success"] else f"ERROR: {res.get('error')}", "info" if res["success"] else "error")


def start_job(target, *args) -> str:
    job_id = _new_job()

    def run() -> None:
        try:
            target(job_id, *args)
        except (Exception, JobStopped) as e:   # a job must never stay "running" on the page
            if not isinstance(e, JobStopped):
                logger.error(traceback.format_exc())
            with JOBS_LOCK:
                JOBS[job_id].update(status="error", error=str(e) or type(e).__name__)
        with JOBS_LOCK:
            stopped = _STOP.pop(job_id, None)
            if stopped is not None and stopped.is_set() and JOBS[job_id]["status"] == "error":
                JOBS[job_id].update(stopped=True, error="Stopped.")

    threading.Thread(target=run, daemon=True).start()
    return job_id


# ----------------------------------------------------------------------
# HTTP handler
# ----------------------------------------------------------------------
class AppRequestHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        static_dir = os.path.dirname(os.path.abspath(__file__))
        super().__init__(*args, directory=static_dir, **kwargs)

    def _json(self, payload: Any, code: int = 200) -> None:
        body = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return {}

    def end_headers(self):
        # Always serve fresh dashboard files after an update
        if not self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _authorized(self) -> bool:
        """Only the app window (which received the per-launch token) may call the API."""
        if not self.path.startswith("/api/") or self.path == "/api/version":
            return True
        host_ok = (self.headers.get("Host") or "") in ALLOWED_HOSTS
        given = self.headers.get("X-AVF-Token") or ""
        if self.path.startswith("/api/media?"):      # <img> and <video> cannot send a header
            given = (parse_qs(urlsplit(self.path).query).get("t") or [""])[0]
        token_ok = bool(SESSION_TOKEN) and hmac.compare_digest(given.encode(), SESSION_TOKEN.encode())
        if host_ok and token_ok:
            return True
        self._json({"error": "Forbidden"}, 403)
        return False

    def _media(self) -> None:
        """A picture or video of the output folder, in parts when the player asks for them (seeking)."""
        path = os.path.realpath((parse_qs(urlsplit(self.path).query).get("p") or [""])[0])
        kind = {".jpg": "image/jpeg", ".png": "image/png", ".mp4": "video/mp4", ".mov": "video/quicktime"}.get(os.path.splitext(path)[1].lower())
        if not kind or not path.startswith(os.path.realpath(OUTPUT_DIR) + os.sep) or not os.path.isfile(path):
            self._json({"error": "Not found"}, 404)
            return
        size = os.path.getsize(path)
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        first, last = 0, size - 1
        if m and (m.group(1) or m.group(2)):
            first = int(m.group(1)) if m.group(1) else max(0, size - int(m.group(2)))
            last = min(size - 1, int(m.group(2))) if m.group(1) and m.group(2) else size - 1
            if first > last:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        self.send_response(206 if m else 200)
        self.send_header("Content-Type", kind)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(last - first + 1))
        if m:
            self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(first)
                left = last - first + 1
                while left > 0:
                    part = f.read(min(1 << 18, left))
                    if not part:
                        break
                    self.wfile.write(part)
                    left -= len(part)
        except (BrokenPipeError, ConnectionError):
            pass    # the player closed or jumped

    def do_GET(self):
        if not self._authorized():
            return
        if self.path.startswith("/api/media?"):
            self._media()
            return

        if self.path == "/api/last-plan":
            self._json(get_last_plan())
            return

        if self.path == "/api/people":
            self._json(people_status())
            return

        if self.path == "/api/smart-ai/settings":
            self._json(smart_ai_settings())
            return

        if self.path == "/api/status":
            self._json({
                "resolve": resolve_adapter.get_status(),
                "premiere": premiere_adapter.get_status(),
                "edius": edius_adapter.get_status(),
                "fcp": fcp_adapter.get_status(),
                "hyperframes": hyperframes_service.is_available(wait=False),
                "claude": ConnectAllEngine(root_dir).check_status()
            })
            return

        if self.path == "/api/version":
            self._json({"app": "ai-video-flow", "version": APP_VERSION})
            return

        if self.path == "/api/premiere/status":
            self._json(premiere_adapter.get_status())
            return

        if self.path == "/api/tools":
            self._json(list_tools())
            return

        if self.path == "/api/diagnostics":
            self._json({
                "environment": dependency_report(),
                "resolve": resolve_adapter.get_status(),
                "premiere": premiere_adapter.get_status(),
                "hyperframes": hyperframes_service.is_available(),
                "claude": ConnectAllEngine(root_dir).check_status()
            })
            return

        if self.path == "/api/license/status":
            self._json(license_status())
            return

        if self.path == "/api/profile":
            self._json({**my_work(), "me": load_profile()})
            return

        if self.path == "/api/plans":
            self._json(fetch_plans())
            return

        if self.path == "/api/update":
            self._json(license_manager.update_info())
            return

        if self.path == "/api/update/status":
            self._json(updater.status())
            return

        if self.path.split("?")[0] == "/api/own-ai":
            self._json({**own_ai.status(fresh="fresh=1" in self.path), "route": cloud_ai_client.route()})
            return

        if self.path.startswith("/api/own-ai/models"):
            pid = self.path.rsplit("=", 1)[-1]
            self._json({"models": own_ai.models(pid) if pid in own_ai.PROVIDERS else []})
            return

        if self.path == "/api/cloud-ai/status":
            self._json(cloud_ai_client.get_status())
            return

        if self.path.startswith("/api/job/"):
            job_id = self.path.rsplit("/", 1)[-1]
            with JOBS_LOCK:
                job = JOBS.get(job_id)
                payload = json.loads(json.dumps(job, default=str)) if job else None
            self._json(payload or {"error": "Unknown job"}, 200 if payload else 404)
            return

        super().do_GET()

    def do_POST(self):
        if not self._authorized():
            return
        data = self._body()

        if self.path == "/api/connect":
            self._json(ConnectAllEngine(root_dir).run_connect_all())

        elif self.path == "/api/test-resolve":
            self._json(resolve_adapter.get_status())

        elif self.path == "/api/resolve/launch":
            self._json(resolve_adapter.launch())

        elif self.path == "/api/resolve/send":
            self._json(send_to_resolve(data.get("plan_path")))

        elif self.path == "/api/resolve/organize-bins":
            self._json(resolve_adapter.organize_bins_automatically())

        elif self.path == "/api/premiere/send":
            self._json(send_to_premiere())

        elif self.path == "/api/premiere/launch":
            self._json(premiere_adapter.launch())

        elif self.path == "/api/premiere/open":
            self._json(premiere_adapter.open_timeline(data.get("xml_path", "")))

        elif self.path == "/api/premiere/state":
            self._json(premiere_adapter.get_project_state())

        elif self.path == "/api/premiere/timeline-state":
            self._json(premiere_adapter.get_timeline_state())

        elif self.path == "/api/premiere/organize-bins":
            self._json(premiere_adapter.organize_bins_automatically())

        elif self.path == "/api/fcp/send":
            self._json(send_to_fcp())

        elif self.path == "/api/edius/status":
            self._json(edius_adapter.get_status())

        elif self.path == "/api/edius/launch":
            self._json(edius_adapter.launch())

        elif self.path == "/api/edius/send":
            self._json(send_to_edius(prefer_edl=bool(data.get("prefer_edl"))))

        elif self.path == "/api/edius/export":
            import glob
            plans_found = glob.glob(os.path.join(OUTPUT_DIR, "*_plan_*.json"))
            if not plans_found:
                self._json({"success": False, "error": "Koi edit plan nahi mila. Pehle 'Make my edit' dabayein."})
            else:
                plans_found.sort(key=os.path.getmtime, reverse=True)
                with open(plans_found[0], "r", encoding="utf-8") as f:
                    pdata = json.load(f)
                edius_dir = os.path.join(OUTPUT_DIR, "edius_timelines")
                os.makedirs(edius_dir, exist_ok=True)
                exported = []
                exported_edls = []
                for pk, pv in pdata.get("plans", {}).items():
                    sname = pv.get("sequence_name") or f"EDIUS_{pk}"
                    xout = os.path.join(edius_dir, f"{sname}_EDIUS.xml")
                    r = edius_adapter.export_plan_to_edius_xml(
                        plan=pv,
                        output_xml_path=xout,
                        audio_file_path=pv.get("audio") or pdata.get("audio"),
                        sequence_name=sname,
                        aspect_ratio=pv.get("aspect_ratio", "16:9"),
                        broll_clips=pv.get("broll_clips")
                    )
                    if r.get("success"):
                        exported.append(xout)
                        if r.get("edl_path"):
                            exported_edls.append(r["edl_path"])
                if exported:
                    _save_last_edius(exported, exported_edls, pdata.get("project_name") or "AI_Video_Flow")
                bridge = edius_adapter.send_to_running_edius(exported, exported_edls) if exported else {}
                self._json({
                    "success": True,
                    "sent": bool(bridge.get("sent")),
                    "needs_admin": bool(bridge.get("needs_admin")),
                    "message": bridge.get("message") or f"{len(exported)} EDIUS XML & EDL timeline(s) export ho gayi!",
                    "xmls": exported,
                    "edls": exported_edls,
                    "edius_dir": edius_dir,
                })

        elif self.path == "/api/browse":
            self._json(browse(data.get("kind", "folder"), data.get("prompt", "Select")))

        elif self.path == "/api/songs":
            from packages.ai_engine.song_picker import list_songs
            path = os.path.expanduser(str(data.get("path") or "").strip().strip('"'))
            folder = os.path.isdir(path)
            self._json({"success": folder or os.path.isfile(path), "path": path, "folder": folder,
                        "count": len(list_songs(path)) if folder else int(os.path.isfile(path))})

        elif self.path == "/api/scan-folder":
            res = scan_folder(data.get("path", ""))
            if res.get("success"):
                # Keep the response light for huge shoots; send first 300 names only
                all_media = res["videos"] + res.get("images", [])
                res["preview"] = [os.path.relpath(v, res["folder"]) for v in all_media[:300]]
                res.pop("videos", None)
                res.pop("images", None)
                res.pop("psds", None)
            self._json(res)

        elif self.path == "/api/run-wedding" and (free_status(force=True) or {"success": True}).get("success") is False:
            self._json({"success": False, "error": free_status()["error"] or "Could not check the free plan. Try again."})

        elif self.path == "/api/run-wedding" and free_projects_left() == 0:
            n = (free_status() or {}).get("limit", free_daily_limit())
            self._json({"success": False, "limit": True,
                        "error": (f"The free plan includes {n} project{'s' if n != 1 else ''} per day. " if n else "The free plan is paused. ")
                        + f"Go unlimited with AI Editing from ₹{price_from()['local']:,}/month"
                        + (", or come back tomorrow." if n else ".")})

        elif self.path == "/api/run-wedding":
            formats = data.get("formats") or ["teaser", "highlight", "full_film"]
            target_nle = data.get("target_nle") or "resolve"
            mode = data.get("mode") or "wedding"
            ref_video = (data.get("ref_video") or "").strip()
            instructions = (data.get("instructions") or "").strip()
            tier = (data.get("tier") or "free").strip().lower()
            if mode in ("podcast", "tutorial"):
                job_id = start_job(longform_job, data.get("folder", ""), formats, target_nle, mode, data.get("cut_level") or "normal", ref_video, instructions,
                                   str(data.get("deliver") or "editor"))
                self._json({"success": True, "job_id": job_id})
                return
            job_id = start_job(wedding_job, data.get("folder", ""), (data.get("audio") or "").strip(), formats, target_nle, mode, ref_video,
                               instructions, tier, bool(data.get("ai_music")), (data.get("voiceover") or "").strip()[:2500],
                               bool(data.get("same_day")), str(data.get("deliver") or "editor"), str(data.get("audio_for") or ""))
            self._json({"success": True, "job_id": job_id})

        elif self.path == "/api/smart-ai/settings":
            self._json(save_smart_ai_settings(bool(data.get("allow_code"))))

        elif self.path == "/api/people/scan":
            self._json({"success": True, "job_id": start_job(people_scan_job)})

        elif self.path == "/api/people/reference":
            role, image = (data.get("role") or "").strip(), (data.get("path") or "").strip()
            if role not in ("bride", "groom", "bride_mother", "bride_father", "groom_mother", "groom_father", "sibling") or not os.path.isfile(image):
                self._json({"success": False, "error": "Choose a role and a photo."}, 400)
            else:
                self._json({"success": True, "job_id": start_job(people_reference_job, role, image)})

        elif self.path in ("/api/people/role", "/api/people/delete", "/api/people/reference/remove"):
            action = {"/api/people/role": "role", "/api/people/delete": "delete",
                      "/api/people/reference/remove": "remove_reference"}[self.path]
            try:
                self._json(people_update(action, data))
            except Exception as e:
                self._json({"success": False, "error": str(e)}, 400)

        elif self.path == "/api/re-edit-timeline":
            prompt = (data.get("prompt") or "").strip()
            timeline = (data.get("timeline") or "all").strip()
            target_nle = (data.get("target_nle") or "").strip()
            ref_video = (data.get("ref_video") or "").strip()
            if not prompt and not ref_video:
                self._json({"success": False, "error": "Write what should change, or choose a reference video."}, 400)
            else:
                job_id = start_job(reedit_timeline_job, prompt, timeline, target_nle, ref_video, str(data.get("deliver") or ""))
                self._json({"success": True, "job_id": job_id})

        elif self.path == "/api/license/status":
            self._json(license_status())

        elif self.path == "/api/license/activate":
            key = (data.get("license_key") or "").strip()
            email = (data.get("email") or "").strip()
            self._json(license_manager.activate_license(key, email))

        elif self.path == "/api/profile":
            self._json(save_profile(data))

        elif self.path == "/api/license/deactivate":
            self._json(license_manager.deactivate_license())

        elif self.path == "/api/license/refresh":
            self._json(license_manager.refresh())

        elif self.path == "/api/update/download":
            self._json(updater.start_download(license_manager.update_info()))

        elif self.path == "/api/update/install":
            with JOBS_LOCK:
                busy = any(j["status"] == "running" for j in JOBS.values())
            if busy:
                self._json({"success": False, "error": "A project is still running. Update once it finishes."}, 409)
            else:
                self._json(updater.install())

        elif self.path == "/api/assistant/send":
            text = (data.get("text") or "").strip()
            if not cloud_ai_client.get_status().get("available"):
                self._json({"success": False, "needs_ai": True, "error": "Connect your AI first (Settings → Your AI)."}, 403)
            elif not text:
                self._json({"success": False, "error": "Type a message first."}, 400)
            else:
                state = {k: str(data.get(k) or "")[:2000] for k in ("nle", "deliver", "folder", "song", "reference", "mode")}
                self._json({"success": True, "job_id": start_job(assistant_job, text[:30000], state)})

        elif self.path.startswith("/api/own-ai/"):
            action = self.path.rsplit("/", 1)[-1]
            try:
                if action == "setup":
                    out = own_ai.open_setup(str(data.get("provider") or ""))
                elif action == "connect":
                    out = own_ai.connect(str(data.get("provider") or ""), str(data.get("key") or ""))
                elif action == "model":
                    own_ai.set_model(str(data.get("model") or ""))
                    out = {"success": True}
                elif action == "disconnect":
                    own_ai.disconnect()
                    out = {"success": True}
                else:
                    raise own_ai.OwnAIError("Unknown request.")
                if action in ("connect", "disconnect") and out.get("success"):
                    reset_chat()   # a chat belongs to the AI that wrote it
                self._json(out)
            except (own_ai.OwnAIError, OSError) as e:
                self._json({"success": False, "error": str(e)}, 400)

        elif self.path == "/api/assistant/reset":
            reset_chat()
            self._json({"success": True})

        elif self.path == "/api/job/stop":
            self._json(stop_job(str(data.get("job_id") or "")))

        elif self.path == "/api/tool":
            job_id = start_job(tool_job, data.get("name", ""), data.get("arguments") or {})
            self._json({"success": True, "job_id": job_id})

        elif self.path == "/api/open-url":
            # Open links (e.g. sponsored ads) in the user's normal browser, not inside the app window
            url = str(data.get("url") or "")
            if url.startswith(("https://", "http://")):
                import webbrowser
                webbrowser.open(url)
                self._json({"success": True})
            else:
                self._json({"success": False, "error": "Only web links can be opened."}, 400)

        elif self.path == "/api/open-folder":
            path = data.get("path") or OUTPUT_DIR
            os.makedirs(path, exist_ok=True) if path == OUTPUT_DIR else None
            if os.path.exists(path):
                single = os.path.isfile(path)     # a file is shown in its folder, not opened
                if platform.system() == "Darwin":
                    subprocess.Popen(["open", "-R", path] if single else ["open", path])
                elif platform.system() == "Windows":
                    if single:
                        subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
                    else:
                        os.startfile(path)  # type: ignore[attr-defined]
                else:
                    subprocess.Popen(["xdg-open", path])
                self._json({"success": True})
            else:
                self._json({"success": False, "error": f"Not found: {path}"})

        else:
            self._json({"error": "Not found"}, 404)

    def log_message(self, format, *args):
        # Silence routine static asset HTTP logs
        return


def start_server(port: int = 5678, token: Optional[str] = None):
    global SESSION_TOKEN
    if token:
        SESSION_TOKEN = token
    ALLOWED_HOSTS.update({f"127.0.0.1:{port}", f"localhost:{port}"})
    server = ThreadingHTTPServer(("127.0.0.1", port), AppRequestHandler)
    threading.Thread(target=fetch_plans, daemon=True).start()  # latest prices / free limit from the admin portal
    if premiere_adapter.get_status().get("installed"):  # ready before the first export, so Premiere loads it on its next start
        threading.Thread(target=premiere_adapter.install_bridge, daemon=True).start()
    logger.info(f"AI Video Flow desktop backend running on http://127.0.0.1:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    start_server()
