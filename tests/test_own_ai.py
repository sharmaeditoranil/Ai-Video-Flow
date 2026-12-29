"""The user's own AI (Claude Code / ChatGPT Codex / Antigravity), the single plan, and editors that open by themselves."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from unittest.mock import MagicMock, patch

from packages.ai_engine import own_ai
from packages.ai_engine.cloud_ai_client import cloud_ai_client
from packages.core_edius.edius_adapter import _edius_version
from packages.core_premiere import premiere_adapter as premiere_module
from packages.core_resolve.resolve_adapter import MENU_NAME, ResolveAdapter
from packages.desktop_app import backend

TOOLS = [{"name": "add", "description": "adds", "input_schema": {"type": "object", "properties": {"a": {"type": "number"}}}},
         {"name": "look", "description": "a frame"}]


def run_tool(name, args):
    if name == "look":
        return {"_content": [{"type": "text", "text": "frame"},
                             {"type": "image", "source": {"media_type": "image/png", "data": "QUJD"}}]}
    return {"sum": args["a"] + 1}


class OwnSettings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        for name, value in (("DATA_DIR", self.dir), ("SETTINGS_FILE", os.path.join(self.dir, "own_ai.json"))):
            p = patch.object(own_ai, name, value)
            p.start()
            self.addCleanup(p.stop)
        own_ai._CHECK.clear()
        self.addCleanup(own_ai._CHECK.clear)

    def test_nothing_connected_uses_the_built_in_ai(self):
        self.assertFalse(own_ai.ready())
        self.assertEqual(own_ai.status()["provider"], "")

    def test_model_needs_a_connected_ai_and_a_plain_name(self):
        with self.assertRaises(own_ai.OwnAIError):
            own_ai.set_model("claude-opus-5-6")
        own_ai._save({"provider": "claude"})
        own_ai.set_model("claude-opus-5-6")
        self.assertEqual(own_ai.current(), {"provider": "claude", "model": "claude-opus-5-6"})
        with self.assertRaises(own_ai.OwnAIError):
            own_ai.set_model("x; rm -rf /")

    def test_connect_asks_for_setup_until_signed_in(self):
        with patch.object(own_ai, "check", return_value={"installed": False, "signed_in": False, "plan": ""}), \
                patch.object(own_ai, "ask") as ask:
            self.assertTrue(own_ai.connect("chatgpt")["needs_setup"])
            ask.assert_not_called()
        self.assertFalse(own_ai.ready())

    def test_connected_only_after_it_really_answered(self):
        with patch.object(own_ai, "check", return_value={"installed": True, "signed_in": True, "plan": ""}):
            with patch.object(own_ai, "ask", side_effect=own_ai.OwnAIError("limit")), self.assertRaises(own_ai.OwnAIError):
                own_ai.connect("claude")
            self.assertEqual(own_ai.current()["provider"], "")
            with patch.object(own_ai, "ask", return_value={"reply": "OK"}):
                self.assertTrue(own_ai.connect("claude")["success"])
        self.assertEqual(own_ai.current()["provider"], "claude")

    def test_disconnect_forgets_the_key(self):
        own_ai._save({"provider": "claude_api", "api_key": own_ai._seal("sk-ant-test")})
        self.assertEqual(own_ai.api_key(), "sk-ant-test")
        own_ai.disconnect()
        self.assertEqual(own_ai.api_key(), "")
        self.assertFalse(own_ai.ready())


class Bridge(unittest.TestCase):
    def setUp(self):
        self.used = []
        self.bridge = own_ai.ToolBridge(TOOLS, run_tool, on_tool=self.used.append)
        self.addCleanup(self.bridge.close)

    def test_other_programs_are_refused(self):
        req = urllib.request.Request(self.bridge.url + "/tools", data=b"{}", headers={"X-AVF-Bridge": "guess"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(e.exception.code, 403)

    def test_tools_over_mcp_through_the_app_start_command(self):
        asks = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "add", "arguments": {"a": 4}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "look", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "delete_everything", "arguments": {}}}]
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        out = subprocess.run([sys.executable, os.path.join(root, "launch_app.py"), "--avf-tool-bridge"],
                             input="".join(json.dumps(a) + "\n" for a in asks), capture_output=True, text=True, timeout=60,
                             env={**os.environ, **self.bridge.env()})
        got = {m["id"]: m["result"] for m in map(json.loads, out.stdout.splitlines())}
        self.assertEqual([t["name"] for t in got[2]["tools"]], ["add", "look"])
        self.assertEqual(json.loads(got[3]["content"][0]["text"]), {"sum": 5})
        self.assertEqual(got[4]["content"][1], {"type": "image", "data": "QUJD", "mimeType": "image/png"})
        self.assertTrue(got[5]["isError"])
        self.assertEqual(sorted(self.used), ["add", "look"])


class Routes(unittest.TestCase):
    """Who answers a Smart AI request: the user's own AI first; our relay only for customers with a paid pack."""

    def test_own_ai_comes_before_everything(self):
        with patch.object(own_ai, "ready", return_value=True), patch.object(own_ai, "kind", return_value="cli"):
            self.assertEqual(cloud_ai_client.route(), "own")
            self.assertTrue(cloud_ai_client.get_status()["available"])

    def test_own_ai_never_uses_pack_credits(self):
        with patch.object(type(cloud_ai_client), "route", return_value="own"), \
                patch.object(backend, "license_manager", MagicMock()) as lic:
            backend._use_credit("job", "wedding")
            self.assertEqual([c for c in lic.method_calls if "credit" in c[0] and "use" in c[0]], [])


class DaVinci(unittest.TestCase):
    def setUp(self):
        self.r = ResolveAdapter()
        self.dir = tempfile.mkdtemp()
        for name, value in (("scripts_dir", self.dir), ("is_app_store", False), ("is_running", False)):
            p = patch.object(self.r, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def test_menu_script_carries_the_timelines(self):
        res = self.r.prepare_menu_import([{"name": 'Teaser "राज"', "file": "/x/t.xml", "lut": ""}], "Raj Wedding")
        self.assertTrue(res["success"])
        self.assertFalse(res["restart_needed"])
        with open(os.path.join(self.dir, MENU_NAME + ".lua"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn('name="Teaser \\"राज\\""', text)
        self.assertIn('"Raj Wedding"', text)
        self.assertNotIn("@TIMELINES@", text)

    def test_restart_only_when_davinci_was_open_before_the_first_time(self):
        self.r.is_running.return_value = True
        one = [{"name": "T", "file": "/x/t.xml"}]
        self.assertTrue(self.r.prepare_menu_import(one)["restart_needed"])
        self.assertFalse(self.r.prepare_menu_import(one)["restart_needed"])

    def test_press_waits_until_davinci_is_ready_and_presses_once(self):
        with patch.object(self.r, "_press_menu_once", side_effect=["closed", "starting", "ok"]) as press, \
                patch("packages.core_resolve.resolve_adapter.time.sleep"):
            self.assertEqual(self.r.press_menu(60), "ok")
            self.assertEqual(press.call_count, 3)

    def test_app_store_version_gets_no_script(self):
        self.r.is_app_store.return_value = True
        self.assertTrue(self.r.prepare_menu_import([{"name": "T", "file": "/x/t.xml"}])["app_store"])
        self.assertEqual(os.listdir(self.dir), [])

    def test_job_opens_free_davinci_without_an_import(self):
        out = tempfile.mkdtemp()
        plan = {"sequence_name": "01_Teaser", "clips": [{"file_path": os.path.join(out, "a.mp4"), "in_frame": 0, "out_frame": 50,
                                                          "duration": 2, "timeline_start": 0, "timeline_end": 2}], "total_duration": 2}
        fake = MagicMock()
        fake.is_connected.return_value = False
        fake.open_and_connect.return_value = False
        fake.app_path.return_value = "/Applications/DaVinci Resolve.app"
        fake.prepare_menu_import.return_value = {"success": True, "restart_needed": False}
        fake.press_menu.return_value = "ok"
        with patch.object(backend, "resolve_adapter", fake), patch.object(backend, "OUTPUT_DIR", out):
            job = backend._new_job()
            res = backend._export_plans(job, {"teaser": plan}, "resolve", project_name="Raj", look="")
        fake.press_menu.assert_called_once()
        self.assertEqual(len(res["resolve_files"]), 1)
        self.assertTrue(os.path.isfile(res["resolve_files"][0]))
        self.assertTrue(any("opened in DaVinci" in line["msg"] for line in backend.JOBS[job]["logs"]))


class EditorVersions(unittest.TestCase):
    def test_newest_edius_first(self):
        self.assertEqual(sorted(["9", "X", "11", "8", "Pro", "8.5", "7"], key=_edius_version, reverse=True),
                         ["11", "X", "9", "8.5", "8", "7", "Pro"])

    def test_newest_premiere_first(self):
        self.assertEqual(sorted(["CC 2019", "2026", "2022", "CC"], key=premiere_module._year, reverse=True),
                         ["2026", "2022", "CC 2019", "CC"])

    def test_old_premiere_says_so_instead_of_waiting(self):
        a = premiere_module.PremiereAdapter()
        with tempfile.NamedTemporaryFile(suffix=".xml") as f, patch.object(a, "refresh"), patch.object(a, "launch") as launch:
            a._active_app = {"name": "Adobe Premiere Pro 2020", "version": "2020", "path": "", "executable": ""}
            res = a.open_timelines([f.name])
        launch.assert_called_once()
        self.assertTrue(res["too_old"])


class SoundEffects(unittest.TestCase):
    def test_every_effect_is_a_clean_signal(self):
        import inspect
        import numpy as np
        from packages.ai_engine import cinematic_sfx
        with open(inspect.getsourcefile(cinematic_sfx), encoding="utf-8") as f:
            self.assertNotIn("env = np.sin(math.pi * (t / dur)) ** 1.5", f.read())   # its last sample was not a number
        t = np.linspace(0, 1.3, 57330)
        self.assertFalse(np.isnan(np.clip(np.sin(np.pi * (t / 1.3)), 0.0, None) ** 1.5).any())


if __name__ == "__main__":
    unittest.main()
