"""
AI Video Flow - Cinematic Transition & Beat-Synced SFX Engine

Synthesizes broadcast-quality 48 kHz 16-bit stereo sound design cues (whooshes,
whip-pans, golden shimmer swells, silky dissolve breaths, DSLR shutter snaps,
tension risers, and sub-bass drop impacts) and mixes them into one frame-accurate
timeline SFX WAV track synced 1:1 to every video transition and video effect.

Zero external audio libraries or network calls required (pure NumPy + wave).
"""

from __future__ import annotations

import math
import os
import wave
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

SAMPLE_RATE = 48000

# Maps video transition names -> matching transition sound cue
TRANSITION_SFX_MAP: Dict[str, str] = {
    "whip_pan": "whip_whoosh",
    "whip": "whip_whoosh",
    "whoosh": "whoosh",
    "zoom_punch": "zoom_whoosh",
    "zoom_in": "zoom_whoosh",
    "zoom_out": "zoom_whoosh",
    "dip_white": "flash_shimmer",
    "flash": "flash_shimmer",
    "light_leak": "golden_shimmer",
    "golden_leak": "golden_shimmer",
    "cross_dissolve": "dissolve_swell",
    "dissolve": "dissolve_swell",
    "dip_black": "dissolve_swell",
    "film_burn": "film_burn_whoosh",
    "glitch": "film_burn_whoosh",
}

# Maps video FX names -> matching audio design cue
FX_SFX_MAP: Dict[str, str] = {
    "speed_ramp": "speed_ramp_drop",
    "speed_ramp_out": "whip_whoosh",
    "cinematic_slowmo": "ethereal_swell",
    "fast_motion": "whoosh",
    "shutter_flash": "shutter_snap",
    "beat_pulse": "sub_pulse",
    "golden_leak": "golden_shimmer",
    "dreamy_halation": "ethereal_swell",
    "warm_glow": "ethereal_swell",
    "film_burn": "film_burn_whoosh",
    "drop_impact": "drop_impact",
    "riser": "riser",
}


def _one_pole_lowpass(x: np.ndarray, cutoff_hz: float, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Fast vectorized spectral low-pass via FFT (clean, phase-linear, zero scipy dep)."""
    n = len(x)
    if n < 4:
        return x.astype(np.float32)
    freqs = np.fft.rfftfreq(n, d=1.0 / sr)
    spec = np.fft.rfft(x)
    # Smooth 2nd-order Butterworth-like magnitude roll-off
    ratio = freqs / max(20.0, float(cutoff_hz))
    gain = 1.0 / np.sqrt(1.0 + ratio ** 4)
    return np.fft.irfft(spec * gain, n=n).astype(np.float32)


def _bandpass(x: np.ndarray, low_hz: float, high_hz: float, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Smooth FFT bandpass filter for sculpted air whooshes and shimmers."""
    n = len(x)
    if n < 4:
        return x.astype(np.float32)
    freqs = np.fft.rfftfreq(n, d=1.0 / sr)
    spec = np.fft.rfft(x)
    lo = max(15.0, float(low_hz))
    hi = max(lo + 40.0, float(high_hz))
    hp = (freqs / lo) ** 2 / np.sqrt(1.0 + (freqs / lo) ** 4)
    lp = 1.0 / np.sqrt(1.0 + (freqs / hi) ** 4)
    return np.fft.irfft(spec * hp * lp, n=n).astype(np.float32)


def _swept_noise(
    duration: float,
    f_start: float,
    f_peak: float,
    f_end: float,
    peak_pos: float = 0.5,
    pan_start: float = -0.6,
    pan_end: float = 0.6,
    seed: int = 101,
    sr: int = SAMPLE_RATE,
) -> np.ndarray:
    """Stereo air whoosh built by blending low/mid/high filtered noise bands along a time curve."""
    n = max(16, int(round(duration * sr)))
    rng = np.random.default_rng(seed)
    white = rng.standard_normal(n).astype(np.float32)
    low = _bandpass(white, max(60.0, min(f_start, f_end) * 0.7), max(280.0, min(f_start, f_end) * 2.0), sr)
    mid = _bandpass(white, 260.0, max(900.0, f_peak * 0.65), sr)
    high = _bandpass(white, max(600.0, f_peak * 0.45), min(12000.0, f_peak * 1.45), sr)

    t = np.linspace(0.0, 1.0, n, dtype=np.float32)
    # Bell envelope peaking right at peak_pos (where the visual cut lands)
    left_mask = t <= peak_pos
    env = np.empty(n, dtype=np.float32)
    p = max(0.05, min(0.95, peak_pos))
    env[left_mask] = np.sin(0.5 * math.pi * (t[left_mask] / p)) ** 1.6
    env[~left_mask] = np.sin(0.5 * math.pi * ((1.0 - t[~left_mask]) / (1.0 - p))) ** 1.9

    # Crossfade frequency bands so the whoosh sweeps upward into the cut and exhales downward
    mono = (
        low * (0.65 * (1.0 - env) + 0.25)
        + mid * (0.90 * env)
        + high * (0.85 * (env ** 1.8))
    ) * env

    # Normalize peak to 0.85
    peak = float(np.max(np.abs(mono)) or 1.0)
    mono = (mono / peak) * 0.85

    # Stereo movement (left -> right or right -> left)
    pan = np.linspace(pan_start, pan_end, n, dtype=np.float32)
    angle = (pan + 1.0) * (math.pi / 4.0)
    left = mono * np.cos(angle)
    right = mono * np.sin(angle)
    return np.stack([left, right], axis=1).astype(np.float32)


def synthesize_cue(kind: str, seed: int = 42, sr: int = SAMPLE_RATE) -> Tuple[np.ndarray, float]:
    """Synthesizes a stereo float32 SFX cue and returns (stereo_array, anchor_offset_seconds).
    `anchor_offset_seconds` is the exact point inside the cue that should align with the cut/beat."""
    k = (kind or "whoosh").strip().lower()

    if k in ("whoosh", "whip_whoosh"):
        dur = 0.42 if k == "whip_whoosh" else 0.52
        anchor = dur * 0.50
        direction = 1.0 if (seed % 2 == 0) else -1.0
        st = _swept_noise(
            dur,
            f_start=180.0,
            f_peak=3600.0 if k == "whip_whoosh" else 2400.0,
            f_end=150.0,
            peak_pos=0.50,
            pan_start=-0.75 * direction,
            pan_end=0.75 * direction,
            seed=seed,
            sr=sr,
        )
        # Add subtle chesty air punch at center
        n = len(st)
        t = np.linspace(0.0, dur, n, dtype=np.float32)
        punch_env = np.exp(-((t - anchor) / 0.055) ** 2)
        sub = np.sin(2.0 * math.pi * 82.0 * t) * punch_env * 0.30
        st[:, 0] += sub
        st[:, 1] += sub
        return st * 0.42, anchor

    if k == "zoom_whoosh":
        dur = 0.52
        anchor = 0.30
        st = _swept_noise(dur, 140.0, 3200.0, 180.0, peak_pos=anchor / dur, pan_start=-0.35, pan_end=0.35, seed=seed, sr=sr)
        n = len(st)
        t = np.linspace(0.0, dur, n, dtype=np.float32)
        # Pitch-drop thump right at anchor
        dt = np.maximum(0.0, t - anchor)
        freq = 95.0 * np.exp(-dt * 9.0) + 34.0
        phase = 2.0 * math.pi * np.cumsum(freq) / sr
        boom_env = np.where(t >= anchor, np.exp(-dt * 7.5), np.exp(-((anchor - t) / 0.015) ** 2))
        boom = np.sin(phase) * boom_env * 0.55
        st[:, 0] += boom
        st[:, 1] += boom
        return st * 0.48, anchor

    if k in ("flash_shimmer", "golden_shimmer"):
        dur = 0.72
        anchor = 0.24
        n = int(round(dur * sr))
        t = np.linspace(0.0, dur, n, dtype=np.float32)
        # Soft airy swell
        air = _swept_noise(dur, 350.0, 4200.0, 500.0, peak_pos=anchor / dur, pan_start=-0.4, pan_end=0.4, seed=seed, sr=sr)
        # Warm crystalline wedding shimmer triad (D5, A5, F#6) with gentle vibrato
        env = np.where(t < anchor, (t / max(0.01, anchor)) ** 1.4, np.exp(-(t - anchor) * 4.2))
        freqs = (587.33, 880.0, 1479.98) if k == "golden_shimmer" else (659.25, 987.77, 1975.53)
        chime_l = np.zeros(n, dtype=np.float32)
        chime_r = np.zeros(n, dtype=np.float32)
        for idx, f0 in enumerate(freqs):
            w = 0.26 / (idx + 1)
            chime_l += np.sin(2.0 * math.pi * (f0 * 0.9985) * t) * w
            chime_r += np.sin(2.0 * math.pi * (f0 * 1.0015) * t) * w
        st = air * 0.32 + np.stack([chime_l * env, chime_r * env], axis=1) * 0.30
        return st * 0.44, anchor

    if k in ("dissolve_swell", "ethereal_swell"):
        dur = 0.95
        anchor = dur * 0.45
        n = int(round(dur * sr))
        t = np.linspace(0.0, dur, n, dtype=np.float32)
        air = _swept_noise(dur, 120.0, 950.0, 140.0, peak_pos=0.45, pan_start=-0.3, pan_end=0.3, seed=seed, sr=sr)
        env = np.clip(np.sin(math.pi * (t / dur)), 0.0, None) ** 1.5
        warm = (
            0.55 * np.sin(2.0 * math.pi * 220.0 * t)
            + 0.30 * np.sin(2.0 * math.pi * 329.63 * t)
            + 0.15 * np.sin(2.0 * math.pi * 440.0 * t)
        ) * env
        st = air * 0.28 + np.stack([warm, warm * 0.96], axis=1) * 0.14
        return st * 0.30, anchor

    if k == "shutter_snap":
        dur = 0.26
        anchor = 0.03
        n = int(round(dur * sr))
        rng = np.random.default_rng(seed)
        t = np.linspace(0.0, dur, n, dtype=np.float32)
        noise = rng.standard_normal(n).astype(np.float32)
        # Dual DSLR mirror + curtain clicks (at 30ms and 68ms)
        c1 = np.exp(-((t - 0.030) / 0.0045) ** 2)
        c2 = np.exp(-((t - 0.068) / 0.0055) ** 2) * 0.72
        click = _bandpass(noise, 1100.0, 7200.0, sr) * (c1 + c2)
        body = np.sin(2.0 * math.pi * 210.0 * t) * (c1 * 0.35 + c2 * 0.22)
        mono = click * 1.4 + body
        peak = float(np.max(np.abs(mono)) or 1.0)
        mono = (mono / peak) * 0.45
        return np.stack([mono, mono * 0.94], axis=1).astype(np.float32), anchor

    if k in ("drop_impact", "speed_ramp_drop", "sub_pulse"):
        dur = 0.95 if k != "sub_pulse" else 0.42
        anchor = 0.28 if k == "speed_ramp_drop" else 0.04
        n = int(round(dur * sr))
        t = np.linspace(0.0, dur, n, dtype=np.float32)
        dt = np.maximum(0.0, t - anchor)
        # Sub-bass exponential pitch drop (72Hz -> 29Hz)
        freq = 44.0 * np.exp(-dt * 4.8) + 29.0
        phase = 2.0 * math.pi * np.cumsum(freq) / sr
        decay = 3.2 if k != "sub_pulse" else 8.0
        sub_env = np.where(t >= anchor, np.exp(-dt * decay), np.exp(-((anchor - t) / 0.012) ** 2))
        sub = np.sin(phase) * sub_env * 0.80
        # Crisp transient click at impact
        rng = np.random.default_rng(seed)
        hit_noise = _bandpass(rng.standard_normal(n).astype(np.float32), 200.0, 2200.0, sr)
        hit = hit_noise * np.exp(-((t - anchor) / 0.028) ** 2) * 0.45
        st = np.stack([sub + hit, sub + hit * 0.95], axis=1).astype(np.float32)
        if k == "speed_ramp_drop":
            lead = _swept_noise(dur, 180.0, 3400.0, 220.0, peak_pos=anchor / dur, pan_start=-0.6, pan_end=0.6, seed=seed, sr=sr)
            st += lead * 0.45
        gain = 0.56 if k != "sub_pulse" else 0.36
        return st * gain, anchor

    if k == "riser":
        dur = 1.65
        anchor = 1.52
        n = int(round(dur * sr))
        t = np.linspace(0.0, dur, n, dtype=np.float32)
        u = np.clip(t / anchor, 0.0, 1.0)
        # Rising tension sweep + airy noise crescendo ending sharply at anchor
        air = _swept_noise(dur, 160.0, 5200.0, 300.0, peak_pos=anchor / dur, pan_start=-0.5, pan_end=0.5, seed=seed, sr=sr)
        freq = 110.0 * (2.0 ** (u * 2.2))
        phase = 2.0 * math.pi * np.cumsum(freq) / sr
        tone_env = np.where(t <= anchor, u ** 2.1, np.exp(-(t - anchor) * 28.0))
        tone = (np.sin(phase) * 0.6 + np.sin(phase * 1.5) * 0.25) * tone_env
        st = air * 0.48 + np.stack([tone, tone * 0.98], axis=1) * 0.22
        return st * 0.45, anchor

    if k == "film_burn_whoosh":
        dur = 0.48
        anchor = 0.24
        st = _swept_noise(dur, 220.0, 4600.0, 260.0, peak_pos=0.5, pan_start=-0.55, pan_end=0.55, seed=seed, sr=sr)
        n = len(st)
        rng = np.random.default_rng(seed + 7)
        t = np.linspace(0.0, dur, n, dtype=np.float32)
        # Subtle warm analog flutter crackle
        flutter = (0.5 + 0.5 * np.sin(2.0 * math.pi * 24.0 * t)) * np.exp(-((t - anchor) / 0.14) ** 2)
        crackle = _bandpass(rng.standard_normal(n).astype(np.float32), 1600.0, 6800.0, sr) * flutter * 0.25
        st[:, 0] += crackle
        st[:, 1] += crackle * 0.9
        return st * 0.42, anchor

    # Default clean cinema whoosh
    return synthesize_cue("whoosh", seed=seed, sr=sr)


def build_sfx_track(
    cues: List[Dict[str, Any]],
    total_duration: float,
    out_wav_path: str,
    sr: int = SAMPLE_RATE,
) -> Optional[str]:
    """Mixes a list of SFX cues [{"at": seconds, "kind": str, "gain": float}] into a
    single broadcast-ready 48 kHz 16-bit stereo WAV track aligned to timeline 00:00:00:00."""
    if not cues or total_duration <= 0:
        return None

    total_samples = max(sr, int(round((total_duration + 1.0) * sr)))
    mix = np.zeros((total_samples, 2), dtype=np.float32)

    placed = 0
    for idx, cue in enumerate(cues):
        kind = str(cue.get("kind") or "").strip().lower()
        if not kind or kind == "none":
            continue
        at = float(cue.get("at") or 0.0)
        gain = float(cue.get("gain", 1.0))
        gain = max(0.1, min(1.8, gain))
        buf, anchor = synthesize_cue(kind, seed=100 + idx * 17, sr=sr)
        start_sample = int(round((at - anchor) * sr))
        src_start = 0
        dst_start = start_sample
        if dst_start < 0:
            src_start = -dst_start
            dst_start = 0
        length = min(len(buf) - src_start, total_samples - dst_start)
        if length <= 0:
            continue
        mix[dst_start:dst_start + length] += buf[src_start:src_start + length] * gain
        placed += 1

    if not placed:
        return None

    # Soft studio limiter (tanh knee above 0.82 so overlapping cues never clip)
    peak = float(np.max(np.abs(mix)))
    if peak > 0.85:
        mix = np.tanh(mix / max(peak, 1.0) * 1.15) * 0.88

    pcm = np.clip(mix * 32767.0, -32767, 32767).astype(np.int16)
    os.makedirs(os.path.dirname(os.path.abspath(out_wav_path)), exist_ok=True)
    with wave.open(out_wav_path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return out_wav_path


def plan_sfx_cues_from_entries(
    entries: List[Dict[str, Any]],
    drop_times: Optional[List[float]] = None,
) -> List[Dict[str, Any]]:
    """Derives frame-accurate SFX cues automatically from each timeline clip's transition,
    video FX, and musical drop alignment so every visual effect has matched audio."""
    cues: List[Dict[str, Any]] = []
    drops = [float(d) for d in (drop_times or []) if d is not None]

    for idx, e in enumerate(entries):
        t_start = float(e.get("timeline_start") or 0.0)
        t_dur = float(e.get("duration") or 0.0)
        trans = str(e.get("transition") or "cut").strip().lower()
        fx = str(e.get("fx") or "none").strip().lower()
        explicit_sfx = str(e.get("sfx") or "auto").strip().lower()

        if explicit_sfx == "none":
            continue

        # 1. Explicit SFX requested by Smart AI Director
        if explicit_sfx and explicit_sfx != "auto":
            cues.append({"at": t_start, "kind": explicit_sfx, "gain": 0.95})

        # 2. Transition-matched SFX (lands right on the cut boundary between clips)
        if idx > 0 and trans in TRANSITION_SFX_MAP:
            cues.append({"at": t_start, "kind": TRANSITION_SFX_MAP[trans], "gain": 0.92})

        # 3. Video-FX & Speed-Change matched SFX (so video effects & speed ramps feel sonically alive!)
        speed_pct = int(e.get("speed_percent") or 100)
        if fx in FX_SFX_MAP:
            fx_cue = FX_SFX_MAP[fx]
            # Avoid doubling golden_shimmer if transition already triggered it at exact same time
            if not (idx > 0 and TRANSITION_SFX_MAP.get(trans) == fx_cue):
                if fx == "speed_ramp_out":
                    fx_at = max(t_start, t_start + t_dur - 0.25)
                elif fx == "speed_ramp":
                    fx_at = t_start + 0.28
                else:
                    fx_at = t_start + 0.04
                cues.append({"at": fx_at, "kind": fx_cue, "gain": 0.88})
        elif speed_pct >= 135:
            # Fast-motion clip gets a tight kinetic whoosh accent
            cues.append({"at": t_start + 0.05, "kind": "whoosh", "gain": 0.78})
        elif speed_pct <= 70 and idx > 0 and trans == "cut":
            # Dramatic slow-motion hero moment gets a gentle atmospheric breath
            cues.append({"at": t_start + 0.05, "kind": "ethereal_swell", "gain": 0.65})

        # 4. Musical drop riser + boom when a cut lands within 0.35s of a major song drop
        if idx > 0 and drops:
            for d in drops:
                if abs(t_start - d) <= 0.35:
                    if t_start >= 1.5:
                        cues.append({"at": t_start, "kind": "riser", "gain": 0.80})
                    if fx != "speed_ramp":
                        cues.append({"at": t_start, "kind": "drop_impact", "gain": 0.85})
                    break

    return cues
