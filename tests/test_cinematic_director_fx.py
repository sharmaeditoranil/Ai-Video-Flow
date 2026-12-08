"""
Tests for the v1.1.25 Cinematic Smart AI Director Engine:
1. Background-compensated subject-action window detection (trims waiting head & dead tail even with camera drift).
2. Automatic action-window enforcement inside director_build_timeline (no waiting frames slip through).
3. Audio-matched Transition & Video-FX stereo SFX synthesis and 48 kHz WAV mixing.
4. Plugin-free FFmpeg cinematic video FX + per-clip auto color balancing & 3D LUT generation.
5. Native FCP7 XML <transitionitem> + dedicated SFX audio track injection in Premiere Pro & EDIUS XMLs.
"""

import json
import os
import sys
import wave
import xml.etree.ElementTree as ET

import cv2
import numpy as np
import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _make_acting_clip(path: str, fps: int = 25, total_s: float = 8.0, act_start: float = 2.5, act_end: float = 5.5) -> str:
    """Creates a synthetic video:
    - [0 .. act_start]: subject stands completely still (waiting for cue) while background gently drifts!
    - [act_start .. act_end]: subject moves actively across the frame (acting!)
    - [act_end .. total_s]: subject stops still again (dead tail).
    """
    w, h = 320, 180
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    out = cv2.VideoWriter(path, fourcc, fps, (w, h))
    total_f = int(fps * total_s)
    for f in range(total_f):
        t = f / fps
        frame = np.full((h, w, 3), (45, 52, 68), dtype=np.uint8)
        # Subtle background texture
        cv2.rectangle(frame, (10, 10), (310, 170), (62, 70, 88), 2)
        # Subject actor in center-foreground: static during waiting head & tail, moving during acting span!
        if act_start <= t <= act_end:
            u = (t - act_start) / max(0.1, act_end - act_start)
            cx = int(110 + 100 * np.sin(u * np.pi * 2.0))
            cy = int(90 + 24 * np.cos(u * np.pi * 3.0))
        else:
            cx, cy = 110, 90
        cv2.circle(frame, (cx, cy), 28, (90, 170, 230), -1)
        cv2.rectangle(frame, (cx - 18, cy + 28), (cx + 18, cy + 72), (55, 110, 210), -1)
        out.write(frame)
    out.release()
    return path


def test_subject_action_detector_trims_waiting_head_and_dead_tail(tmp_path):
    from packages.ai_engine.in_clip_trimmer import InClipTrimmer

    clip_path = _make_acting_clip(str(tmp_path / "bride_acting.mp4"), fps=25, total_s=8.0, act_start=2.5, act_end=5.5)
    trimmer = InClipTrimmer(sample_fps=10, cache_dir=str(tmp_path / "cache"))
    res = trimmer.analyze_clip(clip_path, use_cache=False, wedding=False)

    assert res["has_subject_action"] is True
    # Waiting head (0..2.5s) MUST be trimmed off, and dead tail (5.5..8.0s) MUST be trimmed off!
    assert 1.8 <= res["action_start_seconds"] <= 3.0, f"Unexpected action_start: {res}"
    assert 5.0 <= res["action_end_seconds"] <= 6.3, f"Unexpected action_end: {res}"
    assert res["dead_head_seconds"] >= 1.8
    assert res["dead_tail_seconds"] >= 1.5
    assert isinstance(res["motion_curve"], list) and len(res["motion_curve"]) >= 7


def test_cinematic_sfx_synthesizes_matched_stereo_wav(tmp_path):
    from packages.ai_engine import cinematic_sfx

    entries = [
        {"timeline_start": 0.0, "duration": 2.5, "transition": "cut", "fx": "slow_push_in", "sfx": "auto"},
        {"timeline_start": 2.5, "duration": 2.0, "transition": "whip_pan", "fx": "speed_ramp", "sfx": "auto"},
        {"timeline_start": 4.5, "duration": 2.2, "transition": "light_leak", "fx": "golden_leak", "sfx": "auto"},
        {"timeline_start": 6.7, "duration": 1.8, "transition": "dip_white", "fx": "shutter_flash", "sfx": "auto"},
    ]
    cues = cinematic_sfx.plan_sfx_cues_from_entries(entries, drop_times=[2.5])
    kinds = {c["kind"] for c in cues}
    assert "whip_whoosh" in kinds
    assert "speed_ramp_drop" in kinds
    assert "golden_shimmer" in kinds
    assert "flash_shimmer" in kinds
    assert "shutter_snap" in kinds
    assert "riser" in kinds

    wav_path = str(tmp_path / "sfx_mix.wav")
    out = cinematic_sfx.build_sfx_track(cues, total_duration=8.5, out_wav_path=wav_path)
    assert out == wav_path and os.path.isfile(wav_path)
    with wave.open(wav_path, "rb") as wf:
        assert wf.getnchannels() == 2
        assert wf.getframerate() == 48000
        assert wf.getsampwidth() == 2
        assert wf.getnframes() >= int(8.5 * 48000)


def test_cinematic_fx_color_balance_and_render_subclip(tmp_path):
    from packages.ai_engine import cinematic_fx

    clip_path = _make_acting_clip(str(tmp_path / "hero.mp4"), fps=25, total_s=5.0, act_start=1.0, act_end=4.0)
    lut = cinematic_fx.ensure_wedding_balance_lut(str(tmp_path / "luts"), "auto_wedding")
    assert os.path.isfile(lut) and "LUT_3D_SIZE 33" in open(lut).read()

    for fx_name in ("golden_leak", "dreamy_halation", "beat_pulse", "speed_ramp", "speed_ramp_out", "cinematic_slowmo", "fast_motion", "shutter_flash", "slow_push_in", "film_burn"):
        res = cinematic_fx.render_fx_subclip(
            source_path=clip_path,
            in_seconds=1.0,
            out_seconds=2.4,
            out_dir=str(tmp_path / "fx"),
            fx=fx_name,
            color_preset="auto_wedding",
            aspect="16:9",
            fps=25.0,
            beat_offsets=[0.5],
        )
        assert res is not None and os.path.isfile(res["file_path"]), f"FX render failed for {fx_name}"
        assert os.path.getsize(res["file_path"]) > 4096, f"Empty render for {fx_name}"


def test_director_build_timeline_enforces_acting_window_transitions_sfx_and_xml(tmp_path, monkeypatch):
    from packages.desktop_app import backend
    from packages.core_edius.edius_adapter import edius_adapter
    from packages.core_premiere.premiere_adapter import premiere_adapter

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    monkeypatch.setattr(backend, "OUTPUT_DIR", str(out_dir))

    clip_path = _make_acting_clip(str(tmp_path / "dance.mp4"), fps=25, total_s=8.0, act_start=2.5, act_end=5.5)
    plan_file = out_dir / "last_plan.json"
    plan_data = {
        "mode": "wedding",
        "project_name": "Anil_Wedding_Test",
        "folder": str(tmp_path),
        "target_nle": "edius",
        "analyzed": [{
            "file_path": clip_path,
            "camera": "Cam 01",
            "duration": 8.0,
            "native_fps": 25.0,
            "in_seconds": 2.5,
            "out_seconds": 5.5,
            "action_start_seconds": 2.5,
            "action_end_seconds": 5.5,
            "action_peak_seconds": 4.0,
            "has_subject_action": True,
            "motion_curve": [10, 12, 65, 88, 92, 74, 14, 10],
            "quality_score": 90.0,
            "shot_type": "mid",
        }],
        "plans": {},
    }
    plan_file.write_text(json.dumps(plan_data), encoding="utf-8")

    # Even if cut 0 accidentally asks for waiting prelude 0.0..2.0, action-window guard shifts it to 2.5..4.5!
    res = backend.director_call("director_build_timeline", {
        "key": "teaser",
        "sequence_name": "Acting_FX_Test",
        "color_balance": "auto_wedding",
        "auto_sfx": True,
        "editor": "none",
        "cuts": [
            {"clip": 0, "in": 0.0, "out": 2.0, "transition": "cut", "fx": "none", "note": "Hook"},
            {"clip": 0, "in": 2.6, "out": 4.8, "transition": "light_leak", "fx": "golden_leak", "note": "Golden swell"},
        ],
    })
    assert res["trimmed_to_action"] >= 1
    assert res["sfx_cues"] >= 1 and os.path.isfile(res["sfx_track"])
    assert res["fx_rendered"] >= 1

    saved = json.loads(open(res["plan_file"], encoding="utf-8").read())
    built_plan = saved["plans"]["teaser"]
    # Cut 0 was shifted cleanly past the 0..2.5s waiting prelude!
    assert built_plan["clips"][0]["in_seconds"] >= 2.4

    # Verify BOTH EDIUS XML and Premiere XML contain <transitionitem> + SFX audio track cleanly
    edius_xml = str(tmp_path / "test_edius.xml")
    e_res = edius_adapter.export_plan_to_edius_xml(built_plan, edius_xml, sequence_name="Acting_FX_Test")
    assert e_res["success"] is True
    backend._add_voiceover_xml("", built_plan, edius_xml)
    e_root = ET.parse(edius_xml).getroot()
    assert len(e_root.findall(".//transitionitem")) >= 1
    assert any("SFX_" in (n.text or "") for n in e_root.findall(".//audio//clipitem/name"))

    p_res = premiere_adapter.export_plan_to_premiere_xml(built_plan, output_dir=str(tmp_path / "prem"))
    assert p_res["success"] is True
    backend._add_voiceover_xml("", built_plan, p_res["xml_path"])
    p_root = ET.parse(p_res["xml_path"]).getroot()
    assert len(p_root.findall(".//transitionitem")) >= 1
    assert any("SFX_" in (n.text or "") for n in p_root.findall(".//audio//clipitem/name"))
