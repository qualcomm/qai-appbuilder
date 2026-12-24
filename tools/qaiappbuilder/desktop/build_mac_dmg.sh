#!/bin/bash
# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
# build_mac_dmg.sh - build "QAI Appbuilder.app" and its .dmg (Apple Silicon).
#
# The bundle carries its own Python runtime with the dependencies, uv, the
# Playwright Chromium and the program files. It carries NO user data: the data
# folder is created on the user's Mac at first launch.
#
# Needs: macOS on Apple Silicon, uv (https://docs.astral.sh/uv/), network, and a
# built frontend (frontend/dist). It does NOT need - and does not use - a set-up
# development environment (envs/, data/).
#
# Usage:   ./desktop/build_mac_dmg.sh
# Output:  dist/mac/QAI Appbuilder.app
#          dist/mac/QAIAppBuilder-<version>-macos-arm64.dmg
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

APP_NAME="QAI Appbuilder"
OUT_DIR="$ROOT/dist/mac"
APP="$OUT_DIR/$APP_NAME.app"
RES="$APP/Contents/Resources"
PY_VERSION="3.13"

# Same program folders and files as installer/build_installer.ps1 ($Dirs/$Files).
DIRS="src apps interfaces scripts factory config skills tools samples memory"
FILES="pyproject.toml build_info.json"

say() { echo "[dmg] $*"; }
die() { echo "[dmg] ERROR: $*" >&2; exit 1; }

# --- checks ---
[ "$(uname -s)" = "Darwin" ] || die "run this on macOS"
[ "$(uname -m)" = "arm64" ] || die "only Apple Silicon (arm64) is supported"
[ -f "$ROOT/frontend/dist/index.html" ] || die "frontend/dist is missing; run build.sh first"
UV="$(command -v uv || true)"
[ -n "$UV" ] || UV="$HOME/.local/bin/uv"
[ -x "$UV" ] || die "uv not found (install: curl -LsSf https://astral.sh/uv/install.sh | sh)"

VERSION="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' build_info.json | head -1)"
[ -n "$VERSION" ] || die "no version in build_info.json"
BUILD_ID="$VERSION-$(date +%Y%m%d%H%M%S)"
say "version $VERSION (build $BUILD_ID)"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# Company TLS inspection: let the Chromium downloader (node) and uv trust the
# keychain certificates. Harmless where there is no inspection.
export UV_SYSTEM_CERTS=1
if [ -z "${NODE_EXTRA_CA_CERTS:-}" ]; then
  security find-certificate -a -p /Library/Keychains/System.keychain \
    /System/Library/Keychains/SystemRootCertificates.keychain > "$WORK/ca.pem" 2>/dev/null || true
  [ -s "$WORK/ca.pem" ] && export NODE_EXTRA_CA_CERTS="$WORK/ca.pem"
fi

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$RES/app" "$RES/runtime/bin" "$RES/browsers"

# --- program files ---
# In a git checkout take the COMMITTED files only, so nothing a developer's own
# use left in memory/, skills/ or config/ can end up in the package.
# (xcode-select first: without the developer tools /usr/bin/git is a stub that
# pops up an install dialog.)
if xcode-select -p >/dev/null 2>&1 && git -C "$ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  say "exporting committed program files (git)..."
  # shellcheck disable=SC2086
  git -C "$ROOT" archive HEAD -- $DIRS $FILES | tar -x -C "$RES/app"
else
  say "WARNING: not a git checkout - memory/, skills/ and config/ are copied as they are on disk."
  for d in $DIRS; do
    [ -d "$ROOT/$d" ] || continue
    rsync -a --exclude='__pycache__' --exclude='*.pyc' --exclude='.DS_Store' "$ROOT/$d/" "$RES/app/$d/"
  done
  for f in $FILES; do cp "$ROOT/$f" "$RES/app/$f"; done
fi
mkdir -p "$RES/app/frontend"
rsync -a --exclude='.DS_Store' "$ROOT/frontend/dist/" "$RES/app/frontend/dist/"
echo "$BUILD_ID" > "$RES/app/.bundle_id"

# --- Python runtime + dependencies (built here, from pyproject.toml) ---
say "downloading Python $PY_VERSION..."
UV_PYTHON_INSTALL_DIR="$WORK/py" "$UV" python install "$PY_VERSION" --no-bin >/dev/null
PY_DIR="$(find "$WORK/py" -maxdepth 1 -type d -name "cpython-$PY_VERSION.*-macos-aarch64-none" | head -1)"
[ -n "$PY_DIR" ] || die "uv did not provide a Python runtime"
rsync -a "$PY_DIR/" "$RES/runtime/python/"
PY="$RES/runtime/python/bin/python3"

say "installing dependencies into the bundled Python..."
"$UV" pip install --python "$PY" --break-system-packages --link-mode copy \
  -r "$ROOT/pyproject.toml" --extra search
cp "$UV" "$RES/runtime/bin/uv"

say "downloading Chromium for the browser tools..."
install_chromium() { PLAYWRIGHT_BROWSERS_PATH="$RES/browsers" "$PY" -B -m playwright install chromium; }
if ! install_chromium; then
  # The official CDN redirects to Google storage, which some networks block.
  # Same mirror as installer/_setup_env.bat uses.
  say "download failed; retrying from the mirror..."
  PLAYWRIGHT_DOWNLOAD_HOST="https://cdn.npmmirror.com/binaries/playwright" install_chromium \
    || die "could not download Chromium"
fi

# Console scripts name the build location (and the builder's user name). Make them
# relocatable: uv writes an sh trampoline ('''exec' '/path/python3' ...) when the
# path has a space, which "QAI Appbuilder.app" does, and a plain shebang otherwise.
for f in "$RES/runtime/python/bin"/*; do
  [ -f "$f" ] && [ ! -L "$f" ] || continue
  [ "$(head -c 2 "$f")" = "#!" ] || continue
  BUNDLE_RES="$RES" perl -pi -e '
    s{^\x27\x27\x27exec\x27 \x27\Q$ENV{BUNDLE_RES}\E[^\x27]*\x27}{\x27\x27\x27exec\x27 "\$(dirname -- "\$0")/python3"};
    s{^#!\Q$ENV{BUNDLE_RES}\E.*$}{#!/usr/bin/env python3} if $. == 1;
  ' "$f"
done
if grep -rIqF "$RES" "$RES/runtime/python/bin"; then
  die "a script in the bundle still names the build location"
fi
find "$RES" -type d -name '__pycache__' -prune -exec rm -rf {} +
rm -rf "$RES/browsers/.links"   # Playwright's own bookkeeping; names the build location
# Ship the bytecode. Otherwise any Python started later (the agent's exec tool runs
# this one) writes caches into the .app, which breaks its signature. Hash-based and
# unchecked, so copying the app never makes them look stale.
say "precompiling Python bytecode..."
# -B and -f: the compiler's own imports would otherwise write caches first (naming
# the build location), which it would then keep as up to date.
"$PY" -B -m compileall -f -q -j 0 --invalidation-mode unchecked-hash \
  -s "$RES" -p "QAI-Appbuilder" "$RES/runtime/python/lib" >/dev/null 2>&1 || true
if grep -r -q -a -F "$RES" "$RES"; then
  die "a file in the bundle still names the build location"
fi

# --- icon ---
ICON_SRC="$ROOT/desktop/src-tauri/icons/icon.png"
if [ -f "$ICON_SRC" ]; then
  ICONSET="$WORK/qai.iconset"
  mkdir -p "$ICONSET"
  for s in 16 32 128 256 512; do
    sips -z $s $s "$ICON_SRC" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null 2>&1
    sips -z $((s * 2)) $((s * 2)) "$ICON_SRC" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null 2>&1
  done
  iconutil -c icns "$ICONSET" -o "$RES/AppIcon.icns" 2>/dev/null || true
fi

# --- Info.plist ---
# LSArchitecturePriority: without it macOS may offer to install Rosetta for an
# app whose executable is a shell script.
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key><string>$APP_NAME</string>
    <key>CFBundleDisplayName</key><string>$APP_NAME</string>
    <key>CFBundleIdentifier</key><string>com.qualcomm.qai.appbuilder.mac</string>
    <key>CFBundleVersion</key><string>$VERSION</string>
    <key>CFBundleShortVersionString</key><string>$VERSION</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleExecutable</key><string>launch</string>
    <key>CFBundleIconFile</key><string>AppIcon</string>
    <key>LSMinimumSystemVersion</key><string>11.0</string>
    <key>LSArchitecturePriority</key><array><string>arm64</string></array>
    <key>LSUIElement</key><true/>
    <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
PLIST

# --- launcher ---
cat > "$APP/Contents/MacOS/launch" <<'LAUNCH'
#!/bin/bash
# QAI Appbuilder launcher.
#   1st open : copy the program files to the user's folder, create data/, start
#              the backend and open the browser.
#   next open: if the backend is running, offer "open page" or "stop service".
# Nothing is ever written inside the .app (that would break its signature).
set -u

RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
SUPPORT="$HOME/Library/Application Support/QAI Appbuilder"
APP_ROOT="$SUPPORT/app"
LOG="$SUPPORT/launcher.log"
PIDFILE="$SUPPORT/server.pid"
PY="$RES/runtime/python/bin/python3"
PORT="${QAI_PORT:-8989}"
# "localhost", not 127.0.0.1: the SSO callback is http://localhost:<port>/callback
# and the session cookie must belong to the origin the user's tab is on.
URL="http://localhost:$PORT/"

mkdir -p "$SUPPORT"

case "$(defaults read -g AppleLanguages 2>/dev/null | sed -n 2p)" in
  *zh*) T_RUNNING="QAI Appbuilder 正在运行。"; T_STOP="停止服务"; T_OPEN="打开页面"
        T_OK="好"; T_STARTING="正在启动，请稍候…"; T_STOPPED="服务已停止。"
        T_BUSY="端口 $PORT 已被其它程序占用，无法启动。"; T_FAIL="启动失败。日志目录：" ;;
  *)    T_RUNNING="QAI Appbuilder is running."; T_STOP="Stop service"; T_OPEN="Open page"
        T_OK="OK"; T_STARTING="Starting, please wait..."; T_STOPPED="The service has been stopped."
        T_BUSY="Port $PORT is used by another program, so it cannot start."; T_FAIL="Failed to start. Logs: " ;;
esac

alert() {
  osascript -e "display dialog \"$1\" buttons {\"$T_OK\"} default button 1 with title \"QAI Appbuilder\"" >/dev/null 2>&1
}
notify() { osascript -e "display notification \"$1\" with title \"QAI Appbuilder\"" >/dev/null 2>&1; }
healthy() { curl -s -f -o /dev/null --max-time 2 "http://127.0.0.1:$PORT/api/system/health"; }
server_pid() {
  local pid
  pid="$(cat "$PIDFILE" 2>/dev/null)" || return 1
  [ -n "$pid" ] && ps -p "$pid" -o command= 2>/dev/null | grep -q "apps.cli.serve" && echo "$pid"
}

if PID="$(server_pid)"; then
  CHOICE="$(osascript -e "button returned of (display dialog \"$T_RUNNING\" buttons {\"$T_STOP\", \"$T_OPEN\"} default button \"$T_OPEN\" with title \"QAI Appbuilder\")" 2>/dev/null)"
  if [ "$CHOICE" = "$T_STOP" ]; then
    kill "$PID" 2>/dev/null
    for _ in $(seq 1 40); do server_pid >/dev/null || break; sleep 0.5; done
    rm -f "$PIDFILE"
    notify "$T_STOPPED"
  elif [ "$CHOICE" = "$T_OPEN" ]; then
    open "$URL"
  fi
  exit 0
fi
if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  alert "$T_BUSY"
  exit 1
fi

notify "$T_STARTING"
{
  echo "=== $(date) launch, bundle $(cat "$RES/app/.bundle_id")"

  # Program files live in the user's folder: the app writes next to them (data/,
  # memory/, envs/, its default workspace). Refresh them when the bundle changed,
  # keeping what belongs to the user - as the Windows installer does on upgrade.
  NEEDS_INIT=0
  if ! cmp -s "$RES/app/.bundle_id" "$APP_ROOT/.bundle_id"; then
    mkdir -p "$APP_ROOT/config" "$APP_ROOT/skills" "$APP_ROOT/memory" "$APP_ROOT/frontend"
    for d in src apps interfaces scripts factory tools samples frontend/dist; do
      mkdir -p "$APP_ROOT/$d"
      rsync -a --delete "$RES/app/$d/" "$APP_ROOT/$d/"
    done
    rsync -a "$RES/app/skills/" "$APP_ROOT/skills/"                 # keeps user-installed skills
    rsync -a --ignore-existing "$RES/app/config/" "$APP_ROOT/config/"
    [ -f "$APP_ROOT/memory/USER.md" ] || cp "$RES/app/memory/USER.md" "$APP_ROOT/memory/USER.md"
    rsync -a --exclude='USER.md' "$RES/app/memory/" "$APP_ROOT/memory/"
    cp "$RES/app/pyproject.toml" "$RES/app/build_info.json" "$APP_ROOT/"
    NEEDS_INIT=1
  fi

  export PYTHONPATH="$APP_ROOT/src:$APP_ROOT"
  export PYTHONPYCACHEPREFIX="$SUPPORT/pycache"
  export PYTHONNOUSERSITE=1
  export PATH="$RES/runtime/python/bin:$RES/runtime/bin:$PATH"
  export PLAYWRIGHT_BROWSERS_PATH="$RES/browsers"
  export LANG="${LANG:-en_US.UTF-8}"
  cd "$APP_ROOT" || exit 1

  # Create / migrate data/ (seeds factory defaults; safe to repeat).
  if [ "$NEEDS_INIT" = 1 ] || [ ! -f "$APP_ROOT/data/init_manifest.json" ]; then
    if "$PY" -m scripts.init.install --apply --factory-root "$APP_ROOT/factory" \
        --data-root "$APP_ROOT/data" \
        --sql-migrations "$APP_ROOT/src/qai/platform/persistence/migrations_sql" \
        --secret-backend auto --skip compile_factory; then
      cp "$RES/app/.bundle_id" "$APP_ROOT/.bundle_id"
    else
      echo "data initialisation failed"
    fi
  fi

  # Right after a stop the port can stay in TIME_WAIT for up to a minute, and the
  # backend's own free-port probe refuses it then: wait for it instead of failing.
  for _ in $(seq 1 90); do
    "$PY" -B -c 'import socket,sys; socket.socket().bind(("127.0.0.1", int(sys.argv[1])))' "$PORT" 2>/dev/null && break
    sleep 1
  done

  nohup "$PY" -m apps.cli.serve --host 127.0.0.1 --port "$PORT" </dev/null >>"$SUPPORT/server.log" 2>&1 &
  echo $! > "$PIDFILE"
} >> "$LOG" 2>&1

for _ in $(seq 1 180); do
  healthy && break
  server_pid >/dev/null || break
  sleep 0.5
done
if healthy; then
  open "$URL"
else
  alert "$T_FAIL$SUPPORT"
  exit 1
fi
LAUNCH
chmod +x "$APP/Contents/MacOS/launch"

# --- the package must not contain anybody's data ---
[ ! -e "$RES/app/data" ] || die "data/ ended up in the bundle"
[ ! -e "$RES/app/envs" ] || die "envs/ ended up in the bundle"

# --- ad-hoc signature (no Apple Developer ID yet) ---
# Gives Gatekeeper a consistent bundle ("unidentified developer" instead of
# "damaged"). It is NOT notarisation.
say "signing (ad-hoc)..."
codesign --force --deep --sign - "$APP"
codesign --verify --deep "$APP"

# --- .dmg with the usual drag-to-Applications layout ---
DMG="$OUT_DIR/QAIAppBuilder-$VERSION-macos-arm64.dmg"
mkdir -p "$WORK/dmg"
ditto "$APP" "$WORK/dmg/$APP_NAME.app"
ln -s /Applications "$WORK/dmg/Applications"
rm -f "$DMG"
say "creating the dmg..."
# makehybrid builds the image without mounting it. "hdiutil create -srcfolder"
# copies file by file into a mounted volume, which endpoint security (DLP /
# antivirus treating it as removable media) slows to hours for this many files.
hdiutil makehybrid -hfs -hfs-volume-name "$APP_NAME" -o "$WORK/raw.dmg" "$WORK/dmg" >/dev/null
hdiutil convert "$WORK/raw.dmg" -format UDZO -o "$DMG" >/dev/null
hdiutil verify "$DMG" >/dev/null 2>&1 || die "dmg verification failed"

say "done:"
du -sh "$APP" "$DMG"
