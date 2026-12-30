"""
AI Video Flow - which shots look the same, and which files are not raw footage

Two small checks after the clip analysis, both on this computer:
  * `setup`: clips from the same angle (same place, framing and light) share a number, so an edit does not show the
    same picture again and again.
  * finished edits (an old reel or teaser lying in the footage folder) are left out of the new edit.
"""

import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Tuple

import cv2
import numpy as np

from packages.ai_engine import machine

logger = logging.getLogger("ShotPrep")

SAME_SETUP = 15.0            # average colour / brightness difference (0..255) of two small pictures
EDIT_NAME = re.compile(r"(reel|teaser|trailer|highlight|export|final|whatsapp|insta|edited|status|youtube)", re.I)
VERSION = 5


def _picture(frame: np.ndarray) -> List[int]:
    small = cv2.resize(cv2.GaussianBlur(frame, (0, 0), max(1.0, frame.shape[1] / 160.0)), (12, 7), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(small, cv2.COLOR_BGR2LAB).reshape(-1).astype(int).tolist()


def fix_shoot_order(clips: List[Dict[str, Any]]) -> int:
    """Copied or exported clips carry the date of the copy, not of the shoot. It shows: one camera would have recorded
    two clips at the same time, or higher file numbers would be older. Those clips are put in the order of their file numbers (C0001, C0002…) and marked
    `clock_ok` False, so nothing else is guessed from their time. Returns how many clips were corrected."""
    groups: Dict[Tuple[str, str, str], List[Tuple[int, Dict[str, Any]]]] = {}
    for c in clips:
        folder, name = os.path.split(c.get("file_path") or "")
        m = re.match(r"^(.*?)(\d{3,6})\D*$", os.path.splitext(name)[0])
        if m and not c.get("is_still") and not c.get("audio_placed") and c.get("abs_start"):
            groups.setdefault((str(c.get("camera")), folder, m.group(1)), []).append((int(m.group(2)), c))
    fixed = 0
    for members in groups.values():
        timed = sorted((c for _, c in members), key=lambda c: c["abs_start"])
        clash = sum(1 for a, b in zip(timed, timed[1:]) if b["abs_start"] < a["abs_start"] + float(a.get("duration") or 0) - 1.0)
        by_name = [c for _, c in sorted(members, key=lambda x: x[0])]
        back = sum(1 for a, b in zip(by_name, by_name[1:]) if b["abs_start"] < a["abs_start"] - 1.0)
        size = len(timed)
        broken = (clash >= 2 and clash >= 0.04 * size) or (back >= 3 and back >= 0.08 * size)
        if not broken or len({n for n, _ in members}) < size:
            continue
        at = timed[0]["abs_start"]
        for c in by_name:
            c["abs_start"], c["clock_ok"] = at, False
            at += float(c.get("duration") or 0) + 1.0
        fixed += len(members)
    return fixed


def _look_and_face(clip: Dict[str, Any]) -> Tuple[List[int], Any]:
    """(small picture of the best moment, is a face really visible there?). One read of about 1.4 seconds.
    The second value is None when the clip is not about a face."""
    if clip.get("is_still"):
        return [], None
    faces = clip.get("faces") or {}
    biggest = float(faces.get("biggest") or 0)
    ask = clip.get("shot_type") in ("close_up", "mid") and biggest >= 0.12
    fps = float(clip.get("native_fps") or 25.0)
    last = max(1, int(clip.get("total_frames") or 0) - 2)
    peak = min(last, max(0, int(clip.get("action_peak_frame") or (clip.get("in_frame", 0) + clip.get("out_frame", 0)) // 2)))
    wanted = sorted({min(last, max(0, peak + int(d * fps))) for d in ((-0.6, -0.3, 0.0, 0.4, 0.8) if ask else (0.0,))})
    from packages.ai_engine.in_clip_trimmer import detect_faces
    look: List[int] = []
    seen = 0
    cap = cv2.VideoCapture(clip["file_path"])
    try:
        cap.set(cv2.CAP_PROP_POS_FRAMES, wanted[0])
        for at in range(wanted[0], wanted[-1] + 1):
            if not cap.grab():
                break
            if at not in wanted:
                continue
            ok, frame = cap.retrieve()
            if not ok or frame is None:
                break
            frame = cv2.resize(frame, (640, max(2, int(frame.shape[0] * 640 / frame.shape[1]))), interpolation=cv2.INTER_AREA)
            if at == peak:
                look = _picture(frame)
            if ask:
                seen += any(f["box"][3] >= 0.5 * biggest and (f.get("eyes_open") is None or f["eyes_open"] > 0.25)
                            and f["confidence"] >= 0.8 for f in detect_faces(frame))
    finally:
        cap.release()
    return look, (seen == len(wanted) if ask else None)


def hard_cuts(path: str, seconds: float = 30.0) -> int:
    """Number of cuts between different pictures in the first `seconds`. Raw camera files have none."""
    cap = cv2.VideoCapture(path)
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        step, last, jumps, i = max(1, int(round(fps / 6))), None, 0, 0
        while i < seconds * fps:
            if not cap.grab():
                break
            if i % step == 0:
                ok, frame = cap.retrieve()
                if not ok:
                    break
                now = np.asarray(_picture(frame), dtype=float)
                if last is not None and np.abs(now - last).mean() > 22:
                    jumps += 1
                last = now
            i += 1
        return jumps
    finally:
        cap.release()


def _facts(clip: Dict[str, Any], cache_dir: str) -> Dict[str, Any]:
    from packages.ai_engine.in_clip_trimmer import _content_key
    key = _content_key(clip["file_path"])
    path = os.path.join(cache_dir, f"{key}_{clip.get('action_peak_frame', 0)}_v{VERSION}.json") if key else ""
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
    look, face = _look_and_face(clip)
    facts: Dict[str, Any] = {"look": look, "cuts": 0, "face": face}
    suspicious = EDIT_NAME.search(os.path.basename(clip["file_path"])) and float(clip.get("duration") or 0) >= 6
    if suspicious and not clip.get("is_still"):
        facts["cuts"] = hard_cuts(clip["file_path"])
    if path:
        try:
            os.makedirs(cache_dir, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(facts, f)
        except OSError:
            pass
    return facts


def prepare(clips: List[Dict[str, Any]], cache_dir: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """(raw clips with a `setup` number, finished edits that were left out)."""
    def safe(c: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return _facts(c, cache_dir)
        except Exception as e:
            logger.info(f"{c.get('file_path')}: {e}")
            return {"look": [], "cuts": 0}

    with ThreadPoolExecutor(machine.render_workers()) as pool:
        facts = list(pool.map(safe, clips))
    edits = [c for c, f in zip(clips, facts) if f["cuts"] >= 4]
    if len(edits) * 2 >= len(clips):                       # the folder is made of edits: that is what the editor wants to use
        edits = []
    setups: List[np.ndarray] = []
    keep = []
    for c, f in zip(clips, facts):
        if any(c is e for e in edits):
            continue
        keep.append(c)
        if f.get("face") is not None:
            c["face_at_peak"] = f["face"]
        if not f["look"]:
            continue
        look = np.asarray(f["look"], dtype=float)
        gaps = [np.abs(look - s).mean() for s in setups]
        if gaps and min(gaps) < SAME_SETUP:
            c["setup"] = int(np.argmin(gaps))
        else:
            c["setup"] = len(setups)
            setups.append(look)
    return keep, edits
