"""The app icon has softly rounded corners at every size Windows and the Mac show."""

import os

import pytest

Image = pytest.importorskip("PIL.Image")
ASSETS = os.path.join(os.path.dirname(__file__), "..", "assets")


def test_windows_icon_corners_are_round_at_every_size():
    with Image.open(os.path.join(ASSETS, "icon.ico")) as ico:
        sizes = ico.info["sizes"]
        assert {(16, 16), (32, 32), (48, 48), (256, 256)} <= set(sizes)
        for size in sizes:
            alpha = ico.ico.getimage(size).convert("RGBA").getchannel("A")
            w, h = size
            assert all(alpha.getpixel(p) < 140 for p in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))), size
            assert alpha.getpixel((w // 2, 0)) == 255 and alpha.getpixel((0, h // 2)) == 255, size    # fills its place


def test_mac_icon_is_apples_shape():
    with Image.open(os.path.join(ASSETS, "icon.iconset", "icon_512x512@2x.png")) as img:
        assert img.size == (1024, 1024)
        assert img.convert("RGBA").getchannel("A").getbbox() == (100, 100, 924, 924)
