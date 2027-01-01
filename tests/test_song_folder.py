"""A folder of songs: every film gets the song that suits it; one song can be meant for one film only."""
import json
import os

import pytest

from packages.ai_engine import song_picker as sp
from packages.desktop_app import backend as b


def info(bpm, drops, low, length=240.0):
    return {"bpm": bpm, "drop_times": [10.0 * i for i in range(drops)], "duration": length, "audible_end": length,
            "sections": [{"start": 0, "end": length / 2, "energy": low}, {"start": length / 2, "end": length, "energy": 1.0}],
            "beat_times": [i * 60 / bpm for i in range(int(length * bpm / 60))]}


FAST, BIG, SLOW = ("/s/a.mp3", info(138, 6, .8)), ("/s/b.mp3", info(105, 10, .5)), ("/s/c.mp3", info(84, 1, .1))


def test_the_sound_decides():
    got = sp.choose([SLOW, BIG, FAST], ["teaser", "highlight", "reel"], "/s")
    assert got == {"reel": "/s/a.mp3", "teaser": "/s/b.mp3", "highlight": "/s/c.mp3"}


def test_a_name_decides_first():
    songs = [("/s/Teaser - slow.mp3", SLOW[1]), ("/s/reel/x.mp3", BIG[1]), ("/s/Highlight.mp3", FAST[1])]
    assert sp.choose(songs, ["teaser", "highlight", "reel"], "/s") == {
        "teaser": "/s/Teaser - slow.mp3", "reel": "/s/reel/x.mp3", "highlight": "/s/Highlight.mp3"}


def test_fewer_songs_than_films_and_double_counted_tempo():
    assert set(sp.choose([SLOW], ["teaser", "reel"]).values()) == {"/s/c.mp3"}
    assert sp.character(info(180, 1, .1))["pace"] == pytest.approx(sp.character(info(90, 1, .1))["pace"])


def folder(tmp_path, monkeypatch, names):
    from packages.ai_engine import beat_analyzer as ba
    heard = []
    monkeypatch.setattr(b, "OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(ba.beat_analyzer, "analyze_audio", lambda p, fps=25.0: heard.append(p) or
                        (_ for _ in ()).throw(RuntimeError("broken")) if "broken" in p else heard.append(p) or info(100, 3, .3))
    d = tmp_path / "songs"
    for n in names:
        (d / n).parent.mkdir(parents=True, exist_ok=True)
        (d / n).write_bytes(b"1")
    return str(d), heard


def test_folder_job(tmp_path, monkeypatch):
    d, heard = folder(tmp_path, monkeypatch, ["one.mp3", "more/two.wav", "broken.mp3", "note.txt", ".hidden.mp3"])
    got = b.songs_for_films(b._new_job(), d, "", "wedding", ["teaser", "highlight", "full_film"])
    assert set(got) == {"teaser", "highlight"} and {os.path.basename(v[0]) for v in got.values()} == {"one.mp3", "two.wav"}
    heard.clear()
    b.songs_for_films(b._new_job(), d, "", "wedding", ["teaser"])
    assert not [h for h in heard if "broken" not in h]          # heard once, remembered
    assert b.songs_for_films(b._new_job(), str(tmp_path), "", "wedding", []) != {}
    os.makedirs(tmp_path / "empty")
    assert b.songs_for_films(b._new_job(), str(tmp_path / "empty"), "", "wedding", ["teaser"]) == {}


def test_one_song_for_one_film(tmp_path, monkeypatch):
    d, _ = folder(tmp_path, monkeypatch, ["one.mp3"])
    one = os.path.join(d, "one.mp3")
    assert list(b.songs_for_films(b._new_job(), one, "highlight", "wedding", ["teaser", "highlight"])) == ["highlight"]
    assert list(b.songs_for_films(b._new_job(), one, "full_film", "youtube", ["highlight", "full_film"])) == ["teaser"]
