"""
Tests for "finish it here": the finished MP4 rendered from a plan (packages/ai_engine/final_render.py), the
automatic finishing pass (transitions / effects that follow the story and the song) and the app wiring
(deliver = video, Final Videos folder, Smart AI's render tool).

The renders use the small generated clips of the Story Director tests at preview quality, so they are fast.
"""

import json
import os
import re
import subprocess
import sys

import numpy as np
import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from packages.ai_engine import final_render as fr  # noqa: E402
from packages.ai_engine import story_planner as sp  # noqa: E402
from packages.ai_engine.story_planner import story_planner  # noqa: E402
from tests.test_story_director import wedding  # noqa: E402,F401
from tests.test_music_story import _music, _speechify  # noqa: E402


def probe(path):
    """(video frames, width, height, has audio) of a rendered file."""
    p = subprocess.run([fr._ffmpeg(), "-hide_banner", "-i", path, "-map", "0:v:0", "-c", "copy", "-f", "null", "-"],
                       capture_output=True, text=True)
    frames = int(re.findall(r"frame=\s*(\d+)", p.stderr)[-1])
    w, h = map(int, re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", p.stderr).groups())
    return frames, w, h, "Audio:" in p.stderr


def _song(path, seconds=40.0):
    import soundfile as sf
    t = np.arange(int(seconds * 22050)) / 22050
    sf.write(path, (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), 22050)
    return path


# ---------------------------------------------------------------- the finishing pass

def test_auto_finish_follows_story_and_song(wedding):
    clips = [dict(c) for c in wedding]
    _speechify(clips)
    m = _music()
    plan = story_planner.plan_teaser(clips, target_duration=36.0, story_mode="wedding", beat_times=m["beat_times"], music_info=m)
    cuts = plan["clips"]
    assert cuts[0].get("fx") == "slow_push_in" and "transition" not in cuts[0]
    assert cuts[-1]["transition"] == "cross_dissolve" and cuts[-1]["fx"] == "slow_push_in"     # hero ending
    for prev, e in zip(cuts, cuts[1:]):
        if e.get("duck_music") or prev.get("duck_music"):
            assert e["transition"] == "cross_dissolve"                 # vows glide in and out
        elif "on the drop" in e["why"]:
            assert e["transition"] == "dip_white"                      # a flash on the drop
        elif e["act"] == prev["act"] and e["act"] != "Hero ending":
            assert e["transition"] == "cut"                            # the rhythm inside an act stays clean
    kinds = {e.get("transition") for e in cuts[1:]}
    assert "cut" in kinds and len(kinds) >= 2
    assert sum(1 for e in cuts if e.get("fx") == "warm_glow") <= 3
    assert not any(e.get("fx") for e in cuts if e.get("duck_music"))   # never an effect on a spoken line


def test_auto_finish_keeps_choices_already_made():
    entries = [{"act": "Hook"}, {"act": "Union", "transition": "film_burn", "fx": "none", "why": "x on the drop"}]
    sp.auto_finish(entries, {"Hook": "hook", "Union": "emotion"})
    assert entries[1]["transition"] == "film_burn" and entries[1]["fx"] == "none"


# ---------------------------------------------------------------- the render

def test_render_matches_the_plan_frame_for_frame(wedding, tmp_path):
    clips = [dict(c) for c in wedding]
    _speechify(clips)
    m = _music()
    plan = story_planner.plan_teaser(clips, target_duration=36.0, story_mode="wedding", beat_times=m["beat_times"], music_info=m)
    plan["audio"] = _song(str(tmp_path / "song.wav"))
    out = str(tmp_path / "out" / "teaser.mp4")
    steps = []
    res = fr.render_plan(plan, out, str(tmp_path / "work"), clips=clips, quality="preview",
                         on_progress=lambda pct, msg: steps.append(pct))
    frames, w, h, audio = probe(out)
    assert frames == round(plan["total_duration"] * 25)        # the plan's clock, to the frame
    assert (w, h) == (640, 360) and audio
    assert res["transitions"] >= 2 and res["cuts"] == len(plan["clips"])
    assert res["audio"]["music"] and steps and steps[-1] == 100
    # a second render reuses every piece
    t0 = os.path.getmtime(next(os.scandir(tmp_path / "work" / "pieces" / "preview")).path)
    fr.render_plan(plan, out, str(tmp_path / "work"), clips=clips, quality="preview")
    assert os.path.getmtime(next(os.scandir(tmp_path / "work" / "pieces" / "preview")).path) == t0


def test_render_reel_is_upright_and_silent_film_has_a_sound_track(wedding, tmp_path):
    clips = [dict(c) for c in wedding]
    plan = story_planner.plan_reel(clips, target_duration=12.0)
    out = str(tmp_path / "reel.mp4")
    fr.render_plan(plan, out, str(tmp_path / "work"), clips=clips, quality="preview")
    frames, w, h, audio = probe(out)
    assert (w, h) == (360, 640) and audio
    assert frames == round(plan["total_duration"] * 25)


def _first_frame_light(path):
    raw = subprocess.run([fr._ffmpeg(), "-v", "error", "-i", path, "-frames:v", "1", "-vf", "scale=32:32,format=gray", "-f", "rawvideo", "-"],
                         capture_output=True).stdout
    return float(np.frombuffer(raw, np.uint8).mean())


def test_a_reel_opens_on_its_picture_and_a_film_from_black(tmp_path):
    src = str(tmp_path / "bright.mp4")
    subprocess.run([fr._ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0xd0c0a0:s=640x360:r=25:d=3", "-pix_fmt", "yuv420p", src], check=True)
    cut = {"file_path": src, "timeline_start": 0.0, "timeline_end": 2.0, "duration": 2.0, "in_seconds": 0.0, "out_seconds": 2.0}
    light = {}
    for shape in ("9:16", "16:9"):
        out = str(tmp_path / f"{shape.replace(':', 'x')}.mp4")
        fr.render_plan({"clips": [dict(cut)], "aspect_ratio": shape, "fps": 25, "color_balance": "none"}, out, str(tmp_path / "work"), quality="preview")
        light[shape] = _first_frame_light(out)
    assert light["9:16"] > light["16:9"] + 20 and light["16:9"] < 24


def test_render_refuses_what_it_cannot_do(tmp_path):
    with pytest.raises(fr.RenderError):
        fr.render_plan({"tracks": [[]]}, str(tmp_path / "x.mp4"), str(tmp_path / "w"))
    with pytest.raises(fr.RenderError):
        fr.render_plan({"clips": [{"file_path": "/no/such/clip.mp4", "duration": 2, "timeline_start": 0, "timeline_end": 2}]},
                       str(tmp_path / "x.mp4"), str(tmp_path / "w"))


def test_duck_expression_shape():
    expr = fr._duck_expression([{"start": 10.0, "end": 14.0}])
    assert "between(t\\,10.000\\,14.000)" in expr and str(fr.DUCK_GAIN) in expr


# ---------------------------------------------------------------- app wiring

@pytest.fixture
def project(wedding, tmp_path, monkeypatch):
    b = pytest.importorskip("packages.desktop_app.backend")
    monkeypatch.setattr(b, "OUTPUT_DIR", str(tmp_path))
    data = {"folder": os.path.dirname(wedding[0]["file_path"]), "project_name": "Rohit & Priya", "mode": "wedding",
            "audio": "", "analyzed": [dict(c) for c in wedding], "plans": {}, "target_nle": "none", "deliver": "video"}
    (tmp_path / "last_plan.json").write_text(json.dumps(data))
    return b


def test_videos_land_in_the_final_videos_folder(project, wedding, tmp_path):
    _, data = project._dir_project()
    plans = {"teaser": story_planner.plan_teaser(data["analyzed"], target_duration=12.0, story_mode="wedding"),
             "full_film": {"tracks": [[]], "sequence_name": "03_Full_Wedding_Film"}}
    res = project.render_plans_to_video(project._new_job(), plans, data, quality="final")
    assert len(res) == 1 and res[0]["key"] == "teaser"
    assert os.path.isfile(res[0]["path"]) and os.path.dirname(res[0]["path"]) == str(tmp_path / "Final Videos" / "Rohit _ Priya")
    assert plans["teaser"]["final_video"] == res[0]["path"]
    assert probe(res[0]["path"])[1:3] == (1920, 1080)


def test_smart_ai_can_render_and_check_a_preview(project, wedding):
    project.director_call("director_auto_edit", {"format": "teaser", "seconds": 10, "editor": "none"})
    r = project.director_call("director_render_video", {"key": "teaser"})
    assert r["quality"] == "preview" and os.path.isfile(r["path"]) and r["path"].endswith("_preview.mp4")
    assert "director_render_video" in [t["name"] for t in project._assistant_tools()]
    assert project.director_call("director_render_video", {"key": "nope"}).get("error")
