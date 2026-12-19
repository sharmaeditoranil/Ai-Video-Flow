"""
AI Video Flow - multi-track FCP 7 XML (xmeml v4) for Premiere Pro and EDIUS

Writes one video track (and a matching camera-audio track) per camera, each clip at its synced
position, so the same moment from every camera sits on top of each other.
"""

import os
import re
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Dict, List


def _rate(parent: ET.Element, fps: int) -> None:
    r = ET.SubElement(parent, "rate")
    ET.SubElement(r, "timebase").text = str(fps)
    ET.SubElement(r, "ntsc").text = "FALSE"


def _pathurl(path: str) -> str:
    norm = os.path.abspath(path).replace("\\", "/").lstrip("/")
    return "file://localhost/" + urllib.parse.quote(norm, safe="/:")


def _url_path(url: str) -> str:
    p = urllib.parse.unquote(url[len("file://localhost"):] if url.startswith("file://localhost") else url)
    return p.lstrip("/") if re.match(r"^/[A-Za-z]:/", p) else p  # Windows: /C:/... -> C:/...


_INFO: Dict[str, Dict[str, Any]] = {}


def media_info(path: str) -> Dict[str, Any]:
    """Duration, picture size, frame rate and audio layout of a media file (read with ffmpeg, cached)."""
    if path in _INFO:
        return _INFO[path]
    info: Dict[str, Any] = {"duration": 0.0, "video": False, "width": 1920, "height": 1080, "fps": 25.0,
                            "audio": False, "samplerate": 48000, "channels": 2}
    ext = os.path.splitext(path)[1].lower()
    if ext in {".psd", ".psb", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".svg"}:
        try:
            from PIL import Image
            with Image.open(path) as img:
                w, h = img.size
                info.update(video=True, audio=False, width=w, height=h, fps=25.0, duration=3600.0)
                _INFO[path] = info
                return info
        except Exception:
            info.update(video=True, audio=False, width=1920, height=1080, fps=25.0, duration=3600.0)
            _INFO[path] = info
            return info

    try:
        from packages.ai_engine.audio_io import ffmpeg_path
        err = subprocess.run([ffmpeg_path(), "-hide_banner", "-i", path], capture_output=True, text=True,
                             errors="ignore", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stderr
        m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
        if m:
            info["duration"] = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
        v = re.search(r"Stream #.*?Video: .*?(\d{2,5})x(\d{2,5})(?:.*?([\d.]+) fps)?", err)
        if v:
            info.update(video=True, width=int(v[1]), height=int(v[2]))
            if v[3]:
                info["fps"] = float(v[3])
        a = re.search(r"Stream #.*?Audio: [^,]+, (\d+) Hz, ([^,]+)", err)
        if a:
            layout = a[2].strip()
            n = re.match(r"(\d+) channels", layout)
            info.update(audio=True, samplerate=int(a[1]),
                        channels=1 if layout == "mono" else int(n[1]) if n else 2)
    except Exception:
        pass
    _INFO[path] = info
    return info


def at_timebase(clips: List[Dict[str, Any]], fps: float, sequential: bool = False) -> List[Dict[str, Any]]:
    """Plans count in_frame / out_frame in each camera's own frame rate (what Resolve needs). An XML
    sequence counts every clip in its own timebase, so a 50 fps clip on a 25 fps timeline must be halved -
    otherwise it runs twice as long and from the wrong place in the clip. `sequential`: the clips are laid
    end to end, so lengths are rounded against the running total and the cuts never drift from Resolve's."""
    out = []
    exact = placed = 0.0
    for c in clips:
        path = c.get("file_path") or c.get("path") or ""
        src = float(c.get("native_fps") or 0) or (media_info(path)["fps"] if path else 0) or fps
        c = dict(c)
        if c.get("in_frame") is not None and c.get("out_frame") is not None:
            seconds = (int(c["out_frame"]) - int(c["in_frame"])) / src
            c["in_frame"] = int(round(int(c["in_frame"]) * fps / src))
            spd = int(c.get("speed_percent") or 100)
            planned = (sequential and spd == 100 and not c.get("is_still")
                       and c.get("timeline_start") is not None and c.get("timeline_end") is not None)
            if planned and abs((float(c["timeline_end"]) - float(c["timeline_start"])) - seconds) <= 3.0 / src + 0.02:
                # The plan's clock is the truth: the clip ends on the frame the plan says, so cuts, beats,
                # markers and music ducking never drift (in/out rounding used to add up cut after cut)
                end_f = int(round(float(c["timeline_end"]) * fps))
                length = max(1, end_f - int(placed))
                placed += length
                exact = placed / fps
            elif sequential:
                exact += seconds
                length = max(1, int(round(exact * fps)) - int(placed))
                placed += length
            else:
                length = max(1, int(round(seconds * fps)))
            c["out_frame"] = c["in_frame"] + length
        out.append(c)
    return out


def describe_files(root: ET.Element) -> None:
    """Premiere Pro drops a whole sequence when a <file> does not describe its media, so every
    file definition gets its duration and video/audio characteristics. Clips on audio tracks whose
    file has no sound (e.g. a camera that recorded without audio) are left out for the same reason."""
    silent = set()
    for f in root.iter("file"):
        url = f.findtext("pathurl")
        if url and not media_info(_url_path(url))["audio"] and media_info(_url_path(url))["video"]:
            silent.add(f.get("id"))
    for audio in root.iter("audio"):
        for track in audio.findall("track"):
            for item in track.findall("clipitem"):
                ref = item.find("file")
                if ref is not None and ref.get("id") in silent:
                    track.remove(item)
    max_out_by_fid: Dict[str, int] = {}
    video_fids = set()
    for video in root.iter("video"):
        for item in video.findall(".//clipitem"):
            ref = item.find("file")
            if ref is not None and ref.get("id"):
                fid = ref.get("id")
                video_fids.add(fid)
                try:
                    out_v = int((item.findtext("out") or "0").strip())
                    dur_v = int((item.findtext("duration") or "0").strip())
                    max_out_by_fid[fid] = max(max_out_by_fid.get(fid, 0), out_v, dur_v)
                except ValueError:
                    pass
    for audio in root.iter("audio"):
        for item in audio.findall(".//clipitem"):
            ref = item.find("file")
            if ref is not None and ref.get("id"):
                fid = ref.get("id")
                try:
                    out_v = int((item.findtext("out") or "0").strip())
                    dur_v = int((item.findtext("duration") or "0").strip())
                    max_out_by_fid[fid] = max(max_out_by_fid.get(fid, 0), out_v, dur_v)
                except ValueError:
                    pass

    for f in root.iter("file"):
        url = f.findtext("pathurl")
        if not url or f.find("media") is not None:
            continue
        fid = f.get("id") or ""
        info = media_info(_url_path(url))
        fps = int((f.findtext("rate/timebase") or "").strip() or round(info["fps"]) or 25)
        min_dur = max(1, int(round(info["duration"] * fps)), max_out_by_fid.get(fid, 1))
        dur_el = f.find("duration")
        if dur_el is None:
            ET.SubElement(f, "duration").text = str(min_dur)
        else:
            try:
                if int((dur_el.text or "0").strip()) < min_dur:
                    dur_el.text = str(min_dur)
            except ValueError:
                dur_el.text = str(min_dur)
        media = ET.SubElement(f, "media")
        has_video = bool(info["video"]) or (fid in video_fids)
        if has_video:
            sc = ET.SubElement(ET.SubElement(media, "video"), "samplecharacteristics")
            _rate(sc, fps)
            ET.SubElement(sc, "width").text = str(info["width"])
            ET.SubElement(sc, "height").text = str(info["height"])
            ET.SubElement(sc, "anamorphic").text = "FALSE"
            ET.SubElement(sc, "pixelaspectratio").text = "square"
            ET.SubElement(sc, "fielddominance").text = "none"
        if info["audio"] or not has_video:
            audio = ET.SubElement(media, "audio")
            sc = ET.SubElement(audio, "samplecharacteristics")
            ET.SubElement(sc, "depth").text = "16"
            ET.SubElement(sc, "samplerate").text = str(info["samplerate"])
            ET.SubElement(audio, "channelcount").text = str(info["channels"])


def write_track_sequence(xml_path: str, name: str, tracks: List[List[Dict[str, Any]]], fps: float = 25.0,
                         vertical: bool = False, music_path: str = "", music_seconds: float = 0.0) -> int:
    """`tracks[i]` holds the clips of video track i+1 with timeline_start / in_seconds / out_seconds.
    Returns the number of clips written."""
    fps_i = int(round(fps))
    root = ET.Element("xmeml", version="4")
    seq = ET.SubElement(root, "sequence", id="sequence-1")
    ET.SubElement(seq, "name").text = name
    total = max((c["timeline_end"] for t in tracks for c in t), default=0.0)
    ET.SubElement(seq, "duration").text = str(int(total * fps_i))
    _rate(seq, fps_i)
    media = ET.SubElement(seq, "media")

    video = ET.SubElement(media, "video")
    fmt = ET.SubElement(ET.SubElement(video, "format"), "samplecharacteristics")
    _rate(fmt, fps_i)
    ET.SubElement(fmt, "width").text = "1080" if vertical else "1920"
    ET.SubElement(fmt, "height").text = "1920" if vertical else "1080"
    ET.SubElement(fmt, "pixelaspectratio").text = "square"

    files_written: Dict[str, str] = {}
    count = 0

    def clipitem(track_el: ET.Element, clip: Dict[str, Any], item_id: str, kind: str) -> None:
        start = int(round(clip["timeline_start"] * fps_i))
        src_in = int(round(clip["in_seconds"] * fps_i))
        src_out = max(src_in + 1, int(round(clip["out_seconds"] * fps_i)))
        item = ET.SubElement(track_el, "clipitem", id=item_id)
        ET.SubElement(item, "name").text = os.path.basename(clip["file_path"])
        ET.SubElement(item, "duration").text = str(src_out - src_in)
        _rate(item, fps_i)
        ET.SubElement(item, "start").text = str(start)
        ET.SubElement(item, "end").text = str(start + src_out - src_in)
        ET.SubElement(item, "in").text = str(src_in)
        ET.SubElement(item, "out").text = str(src_out)
        path = clip["file_path"]
        if path in files_written:
            ET.SubElement(item, "file", id=files_written[path])  # reference the file defined earlier
        else:
            fid = f"file-{len(files_written) + 1}"
            files_written[path] = fid
            f = ET.SubElement(item, "file", id=fid)
            ET.SubElement(f, "name").text = os.path.basename(path)
            ET.SubElement(f, "pathurl").text = _pathurl(path)
            _rate(f, fps_i)
        if kind == "audio":
            st = ET.SubElement(item, "sourcetrack")
            ET.SubElement(st, "mediatype").text = "audio"
            ET.SubElement(st, "trackindex").text = "1"

    for ti, track in enumerate(tracks, 1):
        t_el = ET.SubElement(video, "track")
        for ci, clip in enumerate(track, 1):
            clipitem(t_el, clip, f"v{ti}-{ci}", "video")
            count += 1

    audio = ET.SubElement(media, "audio")
    for ti, track in enumerate(tracks, 1):
        t_el = ET.SubElement(audio, "track")
        for ci, clip in enumerate(track, 1):
            clipitem(t_el, clip, f"a{ti}-{ci}", "audio")
    if music_path and music_seconds > 0:
        # The song on its own audio track from 0:00 - the takes above are placed in song time
        clipitem(ET.SubElement(audio, "track"), {"file_path": music_path, "timeline_start": 0.0, "in_seconds": 0.0,
                                                 "out_seconds": music_seconds}, "music-1", "audio")

    _write(root, xml_path)
    return count


def _write(root: ET.Element, xml_path: str) -> None:
    describe_files(root)
    os.makedirs(os.path.dirname(xml_path) or ".", exist_ok=True)
    ET.ElementTree(root).write(xml_path, encoding="UTF-8", xml_declaration=True)
    with open(xml_path, "r+", encoding="utf-8") as fh:  # FCP 7 importers expect the DOCTYPE line
        body = fh.read()
        fh.seek(0)
        fh.write(body.replace("?>", "?>\n<!DOCTYPE xmeml>", 1))


def append_transition_item(
    track_el: ET.Element,
    transition_kind: str,
    cut_frame: int,
    duration_frames: int,
    fps_int: int,
    ntsc_str: str = "FALSE",
) -> bool:
    """Appends an industry-standard FCP7 XML <transitionitem> centered at `cut_frame`.
    Natively imported by Adobe Premiere Pro, Grass Valley EDIUS (7/8/9/X/11 & Dongle), and DaVinci Resolve."""
    k = (transition_kind or "cut").strip().lower()
    if k in ("", "cut", "none"):
        return False
    half = max(2, int(duration_frames) // 2)
    start_f = max(0, int(cut_frame) - half)
    end_f = int(cut_frame) + half
    if k in ("dip_white", "flash", "light_leak", "golden_leak"):
        eff_name, eff_id = "Dip to Color Dissolve", "Dip to Color Dissolve"
        color_rgb = (255, 255, 255) if k in ("dip_white", "flash") else (255, 232, 180)
    elif k in ("dip_black",):
        eff_name, eff_id = "Dip to Color Dissolve", "Dip to Color Dissolve"
        color_rgb = (0, 0, 0)
    else:
        eff_name, eff_id = "Cross Dissolve", "Cross Dissolve"
        color_rgb = None

    tr = ET.SubElement(track_el, "transitionitem")
    r = ET.SubElement(tr, "rate")
    ET.SubElement(r, "timebase").text = str(int(fps_int))
    ET.SubElement(r, "ntsc").text = ntsc_str
    ET.SubElement(tr, "start").text = str(start_f)
    ET.SubElement(tr, "end").text = str(end_f)
    ET.SubElement(tr, "alignment").text = "center"
    eff = ET.SubElement(tr, "effect")
    ET.SubElement(eff, "name").text = eff_name
    ET.SubElement(eff, "effectid").text = eff_id
    ET.SubElement(eff, "effectcategory").text = "Dissolve"
    ET.SubElement(eff, "effecttype").text = "transition"
    ET.SubElement(eff, "mediatype").text = "video"
    if color_rgb is not None:
        param = ET.SubElement(eff, "parameter")
        ET.SubElement(param, "parameterid").text = "color"
        ET.SubElement(param, "name").text = "Color"
        val = ET.SubElement(param, "value")
        ET.SubElement(val, "alpha").text = "255"
        ET.SubElement(val, "red").text = str(color_rgb[0])
        ET.SubElement(val, "green").text = str(color_rgb[1])
        ET.SubElement(val, "blue").text = str(color_rgb[2])
    return True


def add_audio_track(xml_path: str, audio_path: str, seconds: float, start_seconds: float = 0.0,
                    tag: str = "ai-audio") -> bool:
    """Adds `audio_path` (e.g. an AI voiceover or Transition SFX track) on a new audio track of an existing FCP 7 XML sequence."""
    root = ET.parse(xml_path).getroot()
    seq = root.find(".//sequence")  # EDIUS files wrap it in <project><children>
    media = seq.find("media") if seq is not None else None
    if media is None:
        return False
    audio = media.find("audio")
    if audio is None:
        audio = ET.SubElement(media, "audio")
    fps_i = int((seq.findtext("rate/timebase") or "25").strip() or 25)
    start, length = int(round(start_seconds * fps_i)), max(1, int(round(seconds * fps_i)))
    safe_tag = re.sub(r"[^A-Za-z0-9_\-]", "-", str(tag or "ai-audio"))[:24]
    existing_tracks = len(audio.findall("track"))
    uid = f"{safe_tag}-{existing_tracks + 1}"
    t_el = ET.SubElement(audio, "track")
    ET.SubElement(t_el, "enabled").text = "TRUE"
    ET.SubElement(t_el, "locked").text = "FALSE"
    item = ET.SubElement(t_el, "clipitem", id=f"clipitem-{uid}")
    ET.SubElement(item, "name").text = os.path.basename(audio_path)
    ET.SubElement(item, "duration").text = str(length)
    _rate(item, fps_i)
    ET.SubElement(item, "start").text = str(start)
    ET.SubElement(item, "end").text = str(start + length)
    ET.SubElement(item, "in").text = "0"
    ET.SubElement(item, "out").text = str(length)
    f = ET.SubElement(item, "file", id=f"file-{uid}")
    ET.SubElement(f, "name").text = os.path.basename(audio_path)
    ET.SubElement(f, "pathurl").text = _pathurl(audio_path)
    _rate(f, fps_i)
    st = ET.SubElement(item, "sourcetrack")
    ET.SubElement(st, "mediatype").text = "audio"
    ET.SubElement(st, "trackindex").text = "1"
    total = seq.find("duration")
    if total is not None and (total.text or "").isdigit():
        total.text = str(max(int(total.text), start + length))
    _write(root, xml_path)
    return True


def add_sequence_markers(xml_path: str, markers: List[Dict[str, Any]], fps: float = 25.0) -> int:
    """Adds sequence markers (name + comment at a time in seconds) to an FCP7 XML file, e.g. the Story
    Director's "why chosen" note on every cut. Premiere shows them on the sequence's marker track."""
    if not markers:
        return 0
    from xml.sax.saxutils import escape
    with open(xml_path, "r", encoding="utf-8") as f:
        text = f.read()
    end = text.rfind("</sequence>")
    if end < 0:
        return 0
    items = []
    for m in markers:
        frame = int(round(float(m.get("seconds", 0)) * fps))
        items.append(f"<marker><comment>{escape(str(m.get('note', ''))[:250])}</comment><name>{escape(str(m.get('name', 'Marker'))[:60])}</name>"
                     f"<in>{frame}</in><out>-1</out></marker>")
    text = text[:end] + "".join(items) + text[end:]
    with open(xml_path, "w", encoding="utf-8") as f:
        f.write(text)
    return len(items)
