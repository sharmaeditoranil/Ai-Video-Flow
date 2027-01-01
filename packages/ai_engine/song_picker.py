"""
AI Video Flow - which song goes on which film

The editor gives a folder of songs. Every song is listened to once (tempo, drops, build-up, length) and each film gets
the one that suits it: a reel the liveliest, a teaser the strongest drop, a highlight the one that grows. A file or
folder name decides first: "Teaser - ....mp3" is for the teaser.
"""

import hashlib
import json
import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("SongPicker")

AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".aif", ".aiff", ".ogg"}
MAX_SONGS = 40
# words in a file or folder name that say what the song is for
NAMED = {"teaser": r"teaser|trailer|promo", "highlight": r"highlight|cinematic|film\b|main", "reel": r"reels?|shorts?|insta|status",
         "same_day": r"same.?day|sde"}
LIVELY = r"dance|dj|dhol|baraat|barat|sangeet|haldi|mehn?di|party|bhangra|remix"
GENTLE = r"vidaa?i|bidaa?i|emotional|sad|slow|lofi|lo-fi|acoustic|piano"
SECONDS = {"reel": 30.0, "teaser": 60.0, "same_day": 120.0, "highlight": 240.0}


def list_songs(folder: str) -> List[str]:
    out: List[str] = []
    for base, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        out += [os.path.join(base, f) for f in sorted(files)
                if not f.startswith(".") and os.path.splitext(f)[1].lower() in AUDIO_EXTS]
    return out


def listen(path: str, analyze: Callable[[str, float], Dict[str, Any]], cache_dir: str) -> Dict[str, Any]:
    """beat_analyzer's result, kept on disk: the same folder is ready at once the next time."""
    st = os.stat(path)
    cache = os.path.join(cache_dir, "heard_" + hashlib.md5(f"{path}|{st.st_size}|{int(st.st_mtime)}".encode("utf-8")).hexdigest()[:16] + ".json")
    try:
        with open(cache, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        pass
    info = analyze(path, 25.0)
    try:
        os.makedirs(cache_dir, exist_ok=True)
        with open(cache + ".tmp", "w", encoding="utf-8") as f:
            json.dump(info, f, default=float)
        os.replace(cache + ".tmp", cache)
    except (OSError, TypeError, ValueError) as e:
        logger.info(f"song not cached: {e}")
    return info


def character(info: Dict[str, Any]) -> Dict[str, float]:
    """pace (slow 0 - fast 1), punch (drops per minute), build (how much it grows), length in seconds"""
    bpm = float(info.get("bpm") or 100.0)
    while bpm > 165:
        bpm /= 2        # beat trackers often count double
    while 0 < bpm < 62:
        bpm *= 2
    length = float(info.get("audible_end") or info.get("duration") or 0)
    energy = [float(s.get("energy") or 0) for s in info.get("sections") or []]
    top = max(energy, default=0.0)
    return {"pace": min(1.0, max(0.0, (bpm - 70.0) / 70.0)), "length": length,
            "punch": min(1.0, len(info.get("drop_times") or []) / max(0.5, length / 60.0) / 2.0),
            "build": (top - min(energy)) / top if top else 0.0}


def score(film: str, c: Dict[str, float], name: str) -> float:
    pace, punch, build = c["pace"], c["punch"], c["build"]
    if film == "reel":
        s = 0.55 * pace + 0.35 * punch + 0.10 * build
    elif film in ("teaser", "same_day"):
        s = 0.30 * pace + 0.45 * punch + 0.25 * build
    else:
        s = 0.25 * (1.0 - min(1.0, abs(pace - 0.35) / 0.65)) + 0.15 * punch + 0.60 * build
    s += 0.35 * min(1.0, c["length"] / (SECONDS.get(film, 60.0) * 0.8))      # a short song would have to repeat
    low = name.lower()
    if re.search(LIVELY, low):
        s += 0.25 if film != "highlight" else -0.05
    if re.search(GENTLE, low):
        s += 0.20 if film == "highlight" else -0.25
    for other, words in NAMED.items():
        if re.search(rf"(?<![a-z])(?:{words})", low):
            s += 5.0 if other == film else -0.6
    return s


def choose(songs: List[Tuple[str, Dict[str, Any]]], films: List[str], root: str = "", kinds: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """film -> song. `kinds`: what a film really is when its key does not say it (both films of Reels are reels). Every film gets its own song while there are enough; the surest match is given out first."""
    pairs = []
    for path, info in songs:
        name = os.path.relpath(path, root) if root else os.path.basename(path)
        c = character(info)
        pairs += [(score((kinds or {}).get(f, f), c, name), f, path) for f in films]
    pairs.sort(key=lambda p: (-p[0], films.index(p[1]), p[2]))
    out: Dict[str, str] = {}
    used: set = set()
    for _, film, path in pairs:
        if film not in out and path not in used:
            out[film] = path
            used.add(path)
    for _, film, path in pairs:        # fewer songs than films
        out.setdefault(film, path)
    return out
