"""Final Cut Pro: the Premiere timelines of a plan become one FCPXML that opens without questions."""

import os
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from fractions import Fraction
from unittest.mock import patch

from packages.ai_engine.audio_io import ffmpeg_path

from packages.core_edius.edius_adapter import EdiusAdapter
import packages.core_fcp.fcp_adapter  # noqa: F401
from packages.core_premiere.premiere_adapter import premiere_adapter

fcp = sys.modules["packages.core_fcp.fcp_adapter"]   # the package also exports the adapter under this name

FFMPEG = ffmpeg_path()


def seconds(value: str) -> Fraction:
    return Fraction(value.rstrip("s"))


class FinalCutTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.clips = []
        for n in range(3):
            path = os.path.join(self.dir.name, f"C 000{n} & varmala.mp4")
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:r=25:d=6", "-pix_fmt", "yuv420p", path],
                           check=True)
            self.clips.append({"file_path": path, "in_frame": 25 * (1 + n), "out_frame": 25 * (3 + n),
                               "timeline_start": 2.0 * n, "timeline_end": 2.0 * (n + 1), "duration": 2.0})

    def make(self):
        res = premiere_adapter.export_plan_to_premiere_xml({"sequence_name": "Teaser", "clips": self.clips, "total_duration": 6.0},
                                                           output_dir=self.dir.name)
        self.assertTrue(res.get("success"), res)
        xml = next(os.path.join(self.dir.name, f) for f in os.listdir(self.dir.name) if f.endswith(".xml"))
        return fcp.fcp_adapter.export([xml], self.dir.name, "Raj & Neha")

    def test_file_has_library_project_and_all_clips(self):
        made = self.make()
        self.assertTrue(made["success"], made)
        self.assertEqual((made["timelines"], made["clip_count"]), (1, 3))
        root = ET.parse(made["path"]).getroot()
        self.assertEqual(root.get("version"), fcp.FCPXML_VERSION)
        options = {o.get("key"): o.get("value") for o in root.iter("option")}
        self.assertEqual(options["copy assets"], "0")
        self.assertIn(".fcpbundle", options["library location"])
        ids = {r.get("id") for r in root.find("resources")}
        for item in root.iter("asset-clip"):
            self.assertIn(item.get("ref"), ids)
        spine = next(root.iter("spine"))
        end = Fraction(0)
        for item in spine:
            if item.get("offset"):
                self.assertEqual(seconds(item.get("offset")), end)
                end += seconds(item.get("duration"))
        self.assertAlmostEqual(float(end), 6.0, delta=0.1)

    def test_no_final_cut_gives_a_clear_message(self):
        made = self.make()
        with patch.object(fcp.fcp_adapter, "app_path", return_value=""):
            res = fcp.fcp_adapter.open_timelines(made)
        self.assertFalse(res["success"])
        self.assertIn(made["path"], res["error"])


class EdiusOnMacTest(unittest.TestCase):
    def test_mac_gives_files_and_says_what_to_do(self):
        with tempfile.TemporaryDirectory() as d:
            xml = os.path.join(d, "Teaser_EDIUS.xml")
            open(xml, "w").close()
            adapter = EdiusAdapter()
            adapter._system_os = "Darwin"
            res = adapter.send_to_running_edius([xml])
        self.assertTrue(res["success"] and res["manual_needed"])
        self.assertFalse(res["sent"])
        self.assertIn("EDIUS wale PC", res["message"])


if __name__ == "__main__":
    unittest.main()
