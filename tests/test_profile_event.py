"""My Profile (plan days, work on this computer) and the event film."""
import json
import os
import re
import time

import pytest

from packages.desktop_app import backend as b
from packages.licensing.license_manager import LicenseManager

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def clips(n=30):
    return [{"path": f"/x/C{i:04d}.MP4", "duration": 12.0, "fps": 25.0, "width": 1920, "height": 1080, "abs_start": i * 60.0,
             "best_in": 2.0, "best_out": 8.0, "overall_score": 60 + i % 30, "motion_score": 50, "sharpness": 70, "moment": "varmala",
             "segments": [{"start": 2.0, "end": 8.0, "score": 60 + i % 30}]} for i in range(n)]


@pytest.mark.parametrize("key,seconds,upright,name", b.EVENT_FILMS)
def test_event_film_is_not_a_wedding(key, seconds, upright, name):
    p = b._event_film(clips(), key, seconds, "", "", [i * 0.5 for i in range(500)])
    assert p["sequence_name"] == name and p["clips"]
    assert ("9:16" in p.get("aspect_ratio", "")) == upright
    assert p["total_duration"] <= seconds * 1.15
    words = json.dumps([{k: v for k, v in c.items() if k in ("role", "story_role", "section", "label")} for c in p["clips"]]).lower()
    assert not re.search(r"bride|groom|dulh|vidai|varmala|phera", words)


def test_event_director_specs():
    specs = b._desired_director_formats("event", ["highlight", "reel"], False, False, "")
    assert [(s["key"], s["aspect"]) for s in specs] == [("highlight", "16:9"), ("reel", "9:16")]
    assert all("not a wedding" in s["style"] for s in specs)


def test_my_work(tmp_path, monkeypatch):
    monkeypatch.setattr(b, "OUTPUT_DIR", str(tmp_path))
    assert b.my_work() == {"success": True, "edits": 0, "videos": 0, "recent": [], "this_month": 0}
    for i in range(7):
        (tmp_path / f"a{i}_plan_1.json").write_text(json.dumps({"project_name": f"P{i}", "mode": "event", "plans": {"reel": {}}}))
        os.utime(tmp_path / f"a{i}_plan_1.json", (time.time() - i, time.time() - i))
    (tmp_path / "old_plan_1.json").write_text("{broken")
    os.utime(tmp_path / "old_plan_1.json", (1e9, 1e9))
    (tmp_path / b.FINAL_VIDEO_DIR / "P0").mkdir(parents=True)
    (tmp_path / b.FINAL_VIDEO_DIR / "P0" / "x.mp4").write_bytes(b"1")
    w = b.my_work()
    assert (w["edits"], w["videos"]) == (8, 1) and w["this_month"] in range(1, 8)
    assert [r["name"] for r in w["recent"]] == ["P0", "P1", "P2", "P3", "P4"]


def manager(claims, reply):
    m = LicenseManager.__new__(LicenseManager)
    import threading
    m._lock, m.machine_id, m.server_url = threading.RLock(), "M", "https://example.invalid"
    m._license_key, m._claims, m._last_error, m._ended = "AVF-T", claims, "", {}
    m._post = lambda *a, **k: reply
    return m


def test_ended_plan_still_shows_its_date_but_is_not_valid():
    end = int(time.time()) - 86400
    m = manager({"license_key": "AVF-T", "client_name": "Test", "expires_at": end, "plan_type": "unlimited"},
                (403, {"success": False, "_from_server": True, "error": "This license has expired. Please renew."}))
    m.refresh()
    s = m.get_status()
    assert s["expires_at"] == end and s["client_name"] == "Test"
    assert not (s["is_premium"] or s["ai_enabled"] or s["unlimited"] or s["has_credits"] or s["credits_remaining"])
    m._license_key = "AVF-OTHER"
    assert m.get_status()["expires_at"] is None


def test_plan_days(monkeypatch):
    monkeypatch.setattr(b, "free_status", lambda: None)
    monkeypatch.setattr(b, "_cached_plans", lambda: {"plans": [{"name": "Y", "validity_days": 365}]})
    monkeypatch.setattr(b.license_manager, "get_status", lambda: {"plan_name": "Y"})
    assert b.license_status()["plan_days"] == 365
    monkeypatch.setattr(b.license_manager, "get_status", lambda: {"plan_name": "gone"})
    assert b.license_status()["plan_days"] == 0


def test_page_and_engine_know_the_same_modes():
    html = open(os.path.join(ROOT, "packages/desktop_app/index.html"), encoding="utf-8").read()
    js = open(os.path.join(ROOT, "packages/desktop_app/app.js"), encoding="utf-8").read()
    modes = set(re.findall(r'class="mode" data-mode="(\w+)"', html))
    assert modes == set(b.OPEN_FOOTAGE_TOOL["input_schema"]["properties"]["mode"]["enum"])
    outputs = js[js.index("const OUTPUTS = {"):js.index("const LONG_MODES")]
    assert modes == set(re.findall(r"^    (\w+): \[\[", outputs, re.M))
    for i in set(re.findall(r'href="#(i-[\w-]+)"', html)):
        assert f'id="{i}"' in html


def test_edit_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(b, "_profile_file", lambda: str(tmp_path / "x" / "profile.json"))
    assert set(b.load_profile().values()) == {""}
    r = b.save_profile({"name": "  Test   Editor ", "email": "a@example.com", "phone": "+91 90000 00000"})
    assert r["success"] and b.load_profile()["name"] == "Test Editor"
    assert b.save_profile({"email": "wrong@"})["field"] == "email"
    assert b.save_profile({"phone": "abc"})["field"] == "phone"
    assert b.save_profile({"photo": "javascript:alert(1)"})["field"] == "photo"
    assert b.load_profile()["email"] == "a@example.com"          # a refused change keeps what was there
    assert b.save_profile({"photo": "data:image/png;base64,AAAA"})["me"]["photo"]
    assert b.save_profile({"email": "", "photo": ""})["me"]["name"] == "Test Editor"


@pytest.mark.parametrize("sent,system,words", [({"sent": True, "message": "sent"}, "Windows", ""), ({"sent": False, "manual_needed": True}, "Darwin", "Windows"),
                                               ({"sent": False, "needs_project": True}, "Windows", "Open your project")])
def test_done_is_only_said_when_edius_really_got_it(tmp_path, monkeypatch, sent, system, words):
    monkeypatch.setattr(b, "OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(b.platform, "system", lambda: system)
    monkeypatch.setattr(b.subprocess, "Popen", lambda *a, **k: None)
    monkeypatch.setattr(b, "_edius_send_when_ready", lambda *a: None)
    monkeypatch.setattr(b, "prepare_plan_for_editors", lambda *a, **k: 0)
    monkeypatch.setattr(b.edius_adapter, "send_to_running_edius", lambda *a, **k: sent)
    monkeypatch.setattr(b.edius_adapter, "export_plan_to_edius_xml", lambda **k: {"success": True})
    step = b._export_plans(b._new_job(), {"reel": {"sequence_name": "R", "clips": []}}, "edius")["next_step"]
    assert (words in step) if words else step == ""


def test_open_davinci_is_green_except_the_app_store_one():
    js = open(os.path.join(ROOT, "packages/desktop_app/app.js"), encoding="utf-8").read()
    assert "r.app_running && !r.needs_menu_click" in js and "App Store version, cannot connect" in js
