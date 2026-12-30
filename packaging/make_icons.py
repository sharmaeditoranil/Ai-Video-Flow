#!/usr/bin/env python3
"""
Makes the app icons with softly rounded corners from the square master assets/icon_1024.png:

    python3 packaging/make_icons.py        (needs Pillow; on a Mac it writes the .icns too)

assets/icon.ico   Windows: desktop, Start menu, taskbar and the installer. Fills the whole square.
assets/icon.icns  Mac: Apple's own size and corner (824 of 1024, radius 185), so it stands level with other apps.
"""

import os
import shutil
import subprocess

from PIL import Image, ImageDraw

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets")
WINDOWS_CORNER = 0.18       # of the width
WINDOWS_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def rounded(master: Image.Image, size: int, corner: float) -> Image.Image:
    """The master at this size; the corner is drawn four times larger so that its edge is smooth."""
    big = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, size * 4 - 1, size * 4 - 1), radius=corner * size * 4, fill=255)
    img = master.resize((size, size), Image.LANCZOS)
    img.putalpha(big.resize((size, size), Image.LANCZOS))
    return img


def main() -> None:
    master = Image.open(os.path.join(ASSETS, "icon_1024.png")).convert("RGB")

    icons = [rounded(master, s, WINDOWS_CORNER) for s in WINDOWS_SIZES]
    icons[-1].save(os.path.join(ASSETS, "icon.ico"), sizes=[i.size for i in icons], append_images=icons[:-1])

    if not shutil.which("iconutil"):
        return
    sheet = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    sheet.paste(rounded(master, 824, 185 / 824), (100, 100))
    folder = os.path.join(ASSETS, "icon.iconset")
    for name in sorted(os.listdir(folder)):
        if name.endswith(".png"):
            base, _, double = name[len("icon_"):-len(".png")].partition("@")
            size = int(base.split("x")[0]) * (2 if double else 1)
            sheet.resize((size, size), Image.LANCZOS).save(os.path.join(folder, name))
    subprocess.run(["iconutil", "-c", "icns", folder, "-o", os.path.join(ASSETS, "icon.icns")], check=True)


if __name__ == "__main__":
    main()
