"""
Timeline arithmetic audit: every plan the app builds must be internally consistent, and what reaches the
editors must match the plan.

For each cut:   duration == timeline_end - timeline_start
                cuts are back to back, starting at 0
                source span == duration x speed        (frames and, when present, seconds)
                in/out lie inside the source clip
For the plan:   total_duration == end of the last cut; markers sit on cut starts; duck regions and captions
                lie inside their cuts.
For the XML:    the video track is as long as the plan and every clip starts where the plan says (so beats,
                markers and music ducking line up in Premiere / EDIUS / Resolve).
"""

import os
import sys
import xml.etree.ElementTree as ET

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from packages.ai_engine.story_planner import story_planner  # noqa: E402
from tests.test_story_director import wedding  # noqa: E402,F401  (fixture: 25 and 50 fps clips)
from tests.test_music_story import _music, _speechify  # noqa: E402

FRAME = 1.6     # tolerance in source frames for int() / round() of in and out


def check_plan(plan, clips, label=""):
    by = {c["file_path"]: c for c in clips}
    entries = plan["clips"]
    assert entries, label
    t = 0.0
    for i, e in enumerate(entries):
        where = f"{label} cut {i} {os.path.basename(e['file_path'])}"
        assert abs(e["timeline_start"] - t) < 0.011, f"{where}: gap/overlap at {e['timeline_start']} (expected {t})"
        assert abs((e["timeline_end"] - e["timeline_start"]) - e["duration"]) < 0.011, f"{where}: duration != end-start"
        src = by.get(e.get("source_file_path") or e["file_path"])
        fps = float(e.get("native_fps") or (src or {}).get("native_fps") or 25.0)
        speed = float(e.get("speed", 1.0) or 1.0)
        if not e.get("is_still"):
            span = (e["out_frame"] - e["in_frame"]) / fps
            assert abs(span - e["duration"] * speed) <= FRAME / fps + 0.011, \
                f"{where}: source span {span:.3f}s != duration {e['duration']} x speed {speed}"
            if "in_seconds" in e and "out_seconds" in e:
                assert abs((e["out_seconds"] - e["in_seconds"]) - e["duration"] * speed) < 0.03, \
                    f"{where}: in/out seconds {e['in_seconds']}-{e['out_seconds']} != duration x speed"
                assert abs(e["in_frame"] - e["in_seconds"] * fps) <= FRAME, f"{where}: in_frame != in_seconds x fps"
            if src and not e.get("fx_rendered"):
                assert e["in_frame"] >= 0 and e["out_frame"] <= src["total_frames"] + 1, f"{where}: outside the clip"
        assert abs(e.get("speed_percent", 100) - round(speed * 100)) <= 1, f"{where}: speed and speed_percent differ"
        t = e["timeline_end"]
    assert abs(plan["total_duration"] - t) < 0.02, f"{label}: total_duration {plan['total_duration']} != {t}"
    starts = [e["timeline_start"] for e in entries]
    for m in plan.get("markers") or []:
        assert any(abs(m["seconds"] - s) < 0.011 for s in starts), f"{label}: marker at {m['seconds']} is not on a cut"
    for d in plan.get("duck_regions") or []:
        assert any(abs(d["start"] - e["timeline_start"]) < 0.011 and abs(d["end"] - e["timeline_end"]) < 0.011
                   for e in entries if e.get("duck_music")), f"{label}: duck region {d} matches no vows cut"
    for c in plan.get("captions") or []:
        assert any(e["timeline_start"] - 0.01 <= c["start"] < c["end"] <= e["timeline_end"] + 0.01
                   for e in entries if e.get("vow_text")), f"{label}: caption {c} is outside its cut"


def _plans(clips):
    m = _music()
    b = m["beat_times"]
    return {
        "teaser classic": story_planner.plan_teaser(clips, target_duration=30.0),
        "teaser classic beats": story_planner.plan_teaser(clips, target_duration=30.0, beat_times=b),
        "highlight classic beats": story_planner.plan_highlight(clips, target_duration=90.0, beat_times=b),
        "full film": story_planner.plan_full_film(clips),
        "teaser director": story_planner.plan_teaser(clips, target_duration=36.0, story_mode="wedding"),
        "teaser director music": story_planner.plan_teaser(clips, target_duration=36.0, story_mode="wedding", beat_times=b, music_info=m),
        "highlight director music": story_planner.plan_highlight(clips, target_duration=90.0, story_mode="wedding", beat_times=b, music_info=m),
        "reel music": story_planner.plan_reel(clips, beat_times=b, music_info=m),
        "same day music": story_planner.plan_same_day_edit(clips, target_duration=60.0, beat_times=b, music_info=m),
    }


def _with_vows(wedding):
    clips = [dict(c) for c in wedding]
    _speechify(clips)
    pher = next(c for c in clips if c["moment"] == "pheras")
    pher["vow_line"] = {"text": "Main hamesha saath rahungi.", "start": 3.0, "end": 5.2, "rank": 0}
    return clips


def test_every_planner_is_consistent(wedding):
    clips = _with_vows(wedding)
    for label, plan in _plans(clips).items():
        check_plan(plan, clips, label)


def test_slow_motion_cuts_exist_in_the_audit(wedding):
    """The audit is only worth something if it sees retimed cuts."""
    clips = _with_vows(wedding)
    speeds = {e.get("speed", 1.0) for p in _plans(clips).values() for e in p["clips"]}
    assert 0.5 in speeds and 1.0 in speeds


def test_snap_to_beats_keeps_every_cut_consistent(wedding):
    backend = pytest.importorskip("packages.desktop_app.backend")
    clips = _with_vows(wedding)
    beats = [round(0.48 * i, 3) for i in range(1, 200)]
    for label in ("teaser classic", "teaser director", "highlight director music"):
        plan = _plans(clips)[label]
        for e in plan["clips"]:                       # give the cuts in/out seconds like Smart AI's cuts have
            fps = float(next(c for c in clips if c["file_path"] == e["file_path"])["native_fps"])
            e["in_seconds"], e["out_seconds"] = round(e["in_frame"] / fps, 3), round(e["out_frame"] / fps, 3)
        before = [e["timeline_end"] for e in plan["clips"]]
        backend._snap_to_beats(plan, beats)
        check_plan(plan, clips, label + " snapped")
        ends = [e["timeline_end"] for e in plan["clips"][:-1]]
        if plan.get("music_out"):
            # already cut to its own song (bars, drops, song end): snapping again must not touch it
            assert [e["timeline_end"] for e in plan["clips"]] == before
            continue
        on_beat = [x for x in ends if min(abs(x - b) for b in beats) < 0.011]
        assert len(on_beat) >= len(ends) * 0.7, f"{label}: only {len(on_beat)}/{len(ends)} cuts on a beat"


# ---------------------------------------------------------------- Smart AI cut list

@pytest.fixture
def project(wedding, tmp_path, monkeypatch):
    import json
    b = pytest.importorskip("packages.desktop_app.backend")
    monkeypatch.setattr(b, "OUTPUT_DIR", str(tmp_path))
    data = {"folder": os.path.dirname(wedding[0]["file_path"]), "project_name": "Test", "mode": "wedding",
            "audio": "", "analyzed": [dict(c) for c in wedding], "plans": {}, "target_nle": "resolve"}
    (tmp_path / "last_plan.json").write_text(json.dumps(data))
    return b


def test_smart_ai_cut_list_is_consistent(project, wedding):
    cuts = [{"clip": 0, "in": 1.0, "out": 3.0}, {"clip": 3, "in": 1.0, "out": 3.0, "speed_percent": 50},
            {"clip": 4, "in": 2.0, "out": 3.5, "speed_percent": 150}, {"clip": 15, "in": 2.0, "out": 5.0, "live_sound": True}]
    project.director_call("director_build_timeline", {"key": "math", "cuts": cuts, "editor": "none", "auto_sfx": False,
                                                       "color_balance": "none"})
    _, data = project._dir_project()
    plan = data["plans"]["math"]
    check_plan(plan, wedding, "smart ai cuts")
    assert plan["total_duration"] == pytest.approx(2.0 + 4.0 + 1.0 + 3.0, abs=0.15)


# ---------------------------------------------------------------- what reaches the editor

def _xml_track(xml_path):
    root = ET.parse(xml_path).getroot()
    track = next(t for t in root.iter("track") if t.find("clipitem") is not None)   # first video track
    items = [(int(c.findtext("start")), int(c.findtext("end")), int(c.findtext("in")), int(c.findtext("out")))
             for c in track.findall("clipitem")]
    return items


@pytest.mark.parametrize("label", ["teaser classic", "teaser director music", "highlight director music"])
def test_premiere_xml_matches_the_plan(project, wedding, tmp_path, label):
    """Slow motion must not shorten the sequence: each clip starts where the plan says (25 fps sequence)."""
    clips = _with_vows(wedding)
    plan = _plans(clips)[label]
    assert any(e.get("speed", 1.0) != 1.0 for e in plan["clips"])
    project.prepare_plan_for_editors(plan, str(tmp_path / "baked"))
    check_plan(plan, clips, label + " prepared")
    from packages.core_premiere.premiere_adapter import premiere_adapter
    res = premiere_adapter.export_plan_to_premiere_xml(plan, output_dir=str(tmp_path))
    assert res["success"], res
    items = _xml_track(res["xml_path"])
    assert len(items) == len(plan["clips"])
    for (start, end, tin, tout), e in zip(items, plan["clips"]):
        assert abs(start / 25.0 - e["timeline_start"]) <= 0.09, f"{label}: {e['clip_name']} starts at {start / 25.0}s, plan {e['timeline_start']}s"
        assert end - start == tout - tin
    assert abs(items[-1][1] / 25.0 - plan["total_duration"]) <= 0.09


def test_edius_xml_matches_the_plan(project, wedding, tmp_path):
    clips = _with_vows(wedding)
    plan = _plans(clips)["teaser director music"]
    project.prepare_plan_for_editors(plan, str(tmp_path / "baked"))
    from packages.core_edius.edius_adapter import edius_adapter
    out = str(tmp_path / "t_EDIUS.xml")
    res = edius_adapter.export_plan_to_edius_xml(plan=plan, output_xml_path=out, sequence_name=plan["sequence_name"])
    assert res.get("success"), res
    items = _xml_track(out)
    assert abs(items[-1][1] / 25.0 - plan["total_duration"]) <= 0.2
