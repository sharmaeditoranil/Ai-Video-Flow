"""Unit tests for the Full Claude-Code Smart AI Director takeover in wedding_job()."""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from packages.desktop_app import backend


class TestSmartAIDirectorUpgrade(unittest.TestCase):
    def test_desired_director_formats_across_modes(self):
        w = backend._desired_director_formats("wedding", ["teaser", "highlight", "full_film"], False, False, "")
        self.assertEqual([x["key"] for x in w], ["teaser", "highlight"])
        self.assertEqual(w[0]["seconds"], 60)
        self.assertEqual(w[1]["seconds"], 240)

        r = backend._desired_director_formats("reels", ["teaser", "highlight"], False, False, "")
        self.assertEqual([x["key"] for x in r], ["teaser", "highlight"])
        self.assertEqual(r[0]["aspect"], "9:16")

        c = backend._desired_director_formats("custom", ["highlight", "teaser"], True, True, "1:1 ad")
        self.assertEqual([x["key"] for x in c], ["highlight", "teaser"])
        self.assertEqual(c[0]["aspect"], "1:1")

    def test_claude_code_director_build_tracks_built_and_exported_keys(self):
        job_id = backend._new_job()
        specs = [{"key": "teaser", "name": "01_Wedding_Teaser", "seconds": 60, "aspect": "16:9", "style": "wedding_teaser"}]

        def fake_turn(history, user_text, tools, execute, on_event=None, max_steps=100, system_extra="", stop=None):
            self.assertEqual(max_steps, 100)
            self.assertIn("Claude-Code", user_text)
            self.assertIn("director_view_clips", user_text)
            execute("director_build_timeline", {"key": "teaser", "editor": "none", "cuts": []})
            return "Teaser cut with hero bride hook and beat-locked drop."

        with patch.object(backend, "_assistant_execute", return_value=lambda name, args: {"ok": True}), \
             patch.object(backend, "_assistant_tools", return_value=list(backend.DIRECTOR_TOOLS)), \
             patch.object(backend.cloud_ai_client, "assistant_turn", side_effect=fake_turn):
            built, exported, reply = backend._run_claude_code_director_build(
                job_id=job_id,
                mode="wedding",
                desired_specs=specs,
                target_nle="resolve",
                audio_path="",
                music_info=None,
                ref_video="",
                ref_lut_path=None,
                voice_path="",
                instructions="Royal warm cinematic look",
                is_motion_graphics=False,
            )
            self.assertIn("teaser", built)
            self.assertEqual(exported, set())
            self.assertIn("Teaser cut", reply)

    def test_director_build_timeline_accepts_custom_rendered_file_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            title_png = os.path.join(tmp, "intro_title.png")
            with open(title_png, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n")
            plan_path = os.path.join(tmp, "last_plan.json")
            proj = {"folder": tmp, "project_name": "Test", "mode": "wedding", "analyzed": [], "plans": {}, "target_nle": "resolve"}
            with open(plan_path, "w", encoding="utf-8") as f:
                json.dump(proj, f)

            with patch.object(backend, "OUTPUT_DIR", tmp):
                res = backend.director_call(
                    "director_build_timeline",
                    {
                        "key": "teaser",
                        "sequence_name": "01_Claude_Code_Teaser",
                        "editor": "none",
                        "cuts": [{"file_path": title_png, "in": 0.0, "out": 3.5, "role": "Intro Title", "note": "Gold intro card"}],
                    },
                )
                self.assertEqual(res["shots"], 1)
                self.assertEqual(res["duration"], 3.5)
                self.assertEqual(res["skipped"], [])

    def test_run_code_enabled_on_both_os_and_protects_raw_footage(self):
        self.assertGreaterEqual(backend._DIR_IMG_W, 640)
        with tempfile.TemporaryDirectory() as tmp:
            footage_dir = os.path.join(tmp, "raw_footage")
            work_dir = os.path.join(tmp, "work")
            os.makedirs(footage_dir, exist_ok=True)
            os.makedirs(work_dir, exist_ok=True)
            raw_clip = os.path.join(footage_dir, "C001.mp4")
            with open(raw_clip, "wb") as f:
                f.write(b"raw")
            with open(os.path.join(tmp, "last_plan.json"), "w", encoding="utf-8") as f:
                json.dump({"folder": footage_dir}, f)

            with patch.object(backend, "OUTPUT_DIR", tmp):
                for os_name in ("Darwin", "Windows"):
                    with patch.object(backend.platform, "system", return_value=os_name):
                        self.assertTrue(backend.smart_ai_settings()["allow_code"])

                # Attempt to delete raw footage from run_code MUST be blocked by the footage write-guard
                res_del = backend.run_code(
                    f"import os; os.remove({raw_clip!r})",
                    purpose="test footage guard",
                    work_dir=work_dir,
                    sandbox=False,
                )
                self.assertNotEqual(res_del["exit_code"], 0)
                self.assertIn("Blocked modifying original footage", res_del["stderr"])
                self.assertTrue(os.path.isfile(raw_clip))

                # Writing a new render into AVF_WORK MUST succeed
                res_ok = backend.run_code(
                    "import os; p=os.path.join(os.environ['AVF_WORK'], 'out.txt'); open(p,'w').write('ok'); print('RENDER_OK')",
                    purpose="test work dir write",
                    work_dir=work_dir,
                    sandbox=False,
                )
                self.assertEqual(res_ok["exit_code"], 0)
                self.assertIn("RENDER_OK", res_ok["stdout"])
                self.assertIn("out.txt", res_ok["files_in_work_dir"])


if __name__ == "__main__":
    unittest.main()
