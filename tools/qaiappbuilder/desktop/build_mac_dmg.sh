#!/bin/bash
# build_mac_dmg.sh — Build a self-contained macOS .app / .dmg for QAI Appbuilder.
#
# The resulting app bundles its own Python runtime, venv site-packages, app
# source, runtime data, and Playwright Chromium, so it can be copied to any
# Apple-Silicon Mac and run without a pre-existing project checkout.
#
# Usage (from the repository root or tools/qaiappbuilder):
#   ./desktop/build_mac_dmg.sh
#
# Output:
#   dist/mac-full/QAI AppBuilder.app
#   dist/mac-full/QAI AppBuilder SelfContained.dmg
#
# Requirements: macOS 11+ (Apple Silicon), a prepared environment
# (run Setup.command / setup.sh first: venv, data/, frontend/dist, Chromium).

set -euo pipefail

# --- locate project root (this script lives in <root>/desktop/) ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT"

APP_NAME="QAI AppBuilder"
OUT_DIR="$ROOT/dist/mac-full"
APP="$OUT_DIR/$APP_NAME.app"
RES="$APP/Contents/Resources"

echo "[dmg] Project root : $ROOT"
echo "[dmg] Output dir   : $OUT_DIR"

# --- sanity checks ---
command -v hdiutil >/dev/null 2>&1 || { echo "[dmg] ERROR: macOS hdiutil not found" >&2; exit 1; }
[ -d "$ROOT/envs/venv" ] || { echo "[dmg] ERROR: envs/venv missing; run setup.sh first" >&2; exit 1; }
[ -f "$ROOT/frontend/dist/index.html" ] || { echo "[dmg] ERROR: frontend not built; run build.sh first" >&2; exit 1; }
[ -f "$ROOT/data/init_manifest.json" ] || { echo "[dmg] ERROR: data/ not initialized; run setup.sh first" >&2; exit 1; }

# Locate the real Python runtime behind the venv (sys.base_prefix, not the venv).
VENV_PY="$ROOT/envs/venv/bin/python"
PY_BASE="$("$VENV_PY" -c 'import sys; print(sys.base_prefix)' 2>/dev/null)"
[ -z "$PY_BASE" ] || [ ! -d "$PY_BASE" ] && { echo "[dmg] ERROR: cannot locate Python base_prefix" >&2; exit 1; }
echo "[dmg] Python base  : $PY_BASE"

# Playwright browser revision pinned by the installed playwright. Extract the
# chromium-<rev> directory segment from the resolved executable path.
PW_BROWSERS="$("$VENV_PY" -c '
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    for part in p.chromium.executable_path.split("/"):
        if part.startswith("chromium-") and "headless" not in part:
            print(part)
            break
' 2>/dev/null || true)"
[ -z "$PW_BROWSERS" ] && PW_BROWSERS="chromium-1260"
PW_CACHE="${PLAYWRIGHT_BROWSERS_PATH:-$HOME/Library/Caches/ms-playwright}"
echo "[dmg] Chromium     : $PW_BROWSERS"

# --- assemble the bundle skeleton ---
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$RES/runtime" "$RES/app" "$RES/browsers"

# Icon from the existing Tauri assets (falls back to none if absent).
ICON_SRC="$ROOT/desktop/src-tauri/icons/icon.png"
if [ -f "$ICON_SRC" ]; then
  ICONSET="$(mktemp -d)/qai.iconset"
  mkdir -p "$ICONSET"
  for s in 16 32 64 128 256 512; do sips -z "$s" "$s" "$ICON_SRC" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null 2>&1; done
  sips -z 32 32 "$ICON_SRC" --out "$ICONSET/icon_16x16@2x.png" >/dev/null 2>&1
  sips -z 64 64 "$ICON_SRC" --out "$ICONSET/icon_32x32@2x.png" >/dev/null 2>&1
  sips -z 512 512 "$ICON_SRC" --out "$ICONSET/icon_256x256@2x.png" >/dev/null 2>&1
  iconutil -c icns "$ICONSET" -o "$RES/AppIcon.icns" 2>/dev/null || true
fi

# --- copy runtime pieces ---
echo "[dmg] copying Python runtime..."
rsync -a "$PY_BASE/" "$RES/runtime/python/"

echo "[dmg] copying venv..."
mkdir -p "$RES/app/envs"
rsync -a "$ROOT/envs/venv/" "$RES/app/envs/venv/"

echo "[dmg] copying app source / frontend / data..."
for d in src apps interfaces scripts factory config frontend/dist vendor; do
  mkdir -p "$RES/app/$(dirname "$d")"
  rsync -a "$ROOT/$d/" "$RES/app/$d/"
done
# data/ minus the build cache
rsync -a --exclude='pnpm-virtual-store' "$ROOT/data/" "$RES/app/data/"
cp "$ROOT/pyproject.toml" "$RES/app/" 2>/dev/null || true

echo "[dmg] copying Chromium..."
rsync -a "$PW_CACHE/$PW_BROWSERS/" "$RES/browsers/$PW_BROWSERS/"
PW_HEADLESS="${PW_BROWSERS/chromium-/chromium_headless_shell-}"
[ -d "$PW_CACHE/$PW_HEADLESS" ] && rsync -a "$PW_CACHE/$PW_HEADLESS/" "$RES/browsers/$PW_HEADLESS/"

# --- relocate absolute paths inside the bundle ---
VENV="$RES/app/envs/venv"
PYBIN="$RES/runtime/python/bin"
# venv/bin/python3 -> relative path into bundled runtime (4 levels up to Resources)
rm -f "$VENV/bin/python3"
ln -s ../../../../runtime/python/bin/python3.13 "$VENV/bin/python3"
ln -sf python3 "$VENV/bin/python3.13"
# entry-point shebangs -> env python3 (PATH is set by the launcher)
for f in "$VENV/bin"/*; do
  [ -f "$f" ] && [ -x "$f" ] || continue
  case "$(head -1 "$f" 2>/dev/null)" in
    \#!*python*) perl -pi -e 's{^#!.*python[0-9.]*$}{#!/usr/bin/env python3}' "$f" 2>/dev/null || true ;;
  esac
done
# drop bytecode caches that embed the original checkout path
find "$RES/app" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true

# --- write Info.plist ---
cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>QAI AppBuilder</string>
    <key>CFBundleDisplayName</key>
    <string>QAI AppBuilder</string>
    <key>CFBundleIdentifier</key>
    <string>com.qualcomm.qai.appbuilder.mac</string>
    <key>CFBundleVersion</key>
    <string>3.2.1</string>
    <key>CFBundleShortVersionString</key>
    <string>3.2.1</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleExecutable</key>
    <string>launch</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>LSMinimumSystemVersion</key>
    <string>11.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
PLIST

# --- write launcher ---
cat > "$APP/Contents/MacOS/launch" <<'LAUNCH'
#!/bin/bash
# Self-contained launcher: all runtime assets live inside this .app bundle.
set -u
MACOS_DIR="$(cd "$(dirname "$0")" && pwd)"
RES="$(cd "$MACOS_DIR/../Resources" && pwd)"
APP_ROOT="$RES/app"
PYROOT="$RES/runtime/python"
SITE="$APP_ROOT/envs/venv/lib/python3.13/site-packages"
PY="$PYROOT/bin/python3.13"
PORT="${QAI_PORT:-8989}"
URL="http://127.0.0.1:${PORT}/"

USER_DATA="$HOME/Library/Application Support/QAI AppBuilder/data"
LOG="$USER_DATA/logs/launcher.log"
mkdir -p "$USER_DATA/logs" "$USER_DATA/runtime"

# First-run: seed user-writable data from the bundle.
if [ ! -f "$USER_DATA/init_manifest.json" ]; then
  (cd "$APP_ROOT/data" && tar cf - .) | (cd "$USER_DATA" && tar xf -) 2>/dev/null || true
fi

# Run with bundle paths; no venv activation / pyvenv.cfg dependency.
export PYTHONHOME="$PYROOT"
export PYTHONPATH="$APP_ROOT:$APP_ROOT/src:$SITE"
export PATH="$PYROOT/bin:$APP_ROOT/envs/venv/bin:$PATH"
export PLAYWRIGHT_BROWSERS_PATH="$RES/browsers"
export QAI_DATA__DATA_DIR="$USER_DATA"
export QAI_DATA__CONFIG_DIR="$APP_ROOT/config"
export QAI_DATA__BUILD_DIR="$USER_DATA/build"
export NLTK_DATA="$APP_ROOT/vendor/nltk_data"

is_up() { curl -s -o /dev/null --max-time 2 "$URL"; }
if ! is_up; then
  ( cd "$APP_ROOT" && "$PY" -m apps.cli.serve --host 127.0.0.1 --port "$PORT" >> "$LOG" 2>&1 & )
  for i in $(seq 1 40); do is_up && break; sleep 1; done
fi
if is_up; then open "$URL"; else
  osascript -e "display dialog \"QAI AppBuilder failed to start. Check $LOG\" buttons {\"OK\"} default button \"OK\" with icon caution" >/dev/null 2>&1
  exit 1
fi
LAUNCH
chmod +x "$APP/Contents/MacOS/launch"

# --- package dmg ---
echo "[dmg] creating dmg (this can take a minute)..."
DMG="$OUT_DIR/$APP_NAME SelfContained.dmg"
rm -f "$DMG"
hdiutil create -volname "$APP_NAME" -srcfolder "$APP" -ov -format UDZO "$DMG" >/dev/null
hdiutil verify "$DMG" >/dev/null 2>&1 && echo "[dmg] checksum valid"

echo "[dmg] done:"
echo "  $APP"
echo "  $DMG"
