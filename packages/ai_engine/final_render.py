"""
AI Video Flow - Final video render ("finish it here")

Turns an edit plan into a finished MP4 on this computer, for editors who do not want to open an editing
program: every cut at the plan's exact length and place, slow / fast motion, colour balance, real
overlapping transitions, face-centred framing for 9:16, the song with smooth ducking under vows, the vows'
own sound, the SFX track, voiceover, a fade at the end and a loudness of -14 LUFS.

Why a separate module: cinematic_fx renders single styled sub-clips for the editors; nothing else assembles
a whole film. The footage is only read. Pieces are cached, so a second render (or a preview before the
final) is fast.

The plan's clock is kept exactly: piece lengths come from rounding absolute timeline times to frames, so the
sum of all pieces is the plan's length and the music stays in sync.
"""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("ai_video_flow.final_render")

STILL_EXTS = {".psd", ".psb", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"}
XFADE = {"cross_dissolve": "fade", "dip_white": "fadewhite", "dip_black": "fadeblack", "whip_pan": "hblur",
         "light_leak": "fadewhite", "zoom_punch": "zoomin", "film_burn": "fadewhite"}
GROUP = 40            # so many cuts' own sounds are mixed in one ffmpeg run
QUALITIES = {
    # name: (scale of the 1080-class frame, x264 preset, crf)
    "preview": (1 / 3.0, "ultrafast", 30),
    "final": (1.0, "veryfast", 18),
    "4k": (2.0, "veryfast", 17),
}
DUCK_GAIN = 0.126          # -18 dB under vows / speech
DUCK_RAMP = 0.35           # seconds to glide down and back up
LOUDNESS = "loudnorm=I=-14:TP=-1.5:LRA=11"


class RenderError(RuntimeError):
    pass


def _ffmpeg() -> str:
    from packages.ai_engine.audio_io import ffmpeg_path
    return ffmpeg_path()


def _run(cmd: List[str], timeout: int = 900) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode != 0:
        raise RenderError((proc.stderr or "ffmpeg failed").strip()[-400:])


_HDR: Dict[str, bool] = {}
TONEMAP = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
           "zscale=t=bt709:m=bt709:r=tv")


def is_hdr(path: str) -> bool:
    """HLG / PQ footage (iPhone HDR, some Sony / Canon modes) must be tone-mapped or it looks washed out."""
    if path not in _HDR:
        try:
            p = subprocess.run([_ffmpeg(), "-hide_banner", "-i", path], capture_output=True, text=True, timeout=30,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            line = next((l for l in p.stderr.splitlines() if "Video:" in l), "")
            _HDR[path] = "arib-std-b67" in line or "smpte2084" in line
        except Exception:
            _HDR[path] = False
    return _HDR[path]


def frame_size(aspect: str, quality: str = "final") -> Tuple[int, int]:
    from packages.ai_engine.cinematic_fx import _target_dims
    w, h = _target_dims(aspect)
    k = QUALITIES.get(quality, QUALITIES["final"])[0]
    return max(2, int(round(w * k / 2)) * 2), max(2, int(round(h * k / 2)) * 2)


def _entry_source(e: Dict[str, Any]) -> Tuple[float, float, float]:
    """(source in seconds, speed, source fps) of a cut."""
    speed = float(e.get("speed", 1.0) or 1.0)
    dur = float(e.get("duration") or 0)
    fps = float(e.get("native_fps") or 0)
    if fps <= 0 and dur > 0 and e.get("out_frame") is not None:
        fps = (int(e["out_frame"]) - int(e.get("in_frame", 0))) / (dur * speed)
    fps = fps if fps > 0 else 25.0
    a = float(e["in_seconds"]) if e.get("in_seconds") is not None else int(e.get("in_frame", 0)) / fps
    return a, speed, fps


def _focus(e: Dict[str, Any], clip: Optional[Dict[str, Any]]) -> Tuple[float, float]:
    """Where the main face is (fractions of the frame): the crop keeps it in the picture."""
    r = e.get("reframe") or {}
    if r.get("x") is not None:
        return float(r["x"]), float(r.get("y", 0.5))
    boxes = ((clip or {}).get("faces") or {}).get("boxes") or []
    if boxes:
        x, y, w, h = boxes[0]
        return min(1.0, max(0.0, x + w / 2)), min(1.0, max(0.0, y + h / 2))
    return 0.5, 0.5


def _lut_filter(lut: str) -> str:
    """lut3d with a path ffmpeg's filter parser accepts on macOS and Windows (C:\\... has a colon)."""
    p = os.path.abspath(lut).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    return f"lut3d=file='{p}'"


def _chain(e: Dict[str, Any], clip: Optional[Dict[str, Any]], t0: float, t1: float, n_frames: int, w: int, h: int,
           fps: float, color: str, clip_seconds: float, tag: str = "p", lut: str = "", fades: str = "") -> Tuple[List[str], str]:
    """ffmpeg input arguments and a filter chain for the part [t0, t1] of a cut (seconds from the cut's
    start on the timeline; may reach a little outside the cut for transition handles: missing source is
    filled by holding the edge frame)."""
    from packages.ai_engine import cinematic_fx
    path = e["file_path"]
    length = n_frames / fps
    cx, cy = _focus(e, clip)
    cover = (f"scale={w}:{h}:force_original_aspect_ratio=increase,"
             f"crop={w}:{h}:'min(max({cx:.4f}*iw-{w}/2\\,0)\\,iw-{w})':'min(max({cy:.4f}*ih-{h}/2\\,0)\\,ih-{h})',setsar=1")
    try:
        from packages.ai_engine.fcp_xml import media_info
        mi = media_info(path)
        sw, sh = int(mi.get("width") or 0), int(mi.get("height") or 0)
    except Exception:
        sw, sh = 0, 0
    if sw and sh and sh > sw * 1.2 and w >= h:
        # an upright phone clip in a wide / square film: show all of it over a soft blurred copy of itself
        cover = (f"split=2[{tag}a][{tag}b];[{tag}a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                 f"gblur=sigma=28,eq=brightness=-0.10[{tag}bg];[{tag}b]scale=-2:{h}[{tag}fg];"
                 f"[{tag}bg][{tag}fg]overlay=(W-w)/2:0,setsar=1")
    if e.get("is_still") or os.path.splitext(path)[1].lower() in STILL_EXTS:
        frames_total = max(2, int(round(float(e.get("duration") or length) * fps)))
        first = max(0, int(round(t0 * fps)))
        zoom = (f"zoompan=z='1+0.06*(on+{first})/{frames_total}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={w}x{h}:fps={fps:.3f}")
        return (["-loop", "1", "-framerate", f"{fps:.3f}", "-t", f"{length + 0.5:.3f}", "-i", path],
                f"{cover},{zoom}{fades},format=yuv420p")
    src_in, speed, _ = _entry_source(e)
    s0, s1 = src_in + t0 * speed, src_in + t1 * speed
    limit = clip_seconds if clip_seconds > 0 else max(s1, 0.1)
    c0, c1 = min(max(s0, 0.0), max(0.0, limit - 0.04)), min(max(s1, 0.04), limit)
    if c1 - c0 < 0.04:
        c1 = min(limit, c0 + 0.04)
    pad_start = max(0.0, (c0 - s0) / speed)
    pad_stop = max(0.0, length - pad_start - (c1 - c0) / speed) + 0.2
    filters = [f"setpts=(PTS-STARTPTS)/{speed:.5f}", f"fps={fps:.3f}", cover]
    if is_hdr(path):
        filters.append(TONEMAP)
    if color and color != "none" and not (e.get("fx_rendered") and e.get("baked") != "speed"):
        cf = cinematic_fx.build_color_filter(path, (c0 + c1) / 2, color)
        if cf:
            filters.append(cf)
    if lut and os.path.isfile(lut) and not (e.get("fx_rendered") and e.get("baked") != "speed"):
        filters.append(_lut_filter(lut))                  # the look taken from the reference video
    filters.append(f"tpad=start_mode=clone:start_duration={pad_start:.3f}:stop_mode=clone:stop_duration={pad_stop:.3f}")
    if fades:
        filters.append(fades.lstrip(","))
    filters.append("format=yuv420p")
    return ["-ss", f"{c0:.3f}", "-t", f"{max(0.04, c1 - c0):.3f}", "-i", path], ",".join(filters)


def _encode_args(fps: float, quality: str, n_frames: int) -> List[str]:
    _, preset, crf = QUALITIES.get(quality, QUALITIES["final"])
    # every piece carries the same Rec.709 tags and stream settings, so the pieces join without re-encoding
    return ["-an", "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p", "-r", f"{fps:.3f}",
            "-profile:v", "high", "-level", "5.1", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-color_range", "tv", "-video_track_timescale", "90000", "-frames:v", str(int(n_frames)), "-movflags", "+faststart"]


def _resolve_fx(entries: List[Dict[str, Any]], work: str, color: str, aspect: str, fps: float) -> None:
    """Cuts with a film effect that were not rendered for an editor yet are rendered once here (effect,
    colour and speed baked) and then treated like any other source."""
    from packages.ai_engine import cinematic_fx
    for e in entries:
        fx = str(e.get("fx") or "none").lower()
        if fx in ("", "none") or e.get("fx_rendered") or e.get("is_still"):
            continue
        a, speed, src_fps = _entry_source(e)
        b = float(e["out_seconds"]) if e.get("out_seconds") is not None else a + float(e.get("duration") or 0) * speed
        res = cinematic_fx.render_fx_subclip(e["file_path"], a, b, os.path.join(work, "fx"), fx=fx, color_preset=color,
                                             aspect=aspect, fps=fps, speed_percent=int(round(speed * 100)), native_fps=src_fps)
        if res and os.path.isfile(res["file_path"]):
            e["_fx_source"] = e["file_path"]
            e.update(file_path=res["file_path"], in_seconds=0.0, out_seconds=res["out_seconds"], in_frame=0,
                     native_fps=res["fps"], speed=1.0, speed_percent=100, fx_rendered=True)


def _duck_expression(regions: List[Dict[str, Any]]) -> str:
    """Music gain over time: glide down to -18 dB before each vows cut and back up after it."""
    expr = "1"
    for r in sorted(regions, key=lambda r: r["start"], reverse=True):
        a, b = float(r["start"]), float(r["end"])
        g = DUCK_GAIN
        down = f"1-(1-{g})*(t-{a - DUCK_RAMP:.3f})/{DUCK_RAMP}"
        up = f"{g}+(1-{g})*(t-{b:.3f})/{DUCK_RAMP}"
        expr = (f"if(between(t\\,{a - DUCK_RAMP:.3f}\\,{a:.3f})\\,{down}\\,if(between(t\\,{a:.3f}\\,{b:.3f})\\,{g}\\,"
                f"if(between(t\\,{b:.3f}\\,{b + DUCK_RAMP:.3f})\\,{up}\\,{expr})))")
    return expr


def render_plan(plan: Dict[str, Any], out_path: str, work_dir: str, clips: Optional[List[Dict[str, Any]]] = None,
                quality: str = "final", on_progress: Optional[Callable[[int, str], None]] = None,
                max_workers: int = 0, lut_path: Optional[str] = None) -> Dict[str, Any]:
    """Renders `plan` to `out_path` (MP4, H.264 + AAC). `clips` = the analysed clips (for face framing and
    clip lengths). Returns {"path", "duration", "width", "height", "fps", "cuts", "transitions", "audio"}."""
    from packages.ai_engine import machine
    from packages.ai_engine.fcp_xml import media_info
    if plan.get("tracks") and plan.get("film_clips"):      # several cameras of one talk: the film with switched angles
        plan = {**plan, "tracks": None, "clips": plan["film_clips"]}
    if plan.get("tracks"):
        raise RenderError("A multi-camera track layout is made for the editing program, not for a finished video.")
    entries = [dict(e) for e in (plan.get("clips") or []) if e.get("file_path") and float(e.get("duration") or 0) > 0]
    if not entries:
        raise RenderError("This timeline has no cuts to render.")
    for e in entries:
        if not os.path.isfile(e["file_path"]):
            raise RenderError(f"Footage not found (is the drive connected?): {e['file_path']}")
    fps = float(plan.get("fps") or 25.0)
    aspect = str(plan.get("aspect_ratio") or "16:9")
    w, h = frame_size(aspect, quality)
    color = str(plan.get("color_balance") or "auto_wedding")
    lut = str(lut_path or "")
    by_path = {c.get("file_path"): c for c in (clips or [])}
    os.makedirs(work_dir, exist_ok=True)
    cache = os.path.join(work_dir, "pieces", quality)
    os.makedirs(cache, exist_ok=True)
    say = on_progress or (lambda pct, msg: None)

    say(2, "Preparing effects…")
    _resolve_fx(entries, work_dir, color, aspect, fps)

    # timeline (seconds) -> frame, on the plan's own clock
    def F(t: float) -> int:
        return int(round(t * fps))

    starts = [float(e["timeline_start"]) for e in entries]
    ends = [float(e["timeline_end"]) for e in entries]
    total = ends[-1]
    # transition half-lengths at each boundary i (between cut i-1 and i)
    half = [0.0] * (len(entries) + 1)
    kinds: Dict[int, str] = {}
    for i in range(1, len(entries)):
        kind = str(entries[i].get("transition") or "cut").lower()
        if kind not in XFADE:
            continue
        d = float(entries[i].get("transition_duration") or 0.4)
        hd = min(d / 2, (ends[i - 1] - starts[i - 1]) / 2 - 0.08, (ends[i] - starts[i]) / 2 - 0.08)
        if hd >= 2.0 / fps:
            half[i] = round(hd, 3)
            kinds[i] = XFADE[kind]

    def clip_len(e: Dict[str, Any]) -> float:
        c = by_path.get(e["file_path"]) or {}
        d = float(c.get("duration") or 0)
        if d <= 0 and not e.get("is_still"):
            d = float(media_info(e["file_path"]).get("duration") or 0)
        return d

    jobs: List[Tuple[str, List[str]]] = []      # (output piece, ffmpeg command)
    order: List[str] = []
    ff = _ffmpeg()

    def piece_path(tag: str, sig: str) -> str:
        return os.path.join(cache, f"{tag}_{hashlib.sha1(sig.encode('utf-8')).hexdigest()[:16]}.mp4")

    for i, e in enumerate(entries):
        if i in kinds:      # the transition clip into cut i
            hd = half[i]
            n = F(starts[i] + hd) - F(starts[i] - hd)
            prev = entries[i - 1]
            dprev = ends[i - 1] - starts[i - 1]
            in_a, fa = _chain(prev, by_path.get(prev["file_path"]), dprev - hd, dprev + hd, n, w, h, fps, color, clip_len(prev), "x", lut)
            in_b, fb = _chain(e, by_path.get(e["file_path"]), -hd, hd, n, w, h, fps, color, clip_len(e), "y", lut)
            sig = f"T|{kinds[i]}|{in_a}|{fa}|{in_b}|{fb}|{n}|{w}x{h}|{fps}|{quality}"
            out = piece_path(f"t{i:03d}", sig)
            # both inputs run a few frames past the transition (xfade yields nothing when an input is exactly
            # as long as the transition); the output is cut to n frames by the encoder
            fc = (f"[0:v]{fa}[a];[1:v]{fb}[b];"
                  f"[a][b]xfade=transition={kinds[i]}:duration={n / fps:.4f}:offset=0,format=yuv420p[v]")
            jobs.append((out, [ff, "-v", "error", "-y", *in_a, *in_b, "-filter_complex", fc, "-map", "[v]",
                               *_encode_args(fps, quality, n), out]))
            order.append(out)
        t0, t1 = half[i], (ends[i] - starts[i]) - half[i + 1]
        n = F(ends[i] - half[i + 1]) - F(starts[i] + half[i])
        if n <= 0:
            continue
        # a film opens from black and closes to black with the music's fade; a reel opens on its picture (the first
        # frame is the hook, and the cover in the gallery)
        fades = ""
        if i == 0 and plan.get("open_from_black", w > h):
            fades += f",fade=t=in:st=0:d={min(0.4, n / fps / 2):.3f}"
        if i == len(entries) - 1:
            fo = min(max(0.6, float((plan.get("music_out") or {}).get("fade_seconds") or 1.0)), n / fps * 0.8)
            fades += f",fade=t=out:st={max(0.0, n / fps - fo):.3f}:d={fo:.3f}"
        ins, f = _chain(e, by_path.get(e["file_path"]), t0, t1, n, w, h, fps, color, clip_len(e), "p", lut, fades)
        sig = f"B|{ins}|{f}|{n}|{w}x{h}|{fps}|{quality}"
        out = piece_path(f"c{i:03d}", sig)
        jobs.append((out, [ff, "-v", "error", "-y", *ins, "-vf", f, *_encode_args(fps, quality, n), out]))
        order.append(out)

    todo = [(o, c) for o, c in jobs if not (os.path.isfile(o) and os.path.getsize(o) > 300)]
    done = [0]

    def work(job: Tuple[str, List[str]]) -> None:
        out, cmd = job
        tmp = out + ".part.mp4"
        cmd = cmd[:-1] + [tmp]
        _run(cmd, timeout=3600)       # one long 4K cut on a slow laptop
        os.replace(tmp, out)
        done[0] += 1
        say(5 + int(70 * done[0] / max(1, len(todo))), f"Rendering cuts {done[0]}/{len(todo)}")

    if todo:
        with ThreadPoolExecutor(max_workers=max(1, min(max_workers or machine.render_workers(w * h), len(todo)))) as pool:
            try:
                for fut in [pool.submit(work, j) for j in todo]:
                    fut.result()
            except BaseException:                       # an error or Stop: the cuts still waiting are not made
                pool.shutdown(wait=False, cancel_futures=True)
                raise

    say(78, "Joining the film…")
    lst = os.path.join(work_dir, f"join_{hashlib.sha1(out_path.encode('utf-8')).hexdigest()[:10]}.txt")
    with open(lst, "w", encoding="utf-8") as f:
        for p in order:
            f.write("file '" + p.replace("'", "'\\''") + "'\n")
    silent = os.path.join(work_dir, f"video_{hashlib.sha1(out_path.encode('utf-8')).hexdigest()[:10]}.mp4")
    _run([ff, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", "-movflags", "+faststart", silent])

    say(84, "Mixing the sound…")
    audio_info = _mix_audio(plan, entries, total, work_dir, out_path, by_path)

    say(94, "Finishing…")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    tmp_out = out_path + ".part.mp4"
    _run([ff, "-v", "error", "-y", "-i", silent, "-i", audio_info["file"], "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
          "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-t", f"{total:.3f}", "-movflags", "+faststart", tmp_out])
    os.replace(tmp_out, out_path)
    for junk in (lst, silent, audio_info["file"]):
        try:
            os.remove(junk)
        except OSError:
            pass
    say(100, "Done")
    return {"path": out_path, "duration": round(total, 2), "width": w, "height": h, "fps": fps, "cuts": len(entries),
            "transitions": len(kinds), "quality": quality,
            "audio": {k: v for k, v in audio_info.items() if k != "file"}}


def _mix_audio(plan: Dict[str, Any], entries: List[Dict[str, Any]], total: float, work_dir: str, out_path: str,
               by_path: Dict[str, Any]) -> Dict[str, Any]:
    """One WAV for the whole film: song (ducked under vows, faded at the end), the vows' own sound, the SFX
    track and the voiceover, normalised to -14 LUFS. Without a song the cuts keep their own sound."""
    from packages.ai_engine.fcp_xml import media_info
    ff = _ffmpeg()
    wav = os.path.join(work_dir, f"mix_{hashlib.sha1(out_path.encode('utf-8')).hexdigest()[:10]}.wav")
    inputs: List[str] = []
    parts: List[str] = []
    labels: List[str] = []
    info = {"music": False, "vows": 0, "sfx": False, "voiceover": False, "camera_sound": 0}

    def add(args: List[str], chain: str) -> None:
        idx = len(labels)
        inputs.extend(args)
        parts.append(f"[{idx}:a]{chain},aresample=48000,aformat=channel_layouts=stereo[a{idx}]")
        labels.append(f"[a{idx}]")

    song = plan.get("audio") or ""
    if song and os.path.isfile(song):
        regions = plan.get("duck_regions") or [{"start": e["timeline_start"], "end": e["timeline_end"]}
                                                 for e in entries if e.get("duck_music")]
        out = plan.get("music_out") or {}
        fade = float(out.get("fade_seconds", 2.0)) if out else 2.0
        chain = f"atrim=0:{total:.3f},asetpts=PTS-STARTPTS"
        if regions:
            chain += f",volume='{_duck_expression(regions)}':eval=frame"
        if fade > 0.05:
            chain += f",afade=t=out:st={max(0.0, total - fade):.3f}:d={fade:.3f}"
        add(["-i", song], chain)
        info["music"] = True
    with_song = info["music"]
    own_sound: List[Tuple[int, List[str], str]] = []      # (starts at ms, ffmpeg input, filter chain without the delay)
    for e in entries:
        own = bool(e.get("keep_audio") or e.get("duck_music"))
        if (not own and with_song) or e.get("is_still"):
            continue                       # under a song only vows / speech keep their sound
        src = e.get("sound_file") or e["file_path"]      # another angle keeps the main camera's sound
        if not media_info(src).get("audio"):
            continue
        a, speed, _ = _entry_source(e)
        if e.get("sound_file"):
            a = float(e.get("sound_in") or 0.0)
        if abs(speed - 1.0) > 0.01:
            continue                       # retimed cuts have no usable sound
        dur = float(e["duration"])
        ms = int(round(float(e["timeline_start"]) * 1000))
        own_sound.append((ms, ["-ss", f"{max(0.0, a):.3f}", "-t", f"{dur:.3f}", "-i", src],
                          f"afade=t=in:st=0:d=0.04,afade=t=out:st={max(0.0, dur - 0.06):.3f}:d=0.06"))
        info["vows" if own else "camera_sound"] += 1
    group_files: List[str] = []
    if len(own_sound) <= GROUP:
        for ms, args, chain in own_sound:
            add(args, f"{chain},adelay={ms}|{ms}")
    else:
        # A podcast has hundreds of cuts; that many open files is more than a computer allows. Neighbouring
        # cuts are first put together into one sound file each.
        for g in range(0, len(own_sound), GROUP):
            group = own_sound[g:g + GROUP]
            t0 = group[0][0]
            tmp = f"{os.path.splitext(wav)[0]}_g{g // GROUP:03d}.wav"
            args = [x for _, a_, _ in group for x in a_]
            fc = ";".join(f"[{i}:a]{ch},aresample=48000,aformat=channel_layouts=stereo,adelay={ms - t0}|{ms - t0}[a{i}]"
                          for i, (ms, _, ch) in enumerate(group))
            fc += ";" + "".join(f"[a{i}]" for i in range(len(group))) + f"amix=inputs={len(group)}:normalize=0:duration=longest[out]"
            _run([ff, "-v", "error", "-y", *args, "-filter_complex", fc, "-map", "[out]", "-ar", "48000", "-ac", "2", tmp])
            group_files.append(tmp)
            add(["-i", tmp], f"adelay={t0}|{t0}")
    sfx = plan.get("sfx_track") or ""
    if sfx and os.path.isfile(sfx):
        add(["-i", sfx], f"atrim=0:{total:.3f},volume=0.9")
        info["sfx"] = True
    vo = plan.get("voiceover") or ""
    if vo and os.path.isfile(vo):
        add(["-i", vo], "volume=1.0,adelay=1000|1000")
        info["voiceover"] = True

    if not labels:
        _run([ff, "-v", "error", "-y", "-f", "lavfi", "-t", f"{total:.3f}", "-i", "anullsrc=r=48000:cl=stereo", wav])
    else:
        mix = "".join(labels) + (f"amix=inputs={len(labels)}:normalize=0:duration=longest," if len(labels) > 1 else "anull,")
        fc = ";".join(parts) + ";" + mix + f"{LOUDNESS},apad=whole_dur={total:.3f},atrim=0:{total:.3f}[out]"
        _run([ff, "-v", "error", "-y", *inputs, "-filter_complex", fc, "-map", "[out]", "-ar", "48000", "-ac", "2", wav])
    for tmp in group_files:
        try:
            os.remove(tmp)
        except OSError:
            pass
    info["file"] = wav
    return info
