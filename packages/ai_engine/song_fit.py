"""
AI Video Flow - the right part of the song, at the right length

A 60 second teaser should not play the slow first minute of a song, and a 4 minute highlight must not run out of
music. This picks the strongest part (or repeats a chorus on a bar) the way an editor does, writes it as a WAV and
moves the beats, drops and sections with it.
"""

import hashlib
import logging
import os
import subprocess
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger("SongFit")

RATE = 48000
JOIN = 0.03                 # seconds of crossfade where two bars meet
STRONG = ("drop", "chorus")
TIMES = ("beat_times", "beats", "downbeat_times", "drop_times")


def _read(path: str) -> np.ndarray:
    from packages.ai_engine.audio_io import ffmpeg_path
    p = subprocess.run([ffmpeg_path(), "-v", "error", "-i", path, "-vn", "-ac", "2", "-ar", str(RATE), "-f", "f32le", "-"],
                       capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if p.returncode or not p.stdout:
        raise RuntimeError((p.stderr or b"no audio").decode("utf-8", "ignore")[:200])
    return np.frombuffer(p.stdout, dtype=np.float32).reshape(-1, 2).copy()


def _energy(info: Dict[str, Any], a: float, b: float) -> float:
    """Average loudness (0..1) of the song between two times, from its sections."""
    total = 0.0
    for s in info.get("sections") or []:
        total += max(0.0, min(b, s["end"]) - max(a, s["start"])) * float(s.get("energy") or 0)
    return total / max(0.1, b - a)


def best_start(info: Dict[str, Any], seconds: float) -> float:
    """Where a film of `seconds` should start in the song: loud on average, with a drop or chorus a little after
    the opening, from the first beat of a bar."""
    end = float(info.get("audible_end") or info.get("duration") or 0)
    bars = [float(b) for b in info.get("downbeat_times") or [] if float(b) + seconds <= end + 0.05]
    sections = info.get("sections") or []
    if not bars or not sections:
        return 0.0
    hits = [float(s["start"]) for s in sections if s.get("label") in STRONG and s["start"] > 0] + [float(d) for d in info.get("drop_times") or []]
    starts = [float(s["start"]) for s in sections]

    def score(at: float) -> float:
        s = _energy(info, at, at + seconds)
        if any(at + 0.10 * seconds <= h <= at + 0.45 * seconds for h in hits):
            s += 0.30
        if any(abs(at - x) < 0.3 for x in starts):
            s += 0.12
        if any(abs(at + seconds - x) < 1.5 for x in starts + [end]):
            s += 0.06
        return s
    return max(bars, key=lambda b: (round(score(b), 3), -b))


def _pieces(info: Dict[str, Any], seconds: float) -> List[Tuple[float, float]]:
    """Parts of the song, in order, that add up to about `seconds` and finish on the song's own ending."""
    end = float(info.get("audible_end") or info.get("duration") or 0)
    bars = [float(b) for b in info.get("downbeat_times") or []]
    if len(bars) < 12:
        return []
    out_at = next((float(s["start"]) for s in info.get("sections") or [] if s.get("label") == "outro"), end - 6.0)
    leave = max([b for b in bars if b <= min(out_at, end - 4.0)] or [bars[-2]])
    back = next((float(s["start"]) for s in info.get("sections") or [] if s.get("label") in STRONG and 0 < s["start"] < leave - 16), 0.0)
    if not back:
        back = min(bars, key=lambda b: abs(b - 0.25 * leave))
    back = min(bars, key=lambda b: abs(b - back))
    parts, total = [(0.0, leave)], leave
    while seconds - total > end - back:
        parts.append((back, leave))
        total += leave - back
        if len(parts) > 12:
            return []
    rest = seconds - total
    if rest < 14.0:                                      # too short to be a musical ending: leave the last part earlier
        a, b = parts[-1]
        cut = max([x for x in bars if a + 8.0 <= x <= b - (16.0 - rest)] or [b])
        total -= b - cut
        parts[-1] = (a, cut)
        rest = seconds - total
    enter = min([b for b in bars if b < end - 4.0], key=lambda b: abs(b - (end - rest)))
    parts.append((enter, end))
    return parts


def fit_song(path: str, info: Optional[Dict[str, Any]], seconds: float, out_dir: str) -> Tuple[str, Dict[str, Any]]:
    """(song file, its beats and sections) for a film of `seconds`. The original comes back unchanged when it already
    fits or when the song could not be understood."""
    info = dict(info or {})
    end = float(info.get("audible_end") or info.get("duration") or 0)
    if not path or not os.path.isfile(path) or end < 8 or seconds < 8 or abs(end - seconds) <= max(3.0, 0.04 * seconds):
        return path, info
    if seconds < end:
        at = best_start(info, seconds)
        if at < 0.5:
            return path, info
        parts = [(at, min(end, at + seconds + 4.0))]     # a little more, so the last bar can ring out
    else:
        parts = _pieces(info, seconds)
        if not parts:
            return path, info
    try:
        song = _read(path)
        n = int(JOIN * RATE)
        ramp = np.linspace(0, 1, n, dtype=np.float32)[:, None]
        made = np.zeros((0, 2), dtype=np.float32)
        shifts: List[Tuple[float, float, float]] = []    # from, to in the song, new place
        for a, b in parts:
            piece = song[int(a * RATE): int(b * RATE) + n].copy()
            place = max(0, len(made) - n) if len(made) else 0
            shifts.append((a, b, place / RATE))
            if len(made):
                piece[:n] *= np.sqrt(ramp)
                made[-n:] = made[-n:] * np.sqrt(1 - ramp) + piece[:n]
                made = np.concatenate([made, piece[n:]])
            else:
                if a > 0.2:
                    piece[:n] *= ramp
                made = piece
        name = hashlib.sha1(f"{path}|{os.path.getsize(path)}|{os.path.getmtime(path)}|{parts}".encode("utf-8")).hexdigest()[:10]
        os.makedirs(out_dir, exist_ok=True)
        base = "".join(c for c in os.path.splitext(os.path.basename(path))[0] if c.isalnum() or c in " _-")[:40].strip() or "song"
        out = os.path.join(out_dir, f"{base}_{int(round(seconds))}s_{name}.wav")
        if not os.path.isfile(out):
            import wave
            with wave.open(out + ".part", "wb") as w:
                w.setnchannels(2)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes((np.clip(made, -1, 1) * 32767).astype("<i2").tobytes())
            os.replace(out + ".part", out)
    except Exception as e:
        logger.warning(f"Song could not be fitted: {e}")
        return path, info

    new: Dict[str, Any] = {k: v for k, v in info.items() if k not in TIMES}
    for key in TIMES:
        if info.get(key):
            new[key] = sorted({round(float(t) - a + p, 3) for a, b, p in shifts for t in info[key] if a - 0.01 <= float(t) < b - 0.02})
    new["sections"] = [dict(s, start=round(max(a, s["start"]) - a + p, 2), end=round(min(b, s["end"]) - a + p, 2))
                       for a, b, p in shifts for s in info.get("sections") or [] if min(b, s["end"]) - max(a, s["start"]) > 1.0]
    for key in ("vocal_regions", "instrumental_regions"):
        new[key] = [[round(max(a, x) - a + p, 2), round(min(b, y) - a + p, 2)]
                    for a, b, p in shifts for x, y in info.get(key) or [] if min(b, y) - max(a, x) > 1.0]
    length = len(made) / RATE
    new["duration"] = round(length, 2)
    # a part cut out of the middle has no ending of its own: the film ends on a bar with a fade
    new["audible_end"] = round(length - JOIN, 2) if parts[-1][1] >= end - 0.05 and seconds >= end else 0.0
    if not new["audible_end"]:
        new["duration"] = 0.0
    new["fitted"] = {"parts": [[round(a, 2), round(b, 2)] for a, b in parts], "seconds": round(length, 2)}
    return out, new
