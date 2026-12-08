"""Unit tests for the Full Claude-Code Smart AI Director takeover in wedding_job()."""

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

        def fake_turn(history, user_text, tools, execute, on_event=None, max_steps=100, system_extra=""):
            self.assertEqual(max_steps, 100)
            self.assertIn("Claude-Code", user_text)
            self.assertIn("director_view_clips", user_text)
            # Simulate Claude calling director_build_timeline with editor='none'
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
            self.assertEqual(exported, set())  # editor='none' -> cleanly batch-exported once by wedding_job
            self.assertIn("Teaser cut", reply)

    def test_director_vision_width_and_macos_sandbox_default(self):
        self.assertGreaterEqual(backend._DIR_IMG_W, 640)
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(backend, "OUTPUT_DIR", tmp), \
                 patch.object(backend.platform, "system", return_value="Darwin"):
                self.assertTrue(backend.smart_ai_settings()["allow_code"])
            with patch.object(backend, "OUTPUT_DIR", tmp), \
                 patch.object(backend.platform, "system", return_value="Windows"):
                self.assertFalse(backend.smart_ai_settings()["allow_code"])


if __name__ == "__main__":
    unittest.main()
