"""The offline edit engine: asked length, no repeated angles, real shooting order, the right part of the song."""
import math
import os
import sys
import tempfile
import unittest
import wave

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from packages.ai_engine import ai_audio, shot_prep, song_fit
from packages.ai_engine.in_clip_trimmer import label_moments
from packages.ai_engine.story_planner import _golden_entry, asked_seconds, assemble_story, edit_check, story_planner, template_plan

BEAT = 0.5


def clip(i, setup=None, duration=6.0, faces=1, quality=70.0, **extra):
    c = {"file_path": f"/shoot/C{i:04d}.MP4", "duration": duration, "native_fps": 25.0, "quality_score": quality, "tier": "B",
         "shot_type": ("close_up", "mid", "wide")[i % 3], "camera_move": "static", "audio_type": "ambient", "setup": i if setup is None else setup,
         "faces": {"count": faces, "biggest": 0.3 if faces else 0.0, "eyes_open": 1.0}, "camera": "A", "abs_start": 1000.0 + 60 * i,
         "action_start_seconds": 0.3, "action_end_seconds": duration - 0.3, "action_peak_seconds": duration / 2,
         "motion_curve": [60] * int(duration)}
    c.update(extra)
    return c


def song(seconds):
    beats = [round(i * BEAT, 3) for i in range(int(seconds / BEAT) + 1)]
    return {"beat_times": beats, "downbeat_times": beats[::4], "duration": seconds, "audible_end": seconds, "bpm": 120, "drop_times": [40.0],
            "sections": [{"label": "intro", "start": 0.0, "end": 20.0, "energy": 0.2}, {"label": "verse", "start": 20.0, "end": 40.0, "energy": 0.5},
                         {"label": "chorus", "start": 40.0, "end": 80.0, "energy": 0.95}, {"label": "outro", "start": 80.0, "end": seconds, "energy": 0.2}],
            "instrumental_regions": [], "vocal_regions": []}


def windows_overlap(entries):
    by = {}
    for e in entries:
        by.setdefault(e["file_path"], []).append((e["in_frame"], e["out_frame"]))
    return any(a[1] > b[0] + 1 for v in by.values() for a, b in zip(sorted(v), sorted(v)[1:]))


class Length(unittest.TestCase):
    def test_teaser_reaches_the_asked_length_on_the_beat(self):
        clips = [clip(i) for i in range(80)]
        p = story_planner.plan_teaser(clips, target_duration=60.0, story_mode="wedding", beat_times=song(60)["beat_times"], music_info=song(60))
        r = edit_check(p["clips"], clips, 60.0, song(60)["beat_times"])
        self.assertAlmostEqual(r["seconds"], 60.0, delta=2.0)
        self.assertGreaterEqual(r["on_beat"], 90)
        self.assertEqual(r["too_short"], 0)
        self.assertEqual(r["same_angle_twice"], 0)

    def test_few_long_clips_give_more_than_one_moment_but_never_the_same_picture(self):
        clips = [clip(i, duration=40.0) for i in range(12)]
        p = story_planner.plan_teaser(clips, target_duration=60.0, story_mode="wedding", beat_times=song(60)["beat_times"], music_info=song(60))
        self.assertGreater(p["total_duration"], 50.0)
        self.assertFalse(windows_overlap(p["clips"]))

    def test_cut_is_never_longer_than_the_clip(self):
        clips = [clip(i, duration=1.2) for i in range(90)]
        entries, _ = assemble_story(clips, template_plan("highlight", 120.0), 120.0, song(120)["beat_times"], {}, None, song(120))
        self.assertEqual(edit_check(entries, clips, 120.0)["too_short"], 0)

    def test_window_starts_earlier_instead_of_running_out(self):
        e = _golden_entry(clip(1, duration=4.0, action_start_seconds=3.0, action_end_seconds=3.8, action_peak_seconds=3.4), 2.0, 0.0, 1.0, "")
        self.assertGreaterEqual(e["out_frame"] - e["in_frame"], 49)

    def test_length_belongs_to_the_film_it_names(self):
        t = "60 sec teaser aur 5 min highlight"
        self.assertEqual((asked_seconds(t, "teaser"), asked_seconds(t, "highlight"), asked_seconds(t, "reel")), (60.0, 300.0, None))
        t = "reel 20 second ki, highlight 4 min"
        self.assertEqual((asked_seconds(t, "reel"), asked_seconds(t, "highlight")), (20.0, 240.0))
        self.assertEqual(asked_seconds("90 sec", "teaser"), 90.0)
        self.assertIsNone(asked_seconds("2 couple", "teaser"))


class Variety(unittest.TestCase):
    def test_same_angle_is_not_shown_twice_in_a_row(self):
        clips = [clip(i, setup=i // 5) for i in range(80)]
        p = story_planner.plan_teaser(clips, target_duration=60.0, story_mode="wedding", beat_times=song(60)["beat_times"], music_info=song(60))
        self.assertLessEqual(edit_check(p["clips"], clips, 60.0)["same_angle_twice"], 1)

    def test_hidden_face_does_not_open_or_close_the_film(self):
        clips = [clip(i, tier="A", quality=80.0) for i in range(60)]
        clips[10].update(quality_score=99.0, face_at_peak=False, shot_type="close_up")
        clips[55].update(quality_score=99.0, face_at_peak=False, shot_type="close_up")
        p = story_planner.plan_teaser(clips, target_duration=45.0, story_mode="wedding", beat_times=song(60)["beat_times"], music_info=song(60))
        hidden = {clips[10]["file_path"], clips[55]["file_path"]}
        self.assertNotIn(p["clips"][0]["file_path"], hidden)
        self.assertNotIn(p["clips"][-1]["file_path"], hidden)

    def test_faces_come_between_details(self):
        clips = [clip(i, faces=0, shot_type="detail", quality=90.0) for i in range(30)] + [clip(i) for i in range(30, 90)]
        entries, _ = assemble_story(clips, template_plan("highlight", 150.0), 150.0, song(150)["beat_times"], {}, None, song(150))
        faces = {c["file_path"]: c["faces"]["count"] for c in clips}
        run = longest = 0
        for e in entries:
            run = 0 if faces[e["file_path"]] else run + 1
            longest = max(longest, run)
        self.assertLessEqual(longest, 4)


class ShootOrder(unittest.TestCase):
    def test_copied_files_follow_their_numbers(self):
        clips = [clip(i, abs_start=5000.0 + (i * 7) % 20) for i in range(20)]
        self.assertEqual(shot_prep.fix_shoot_order(clips), 20)
        order = sorted(clips, key=lambda c: c["abs_start"])
        self.assertEqual([c["file_path"] for c in order], [f"/shoot/C{i:04d}.MP4" for i in range(20)])
        clips[0].update(moment="haldi", moment_source="folder", moment_confidence=0.95)
        self.assertEqual(label_moments(clips), 0)              # a false clock names no rituals

    def test_real_clock_is_left_alone(self):
        clips = [clip(i) for i in range(20)]
        before = [c["abs_start"] for c in clips]
        self.assertEqual(shot_prep.fix_shoot_order(clips), 0)
        self.assertEqual(before, [c["abs_start"] for c in clips])


class Song(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "song.wav")
        t = np.arange(100 * 48000) / 48000
        with wave.open(self.path, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(48000)
            w.writeframes((np.sin(t * 2 * math.pi * 220) * 9000).astype("<i2").tobytes())

    def length(self, p):
        with wave.open(p) as w:
            return w.getnframes() / w.getframerate()

    def test_teaser_gets_the_strong_part_from_a_bar(self):
        out, info = song_fit.fit_song(self.path, song(100.0), 40.0, self.dir)
        a, _ = info["fitted"]["parts"][0]
        self.assertGreater(a, 20.0)
        self.assertEqual(a % 2.0, 0.0)
        self.assertGreaterEqual(self.length(out), 40.0)
        self.assertAlmostEqual(info["beat_times"][0], 0.0, places=2)

    def test_long_film_is_never_without_music(self):
        out, info = song_fit.fit_song(self.path, song(100.0), 240.0, self.dir)
        self.assertAlmostEqual(self.length(out), 240.0, delta=4.0)
        gaps = np.diff(info["beat_times"])
        self.assertLess(gaps.max(), 2.5 * BEAT)

    def test_original_file_stays_untouched(self):
        before = os.path.getmtime(self.path), os.path.getsize(self.path)
        song_fit.fit_song(self.path, song(100.0), 40.0, self.dir)
        self.assertEqual(before, (os.path.getmtime(self.path), os.path.getsize(self.path)))


class Words(unittest.TestCase):
    def test_guessed_lines_are_not_used(self):
        good = ai_audio.split_lines([{"text": w, "start": i * .4, "end": i * .4 + .3, "p": .9} for i, w in enumerate("I love you forever".split())])[0]
        bad = ai_audio.split_lines([{"text": w, "start": i * .4, "end": i * .4 + .3, "p": .3} for i, w in enumerate("I love you forever".split())])[0]
        self.assertTrue(ai_audio.clear_line(good))
        self.assertFalse(ai_audio.clear_line(bad))
        self.assertFalse(ai_audio.clear_line({"text": "la la la la la la", "sure": 0.9}))
        self.assertFalse(ai_audio.clear_line({"text": "चलो मिल लेते हैं, तो भी आप भी आप चानक से आप फिर देखे", "sure": 0.82}))


if __name__ == "__main__":
    unittest.main()
