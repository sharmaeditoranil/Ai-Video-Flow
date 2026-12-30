#!/bin/bash
# Builds the standalone macOS app (Python + all AI libraries bundled, no install needed)
#   dist/AI-Video-Flow-Mac-<arch>.dmg   drag-to-Applications installer
# Usage: bash packaging/build_mac_app.sh   [PYTHON=/path/to/python3.12]
set -e
ROOT="$( cd "$( dirname "${BASH_SOURCE[0]}" )/.." && pwd )"
cd "$ROOT"

PY="${PYTHON:-$(command -v python3.12 || command -v python3.11 || command -v python3)}"
ARCH="$(uname -m)"
VENV="$ROOT/.build-venv"
echo "[1/4] Build Python: $PY ($("$PY" --version)) on $ARCH"

if [ ! -x "$VENV/bin/python" ]; then
    "$PY" -m venv "$VENV"
fi
"$VENV/bin/pip" install --upgrade pip --quiet
"$VENV/bin/pip" install -r requirements.txt -r packaging/requirements-build.txt --quiet

# pip takes the numpy and scipy made for the macOS of this computer; older Macs need the ones made for macOS 12
rm -rf build/older && mkdir -p build/older
for LIB in numpy scipy; do
    "$VENV/bin/pip" download --quiet --no-deps --only-binary=:all: --platform "macosx_12_0_$ARCH" -d build/older \
        "$LIB==$("$VENV/bin/python" -c "import importlib.metadata as m; print(m.version('$LIB'))")"
done
"$VENV/bin/pip" install --quiet --no-deps --force-reinstall build/older/*.whl

echo "      Signing the Premiere Pro bridge..."
"$VENV/bin/python" packaging/sign_premiere_bridge.py

echo "[2/4] Building AI Video Flow.app with PyInstaller..."
rm -rf build/work "build/dist/AI Video Flow" "build/dist/AI Video Flow.app"
"$VENV/bin/pyinstaller" --noconfirm --clean --log-level WARN \
    --distpath build/dist --workpath build/work packaging/ai_video_flow.spec

APP="build/dist/AI Video Flow.app"
codesign --force --deep --sign - "$APP"

echo "      Every part runs on the oldest macOS that the app promises..."
"$VENV/bin/python" packaging/check_oldest_macos.py "$APP"

echo "[3/4] Smoke test: MCP helper answers initialize..."
echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' \
    | "$APP/Contents/MacOS/ai-video-flow-mcp" > build/smoke.log 2>&1 || true
grep -q '"serverInfo"' build/smoke.log \
    && echo "      MCP helper OK" || { tail -12 build/smoke.log; echo "      MCP helper FAILED"; exit 1; }

echo "      Self-test: the finished app makes real films with its own parts..."
"$APP/Contents/MacOS/ai-video-flow-mcp" --self-test > build/self-test.log 2>&1 \
    && grep '^SELF TEST' build/self-test.log || { grep '^FAIL\|^SELF\|^Trace' build/self-test.log || tail -20 build/self-test.log; exit 1; }
codesign --verify --deep --strict "$APP"      # the self-test must leave the app as it was signed

echo "[4/4] Creating DMG..."
DMG_STAGE="build/dmg"
rm -rf "$DMG_STAGE" && mkdir -p "$DMG_STAGE"
cp -R "$APP" "$DMG_STAGE/"
ln -s /Applications "$DMG_STAGE/Applications"
cp packaging/INSTALL_GUIDE.txt "$DMG_STAGE/Install Guide.txt"
mkdir -p dist
OUT="dist/AI-Video-Flow-Mac-$ARCH.dmg"
rm -f "$OUT"
hdiutil create -volname "AI Video Flow" -srcfolder "$DMG_STAGE" -ov -format UDZO "$OUT" >/dev/null
rm -rf "$DMG_STAGE"

echo ""
echo "Done: $OUT ($(du -h "$OUT" | cut -f1))"
echo "SHA-256: $(shasum -a 256 "$OUT" | cut -d' ' -f1)"
