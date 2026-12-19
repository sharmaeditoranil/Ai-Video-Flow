"""Unit tests for Smart Dongle-Safe Grass Valley EDIUS Adapter & Direct-Open Bridge."""

import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

from packages.core_edius.edius_adapter import (
    EdiusAdapter,
    _edius_pathurl,
    _frames_to_tc,
    _normalize_fps,
    _detect_plan_fps,
    _parse_edius_window_title,
)


class TestEdiusDongleAdapter(unittest.TestCase):
    def test_parse_edius_window_titles(self):
        p1 = _parse_edius_window_title("EDIUS X - [Wedding_Rohit_Priya]")
        self.assertEqual(p1["version"], "X")
        self.assertEqual(p1["project_name"], "Wedding_Rohit_Priya")
        self.assertTrue(p1["has_project_in_title"])

        p2 = _parse_edius_window_title("EDIUS 9 - SmartCut_Song01.ezp")
        self.assertEqual(p2["version"], "9")
        self.assertEqual(p2["project_name"], "SmartCut_Song01")
        self.assertTrue(p2["has_project_in_title"])

        p3 = _parse_edius_window_title("EDIUS 11")
        self.assertEqual(p3["version"], "11")
        self.assertEqual(p3["project_name"], "")
        self.assertFalse(p3["has_project_in_title"])

    def test_normalize_fps_broadcast_rates(self):
        self.assertEqual(_normalize_fps(25.0), (25.0, 25, False))
        self.assertEqual(_normalize_fps(50.0), (50.0, 50, False))
        self.assertEqual(_normalize_fps(29.97), (29.97, 30, True))
        self.assertEqual(_normalize_fps(23.976), (23.976, 24, True))
        self.assertEqual(_normalize_fps(0), (25.0, 25, False))

    def test_pathurl_encodes_spaces_and_symbols(self):
        url = _edius_pathurl("/Volumes/Wedding Drive/Rohit & Priya/Clip #1.mp4")
        self.assertTrue(url.startswith("file://localhost/"))
        self.assertIn("Wedding%20Drive", url)
        self.assertIn("Rohit%20%26%20Priya", url)
        self.assertIn("Clip%20%231.mp4", url)
        self.assertNotIn(" ", url)

    def test_frames_to_tc(self):
        self.assertEqual(_frames_to_tc(0, 25), "00:00:00:00")
        self.assertEqual(_frames_to_tc(25, 25), "00:00:01:00")
        self.assertEqual(_frames_to_tc(25 * 65 + 12, 25), "00:01:05:12")

    def test_export_xml_guarantees_file_duration_links_audio_format_and_edl(self):
        adapter = EdiusAdapter()
        with tempfile.TemporaryDirectory() as tmp:
            media_dir = os.path.join(tmp, "Rohit & Priya Shoot")
            os.makedirs(media_dir, exist_ok=True)
            c1 = os.path.join(media_dir, "Bride Entry #1.mp4")
            c2 = os.path.join(media_dir, "Varmala Slow Mo.mp4")
            for p in (c1, c2):
                with open(p, "wb") as f:
                    f.write(b"dummy")

            plan = {
                "sequence_name": "01_Wedding_Teaser",
                "clips": [
                    {"file_path": c1, "in_frame": 0, "out_frame": 150, "native_fps": 50.0},
                    {"file_path": c2, "in_frame": 50, "out_frame": 250, "native_fps": 50.0},
                ],
            }
            self.assertEqual(_detect_plan_fps(plan), 50.0)

            xml_out = os.path.join(tmp, "edius_out", "01_Wedding_Teaser_EDIUS.xml")
            res = adapter.export_plan_to_edius_xml(plan, xml_out)
            self.assertTrue(res["success"])
            self.assertEqual(res["fps"], 50.0)
            self.assertTrue(os.path.isfile(xml_out))
            self.assertTrue(os.path.isfile(res["edl_path"]))

            with open(xml_out, "r", encoding="utf-8") as f:
                raw_xml = f.read()
            self.assertIn("<!DOCTYPE xmeml>", raw_xml)
            self.assertIn("Rohit%20%26%20Priya%20Shoot", raw_xml)
            root = ET.fromstring(raw_xml)
            seq = root.find(".//sequence")
            self.assertIsNotNone(seq)
            self.assertTrue(bool(seq.findtext("uuid")))
            self.assertEqual(seq.findtext("rate/timebase"), "50")
            self.assertEqual(seq.findtext("rate/ntsc"), "FALSE")
            self.assertEqual(seq.findtext("duration"), "350")
            self.assertIsNotNone(seq.find("timecode"))
            # Audio format block required by EDIUS
            self.assertEqual(seq.findtext("media/audio/format/samplecharacteristics/samplerate"), "48000")
            # File duration MUST be >= clip out_frame even on unprobed dummy clips
            file_durs = [int(f.findtext("duration")) for f in root.iter("file") if f.find("duration") is not None]
            self.assertTrue(all(d >= 150 for d in file_durs))
            self.assertTrue(any(d >= 250 for d in file_durs))
            # Linked V1/A1 clipitems present
            v1_links = seq.findall("media/video/track/clipitem/link")
            self.assertGreaterEqual(len(v1_links), 2)

            with open(res["edl_path"], "r", encoding="utf-8") as f:
                edl_text = f.read()
            self.assertIn("TITLE: 01_WEDDING_TEASER", edl_text)
            self.assertIn("FCM: NON-DROP FRAME", edl_text)
            self.assertIn("* FROM CLIP NAME: Bride Entry #1.mp4", edl_text)

    def test_dongle_edius_admin_auto_elevates_direct_bridge(self):
        adapter = EdiusAdapter()
        adapter._system_os = "Windows"
        with tempfile.TemporaryDirectory() as tmp:
            xml_path = os.path.join(tmp, "test_EDIUS.xml")
            with open(xml_path, "w", encoding="utf-8") as f:
                f.write("<xmeml version='4'/>")

            fake_dongle = {"present": True, "vendor": "SmartCut Wedding Dongle", "kind": "project_dongle", "details": ["Process: SmartCut"]}
            fake_win = [{
                "hwnd": 12345,
                "pid": 9999,
                "title": "EDIUS 9 - [SmartCut_Wedding_Project.ezp]",
                "class_name": "EDIUS_MAIN",
                "exe_path": r"X:\SmartCut\EDIUS.exe",
                "exe_name": "EDIUS.exe",
                "version": "9",
                "project_name": "SmartCut_Wedding_Project",
                "has_open_project": True,
                "elevated": True,
                "is_dongle_suspected": True,
                "has_owner": False,
            }]
            with patch.object(adapter, "detect_dongles", return_value=fake_dongle), \
                 patch.object(adapter, "detect_running_windows", return_value=fake_win), \
                 patch.object(adapter, "is_current_process_elevated", return_value=False), \
                 patch.object(adapter, "_copy_to_clipboard", return_value=True), \
                 patch.object(adapter, "_run_ps_direct_import", return_value={"sent": True, "imported": ["test_EDIUS.xml"], "method": "UI Automation (FCP XML)"}) as mock_ps:
                res = adapter.send_to_running_edius([xml_path])
                self.assertTrue(res["success"])
                self.assertTrue(res["sent"])
                self.assertTrue(res["dongle_detected"])
                self.assertEqual(res["dongle_vendor"], "SmartCut Wedding Dongle")
                self.assertEqual(res["active_project"], "SmartCut_Wedding_Project")
                # Must have requested UAC elevation automatically because Dongle EDIUS is elevated!
                mock_ps.assert_called_once()
                self.assertTrue(mock_ps.call_args.kwargs["elevate"])

    def test_dongle_edius_uac_cancelled_graceful_fallback(self):
        adapter = EdiusAdapter()
        adapter._system_os = "Windows"
        with tempfile.TemporaryDirectory() as tmp:
            xml_path = os.path.join(tmp, "test_EDIUS.xml")
            with open(xml_path, "w", encoding="utf-8") as f:
                f.write("<xmeml version='4'/>")

            fake_dongle = {"present": True, "vendor": "Monarch Wedding Dongle", "kind": "project_dongle", "details": []}
            fake_win = [{
                "hwnd": 12345,
                "pid": 9999,
                "title": "EDIUS X - [Monarch_Teaser]",
                "class_name": "EDIUS_MAIN",
                "exe_path": r"D:\Monarch\EDIUS.exe",
                "exe_name": "EDIUS.exe",
                "version": "X",
                "project_name": "Monarch_Teaser",
                "has_open_project": True,
                "elevated": True,
                "is_dongle_suspected": True,
                "has_owner": False,
            }]
            with patch.object(adapter, "detect_dongles", return_value=fake_dongle), \
                 patch.object(adapter, "detect_running_windows", return_value=fake_win), \
                 patch.object(adapter, "is_current_process_elevated", return_value=False), \
                 patch.object(adapter, "_copy_to_clipboard", return_value=True), \
                 patch.object(adapter, "_run_ps_direct_import", return_value={"sent": False, "uac_cancelled": True, "error": "cancelled"}):
                res = adapter.send_to_running_edius([xml_path])
                self.assertTrue(res["success"])
                self.assertFalse(res["sent"])
                self.assertTrue(res["needs_admin"])
                self.assertTrue(res["clipboard_copied"])
                self.assertIn("Monarch Wedding Dongle", res["message"])

    def test_launch_preserves_running_dongle_session(self):
        adapter = EdiusAdapter()
        adapter._system_os = "Windows"
        with patch.object(adapter, "refresh", return_value=None), \
             patch.object(adapter, "is_running", return_value=True):
            res = adapter.launch()
            self.assertTrue(res["success"])
            self.assertIn("already running", res["message"].lower())


if __name__ == "__main__":
    unittest.main()


class TestEdiusWaitsForProject(unittest.TestCase):
    """Dongle or no dongle: when EDIUS is not ready yet, the app waits and then sends by itself."""

    def _xml(self, tmp):
        p = os.path.join(tmp, "t_EDIUS.xml")
        with open(p, "w", encoding="utf-8") as f:
            f.write("<xmeml version='4'/>")
        return p

    def test_closed_edius_says_a_project_is_needed(self):
        adapter = EdiusAdapter()
        adapter._system_os = "Windows"
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(adapter, "detect_dongles", return_value={"present": False, "vendor": "", "kind": "none"}), \
                 patch.object(adapter, "detect_running_windows", return_value=[]), \
                 patch.object(adapter, "_copy_to_clipboard", return_value=True):
                res = adapter.send_to_running_edius([self._xml(tmp)], auto_launch=False)
        self.assertFalse(res["sent"])
        self.assertTrue(res["needs_project"])

    def test_sends_by_itself_once_a_project_is_open(self):
        adapter = EdiusAdapter()
        adapter._system_os = "Windows"
        win = {"hwnd": 1, "pid": 2, "title": "EDIUS X - [Shaadi]", "project_name": "Shaadi", "has_open_project": True,
               "elevated": False, "is_dongle_suspected": False}
        seen = []
        with tempfile.TemporaryDirectory() as tmp:
            xml = self._xml(tmp)
            with patch.object(adapter, "detect_dongles", return_value={"present": False, "vendor": "", "kind": "none"}), \
                 patch.object(adapter, "detect_running_windows", side_effect=[[], [], [win], [win], [win]]), \
                 patch.object(adapter, "is_current_process_elevated", return_value=False), \
                 patch.object(adapter, "_copy_to_clipboard", return_value=True), \
                 patch.object(adapter, "_run_ps_direct_import", return_value={"sent": True, "imported": ["t_EDIUS.xml"], "method": "x"}) as ps:
                res = adapter.send_when_ready([xml], wait_seconds=5, poll_seconds=0.01, on_done=seen.append)
        self.assertTrue(res["sent"])
        ps.assert_called_once()
        self.assertFalse(ps.call_args.kwargs["elevate"])
        self.assertEqual(seen, [res])

    def test_wait_gives_up_quietly_and_a_new_wait_replaces_the_old(self):
        adapter = EdiusAdapter()
        adapter._system_os = "Windows"
        with patch.object(adapter, "detect_running_windows", return_value=[]), \
             patch.object(adapter, "_run_ps_direct_import") as ps:
            res = adapter.send_when_ready(["x.xml"], wait_seconds=0.05, poll_seconds=0.01)
            self.assertTrue(res["timed_out"])
            ps.assert_not_called()
            with patch.object(adapter, "detect_running_windows", side_effect=lambda: adapter.cancel_waiting() or []):
                self.assertTrue(adapter.send_when_ready(["x.xml"], wait_seconds=2, poll_seconds=0.01).get("replaced"))
