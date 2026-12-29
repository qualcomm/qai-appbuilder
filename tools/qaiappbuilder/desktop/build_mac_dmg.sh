#!/bin/bash
# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
# build_mac_dmg.sh - build "QAI Appbuilder.app" and its .dmg (Apple Silicon).
#
# A small package, like the Windows installer: the program files, uv and a locked
# dependency list. Python, the dependencies and the headless Chromium are
# downloaded on the user's Mac at first launch. No user data is packaged.
#
# Needs: macOS on Apple Silicon, uv (https://docs.astral.sh/uv/) and network. The
# frontend is built first, with a Node.js this script downloads from nodejs.org
# (checked against a pinned SHA256) into envs/node-build.
# A set-up development environment (Setup.command) is not needed.
#
# Usage:   ./desktop/build_mac_dmg.sh                  build the frontend, then package
#          ./desktop/build_mac_dmg.sh --skip-frontend  package the existing frontend/dist
# Output:  dist/mac/QAI Appbuilder.app
#          dist/mac/QAIAppBuilder-<version>-macos-arm64.dmg
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

APP_NAME="QAI Appbuilder"
OUT_DIR="$ROOT/dist/mac"
APP="$OUT_DIR/$APP_NAME.app"
RES="$APP/Contents/Resources"
PY_VERSION="3.13"   # keep in step with PY_VERSION in the launcher below
NODE_VERSION="22.24.0"
NODE_SHA256="3c50870c74752340f1413be9b5005f1b1d71dbbe8e1a890a9425568614a75b5b"   # darwin-arm64 .tar.gz
PNPM_VERSION="11.9.0"   # keep in step with "packageManager" in frontend/package.json

# Same program folders and files as installer/build_installer.ps1 ($Dirs/$Files).
DIRS="src apps interfaces scripts factory config skills tools samples memory"
FILES="pyproject.toml build_info.json"

say() { echo "[dmg] $*"; }
die() { echo "[dmg] ERROR: $*" >&2; exit 1; }

BUILD_FRONTEND=1
for arg in "$@"; do
  case "$arg" in
    --skip-frontend) BUILD_FRONTEND=0 ;;
    *) die "unknown option: $arg (only --skip-frontend)" ;;
  esac
done

# --- checks ---
[ "$(uname -s)" = "Darwin" ] || die "run this on macOS"
[ "$(uname -m)" = "arm64" ] || die "only Apple Silicon (arm64) is supported"
UV="$(command -v uv || true)"
[ -n "$UV" ] || UV="$HOME/.local/bin/uv"
[ -x "$UV" ] || die "uv not found (install: curl -LsSf https://astral.sh/uv/install.sh | sh)"


VERSION="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' build_info.json | head -1)"
[ -n "$VERSION" ] || die "no version in build_info.json"
BUILD_ID="$VERSION-$(date +%Y%m%d%H%M%S)"
say "version $VERSION (build $BUILD_ID)"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
export UV_SYSTEM_CERTS=1   # company TLS inspection: trust the keychain certificates

# --- frontend: rebuilt by default, so that a stale frontend/dist is never packaged ---
if [ "$BUILD_FRONTEND" -eq 1 ]; then
  node_name="node-v$NODE_VERSION-darwin-arm64"
  node_dir="$ROOT/envs/node-build"
  if [ ! -x "$node_dir/$node_name/bin/node" ]; then
    say "downloading Node.js $NODE_VERSION..."
    curl -fsSL --retry 5 --retry-delay 2 -o "$WORK/node.tar.gz" \
      "https://nodejs.org/dist/v$NODE_VERSION/$node_name.tar.gz"
    echo "$NODE_SHA256  $WORK/node.tar.gz" | shasum -a 256 -c - >/dev/null || die "Node.js checksum mismatch"
    mkdir -p "$node_dir"
    tar -xzf "$WORK/node.tar.gz" -C "$node_dir"
  fi
  say "building the frontend..."
  (
    export PATH="$node_dir/pnpm/bin:$node_dir/$node_name/bin:$PATH"
    export npm_config_cache="$node_dir/npm-cache" npm_config_store_dir="$node_dir/pnpm-store"
    npm install --global --prefix "$node_dir/pnpm" "pnpm@$PNPM_VERSION" --no-fund --no-audit
    cd "$ROOT/frontend"
    pnpm install --config.confirmModulesPurge=false
    pnpm exec vite build
  )
fi
[ -f "$ROOT/frontend/dist/index.html" ] || die "frontend/dist is missing; run without --skip-frontend"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$RES/app" "$RES/runtime/bin"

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

# --- locked dependencies: every user installs exactly these, verified by hash ---
say "locking dependencies..."
"$UV" pip compile pyproject.toml --extra search \
  --python-version "$PY_VERSION" --python-platform aarch64-apple-darwin \
  --generate-hashes --no-header --no-annotate --quiet \
  -o "$RES/app/requirements-macos.lock"
cp "$UV" "$RES/runtime/bin/uv"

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
#   double-click : if the backend runs, offer "open page" / "stop service";
#                  otherwise start the work in the background (--run) and exit.
#   --run        : copy the program files to the user's folder, set up Python,
#                  the dependencies and headless Chromium if needed (progress in
#                  the browser), create data/, start the backend, open the page.
# Nothing is ever written inside the .app (that would break its signature).
set -u

SELF="$(cd "$(dirname "$0")" && pwd)/launch"
RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
SUPPORT="${QAI_HOME:-$HOME/Library/Application Support/QAI Appbuilder}"
APP_ROOT="$SUPPORT/app"
ENVS="$APP_ROOT/envs"
VENV="$ENVS/venv"
PY="$VENV/bin/python"
BROWSERS="$ENVS/ms-playwright"
UV="$RES/runtime/bin/uv"
LOCK="$RES/app/requirements-macos.lock"
MARKER="$ENVS/.setup_ok"
LOG="$SUPPORT/launcher.log"
PIDFILE="$SUPPORT/server.pid"
RUNPID="$SUPPORT/launcher.pid"
PAGE="$SUPPORT/progress.html"
STATE="$SUPPORT/progress.state"
PY_VERSION="3.13"
PORT="${QAI_PORT:-8989}"
# "localhost", not 127.0.0.1: the SSO callback is http://localhost:<port>/callback
# and the session cookie must belong to the origin the user's tab is on.
URL="http://localhost:$PORT/"

# Fallback mirrors, the same as the Windows installer (scripts/setup/net_config.ps1).
CN_PYTHON="https://registry.npmmirror.com/-/binary/python-build-standalone/"
CN_PYPI="https://pypi.tuna.tsinghua.edu.cn/simple"
CN_PLAYWRIGHT="https://cdn.npmmirror.com/binaries/playwright"

mkdir -p "$SUPPORT"

case "$(defaults read -g AppleLanguages 2>/dev/null | sed -n 2p)" in
  *zh*) T_RUNNING="QAI Appbuilder 正在运行。"; T_STOP="停止服务"; T_OPEN="打开页面"
        T_OK="好"; T_STARTING="正在启动，请稍候…"; T_STOPPED="服务已停止。"
        T_BUSY="端口 $PORT 已被其它程序占用，无法启动。"; T_FAIL="启动失败。日志目录："
        T_TITLE="正在准备 QAI Appbuilder"
        T_NOTE="首次启动需要下载运行环境（约 250 MB），请保持网络连接。完成后本页会自动打开应用。"
        T_S1="下载 Python"; T_S2="安装依赖"; T_S3="下载浏览器组件"; T_S4="初始化数据"; T_S5="启动服务"
        T_READY="已就绪，正在打开应用…"; T_LINK="打开 QAI Appbuilder"
        T_FAILED="安装未完成"; T_RETRY="请检查网络后再次打开 QAI Appbuilder，会从中断处继续。日志："
        T_DISK="磁盘空间不足，需要至少 2 GB 可用空间。" ;;
  *)    T_RUNNING="QAI Appbuilder is running."; T_STOP="Stop service"; T_OPEN="Open page"
        T_OK="OK"; T_STARTING="Starting, please wait..."; T_STOPPED="The service has been stopped."
        T_BUSY="Port $PORT is used by another program, so it cannot start."; T_FAIL="Failed to start. Logs: "
        T_TITLE="Setting up QAI Appbuilder"
        T_NOTE="The first launch downloads the runtime (about 250 MB). Stay connected; the app opens here when done."
        T_S1="Download Python"; T_S2="Install dependencies"; T_S3="Download browser component"; T_S4="Create data"; T_S5="Start the service"
        T_READY="Ready, opening the app..."; T_LINK="Open QAI Appbuilder"
        T_FAILED="Setup did not finish"; T_RETRY="Check the network and open QAI Appbuilder again; it continues where it stopped. Log: "
        T_DISK="Not enough disk space: at least 2 GB must be free." ;;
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
running_setup() {
  local pid
  pid="$(cat "$RUNPID" 2>/dev/null)" || return 1
  [ -n "$pid" ] && ps -p "$pid" -o command= 2>/dev/null | grep -q -- "launch --run"
}

# ---------------------------------------------------------------- double-click
if [ "${1:-}" != "--run" ]; then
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
  elif running_setup; then
    [ -f "$PAGE" ] && open "$PAGE"
  elif lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
    alert "$T_BUSY"
    exit 1
  else
    nohup "$SELF" --run </dev/null >/dev/null 2>&1 &
  fi
  exit 0
fi

# ---------------------------------------------------------------------- worker
echo $$ > "$RUNPID"
PAGE_PID=""
cleanup() { [ -n "$PAGE_PID" ] && kill "$PAGE_PID" 2>/dev/null; rm -f "$RUNPID"; }
trap cleanup EXIT
exec >>"$LOG" 2>&1
echo "=== $(date) launch, bundle $(cat "$RES/app/.bundle_id")"

# --- progress page (only shown when the environment has to be set up) ---
SHOW_PAGE=0
render() {  # running | ready | failed
  {
    echo '<!doctype html><meta charset="utf-8">'
    [ "$1" = running ] && echo '<meta http-equiv="refresh" content="2">'
    [ "$1" = ready ] && echo "<meta http-equiv=\"refresh\" content=\"1; url=$URL\">"
    echo "<title>$T_TITLE</title>"
    echo '<style>body{font:15px -apple-system,sans-serif;max-width:680px;margin:48px auto;color:#222;padding:0 20px}
ul{padding-left:0}li{list-style:none;margin:8px 0}.wait{color:#999}.run{font-weight:600}.fail{color:#c00}
pre{background:#f4f4f6;padding:12px;border-radius:8px;font-size:12px;white-space:pre-wrap;word-break:break-all}</style>'
    echo "<h2>$T_TITLE</h2><p>$T_NOTE</p><ul>"
    while IFS='|' read -r status label; do
      case "$status" in
        done) mark="✅" ;; run) mark="⏳" ;; fail) mark="❌" ;; skip) mark="⚠️" ;; *) mark="▫️" ;;
      esac
      echo "<li class=\"$status\">$mark $label</li>"
    done < "$STATE"
    echo '</ul>'
    [ "$1" = ready ] && echo "<p><b>$T_READY</b></p><p><a href=\"$URL\">$T_LINK</a></p>"
    [ "$1" = failed ] && echo "<p class=\"fail\"><b>$T_FAILED</b><br>${2:-}</p><p>$T_RETRY$LOG</p>"
    echo '<pre>'
    tail -n 12 "$LOG" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'
    echo '</pre>'
  } > "$PAGE.tmp" && mv -f "$PAGE.tmp" "$PAGE"
}
step() {  # <number> <wait|run|done|fail|skip>
  awk -F'|' -v n="$1" -v s="$2" 'BEGIN{OFS="|"} NR==n{$1=s} {print}' "$STATE" > "$STATE.tmp" && mv -f "$STATE.tmp" "$STATE"
}
start_page() {
  SHOW_PAGE=1
  printf 'wait|%s\n' "$T_S1" "$T_S2" "$T_S3" "$T_S4" "$T_S5" > "$STATE"
  render running
  ( while sleep 2 && kill -0 $$ 2>/dev/null; do render running; done ) &
  PAGE_PID=$!
  open "$PAGE"
}
stop_page() { [ -n "$PAGE_PID" ] && { kill "$PAGE_PID" 2>/dev/null; wait "$PAGE_PID" 2>/dev/null; PAGE_PID=""; }; }
fail() {  # <step number> <message>
  echo "ERROR: $2"
  if [ "$SHOW_PAGE" = 1 ]; then stop_page; step "$1" fail; render failed "$2"; notify "$T_FAILED"
  else alert "$T_FAIL$SUPPORT"; fi
  exit 1
}
mark_step() { if [ "$SHOW_PAGE" = 1 ]; then step "$1" "$2"; fi; }

# --- program files ---
# They live in the user's folder: the app writes next to them (data/, memory/,
# envs/, its default workspace). Refresh them when the bundle changed, keeping
# what belongs to the user - as the Windows installer does on upgrade.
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
mkdir -p "$ENVS"

export UV_PYTHON_INSTALL_DIR="$ENVS/python"
export UV_CACHE_DIR="$ENVS/uv-cache"
export UV_SYSTEM_CERTS=1 UV_NO_PROGRESS=1 UV_HTTP_TIMEOUT="${UV_HTTP_TIMEOUT:-120}"
export PYTHONNOUSERSITE=1
export LANG="${LANG:-en_US.UTF-8}"
cd "$APP_ROOT" || exit 1

get_chromium() {
  PLAYWRIGHT_BROWSERS_PATH="$BROWSERS" "$PY" -m playwright install --only-shell chromium && return 0
  echo "download failed; retrying from the mirror..."
  PLAYWRIGHT_BROWSERS_PATH="$BROWSERS" PLAYWRIGHT_DOWNLOAD_HOST="$CN_PLAYWRIGHT" \
    "$PY" -m playwright install --only-shell chromium
}
have_chromium() { ls -d "$BROWSERS"/chromium_headless_shell-* >/dev/null 2>&1; }

# --- environment: needed on the first launch and when the dependencies change ---
ENV_ID="$(shasum "$LOCK" | cut -d' ' -f1)-$PY_VERSION"
if [ "$(cat "$MARKER" 2>/dev/null)" != "$ENV_ID" ] || ! "$PY" -c '' >/dev/null 2>&1; then
  rm -f "$MARKER"
  # Company TLS inspection: the Chromium downloader (node) must trust the keychain.
  security find-certificate -a -p /Library/Keychains/System.keychain \
    /System/Library/Keychains/SystemRootCertificates.keychain > "$SUPPORT/ca.pem" 2>/dev/null
  [ -s "$SUPPORT/ca.pem" ] && export NODE_EXTRA_CA_CERTS="${NODE_EXTRA_CA_CERTS:-$SUPPORT/ca.pem}"
  start_page
  free_kb="$(df -k "$SUPPORT" | awk 'NR==2{print $4}')"
  [ "${free_kb:-0}" -ge 2097152 ] || fail 1 "$T_DISK"

  step 1 run
  if ! "$UV" python install "$PY_VERSION" --no-bin; then
    echo "download failed; retrying from the mirror..."
    UV_PYTHON_INSTALL_MIRROR="$CN_PYTHON" "$UV" python install "$PY_VERSION" --no-bin || fail 1 "$T_S1"
  fi
  step 1 done

  step 2 run
  if ! "$PY" -c '' >/dev/null 2>&1; then
    "$UV" venv "$VENV" --python "$PY_VERSION" --python-preference only-managed --clear || fail 2 "$T_S2"
  fi
  if ! "$UV" pip install --python "$PY" --require-hashes -r "$LOCK"; then
    echo "download failed; retrying from the mirror..."
    "$UV" pip install --python "$PY" --require-hashes -r "$LOCK" --index-url "$CN_PYPI" || fail 2 "$T_S2"
  fi
  step 2 done

  # The browser tools work without it, so a failure does not stop the setup.
  step 3 run
  if get_chromium; then step 3 done; else step 3 skip; echo "WARNING: Chromium not downloaded"; fi
  echo "$ENV_ID" > "$MARKER"
fi

export PYTHONPATH="$APP_ROOT/src:$APP_ROOT"
export VIRTUAL_ENV="$VENV"
export PATH="$VENV/bin:$RES/runtime/bin:$PATH"
export PLAYWRIGHT_BROWSERS_PATH="$BROWSERS"

# --- data/ (seeds factory defaults and migrates; safe to repeat) ---
[ "$SHOW_PAGE" = 1 ] || notify "$T_STARTING"
mark_step 4 run
if [ "$NEEDS_INIT" = 1 ] || [ ! -f "$APP_ROOT/data/init_manifest.json" ]; then
  "$PY" -m scripts.init.install --apply --factory-root "$APP_ROOT/factory" \
    --data-root "$APP_ROOT/data" \
    --sql-migrations "$APP_ROOT/src/qai/platform/persistence/migrations_sql" \
    --secret-backend auto --skip compile_factory || fail 4 "$T_S4"
  cp "$RES/app/.bundle_id" "$APP_ROOT/.bundle_id"
fi
mark_step 4 done

# --- backend ---
mark_step 5 run
# Right after a stop the port can stay in TIME_WAIT for up to a minute, and the
# backend's own free-port probe refuses it then: wait for it instead of failing.
for _ in $(seq 1 90); do
  "$PY" -c 'import socket,sys; socket.socket().bind(("127.0.0.1", int(sys.argv[1])))' "$PORT" 2>/dev/null && break
  sleep 1
done
nohup "$PY" -m apps.cli.serve --host 127.0.0.1 --port "$PORT" </dev/null >>"$SUPPORT/server.log" 2>&1 &
echo $! > "$PIDFILE"
for _ in $(seq 1 180); do
  healthy && break
  server_pid >/dev/null || break
  sleep 0.5
done
healthy || fail 5 "$T_S5"
mark_step 5 done

if [ "$SHOW_PAGE" = 1 ]; then
  stop_page
  render ready      # the progress tab moves on to the app by itself
  notify "$T_READY"
else
  open "$URL"
  # A browser component that failed earlier is retried quietly, after the start.
  have_chromium || get_chromium || echo "WARNING: Chromium still not downloaded"
fi
LAUNCH
chmod +x "$APP/Contents/MacOS/launch"

# --- the package must not contain anybody's data or name the build location ---
[ ! -e "$RES/app/data" ] || die "data/ ended up in the bundle"
[ ! -e "$RES/app/envs" ] || die "envs/ ended up in the bundle"
if grep -r -q -a -F "$ROOT" "$RES"; then
  die "a file in the bundle names the build location"
fi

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
# antivirus treating it as removable media) can slow to hours.
hdiutil makehybrid -hfs -hfs-volume-name "$APP_NAME" -o "$WORK/raw.dmg" "$WORK/dmg" >/dev/null
hdiutil convert "$WORK/raw.dmg" -format UDZO -o "$DMG" >/dev/null
hdiutil verify "$DMG" >/dev/null 2>&1 || die "dmg verification failed"

say "done:"
du -sh "$APP" "$DMG"
