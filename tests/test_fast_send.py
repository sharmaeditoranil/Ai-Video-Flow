"""Sending an edit to Premiere, DaVinci, EDIUS and Final Cut: fast on weak and strong computers, nothing lost."""

import os
import subprocess
import threading
import time
import xml.etree.ElementTree as ET

import pytest

from packages.ai_engine import cinematic_fx, machine
from packages.ai_engine.audio_io import ffmpeg_path
from packages.desktop_app import backend


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    p = str(tmp_path_factory.mktemp("src") / "C0001.mp4")
    subprocess.run([ffmpeg_path(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=3",
                    "-f", "lavfi", "-i", "sine=duration=3", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", p], check=True)
    return p


def _computer(monkeypatch, cores, ram):
    monkeypatch.setattr(machine.os, "cpu_count", lambda: cores)
    monkeypatch.setattr(machine, "_memory_gb", lambda: ram)


@pytest.mark.parametrize("cores,ram,power,hd,uhd,look", [
    (4, 7.9, "weak", 1, 1, 1), (8, 3.9, "weak", 1, 1, 1), (8, 7.9, "normal", 2, 1, 1),
    (6, 16, "normal", 2, 2, 1), (10, 16, "strong", 3, 3, 2)])
def test_work_fits_the_computer(monkeypatch, cores, ram, power, hd, uhd, look):
    _computer(monkeypatch, cores, ram)
    assert machine.power() == power
    assert machine.render_workers() == hd and machine.render_workers(3840 * 2160) == uhd
    assert machine.analysis_workers() == look


def test_processor_encoder_always_remains(monkeypatch):
    monkeypatch.setattr(machine, "_HW", "")
    assert [n for n, _ in machine.encoders(3840, 2160)] == ["processor", "safe"]
    monkeypatch.setattr(machine, "_HW", "nvenc")
    monkeypatch.setattr(machine, "_hw_failures", 0)
    assert machine.encoders(3840, 2160)[0][0] == "hardware"
    machine.hardware_failed()
    machine.hardware_failed()
    assert machine.encoders(3840, 2160)[0][0] == "processor"


def test_long_4k_cut_is_not_given_up():
    assert machine.render_timeout(10, 3840, 2160) > 2000


def test_failing_graphics_card_costs_no_cut(monkeypatch, tmp_path, clip):
    _computer(monkeypatch, 4, 4)
    monkeypatch.setattr(machine, "_HW", "videotoolbox")
    monkeypatch.setattr(machine, "_hw_failures", 0)
    monkeypatch.setattr(machine, "_hw_args", lambda *a: ["-c:v", "no_such_encoder"])
    res = cinematic_fx.render_fx_subclip(clip, 0.5, 1.5, str(tmp_path), color_preset="none", speed_percent=50, keep_source_size=True)
    assert res and os.path.isfile(res["file_path"])
    assert [f for f in os.listdir(tmp_path) if "part" in f] == []


def test_failed_render_leaves_nothing_behind(monkeypatch, tmp_path, clip):
    def half(cmd, timeout):
        with open(cmd[-1], "wb") as f:
            f.write(b"x" * 5000)
        raise subprocess.TimeoutExpired("ffmpeg", timeout)
    monkeypatch.setattr(machine, "run_ffmpeg", half)
    monkeypatch.setattr(machine, "_HW", "")
    assert cinematic_fx.render_fx_subclip(clip, 0.5, 1.5, str(tmp_path), speed_percent=50) is None
    assert os.listdir(tmp_path) == []


def test_light_leak_comes_and_goes(tmp_path, clip):
    """The leak is strong at the start, gone in the middle."""
    import cv2
    a = cinematic_fx.render_fx_subclip(clip, 0, 3, str(tmp_path / "a"), fx="golden_leak", color_preset="none")
    b = cinematic_fx.render_fx_subclip(clip, 0, 3, str(tmp_path / "b"), fx="slow_push_in", color_preset="none")

    def light(path, second):
        cap = cv2.VideoCapture(path)
        cap.set(cv2.CAP_PROP_POS_MSEC, second * 1000)
        ok, frame = cap.read()
        assert ok
        return float(frame.mean())
    assert light(a["file_path"], 0.2) - light(b["file_path"], 0.2) > 15
    assert abs(light(a["file_path"], 1.6) - light(b["file_path"], 1.6)) < 5


def test_leak_commands_fit_a_windows_command_line():
    assert len(cinematic_fx._leak_commands(30, 60)) < 12000


def _cuts(clip, n):
    return [{"file_path": clip, "in_seconds": 0.1 * i, "out_seconds": 0.1 * i + 1, "duration": 2.0, "timeline_start": 2.0 * i,
             "timeline_end": 2.0 * i + 2, "speed_percent": 50, "fx": "none"} for i in range(n)]


def test_progress_and_stop(tmp_path, clip):
    seen = []
    assert cinematic_fx.render_timeline_fx_batch(_cuts(clip, 3), str(tmp_path / "a"), color_preset="none", keep_source_size=True,
                                                 on_progress=lambda d, t: seen.append((d, t))) == 3
    assert seen == [(1, 3), (2, 3), (3, 3)]

    def stop(done, total):
        raise backend.JobStopped("Stopped.")
    with pytest.raises(backend.JobStopped):
        cinematic_fx.render_timeline_fx_batch(_cuts(clip, 12), str(tmp_path / "b"), color_preset="none", keep_source_size=True,
                                              max_workers=1, on_progress=stop)
    assert len(os.listdir(tmp_path / "b")) < 6


def test_next_clip_is_prepared_meanwhile(monkeypatch):
    monkeypatch.setattr(machine, "analysis_workers", lambda: 2)
    running, most, lock = [0], [0], threading.Lock()

    def work(x):
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        if x == "bad":
            raise ValueError("broken file")
        return x.upper()
    get = backend._look_ahead(work, ["a", "bad", "c", "d"])
    assert get(0) == "A"
    with pytest.raises(ValueError):
        get(1)
    assert [get(2), get(3)] == ["C", "D"] and most[0] == 2


def test_each_file_is_described_once_to_premiere(tmp_path, clip):
    from packages.ai_engine.fcp_xml import describe_files
    from packages.core_premiere.premiere_adapter import premiere_adapter
    cuts = [{"file_path": clip, "in_frame": 10 * i, "out_frame": 10 * i + 20, "duration": 0.8, "native_fps": 25,
             "timeline_start": 0.8 * i, "timeline_end": 0.8 * i + 0.8} for i in range(4)]
    out = str(tmp_path / "s.xml")
    premiere_adapter._write_native_premiere_xml(out, "Teaser", cuts, 25.0)
    root = ET.parse(out).getroot()
    describe_files(root)
    files = list(root.iter("file"))
    full = [f for f in files if f.find("pathurl") is not None]
    assert len(full) == 1 and full[0].find("media/video") is not None and full[0].find("media/audio") is not None
    assert len(files) == 8 and {f.get("id") for f in files} == {full[0].get("id")}
    assert files[0] is full[0]                 # described where it is first used


class _Item:
    def __init__(self, path):
        self.path = path

    def GetClipProperty(self, _):
        return self.path


class _Folder:
    def __init__(self, items, subs=()):
        self.items, self.subs = items, list(subs)

    def GetClipList(self):
        return self.items

    def GetSubFolderList(self):
        return self.subs


def test_second_send_finds_the_clips_already_in_davinci(monkeypatch):
    class Pool:
        def GetRootFolder(self):
            return _Folder([], [_Folder([_Item("/w/a.mp4"), _Item("/w/b.mp4")])])

    class Project:
        def GetMediaPool(self):
            return Pool()
    asked = []
    monkeypatch.setattr(backend.resolve_adapter, "_current_project", Project(), raising=False)
    monkeypatch.setattr(backend.resolve_adapter, "import_media_files", lambda p, bin_name=None: asked.append(p) or [_Item(x) for x in p])
    plans = {"t": {"clips": [{"file_path": "/w/a.mp4"}, {"file_path": "/w/c.mp4"}]}, "m": {"tracks": [[{"file_path": "/w/b.mp4"}]]}}
    found = backend._resolve_media(backend._plan_files(plans))
    assert asked == [["/w/c.mp4"]]
    assert {os.path.normpath(p) for p in ("/w/a.mp4", "/w/b.mp4", "/w/c.mp4")} <= set(found)
