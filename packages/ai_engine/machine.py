"""
AI Video Flow - What this computer can do

The app runs on a 4-core laptop with 4 GB as well as on a big editing machine. Everything that renders asks
here how many clips to make at once and which video encoder to use, so a weak computer is not choked and a
strong one is not left idle. Nothing to set for the user.

The graphics card's encoder is used only after a real test on this computer (encode, read back, compare the
picture); any render that fails with it is made again with the normal processor encoder.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
from typing import List, Optional, Tuple

logger = logging.getLogger("ai_video_flow.machine")

_FULL_HD = 1920 * 1080
_LOCK = threading.Lock()
_HW: Optional[str] = None            # None: not tested yet, "": none works
_hw_failures = 0
# the first one that passes the test is used
_HW_ORDER = {"darwin": ("videotoolbox", "videotoolbox_bitrate"), "win32": ("nvenc", "qsv", "amf")}


def _memory_gb() -> float:
    try:
        if sys.platform == "win32":
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (n, ctypes.c_ulonglong) for n in ("total", "avail", "total_page", "avail_page", "total_virt", "avail_virt", "ext")]
            s = Status()
            s.length = ctypes.sizeof(Status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)):
                return s.total / 1024 ** 3
        else:
            return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1024 ** 3
    except Exception as e:
        logger.info(f"Memory size unknown: {e}")
    return 8.0


def power() -> str:
    """weak / normal / strong"""
    cores, ram = os.cpu_count() or 4, _memory_gb()
    if cores <= 4 or ram < 7:
        return "weak"
    return "strong" if cores >= 8 and ram >= 15 else "normal"


def render_workers(pixels: int = _FULL_HD) -> int:
    """How many clips are rendered at once (each render already uses several cores)."""
    n = {"weak": 1, "normal": 2, "strong": 3}[power()]
    return 1 if n == 2 and pixels > _FULL_HD * 1.5 and _memory_gb() < 9 else n


def analysis_workers() -> int:
    """How many clips are looked at in the same moment."""
    return 2 if power() == "strong" else 1


def x264_preset() -> str:
    return "superfast" if power() == "weak" else "veryfast"


def _hw_args(name: str, width: int, height: int, fps: float) -> List[str]:
    rate = f"{max(8, int(width * height * max(fps, 24.0) * 0.45 / 1e6))}M"
    return {
        "videotoolbox": ["-c:v", "h264_videotoolbox", "-q:v", "70", "-profile:v", "high", "-pix_fmt", "yuv420p"],
        "videotoolbox_bitrate": ["-c:v", "h264_videotoolbox", "-b:v", rate, "-profile:v", "high", "-pix_fmt", "yuv420p"],       # Intel Macs
        "nvenc": ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "18", "-b:v", "0", "-profile:v", "high", "-pix_fmt", "yuv420p"],
        "qsv": ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "18", "-profile:v", "high", "-pix_fmt", "nv12"],
        "amf": ["-c:v", "h264_amf", "-quality", "balanced", "-rc", "cqp", "-qp_i", "18", "-qp_p", "20", "-profile:v", "high", "-pix_fmt", "nv12"],
    }[name]


def _works(ffmpeg: str, name: str) -> bool:
    """A real one-second encode on this computer whose picture must come back right."""
    src = ["-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25:duration=1"]
    with tempfile.TemporaryDirectory(prefix="avf_hw_") as d:
        out = os.path.join(d, "t.mp4")
        try:
            if run_ffmpeg([ffmpeg, "-v", "error", "-y", *src, *_hw_args(name, 1280, 720, 25), out], 25)[0]:
                return False
            code, text = run_ffmpeg([ffmpeg, "-hide_banner", "-i", out, *src, "-lavfi", "[0:v][1:v]psnr", "-f", "null", "-"], 25)
        except (OSError, subprocess.SubprocessError):
            return False
    psnr = re.search(r"average:(inf|[\d.]+)", text)
    frames = re.findall(r"frame=\s*(\d+)", text)
    return code == 0 and bool(psnr) and float(psnr.group(1)) >= 32 and bool(frames) and int(frames[-1]) == 25


def hardware_encoder() -> str:
    """Name of the graphics card encoder that works here, "" when there is none. Tested once per start."""
    global _HW
    with _LOCK:
        if _HW is None:
            _HW = ""
            try:
                from packages.ai_engine.audio_io import ffmpeg_path
                ff = ffmpeg_path()
                _HW = next((n for n in _HW_ORDER.get(sys.platform, ()) if _works(ff, n)), "")
            except Exception as e:
                logger.info(f"Hardware encoder test: {e}")
            logger.info(f"Computer: {power()}, {os.cpu_count()} cores, {_memory_gb():.0f} GB, video encoder: {_HW or 'processor'}")
        return _HW


def hardware_failed() -> None:
    """Two failed renders: the processor makes the rest."""
    global _HW, _hw_failures
    with _LOCK:
        _hw_failures += 1
        if _hw_failures >= 2:
            _HW = ""


def encoders(width: int, height: int, fps: float = 25.0) -> List[Tuple[str, List[str]]]:
    """(name, ffmpeg arguments) to try in this order; the last ones always work and need little memory."""
    out = []
    # a strong processor makes Full HD as fast by itself
    if (width * height > _FULL_HD * 1.05 or power() != "strong") and hardware_encoder():
        out.append(("hardware", _hw_args(hardware_encoder(), width, height, fps)))
    out.append(("processor", ["-c:v", "libx264", "-preset", x264_preset(), "-crf", "17", "-pix_fmt", "yuv420p"]))
    out.append(("safe", ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "17", "-threads", "2", "-pix_fmt", "yuv420p"]))
    return out


def render_timeout(seconds: float, width: int, height: int) -> float:
    """A long 4K cut on a slow laptop takes minutes and must not be given up."""
    return 180 + 60 * max(0.0, seconds) * max(1.0, width * height / _FULL_HD)


def run_ffmpeg(cmd: List[str], timeout: float) -> Tuple[int, str]:
    """Runs ffmpeg a little below normal priority, so the computer stays usable. Returns (exit code, messages)."""
    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=flags) as p:
        if sys.platform != "win32":
            try:
                os.setpriority(os.PRIO_PROCESS, p.pid, 5)
            except OSError:
                pass
        try:
            _, err = p.communicate(timeout=timeout)
        except BaseException:
            p.kill()
            p.communicate()
            raise
    return p.returncode, (err or b"").decode("utf-8", "replace")
