"""AI Chat works like Claude Code: opens footage by itself, remembers, shows what it sees, plays the result, can be stopped."""

import base64
import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import quote

from PIL import Image

from packages.ai_engine import own_ai
from packages.ai_engine.cloud_ai_client import cloud_ai_client
from packages.desktop_app import backend


def wait(job_id, seconds=10):
    end = time.time() + seconds
    while backend.JOBS[job_id]["status"] == "running" and time.time() < end:
        time.sleep(0.02)
    time.sleep(0.05)
    return backend.JOBS[job_id]


def frame():
    b = io.BytesIO()
    Image.new("RGB", (640, 360), "red").save(b, "JPEG")
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(b.getvalue()).decode()}}


class Chat(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp()
        for target, name, value in ((backend, "OUTPUT_DIR", self.out), (own_ai, "DATA_DIR", tempfile.mkdtemp())):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        backend.ASSISTANT_HISTORY.clear()
        backend.CHAT_SESSION.clear()
        self.addCleanup(backend.ASSISTANT_HISTORY.clear)
        self.addCleanup(backend.CHAT_SESSION.clear)

    def project(self, files):
        folder = tempfile.mkdtemp()
        for f in files:
            open(os.path.join(folder, f), "wb").close()
        data = {"folder": folder, "project_name": "Raj Neha", "mode": "wedding", "audio": "", "target_nle": "resolve",
                "analyzed": [{"file_path": os.path.join(folder, f)} for f in files],
                "plans": {"teaser": {"sequence_name": "01_Teaser", "clips": [], "total_duration": 60}}}
        with open(os.path.join(self.out, "last_plan.json"), "w") as f:
            json.dump(data, f)
        return folder

    def test_a_stopped_job_ends_and_says_so(self):
        def endless(job_id):
            while True:
                backend._progress(job_id, 10)
                time.sleep(0.01)
        job_id = backend.start_job(endless)
        self.assertTrue(backend.stop_job(job_id)["success"])
        job = wait(job_id)
        self.assertEqual((job["status"], job["error"]), ("error", "Stopped."))
        self.assertFalse(backend.stop_job(job_id)["success"])

    def test_a_crash_never_leaves_the_page_waiting(self):
        def crash(job_id):
            raise ValueError("broken")
        self.assertEqual(wait(backend.start_job(crash))["error"], "broken")

    def test_the_chat_can_open_footage_and_knows_what_is_on_screen(self):
        seen = {}

        def turn(history, text, tools, execute, **kw):
            seen.update(text=text, tools=[t["name"] for t in tools], kw=kw)
            return "ok"
        with patch.object(cloud_ai_client, "assistant_turn", side_effect=turn):
            wait(backend.start_job(backend.assistant_job, "teaser banao", {"nle": "edius", "deliver": "both", "folder": "/F/Raj"}))
        self.assertIn("director_open_footage", seen["tools"])
        self.assertIn("folder: /F/Raj", seen["text"])
        self.assertIn("EDIUS and a finished video", seen["text"])
        self.assertTrue(seen["text"].endswith("teaser banao"))
        self.assertIs(seen["kw"]["session"], backend.CHAT_SESSION)

    def test_opening_the_same_folder_again_keeps_its_timelines(self):
        folder = self.project(["a.mp4", "b.mp4"])
        with patch.object(backend, "wedding_job", side_effect=AssertionError("must not analyse again")):
            r = backend._open_footage({"folder": folder}, backend._new_job(), "premiere", "video")
        self.assertEqual([t["key"] for t in r["timelines"]], ["teaser"])
        self.assertEqual((r["editor"], r["deliver"]), ("premiere", "video"))

    def test_a_new_folder_is_analysed_and_counted_like_a_project(self):
        self.project(["a.mp4"])
        other = tempfile.mkdtemp()
        open(os.path.join(other, "c.mp4"), "wb").close()
        got = []

        def analyse(job, folder, song, formats, nle, mode, *a, deliver="editor"):
            got.append((folder, formats, nle, deliver))
            backend._log(job, "[1/1] c.mp4")
            with backend.JOBS_LOCK:
                backend.JOBS[job].update(status="done")
        chat = backend._new_job()
        with patch.object(backend, "wedding_job", side_effect=analyse), patch.object(backend, "free_status", return_value=None):
            backend._open_footage({"folder": other}, chat, "resolve", "editor")
        self.assertEqual(got, [(other, [], "resolve", "editor")])
        self.assertIn("[1/1] c.mp4", [l["msg"] for l in backend.JOBS[chat]["logs"]])
        self.assertEqual(backend.JOBS[chat]["status"], "running")      # the chat itself goes on
        with patch.object(backend, "free_status", return_value={"success": True, "left": 0}), self.assertRaises(RuntimeError):
            backend._open_footage({"folder": tempfile.mkdtemp()}, chat, "resolve", "editor")
        with patch.object(backend, "free_status", return_value={"success": True, "left": 0}), self.assertRaisesRegex(RuntimeError, "free projects"):
            backend._open_footage({"folder": other}, chat, "resolve", "editor")

    def test_frames_and_videos_appear_in_the_chat(self):
        job_id = backend._new_job()
        backend._show_in_chat(job_id, "director_view_clips", {"_content": [{"type": "text", "text": "x"}, frame()]})
        backend._show_in_chat(job_id, "director_render_video", {"name": "01_Teaser", "path": "/x/01.mp4"})
        a, b = backend.JOBS[job_id]["logs"]
        self.assertEqual(Image.open(a["paths"][0]).size, (360, 203))
        self.assertEqual((b["level"], b["path"]), ("video", "/x/01.mp4"))
        backend.reset_chat()
        self.assertFalse(os.path.exists(a["paths"][0]))

    def test_claude_carries_on_where_it_was(self):
        calls = []

        def run(system, prompt, tools, execute, on_event=None, stop=None, web=False, session=None):
            calls.append((prompt, web))
            if session.get("id") == "gone":
                session["id"] = ""
                raise own_ai.OwnAISessionLost("gone")
            session["id"] = "s1"
            return "Teaser ready"
        history, session = [], {}
        with patch.object(cloud_ai_client, "route", return_value="own"), patch.object(own_ai, "run_agent", side_effect=run):
            for text in ("teaser banao", "bride ka shot lamba karo"):
                cloud_ai_client.assistant_turn(history, text, [], None, session=session)
            self.assertEqual(calls[1], ("bride ka shot lamba karo", True))     # nothing repeated: it remembers
            session["id"] = "gone"
            cloud_ai_client.assistant_turn(history, "ab gaana halka", [], None, session=session)
        self.assertIn("Editor: teaser banao", calls[-1][0])                    # told again when it does not
        self.assertEqual(len(history), 6)

    def test_a_stray_api_key_is_not_used(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-old", "OPENAI_API_KEY": "x", "HOME_OK": "1"}):
            env = own_ai._env()
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertEqual(env["HOME_OK"], "1")

    def test_stop_ends_the_ai_program_at_once(self):
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        began = time.time()
        with self.assertRaises(own_ai.OwnAIStopped):
            own_ai._pump([os.sys.executable, "-c", "import time; time.sleep(30)"], self.out, "", lambda m: None, 60, stop=stop)
        self.assertLess(time.time() - began, 5)

    def test_notes_are_shown_before_the_tool_runs(self):
        got = []
        r = own_ai._Reader("claude", on_text=lambda t: got.append(t), on_tool=lambda n: got.append("tool " + n))
        say = lambda *blocks: r({"type": "assistant", "session_id": "s9", "message": {"content": list(blocks)}})   # noqa: E731
        say({"type": "text", "text": "Footage dekhta hoon."})
        self.assertEqual(got, [])
        say({"type": "tool_use", "name": "mcp__avf__director_list_clips"})
        say({"type": "tool_use", "name": "WebSearch"})
        say({"type": "text", "text": "Teaser ready."})
        r({"type": "result", "result": "Teaser ready."})
        self.assertEqual(got, ["Footage dekhta hoon.", "tool WebSearch"])
        self.assertEqual((r.text, r.session), ("Teaser ready.", "s9"))


class Media(unittest.TestCase):
    def setUp(self):
        self.out = os.path.realpath(tempfile.mkdtemp())
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), backend.AppRequestHandler)
        host = f"127.0.0.1:{self.server.server_address[1]}"
        self.url = "http://" + host
        for name, value in (("OUTPUT_DIR", self.out), ("SESSION_TOKEN", "tok"), ("ALLOWED_HOSTS", {host})):
            p = patch.object(backend, name, value)
            p.start()
            self.addCleanup(p.stop)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.file = os.path.join(self.out, "film é.mp4")
        with open(self.file, "wb") as f:
            f.write(bytes(range(100)))

    def get(self, path, token="tok", **headers):
        req = urllib.request.Request(f"{self.url}/api/media?t={token}&p={quote(path)}", headers=headers)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, b"", dict(e.headers)

    def test_the_player_can_jump(self):
        self.assertEqual(self.get(self.file)[:2], (200, bytes(range(100))))
        code, body, head = self.get(self.file, Range="bytes=10-19")
        self.assertEqual((code, body, head["Content-Range"]), (206, bytes(range(10, 20)), "bytes 10-19/100"))
        self.assertEqual(self.get(self.file, Range="bytes=90-")[1], bytes(range(90, 100)))
        self.assertEqual(self.get(self.file, Range="bytes=-5")[1], bytes(range(95, 100)))
        self.assertEqual(self.get(self.file, Range="bytes=200-")[0], 416)

    def test_only_this_window_and_only_the_output_folder(self):
        self.assertEqual(self.get(self.file, token="wrong")[0], 403)
        self.assertEqual(self.get(self.file, token="")[0], 403)
        self.assertEqual(self.get("/etc/passwd")[0], 404)
        outside = os.path.join(tempfile.mkdtemp(), "x.mp4")
        open(outside, "wb").close()
        self.assertEqual(self.get(outside)[0], 404)
        self.assertEqual(self.get(self.out + "/../" + os.path.basename(os.path.dirname(outside)) + "/x.mp4")[0], 404)
        with open(os.path.join(self.out, "last_plan.json"), "w") as f:
            f.write("{}")
        self.assertEqual(self.get(os.path.join(self.out, "last_plan.json"))[0], 404)




# ---- Podcast / class: "Finished video" makes videos too ----

def _cut(t, d, path="/a.mp4", src=None):
    return {"file_path": path, "timeline_start": t, "timeline_end": t + d, "duration": d,
            "in_seconds": t if src is None else src, "out_seconds": (t if src is None else src) + d, "in_frame": 0, "out_frame": int(d * 25)}


def test_angles_change_at_cuts_and_the_sound_stays_with_the_main_camera():
    main = [_cut(0, 5), _cut(5, 4), _cut(9, 6), _cut(15, 3), _cut(18, 8)]
    other = [_cut(9, 6, "/b.mp4", 7), _cut(18, 5, "/b.mp4", 16)]          # camera B misses a part of the last cut
    film = backend._switch_angles(main, [other])
    assert [c["file_path"] for c in film] == ["/a.mp4", "/a.mp4", "/b.mp4", "/a.mp4", "/a.mp4"]
    assert film[2]["sound_file"] == "/a.mp4" and film[2]["sound_in"] == 9 and film[2]["in_seconds"] == 7
    assert [(c["timeline_start"], c["timeline_end"]) for c in film] == [(c["timeline_start"], c["timeline_end"]) for c in main]
    assert backend._switch_angles(main, []) == main


def test_a_photo_ad_is_wide_unless_a_reel_is_asked_for():
    assert backend._ad_shape(False, "Diwali offer, 20% off") == "16:9"
    assert backend._ad_shape(False, "Instagram reel banaiye") == "9:16"
    assert backend._ad_shape(False, "", short=True) == "9:16"
    assert backend._ad_shape(True, "reel") == "1:1"


def test_a_podcast_can_be_finished_as_a_video(tmp_path, monkeypatch):
    import subprocess
    from packages.ai_engine import final_render
    src = tmp_path / "in" / "talk.mp4"
    src.parent.mkdir()
    # 3 s of sound, 2 s of silence, again and again: long enough for shorts (70 s after the silence is cut)
    subprocess.run([final_render._ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=125", "-f", "lavfi", "-i",
                    "aevalsrc='0.4*sin(2*PI*300*t)*lt(mod(t,5),3)':s=16000:d=125", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(src)],
                   check=True)
    monkeypatch.setattr(backend, "OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(backend, "_claim_free_project", lambda *a: None)
    seen = []
    real = final_render.render_plan
    monkeypatch.setattr(final_render, "render_plan", lambda plan, *a, **k: seen.append(plan) or real(plan, *a, **{**k, "quality": "preview"}))
    job = backend._new_job()
    backend.longform_job(job, str(src.parent), ["clean", "shorts"], "resolve", "podcast", deliver="video")
    done = backend.JOBS.pop(job)
    assert done["status"] == "done", done["error"]
    names = sorted(os.path.basename(v) for v in done["result"]["final_videos"])
    assert names[:2] == ["01_Podcast_Clean_Edit.mp4", "02_Podcast_Short_1_9x16.mp4"]
    for plan in seen:                                  # every film starts at 0 and has no gaps
        t = 0.0
        for c in plan["clips"]:
            assert abs(c["timeline_start"] - t) < 0.06 and abs(c["out_seconds"] - c["in_seconds"] - c["duration"]) < 0.06
            t = c["timeline_end"]
        assert abs(plan["total_duration"] - t) < 0.06


def test_stop_is_noticed_in_the_middle_of_a_long_analysis(monkeypatch):
    started = threading.Event()

    def slow():
        started.set()
        time.sleep(5)

    def work(job_id):
        try:
            backend._stoppable(job_id, slow)
        except Exception:
            pass                       # "skip this clip and go on" must not swallow Stop
        with backend.JOBS_LOCK:
            backend.JOBS[job_id].update(status="done")

    job = backend.start_job(work)
    started.wait(5)
    t0 = time.time()
    assert backend.stop_job(job)["success"]
    done = wait(job, 4)
    assert (done["status"], done["error"]) == ("error", "Stopped.") and time.time() - t0 < 1.5
    assert backend._stoppable("", lambda a, b: a + b, 2, 3) == 5


if __name__ == "__main__":
    unittest.main()
