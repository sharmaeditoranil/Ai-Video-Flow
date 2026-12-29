"""
AI Video Flow - Final Cut Pro (Mac)

Turns the timelines the app already writes for Premiere Pro (FCP 7 XML) into one FCPXML file and opens it.
Final Cut Pro then makes the library, the event and the projects by itself; nobody imports anything.
"""

import glob
import logging
import math
import os
import platform
import plistlib
import re
import subprocess
import time
import urllib.parse
import xml.etree.ElementTree as ET
from fractions import Fraction
from typing import Any, Dict, List, Optional, Tuple

from packages.ai_engine.fcp_xml import _url_path, media_info

logger = logging.getLogger("FinalCutAdapter")

FCPXML_VERSION = "1.9"                       # Final Cut Pro 10.4.9 (2020) and newer
BUNDLE_IDS = ("com.apple.FinalCut", "com.apple.FinalCutApp", "com.apple.FinalCutTrial")     # not Final Cut Pro 7
STILLS = {".psd", ".psb", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".heic"}
CROSS_DISSOLVE = "FxPlug:4731E73A-8DAC-4113-9A30-AE85B1761265"


def _t(value: Fraction) -> str:
    """A time the way FCPXML writes it: 0s, 5s or 1001/30000s."""
    value = Fraction(value)
    return f"{value.numerator}s" if value.denominator == 1 else f"{value.numerator}/{value.denominator}s"


def _frame_duration(fps: float) -> Fraction:
    """29.97 -> 1001/30000. ffmpeg prints rates with two decimals."""
    whole = round(fps)
    if whole and abs(fps - whole) > 0.005 and abs(fps - whole * 1000 / 1001) < 0.02:
        return Fraction(1001, whole * 1000)
    if whole and abs(fps - whole) <= 0.005:
        return Fraction(1, whole)
    return 1 / Fraction(fps).limit_denominator(1000) if fps > 0 else Fraction(1, 25)


def _db(level: float) -> str:
    return "-96dB" if level <= 0.0001 else f"{20 * math.log10(level):.2f}dB".replace("-0.00dB", "0dB").replace("0.00dB", "0dB")


def _probe(path: str) -> Dict[str, Any]:
    """media_info plus the two things Final Cut needs on top: the clip's own timecode and its rotation."""
    info = dict(media_info(path))
    info["still"] = os.path.splitext(path)[1].lower() in STILLS
    info["tc"] = Fraction(0)
    if info["still"] or not info["video"]:
        return info
    info["frame"] = _frame_duration(float(info["fps"] or 25))
    try:
        from packages.ai_engine.audio_io import ffmpeg_path
        err = subprocess.run([ffmpeg_path(), "-hide_banner", "-i", path], capture_output=True, text=True, errors="ignore").stderr
        tc = re.search(r"timecode\s*:\s*(\d+):(\d+):(\d+)([:;.])(\d+)", err)
        if tc:
            h, m, s, f = int(tc[1]), int(tc[2]), int(tc[3]), int(tc[5])
            nominal = round(1 / info["frame"])
            frames = (h * 3600 + m * 60 + s) * nominal + f
            if tc[4] in ";." and nominal % 30 == 0:       # drop frame: 2 (or 4) numbers skipped each minute, not each tenth
                minutes = h * 60 + m
                frames -= (nominal // 15) * (minutes - minutes // 10)
            info["tc"] = frames * info["frame"]
        turn = re.search(r"rotation of (-?[\d.]+) degrees|rotate\s*:\s*(-?\d+)", err)
        if turn and round(abs(float(turn[1] or turn[2]))) % 180 == 90:
            info["width"], info["height"] = info["height"], info["width"]
    except Exception as e:
        logger.info(f"Timecode of {path}: {e}")
    return info


class _Item:
    """One clip of the source XML: position and length on the timeline, start inside the file (all in seconds)."""

    def __init__(self, el: ET.Element, files: Dict[str, str], fps: int):
        ref = el.find("file")
        self.path = files.get(ref.get("id") or "", "") if ref is not None else ""
        self.name = el.findtext("name") or os.path.basename(self.path)
        n = lambda tag: Fraction(int(float(el.findtext(tag) or 0)), fps)
        self.start, self.src = n("start"), n("in")
        self.length = n("end") - self.start
        self.level: Optional[float] = None
        self.keys: List[Tuple[Fraction, float]] = []
        for p in el.iter("parameter"):
            if p.findtext("parameterid") == "level":
                if p.findtext("value"):
                    self.level = float(p.findtext("value"))
                self.keys = [(Fraction(int(float(k.findtext("when") or 0)), fps), float(k.findtext("value") or 1)) for k in p.findall("keyframe")]
        self.taken = False

    @property
    def end(self) -> Fraction:
        return self.start + self.length


def _clean_keys(keys: List[Tuple[Fraction, float]]) -> List[Tuple[Fraction, float]]:
    """Keyframes in time order. Two ducks close to each other must not let the music jump up in between."""
    low = [(a[0], b[0], a[1]) for a, b in zip(keys, keys[1:]) if a[1] == b[1] < 1 and b[0] > a[0]]
    out: Dict[Fraction, float] = {}
    for when, value in keys:
        if any(a <= when <= b and value > lv for a, b, lv in low):
            continue
        out[when] = min(value, out.get(when, value))
    return sorted(out.items())


class _Writer:
    def __init__(self) -> None:
        self.resources = ET.Element("resources")
        self.formats: Dict[Tuple, str] = {}
        self.assets: Dict[str, Tuple[str, Dict[str, Any]]] = {}
        self.dissolve = ""

    def _id(self) -> str:
        return f"r{len(self.resources) + 1}"

    def format(self, frame: Optional[Fraction], w: int, h: int) -> str:
        key = (frame, w, h)
        if key not in self.formats:
            self.formats[key] = self._id()
            attrs = {"id": self.formats[key], "width": str(w), "height": str(h)}
            if frame:
                attrs.update(frameDuration=_t(frame), colorSpace="1-1-1 (Rec. 709)")
            else:
                attrs["name"] = "FFVideoFormatRateUndefined"
            ET.SubElement(self.resources, "format", attrs)
        return self.formats[key]

    def asset(self, path: str) -> Tuple[str, Dict[str, Any]]:
        path = os.path.abspath(path)
        if path in self.assets:
            return self.assets[path]
        info = _probe(path)
        fmt = ""
        if info["video"]:
            fmt = self.format(None if info["still"] else info["frame"], info["width"], info["height"])
        rid = self._id()
        a = {"id": rid, "name": os.path.splitext(os.path.basename(path))[0], "start": _t(info["tc"])}
        if info["still"]:
            info["length"] = Fraction(3600)
            a["duration"] = "0s"
        elif info["video"]:
            info["length"] = max(1, int(float(info["duration"]) / float(info["frame"]) + 0.01)) * info["frame"]
            a["duration"] = _t(info["length"])
        else:
            rate = int(info["samplerate"] or 48000)
            info["length"] = Fraction(int(float(info["duration"]) * rate), rate)
            a["duration"] = _t(info["length"])
        if info["video"]:
            a.update(hasVideo="1", format=fmt, videoSources="1")
        if info["audio"]:
            a.update(hasAudio="1", audioSources="1", audioChannels=str(info["channels"]), audioRate=str(info["samplerate"]))
        el = ET.SubElement(self.resources, "asset", a)
        ET.SubElement(el, "media-rep", kind="original-media", src="file://" + urllib.parse.quote(path))
        self.assets[path] = (rid, info)
        return self.assets[path]

    def cross_dissolve(self) -> str:
        if not self.dissolve:
            self.dissolve = self._id()
            ET.SubElement(self.resources, "effect", id=self.dissolve, name="Cross Dissolve", uid=CROSS_DISSOLVE)
        return self.dissolve

    def fit(self, item: _Item, frame: Fraction) -> bool:
        """Final Cut refuses a clip that asks for more than the file holds: slide it back, then shorten it."""
        if not item.path or not os.path.isfile(item.path) or item.length <= 0:
            return False
        info = self.asset(item.path)[1]
        if info["still"]:
            item.src = Fraction(0)
            return True
        have = info["length"] // frame * frame
        if item.src + item.length > have:
            item.src = max(Fraction(0), have - item.length)
            item.length = min(item.length, have - item.src)
        return item.length > 0

    def clip(self, parent: ET.Element, item: _Item, offset: Fraction, frame: Fraction, vertical: bool,
             sound: Optional[_Item], lane: int = 0, only: str = "") -> ET.Element:
        rid, info = self.asset(item.path)
        a = {"ref": rid, "name": os.path.splitext(item.name)[0], "offset": _t(offset), "start": _t(info["tc"] + item.src), "duration": _t(item.length)}
        if lane:
            a["lane"] = str(lane)
        if info["still"]:
            el = ET.SubElement(parent, "video", a)
        else:
            if only:
                a["srcEnable"] = only
            if only == "audio" or not info["video"]:
                a["audioRole"] = "dialogue" if info["video"] else "music"
            el = ET.SubElement(parent, "asset-clip", a)
            if only != "audio" and info["video"] and info["frame"] != frame:
                ET.SubElement(el, "conform-rate", scaleEnabled="0")
        if only != "audio" and info["video"] and vertical:
            ET.SubElement(el, "adjust-conform", type="fill")
        if sound is not None and (sound.keys or sound.level not in (None, 1.0)):
            vol = ET.SubElement(el, "adjust-volume")
            keys = _clean_keys(sound.keys)
            if keys:
                anim = ET.SubElement(ET.SubElement(vol, "param", name="amount"), "keyframeAnimation")
                for when, value in keys:
                    if when <= item.length:
                        ET.SubElement(anim, "keyframe", time=_t(info["tc"] + item.src + when), value=_db(value))
            else:
                vol.set("amount", _db(sound.level))
        return el

    def project(self, parent: ET.Element, xml_path: str) -> int:
        """Adds the sequence of one FCP 7 XML file as a project. Returns the number of picture clips."""
        seq = ET.parse(xml_path).getroot().find(".//sequence")
        if seq is None:
            return 0
        fps = int((seq.findtext("rate/timebase") or "25").strip() or 25)
        frame = Fraction(1, fps)
        files = {f.get("id") or "": _url_path(f.findtext("pathurl")) for f in seq.iter("file") if f.findtext("pathurl")}
        size = seq.find("media/video/format/samplecharacteristics")
        w, h = (int(size.findtext("width") or 1920), int(size.findtext("height") or 1080)) if size is not None else (1920, 1080)

        def tracks(kind: str) -> List[List[_Item]]:
            out = []
            for t in seq.findall(f"media/{kind}/track"):
                items = [i for i in (_Item(e, files, fps) for e in t.findall("clipitem")) if self.fit(i, frame)]
                out.append(sorted(items, key=lambda i: i.start))
            return out

        video, audio = tracks("video"), tracks("audio")
        main = video[0] if video else []
        end = max([i.end for t in video + audio for i in t], default=Fraction(0))
        if not end:
            return 0

        def sound_of(item: _Item) -> Optional[_Item]:
            for t in audio:
                for a in t:
                    if not a.taken and a.path == item.path and a.start == item.start and a.src == item.src and a.length == item.length:
                        a.taken = True
                        return a
            return None

        proj = ET.SubElement(parent, "project", name=seq.findtext("name") or os.path.splitext(os.path.basename(xml_path))[0])
        sq = ET.SubElement(proj, "sequence", format=self.format(frame, w, h), duration=_t(end), tcStart="0s", tcFormat="NDF",
                           audioLayout="stereo", audioRate="48k")
        spine = ET.SubElement(sq, "spine")
        base: List[Tuple[Fraction, Fraction, Fraction, ET.Element]] = []      # timeline start, end, local start, element

        def gap(a: Fraction, b: Fraction) -> None:
            if b > a:
                base.append((a, b, Fraction(0), ET.SubElement(spine, "gap", name="Gap", offset=_t(a), start="0s", duration=_t(b - a))))

        fades: Dict[Fraction, Fraction] = {}
        track1 = seq.find("media/video/track")
        for tr in (track1.findall("transitionitem") if track1 is not None else []):
            a, b = int(tr.findtext("start") or 0), int(tr.findtext("end") or 0)
            fades[Fraction((a + b) // 2, fps)] = Fraction((b - a) // 2, fps)

        at, count, before = Fraction(0), 0, None
        for item in main:
            if item.start < at:                              # never two picture clips at once on the main storyline
                cut = at - item.start
                item.start, item.src, item.length = at, item.src + cut, item.length - cut
                if item.length <= 0:
                    continue
            gap(at, item.start)
            half = fades.get(item.start)
            if half and before is not None and before.end == item.start:
                info_a, info_b = self.asset(before.path)[1], self.asset(item.path)[1]
                spare_a = half if info_a["still"] else (info_a["length"] - before.src - before.length) // frame * frame
                spare_b = half if info_b["still"] else item.src
                half = min(half, spare_a, spare_b, before.length / 2 // frame * frame, item.length / 2 // frame * frame)
                if half >= frame:
                    tr = ET.SubElement(spine, "transition", name="Cross Dissolve", offset=_t(item.start - half), duration=_t(half * 2))
                    ET.SubElement(tr, "filter-video", ref=self.cross_dissolve(), name="Cross Dissolve")
            sound = sound_of(item)
            has_sound = self.asset(item.path)[1]["audio"]
            el = self.clip(spine, item, item.start, frame, h > w, sound, only="" if sound or not has_sound else "video")
            info = self.asset(item.path)[1]
            base.append((item.start, item.end, info["tc"] + item.src, el))
            at, before, count = item.end, item, count + 1
        gap(at, end)

        def host(when: Fraction) -> Tuple[ET.Element, Fraction]:
            for a, b, local, el in base:
                if a <= when < b:
                    return el, local + when - a
            a, b, local, el = base[-1]
            return el, local + when - a

        for n, t in enumerate(video[1:], 1):
            for item in t:
                el, where = host(item.start)
                sound = sound_of(item)
                self.clip(el, item, where, frame, h > w, sound, lane=n, only="" if sound or not self.asset(item.path)[1]["audio"] else "video")
                count += 1
        lane = 0
        for t in audio:
            left = [a for a in t if not a.taken]
            lane -= 1 if left else 0
            for item in left:
                el, where = host(item.start)
                self.clip(el, item, where, frame, False, item, lane=lane, only="audio" if self.asset(item.path)[1]["video"] else "")
        for m in seq.findall("marker"):                      # after the attached clips: FCPXML wants this order
            when = Fraction(int(float(m.findtext("in") or 0)), fps)
            if when < end:
                el, where = host(when)
                attrs = {"start": _t(where), "duration": _t(frame), "value": (m.findtext("name") or "Marker")[:120]}
                if m.findtext("comment"):
                    attrs["note"] = m.findtext("comment") or ""
                ET.SubElement(el, "marker", attrs)
        return count


class FinalCutAdapter:
    def app_path(self) -> str:
        """The newest Final Cut Pro on this Mac ('' when there is none). Final Cut Pro 7 is a different program."""
        best = ("", (0,))
        if platform.system() != "Darwin":
            return ""
        for app in glob.glob("/Applications/Final Cut Pro*.app") + glob.glob(os.path.expanduser("~/Applications/Final Cut Pro*.app")):
            info = self._info(app)
            if info.get("CFBundleIdentifier") in BUNDLE_IDS:
                ver = tuple(int(x) for x in re.findall(r"\d+", str(info.get("CFBundleShortVersionString") or "0")))
                if ver > best[1]:
                    best = (app, ver)
        return best[0]

    @staticmethod
    def _info(app: str) -> Dict[str, Any]:
        try:
            with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
                return plistlib.load(f)
        except Exception:
            return {}

    def is_running(self) -> bool:
        if platform.system() != "Darwin":
            return False
        try:
            return subprocess.run(["pgrep", "-f", r"/Final Cut Pro[^/]*\.app/Contents/MacOS/"], capture_output=True, timeout=5).returncode == 0
        except Exception:
            return False

    def get_status(self) -> Dict[str, Any]:
        app = self.app_path()
        return {"supported": platform.system() == "Darwin", "installed": bool(app), "running": bool(app) and self.is_running(),
                "version": str(self._info(app).get("CFBundleShortVersionString") or "") if app else "",
                "app_name": os.path.splitext(os.path.basename(app))[0] if app else ""}

    def write_fcpxml(self, premiere_xmls: List[str], out_path: str, event: str, library: str = "") -> Dict[str, Any]:
        """One FCPXML with every timeline. `library`: the .fcpbundle Final Cut should use, so it asks nothing."""
        w = _Writer()
        root = ET.Element("fcpxml", version=FCPXML_VERSION)
        options = ET.SubElement(root, "import-options")
        if library:
            ET.SubElement(options, "option", key="library location", value="file://" + urllib.parse.quote(library))
        ET.SubElement(options, "option", key="copy assets", value="0")        # footage stays where it is
        ET.SubElement(options, "option", key="suppress warnings", value="1")
        root.append(w.resources)
        ev = ET.SubElement(root, "event", name=event)
        counts = [w.project(ev, x) for x in premiere_xmls if os.path.isfile(x)]
        if not any(counts):
            return {"success": False, "error": "No timeline could be written for Final Cut Pro."}
        ET.indent(root, space="  ")
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n\n' + ET.tostring(root, encoding="unicode") + "\n")
        return {"success": True, "path": out_path, "timelines": sum(1 for c in counts if c), "clip_count": sum(counts),
                "event": event, "library": library}

    def export(self, premiere_xmls: List[str], out_dir: str, project_name: str = "") -> Dict[str, Any]:
        name = re.sub(r"[^\w\- ]+", "_", project_name or "").strip() or "AI Video Flow"
        stamp = time.strftime("%d-%m-%Y %H.%M.%S")
        return self.write_fcpxml(premiere_xmls, os.path.join(out_dir, f"{name} {stamp}.fcpxml"), f"{name} {stamp}",
                                 os.path.join(os.path.abspath(out_dir), f"{name}.fcpbundle"))

    def open_timelines(self, made: Dict[str, Any], wait: float = 120.0) -> Dict[str, Any]:
        """Opens the file in Final Cut Pro (starts it when closed) and waits until the event is in the library."""
        app = self.app_path()
        n = made.get("timelines", 0)
        what = f"{n} timeline{'s' if n != 1 else ''}"
        if not app:
            return {"success": False, "sent": False, "error": f"Final Cut Pro is not installed on this Mac. {what} saved: {made.get('path')}"}
        if not os.path.isfile(made.get("path", "")):
            return {"success": False, "sent": False, "error": "The Final Cut Pro file is missing. Make the edit again."}
        res = subprocess.run(["open", "-a", app, made["path"]], capture_output=True, text=True)
        if res.returncode:
            return {"success": False, "sent": False, "error": f"Final Cut Pro did not open: {res.stderr.strip()[:200]}"}
        end = time.time() + wait
        while time.time() < end:
            if os.path.exists(os.path.join(made["library"], made["event"], "CurrentVersion.fcpevent")):
                return {"success": True, "sent": True, "message": f"{what} opened in Final Cut Pro."}
            time.sleep(1)
        return {"success": True, "sent": False, "message": f"Final Cut Pro is open with {what}. If it shows a window, press Continue or Import."}


fcp_adapter = FinalCutAdapter()
