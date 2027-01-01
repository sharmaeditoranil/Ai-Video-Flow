"""Proof that a built app really works: `ai-video-flow-mcp --self-test` makes small films with the app's own parts.

The build runs it inside every finished installer (Windows, Mac, Intel Mac), so a library that is missing from the
package stops the build instead of reaching a customer. Nothing is sent anywhere, no editing program is opened and
no free project is used; everything is made in a temporary folder that is removed afterwards.
"""

import importlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

LIBRARIES = ["PIL.Image", "PIL.ImageDraw", "PIL.ImageFont", "anthropic", "certifi", "cryptography.hazmat.primitives.asymmetric.ed25519", "cv2", "imageio_ffmpeg",
             "librosa", "numpy", "opentimelineio", "scenedetect", "soundfile", "webview", "yt_dlp"]
INTEL_MAC = platform.system() == "Darwin" and platform.machine() == "x86_64"
if not INTEL_MAC:
    LIBRARIES.append("faster_whisper")      # no onnxruntime for Intel Macs: speech is written down by the customer's AI there


def _ffmpeg(*args: str) -> None:
    from packages.ai_engine.audio_io import ffmpeg_path
    subprocess.run([ffmpeg_path(), "-v", "error", "-y", *args], check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _footage(root: str) -> dict:
    """Six short moving clips, a song with a clear beat, a talk with pauses and two photos."""
    from PIL import Image, ImageDraw
    paths = {k: os.path.join(root, k) for k in ("shaadi", "talk", "photos")}
    for p in paths.values():
        os.makedirs(p)
    looks = ["testsrc2", "mandelbrot", "life=mold=10:ratio=0.3:death_color=#803010:life_color=#f0c060", "testsrc", "smptehdbars", "gradients=speed=0.05"]
    for i, look in enumerate(looks):
        sep = ":" if "=" in look else "="
        _ffmpeg("-f", "lavfi", "-i", f"{look}{sep}s=640x360:r=25", "-f", "lavfi", "-i", f"sine=frequency={220 + 60 * i}:sample_rate=48000",
                "-t", "6", "-vf", f"scroll=horizontal={0.002 * (i + 1)},format=yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                os.path.join(paths["shaadi"], f"C{i + 1:04d}.mp4"))
    paths["song"] = os.path.join(root, "song.mp3")
    _ffmpeg("-f", "lavfi", "-i", "aevalsrc='0.7*sin(2*PI*60*t)*exp(-18*mod(t,0.5))+0.12*sin(2*PI*440*t)*gt(mod(t,8),4)':s=44100", "-t", "40", paths["song"])
    paths["songs"] = os.path.join(root, "songs")
    os.makedirs(paths["songs"])
    for name in ("Reel dance.mp3", "Highlight.mp3"):
        shutil.copy(paths["song"], os.path.join(paths["songs"], name))
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=s=640x360:r=25", "-f", "lavfi", "-i", "aevalsrc='0.4*sin(2*PI*300*t)*lt(mod(t,5),3)':s=16000",
            "-t", "20", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", os.path.join(paths["talk"], "talk.mp4"))
    for i, colour in enumerate(("#7a1f2b", "#1f4d7a")):
        img = Image.new("RGB", (1200, 800), colour)
        ImageDraw.Draw(img).ellipse((300, 150, 900, 650), fill="#f4d58d")
        img.save(os.path.join(paths["photos"], f"photo{i + 1}.jpg"), quality=88)
    return paths


def run() -> int:
    started, bad = time.time(), []
    root = tempfile.mkdtemp(prefix="avf-self-test-")
    sys.dont_write_bytecode = True                                  # nothing may be written into the signed app
    os.environ["NUMBA_CACHE_DIR"] = os.path.join(root, "numba")

    def check(name: str, fn) -> None:
        t = time.time()
        try:
            note = fn() or ""
            print(f"OK    {name}  {note}  ({time.time() - t:.1f} s)", flush=True)
        except Exception as e:
            bad.append(name)
            print(f"FAIL  {name}: {type(e).__name__}: {e}", flush=True)
            print("      " + traceback.format_exc(limit=-3).replace("\n", " | ")[:600], flush=True)

    for lib in LIBRARIES:
        check(f"library {lib}", lambda lib=lib: importlib.import_module(lib) and "")

    def picture_formats() -> str:
        from PIL import Image
        Image.init()
        missing = {".psd", ".jpg", ".png", ".webp", ".tif"} - set(Image.registered_extensions())
        if missing:
            raise RuntimeError(f"not readable: {sorted(missing)}")
        return "PSD, JPG, PNG, WebP, TIFF"

    check("picture formats", picture_formats)
    from packages.ai_engine import own_ai, people
    from packages.desktop_app import backend as b
    b.OUTPUT_DIR = people.OUTPUT_DIR = os.path.join(root, "out")
    own_ai.SETTINGS_FILE = os.path.join(root, "own_ai.json")
    b._claim_free_project = lambda *a, **k: None
    os.makedirs(b.OUTPUT_DIR)
    paths: dict = {}
    check("test footage (ffmpeg, pictures)", lambda: paths.update(_footage(root)) or "")

    def films(target, *args, count: int = 1, **kw) -> str:
        job = b._new_job()
        target(job, *args, **kw)
        done = b.JOBS[job]
        if done["status"] != "done":
            raise RuntimeError(done["error"])
        made = (done["result"] or {}).get("final_videos") or []
        if len(made) < count or any(os.path.getsize(v) < 20000 for v in made):
            raise RuntimeError(f"{len(made)} video(s) made; " + " / ".join(x["msg"] for x in done["logs"] if x["level"] in ("error", "warning"))[-400:])
        return ", ".join(os.path.basename(v) for v in made)

    def ai_sees() -> str:
        out = b.director_call("director_view_clips", {"indices": [0, 1], "frames_per_clip": 2})
        pictures = [x for x in out["_content"] if x.get("type") == "image"]
        if len(pictures) != 4:
            raise RuntimeError(str([x.get("text") for x in out["_content"]])[:300])
        return f"{len(pictures)} frames"

    def ai_code() -> str:
        out = b.run_code("import numpy, cv2, os\nfrom PIL import Image, ImageDraw\n"
                         "Image.new('RGB',(64,64),'red').save(os.path.join(os.environ['AVF_WORK'],'a.png'))\nprint('code runs')", "self test", 90)
        if out.get("exit_code") != 0 or "code runs" not in out.get("stdout", ""):
            raise RuntimeError(json.dumps(out)[:500])
        return "own code runs"

    def my_profile() -> str:
        b._profile_file = lambda: os.path.join(root, "profile.json")
        if not b.save_profile({"name": "Test Editor", "email": "test@example.com"}).get("success") or b.load_profile()["name"] != "Test Editor":
            raise RuntimeError("the profile was not saved")
        work = b.my_work()
        if work["edits"] < 1 or work["videos"] < 2:
            raise RuntimeError(f"work not counted: {work}")
        return f"{work['edits']} edits, {work['videos']} videos"

    def exports() -> str:
        import packages.core_fcp.fcp_adapter  # noqa: F401
        from packages.core_edius.edius_adapter import EdiusAdapter
        from packages.core_premiere.premiere_adapter import premiere_adapter
        fcp = sys.modules["packages.core_fcp.fcp_adapter"]
        with open(os.path.join(b.OUTPUT_DIR, "last_plan.json"), encoding="utf-8") as f:
            plan = next(iter(json.load(f)["plans"].values()))
        res = premiere_adapter.export_plan_to_premiere_xml(plan, output_dir=root)
        if not res.get("success"):
            raise RuntimeError(f"Premiere: {res}")
        edius = os.path.join(root, "edius.xml")
        EdiusAdapter().export_plan_to_edius_xml(plan=plan, output_xml_path=edius, audio_file_path=paths["song"], sequence_name="Test")
        final_cut = fcp.fcp_adapter.write_fcpxml([res["xml_path"]], os.path.join(root, "fcp.fcpxml"), "Test")
        if not final_cut.get("success") or os.path.getsize(edius) < 500:
            raise RuntimeError(f"Final Cut: {final_cut}; EDIUS: {os.path.getsize(edius)} bytes")
        return "Premiere, EDIUS, Final Cut"

    if paths:
        check("wedding teaser and reel", lambda: films(b.wedding_job, paths["shaadi"], paths["song"], ["teaser", "reel"], "none", "wedding", "", "", "free",
                                                      deliver="video", count=2))
        check("the AI sees the footage", ai_sees)
        check("event film with a folder of songs", lambda: films(b.wedding_job, paths["shaadi"], paths["songs"], ["highlight", "reel"], "none", "event", "", "",
                                                                 "free", deliver="video", count=2))
        check("my profile", my_profile)
        check("the AI runs its own code", ai_code)
        check("editing program files", exports)
        check("podcast", lambda: films(b.longform_job, paths["talk"], ["clean"], "none", "podcast", deliver="video"))
        check("photo ad", lambda: films(b.wedding_job, paths["photos"], paths["song"], ["highlight"], "none", "custom", "", "", "free", deliver="video"))
        check("own AI list", lambda: ", ".join(p["name"] for p in own_ai.status()["providers"]))
    shutil.rmtree(root, ignore_errors=True)
    print(f"{'SELF TEST FAILED: ' + ', '.join(bad) if bad else 'SELF TEST PASSED'}  ({time.time() - started:.0f} s, {platform.system()} {platform.machine()})", flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(run())
