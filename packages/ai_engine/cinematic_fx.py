"""
AI Video Flow - Audio-Synced Cinematic Film FX & Auto Color Balance Engine

Applies non-destructive, plugin-free wedding & commercial cinema effects and
automatic exposure/white-balance color matching so edits look graded and
musically alive in DaVinci Resolve, Adobe Premiere Pro, AND Grass Valley EDIUS
(Standard & Dongle) with zero missing third-party plugins.

All outputs are written strictly into AVF_WORK/fx_clips/ (hash-cached);
raw user footage is NEVER modified.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, List, Optional, Tuple

import cv2
import numpy as np

from packages.ai_engine import machine

logger = logging.getLogger("ai_video_flow.cinematic_fx")

MIN_RENDER_BYTES = 600      # a real MP4 with one frame is larger; ffmpeg's exit code is the main check

SUPPORTED_FX = {
    "none",
    "slow_push_in",
    "slow_zoom_out",
    "beat_pulse",
    "golden_leak",
    "dreamy_halation",
    "warm_glow",
    "speed_ramp",
    "speed_ramp_out",
    "cinematic_slowmo",
    "fast_motion",
    "shutter_flash",
    "film_burn",
}

COLOR_PRESETS: Dict[str, Dict[str, float]] = {
    "none":           {"sat": 1.00, "con": 1.00, "warm_r": 0.00, "warm_b": 0.00, "lift": 0.00},
    "clean_balance":  {"sat": 1.04, "con": 1.03, "warm_r": 0.01, "warm_b": -0.01, "lift": 0.01},
    "auto_wedding":   {"sat": 1.07, "con": 1.05, "warm_r": 0.03, "warm_b": -0.025, "lift": 0.015},
    "cinematic_warm": {"sat": 1.08, "con": 1.07, "warm_r": 0.045, "warm_b": -0.035, "lift": 0.01},
    "golden_hour":    {"sat": 1.10, "con": 1.06, "warm_r": 0.06, "warm_b": -0.045, "lift": 0.02},
    "royal_film":     {"sat": 1.06, "con": 1.09, "warm_r": 0.025, "warm_b": -0.015, "lift": -0.005},
}


def analyze_clip_color(video_path: str, sample_time: float = 1.0) -> Dict[str, float]:
    """Samples one frame at `sample_time` and computes conservative, skin-tone-safe
    exposure, white-balance (RGB gain/shift), and saturation correction parameters."""
    stats = {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0, "rm": 0.0, "gm": 0.0, "bm": 0.0}
    if not video_path or not os.path.isfile(video_path):
        return stats
    cap = cv2.VideoCapture(video_path)
    try:
        if not cap.isOpened():
            return stats
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        target_f = max(0, min(max(0, total - 1), int(round(sample_time * fps))))
        cap.set(cv2.CAP_PROP_POS_FRAMES, target_f)
        ok, frame = cap.read()
        if not ok or frame is None:
            return stats
        small = cv2.resize(frame, (240, 135))
        # Perceptual luminance (target balanced midtone around 118/255 for wedding cinema)
        ycrcb = cv2.cvtColor(small, cv2.COLOR_BGR2YCrCb)
        y_mean = float(np.mean(ycrcb[:, :, 0]))
        y_std = float(np.std(ycrcb[:, :, 0]))
        # Gentle exposure lift/pull (clamped to [-0.07, +0.08] so highlights never blow out)
        lum_delta = (118.0 - y_mean) / 255.0
        brightness = float(np.clip(lum_delta * 0.28, -0.07, 0.08))
        # Gentle contrast lift if footage is flat (e.g. S-Log / C-Log / flat hall lighting)
        contrast = 1.08 if y_std < 38.0 else (1.03 if y_std < 52.0 else 0.99)

        # Conservative gray-world white-balance neutralization (35% strength to keep mood natural)
        b_m, g_m, r_m = [float(np.mean(small[:, :, c])) for c in (0, 1, 2)]
        gray = (r_m + g_m + b_m) / 3.0 + 1e-4
        rm = float(np.clip(((gray - r_m) / 255.0) * 0.35, -0.055, 0.055))
        gm = float(np.clip(((gray - g_m) / 255.0) * 0.35, -0.045, 0.045))
        bm = float(np.clip(((gray - b_m) / 255.0) * 0.35, -0.055, 0.055))

        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        sat_mean = float(np.mean(hsv[:, :, 1])) / 255.0
        sat_mult = 1.12 if sat_mean < 0.22 else (0.96 if sat_mean > 0.58 else 1.02)

        stats.update(
            brightness=round(brightness, 4),
            contrast=round(contrast, 4),
            saturation=round(sat_mult, 4),
            rm=round(rm, 4),
            gm=round(gm, 4),
            bm=round(bm, 4),
        )
        return stats
    except Exception as e:
        logger.debug(f"Color analysis fallback for {video_path}: {e}")
        return stats
    finally:
        cap.release()


def build_color_filter(video_path: str, sample_time: float, preset: str = "auto_wedding") -> str:
    """Returns an FFmpeg filter expression combining per-clip auto exposure/WB balancing
    with the chosen filmic color preset."""
    p_key = (preset or "none").strip().lower()
    if p_key == "none":
        return ""
    p = COLOR_PRESETS.get(p_key, COLOR_PRESETS["auto_wedding"])
    c = analyze_clip_color(video_path, sample_time)
    bri = float(np.clip(c["brightness"] + p["lift"], -0.09, 0.10))
    con = float(np.clip(c["contrast"] * p["con"], 0.92, 1.18))
    sat = float(np.clip(c["saturation"] * p["sat"], 0.88, 1.25))
    rm = float(np.clip(c["rm"] + p["warm_r"], -0.09, 0.09))
    gm = float(np.clip(c["gm"], -0.06, 0.06))
    bm = float(np.clip(c["bm"] + p["warm_b"], -0.09, 0.09))
    return (
        f"eq=brightness={bri:.4f}:contrast={con:.4f}:saturation={sat:.4f},"
        f"colorbalance=rm={rm:.4f}:gm={gm:.4f}:bm={bm:.4f}:rh={p['warm_r']*0.5:.4f}:bh={p['warm_b']*0.5:.4f}"
    )


def ensure_wedding_balance_lut(out_dir: str, preset: str = "auto_wedding") -> str:
    """Generates a balanced 33x33x33 .cube 3D LUT matching the chosen color balance preset
    for non-destructive application in DaVinci Resolve / Premiere Lumetri / EDIUS."""
    p_key = (preset or "auto_wedding").strip().lower()
    p = COLOR_PRESETS.get(p_key, COLOR_PRESETS["auto_wedding"])
    os.makedirs(out_dir, exist_ok=True)
    lut_path = os.path.join(out_dir, f"AI_ColorBalance_{p_key}.cube")
    if os.path.isfile(lut_path):
        return lut_path

    size = 33
    grid = np.linspace(0.0, 1.0, size, dtype=np.float32)
    con = p["con"]
    warm_r = p["warm_r"]
    warm_b = p["warm_b"]
    lift = p["lift"]

    with open(lut_path, "w", encoding="utf-8") as f:
        f.write(f"# AI Video Flow - Auto Color Balance LUT ({p_key})\n")
        f.write(f'TITLE "AI_ColorBalance_{p_key}"\n')
        f.write(f"LUT_3D_SIZE {size}\n")
        f.write("DOMAIN_MIN 0.0 0.0 0.0\n")
        f.write("DOMAIN_MAX 1.0 1.0 1.0\n\n")
        for b in grid:
            for g in grid:
                for r in grid:
                    # Gentle shadow lift + filmic contrast S-shoulder + warm skin protection
                    rr = float(r) ** 0.94 + lift
                    gg = float(g) ** 0.94 + lift
                    bb = float(b) ** 0.96 + lift * 0.7
                    rr = 0.5 + (rr - 0.5) * con + warm_r * (1.0 - abs(2.0 * rr - 1.0))
                    gg = 0.5 + (gg - 0.5) * con
                    bb = 0.5 + (bb - 0.5) * con + warm_b * (1.0 - abs(2.0 * bb - 1.0))
                    # Soft highlight roll-off above 0.78
                    if rr > 0.78:
                        rr = 0.78 + (rr - 0.78) * 0.84
                    if gg > 0.78:
                        gg = 0.78 + (gg - 0.78) * 0.84
                    if bb > 0.78:
                        bb = 0.78 + (bb - 0.78) * 0.80
                    f.write(f"{min(max(rr,0.0),1.0):.6f} {min(max(gg,0.0),1.0):.6f} {min(max(bb,0.0),1.0):.6f}\n")
    return lut_path


def _target_dims(aspect: str) -> Tuple[int, int]:
    a = str(aspect or "16:9")
    if "9:16" in a:
        return 1080, 1920
    if "1:1" in a:
        return 1080, 1080
    if "4:5" in a:
        return 1080, 1350
    return 1920, 1080


def _source_size(path: str) -> Tuple[int, int]:
    cap = cv2.VideoCapture(path)
    try:
        return int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1920), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1080)
    finally:
        cap.release()


def _glow(w: int, h: int, look: str, sigma: float) -> str:
    """A blurred copy of the picture for glows and leaks. The blur is so wide that a quarter-size copy looks the
    same and costs a fraction of the time."""
    return (f"scale={max(2, w // 8 * 2)}:{max(2, h // 8 * 2)},{look},gblur=sigma={sigma / 4:g},"
            f"scale={w}:{h}:flags=bilinear")


def _leak_commands(target_dur: float, fps: float) -> str:
    """How strong the light leak is over time (at the start and the end of the cut), as ffmpeg commands. Only
    changes are written: a command line has a length limit on Windows."""
    tail = round(max(0.4, target_dur - 0.15), 2)
    out, last = [], None
    for n in range(int(math.ceil(target_dur * fps)) + 1):
        t = n / fps
        v = min(1.0, 0.42 * (math.exp(-((t - 0.18) / 0.34) ** 2) + 0.45 * math.exp(-((t - tail) / 0.28) ** 2)))
        if last is None or abs(v - last) >= 0.002:
            # half a frame early, so rounding never makes it one frame late
            out.append(f"{max(0.0, t - 0.5 / fps):.3f} blend@leak all_opacity {v:.3f}")
            last = v
    return ";".join(out)


def render_fx_subclip(
    source_path: str,
    in_seconds: float,
    out_seconds: float,
    out_dir: str,
    fx: str = "none",
    color_preset: str = "auto_wedding",
    aspect: str = "16:9",
    fps: float = 25.0,
    speed_percent: int = 100,
    native_fps: float = 0.0,
    beat_offsets: Optional[List[float]] = None,
    keep_audio: bool = False,
    keep_source_size: bool = False,
) -> Optional[Dict[str, Any]]:
    """Renders a trimmed, color-balanced, retimed (slow-mo / fast-mo / speed-ramp) and audio-FX-styled
    high-quality subclip into `out_dir`. Works identically across EDIUS, Premiere Pro, and DaVinci Resolve."""
    from packages.ai_engine.audio_io import ffmpeg_path

    if not source_path or not os.path.isfile(source_path):
        return None

    fx_key = (fx or "none").strip().lower()
    if fx_key not in SUPPORTED_FX:
        fx_key = "none"
    color_key = (color_preset or "none").strip().lower()
    speed = max(25, min(400, int(speed_percent or 100)))
    if fx_key == "cinematic_slowmo" and speed >= 95:
        speed = 50
    elif fx_key == "fast_motion" and speed <= 105:
        speed = 180

    if fx_key == "none" and color_key == "none" and speed == 100:
        return None

    src_dur = max(0.25, float(out_seconds) - float(in_seconds))
    w, h = _target_dims(aspect)
    fps_val = float(fps or 25.0)
    src_fps = float(native_fps or 0.0)
    if src_fps <= 0.0:
        try:
            cap = cv2.VideoCapture(source_path)
            src_fps = float(cap.get(cv2.CAP_PROP_FPS) or fps_val)
            cap.release()
        except Exception:
            src_fps = fps_val
    beats_norm = [round(float(b), 2) for b in (beat_offsets or []) if 0.0 <= float(b) <= src_dur * 2.5][:6]

    # Deterministic content hash cache (instant on repeat renders)
    # keep_source_size: a speed-only render for the editors keeps the clip's own resolution (e.g. 4K)
    keep_src = bool(keep_source_size and fx_key in ("none", "cinematic_slowmo", "fast_motion"))
    sig_str = f"{os.path.abspath(source_path)}|{in_seconds:.3f}|{out_seconds:.3f}|{fx_key}|{color_key}|{'src' if keep_src else f'{w}x{h}'}|{fps_val:.2f}|{speed}|{beats_norm}|{keep_audio}"
    h_id = hashlib.sha1(sig_str.encode("utf-8")).hexdigest()[:14]
    os.makedirs(out_dir, exist_ok=True)
    out_mp4 = os.path.join(out_dir, f"fx_{fx_key}_{speed}p_{h_id}.mp4")

    # Target output duration
    if fx_key == "speed_ramp":
        # Fast kinetic rush-in (first 32% at 1.85x) -> dramatic slow-mo (rest at 0.52x)
        split_src = min(src_dur * 0.32, 0.9)
        target_dur = (split_src / 1.85) + ((src_dur - split_src) / 0.52)
    elif fx_key == "speed_ramp_out":
        # Silky slow-mo (first 68% at 0.55x) -> energetic fast whip-out (last 32% at 1.95x)
        split_src = max(0.4, src_dur * 0.68)
        target_dur = (split_src / 0.55) + ((src_dur - split_src) / 1.95)
    else:
        target_dur = src_dur * (100.0 / speed)

    if os.path.isfile(out_mp4) and os.path.getsize(out_mp4) > MIN_RENDER_BYTES:
        return {
            "file_path": out_mp4,
            "in_seconds": 0.0,
            "out_seconds": round(target_dur, 3),
            "duration": round(target_dur, 3),
            "fps": fps_val,
            "cached": True,
        }

    # Build clean FFmpeg filtergraph
    base_scale = ("scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1,format=yuv420p" if keep_src else
                  f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,format=yuv420p")
    color_f = build_color_filter(source_path, (in_seconds + out_seconds) * 0.5, color_key)

    pre_filters = [base_scale]
    if color_f:
        pre_filters.append(color_f)

    # Retime / Slow-Motion / Fast-Motion / Speed-Ramp stage
    if fx_key == "speed_ramp":
        split_src = min(src_dur * 0.32, 0.9)
        pre_filters.append(
            f"setpts='if(lt(T\\,{split_src:.3f})\\,PTS/1.85\\,{split_src/1.85:.4f}/TB+(PTS-{split_src:.3f}/TB)/0.52)'"
        )
        pre_filters.append(f"fps={fps_val:.3f}")
        if src_fps < 45.0:
            pre_filters.append("tblend=all_mode=average,framestep=1")
    elif fx_key == "speed_ramp_out":
        split_src = max(0.4, src_dur * 0.68)
        pre_filters.append(
            f"setpts='if(lt(T\\,{split_src:.3f})\\,PTS/0.55\\,{split_src/0.55:.4f}/TB+(PTS-{split_src:.3f}/TB)/1.95)'"
        )
        pre_filters.append(f"fps={fps_val:.3f}")
        if src_fps < 45.0:
            pre_filters.append("tblend=all_mode=average,framestep=1")
    elif speed != 100:
        pre_filters.append(f"setpts=PTS*{100.0 / speed:.4f}")
        pre_filters.append(f"fps={fps_val:.3f}")
        # Smooth motion-blended slow motion when slowing down standard 24-30fps clips
        if speed < 90 and src_fps < 45.0:
            pre_filters.append("tblend=all_mode=average,framestep=1")
    else:
        pre_filters.append(f"fps={fps_val:.3f}")
    pre_chain = ",".join(pre_filters)

    # Visual cinema FX stage (every FFmpeg expression comma is properly escaped for filtergraph parsing)
    filter_complex = ""
    if fx_key == "slow_push_in":
        n_f = max(2, int(round(target_dur * fps_val)))
        filter_complex = (
            f"[0:v]{pre_chain},"
            f"zoompan=z='1+0.075*on/{n_f}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={w}x{h}:fps={fps_val:.3f}[vout]"
        )
    elif fx_key == "slow_zoom_out":
        n_f = max(2, int(round(target_dur * fps_val)))
        filter_complex = (
            f"[0:v]{pre_chain},"
            f"zoompan=z='1.075-0.075*on/{n_f}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={w}x{h}:fps={fps_val:.3f}[vout]"
        )
    elif fx_key == "beat_pulse":
        # Subtle rhythmic 1.0 -> 1.045 zoom pulse + warm brightness pop synced to beat_offsets (or entry)
        b_times = beats_norm if beats_norm else [0.08]
        pulse_t = "+".join(f"exp(-pow((t-{bt:.2f})/0.13\\,2))" for bt in b_times[:4])
        pulse_on = "+".join(f"exp(-pow(((on/{fps_val:.3f})-{bt:.2f})/0.13\\,2))" for bt in b_times[:4])
        filter_complex = (
            f"[0:v]{pre_chain},"
            f"zoompan=z='1+0.045*min(1\\,{pulse_on})':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={w}x{h}:fps={fps_val:.3f},"
            f"eq=brightness='0.055*min(1\\,{pulse_t})':eval=frame[vout]"
        )
    elif fx_key == "shutter_flash":
        # Crisp 3-frame white camera-flash pop at clip entry (and first beat if present)
        b_times = [0.02] + [bt for bt in beats_norm if bt > 0.35][:2]
        flash_terms = "+".join(f"exp(-pow((t-{bt:.2f})/0.055\\,2))" for bt in b_times)
        filter_complex = (
            f"[0:v]{pre_chain},"
            f"eq=brightness='0.34*min(1\\,{flash_terms})':contrast='1+0.12*min(1\\,{flash_terms})':eval=frame[vout]"
        )
    elif fx_key in ("dreamy_halation", "warm_glow"):
        # Authentic Pro-Mist film halation: extract bright highlights, blur softly, screen-blend gently!
        strength = "0.24" if fx_key == "dreamy_halation" else "0.18"
        filter_complex = (
            f"[0:v]{pre_chain},split=2[base][hi];"
            f"[hi]{_glow(w, h, 'eq=brightness=-0.12:contrast=1.35:saturation=1.25', 18)}[glow];"
            f"[base][glow]blend=all_mode=screen:all_opacity={strength}[vout]"
        )
    elif fx_key in ("golden_leak", "film_burn"):
        # Warm golden wedding light-leak / 35mm analog film burn bloom sweep at entry & exit
        r_gain = "0.24" if fx_key == "film_burn" else "0.17"
        g_gain = "0.09" if fx_key == "film_burn" else "0.11"
        warm = f"eq=brightness=0.12:saturation=1.45,colorbalance=rm={r_gain}:gm={g_gain}:bm=-0.06:rh={r_gain}:gh={g_gain}"
        filter_complex = (
            f"[0:v]{pre_chain},split=2[base][leak];"
            f"[leak]{_glow(w, h, warm, 24)}[warm];"
            f"[base]sendcmd=c='{_leak_commands(target_dur, fps_val)}'[timed];"
            f"[timed][warm]blend@leak=all_mode=screen:all_opacity=0[vout]"
        )
    else:
        # Clean color-balanced / speed-ramped render
        filter_complex = f"[0:v]{pre_chain}[vout]"

    cmd = [
        ffmpeg_path(), "-v", "error", "-y",
        "-ss", f"{max(0.0, float(in_seconds)):.3f}",
        "-t", f"{src_dur:.3f}",
        "-i", source_path,
        "-filter_complex", filter_complex,
        "-map", "[vout]",
    ]
    if keep_audio and fx_key not in ("speed_ramp", "speed_ramp_out", "cinematic_slowmo", "fast_motion") and speed == 100:
        cmd += ["-map", "0:a?", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    else:
        cmd += ["-an"]

    out_w, out_h = _source_size(source_path) if keep_src else (w, h)
    limit = machine.render_timeout(target_dur, out_w, out_h)
    tmp_mp4 = f"{out_mp4[:-4]}.{uuid.uuid4().hex[:8]}.part.mp4"      # a stopped render never looks like a finished one
    try:
        for name, enc in machine.encoders(out_w, out_h, fps_val):
            try:
                code, said = machine.run_ffmpeg(
                    cmd + enc + ["-movflags", "+faststart", "-t", f"{max(0.25, target_dur):.3f}", tmp_mp4], limit)
                if code == 0 and os.path.isfile(tmp_mp4) and os.path.getsize(tmp_mp4) >= MIN_RENDER_BYTES:
                    os.replace(tmp_mp4, out_mp4)
                    return {
                        "file_path": out_mp4,
                        "in_seconds": 0.0,
                        "out_seconds": round(target_dur, 3),
                        "duration": round(target_dur, 3),
                        "fps": fps_val,
                        "cached": False,
                    }
            except Exception as e:
                said = str(e)
            if name == "hardware":
                machine.hardware_failed()
            logger.warning(f"FX render ({fx_key}, {name}) failed for {os.path.basename(source_path)}: {said[:240]}")
        return None
    finally:
        try:
            os.remove(tmp_mp4)
        except OSError:
            pass


def render_timeline_fx_batch(
    entries: List[Dict[str, Any]],
    out_dir: str,
    color_preset: str = "auto_wedding",
    aspect: str = "16:9",
    fps: float = 25.0,
    beat_times: Optional[List[float]] = None,
    render_all_color_balance: bool = False,
    max_workers: int = 0,
    keep_source_size: bool = False,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> int:
    """Renders FX-styled (and optionally color-balanced) cuts in parallel, updating each entry
    in-place to point to its rendered subclip while preserving `source_file_path` metadata.
    Returns count of entries enhanced. max_workers 0: as many as suit this computer. `on_progress(done, total)` is
    called after every cut and may raise to stop: the cuts still waiting are then not made."""
    beats = [float(b) for b in (beat_times or [])]
    tasks: List[Tuple[int, Dict[str, Any], List[float]]] = []

    for idx, e in enumerate(entries):
        if e.get("is_still"):
            continue
        fx = str(e.get("fx") or "none").strip().lower()
        spd = int(e.get("speed_percent") or 100)
        need_fx = (fx in SUPPORTED_FX and fx != "none") or (spd != 100)
        need_color = bool(render_all_color_balance and color_preset and color_preset != "none")
        if not (need_fx or need_color):
            continue
        t0 = float(e.get("timeline_start") or 0.0)
        t1 = float(e.get("timeline_end") or (t0 + float(e.get("duration") or 0.0)))
        rel_beats = [round(b - t0, 3) for b in beats if t0 - 0.05 <= b <= t1 + 0.05]
        tasks.append((idx, e, rel_beats))

    if not tasks:
        return 0

    rendered = 0
    if not max_workers:
        biggest = max((w * h for w, h in {_source_size(str(e.get("file_path") or "")) for _, e, _ in tasks}), default=0) \
            if keep_source_size else 0
        max_workers = machine.render_workers(biggest or 1920 * 1080)
    pool = ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(tasks))))
    try:
        fut_map = {
            pool.submit(
                render_fx_subclip,
                source_path=str(e.get("file_path") or ""),
                in_seconds=float(e.get("in_seconds") or 0.0),
                out_seconds=float(e.get("out_seconds") or 0.0),
                out_dir=out_dir,
                fx=str(e.get("fx") or "none"),
                color_preset=color_preset,
                aspect=aspect,
                fps=fps,
                speed_percent=int(e.get("speed_percent") or 100),
                native_fps=float(e.get("native_fps") or 0.0),
                beat_offsets=rel_beats,
                keep_audio=bool(e.get("keep_audio") or e.get("duck_music")),
                keep_source_size=keep_source_size,
            ): (idx, e)
            for idx, e, rel_beats in tasks
        }
        for n, fut in enumerate(as_completed(fut_map), 1):
            idx, e = fut_map[fut]
            try:
                res = fut.result()
                if res and os.path.isfile(res["file_path"]):
                    e["source_file_path"] = e.get("file_path")
                    e["file_path"] = res["file_path"]
                    e["clip_name"] = os.path.basename(res["file_path"])
                    e["native_fps"] = res["fps"]
                    e["in_seconds"] = 0.0
                    e["out_seconds"] = res["out_seconds"]
                    e["in_frame"] = 0
                    e["out_frame"] = max(1, int(round(res["out_seconds"] * res["fps"])))
                    e["duration"] = res["duration"]
                    # Speed is already baked into the rendered FX subclip; preserve requested_speed_percent for timeline inspection
                    e["requested_speed_percent"] = int(e.get("speed_percent") or 100)
                    e["speed"] = 1.0
                    e["speed_percent"] = 100
                    e["fx_rendered"] = True
                    rendered += 1
            except Exception as exc:
                logger.warning(f"Parallel FX render skipped for cut {idx}: {exc}")
            if on_progress:
                on_progress(n, len(tasks))
    finally:
        pool.shutdown(wait=True, cancel_futures=True)

    # Recalculate contiguous timeline_start / timeline_end after any speed-ramp duration shift
    if rendered:
        cursor = 0.0
        for e in entries:
            d = float(e.get("duration") or 0.0)
            e["timeline_start"] = round(cursor, 3)
            e["timeline_end"] = round(cursor + d, 3)
            cursor += d
    return rendered
