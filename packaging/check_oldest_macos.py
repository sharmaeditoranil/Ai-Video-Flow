#!/usr/bin/env python3
"""
Stops the Mac build when a part of the finished app needs a newer macOS than the app itself promises
(LSMinimumSystemVersion): on such a Mac the app would open and then stop.

    python3 packaging/check_oldest_macos.py "build/dist/AI Video Flow.app"
"""

import os
import plistlib
import re
import subprocess
import sys

# Only for writing down speech on Apple Silicon. Without them the app works and says so; no builds for older macOS exist.
OPTIONAL = ("av/", "onnxruntime/")


def number(version: str) -> tuple:
    return tuple(int(x) for x in version.split("."))[:2]


def needs(path: str) -> str:
    """The oldest macOS a program or library file is made for ('' = not such a file)."""
    with open(path, "rb") as f:
        if f.read(4) not in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
            return ""
    text = subprocess.run(["otool", "-l", path], capture_output=True, text=True).stdout
    found = re.findall(r"^\s*minos ([\d.]+)", text, re.M) or re.findall(
        r"LC_VERSION_MIN_MACOSX\s+cmdsize \d+\s+version ([\d.]+)", text)
    return max(found, key=number) if found else ""


def main() -> None:
    app = sys.argv[1]
    with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
        promised = plistlib.load(f)["LSMinimumSystemVersion"]
    checked, bad = 0, []
    for folder, _dirs, files in os.walk(os.path.join(app, "Contents")):
        for name in files:
            path = os.path.join(folder, name)
            if os.path.islink(path):
                continue
            version = needs(path)
            if not version:
                continue
            checked += 1
            part = os.path.relpath(path, os.path.join(app, "Contents")).split(os.sep, 1)[-1]
            if number(version) > number(promised) and not part.startswith(OPTIONAL):
                bad.append(f"{version}  {part}")
    if bad or checked < 50:
        print(f"Needs a newer macOS than {promised} ({checked} parts looked at):")
        print("\n".join(sorted(bad)[:20]))
        sys.exit(1)
    print(f"      macOS {promised} and newer: all {checked} parts fit")


if __name__ == "__main__":
    main()
