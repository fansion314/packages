#!/usr/bin/bash
# Run as the ordinary build user on native Arch, using the package archive's exact files.
set -euo pipefail
[[ $(uname -sm) == 'Linux x86_64' && $EUID -ne 0 ]]
archive=$(realpath "${1:?Arch package archive required}")
source_dir=$(realpath "${2:?prepared upstream source directory required}")
smoke_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
stage=$(mktemp -d /tmp/orca-ade-smoke.XXXXXXXX)
trap 'status=$?; if ((status)); then cat "$stage/gui.log" 2>/dev/null || true; fi; rm -rf "$stage"' EXIT

bsdtar -xf "$archive" -C "$stage" usr
resources="$stage/usr/lib/orca-ade"
desktop="$stage/usr/share/applications/orca-ide.desktop"
desktop-file-validate "$desktop"
grep -Fx 'Exec=/usr/bin/orca-ade %U' "$desktop"
grep -Fx 'MimeType=x-scheme-handler/orca;' "$desktop"
test "$(readlink "$stage/usr/bin/orca-ade")" = ../lib/orca-ade/bin/orca-ade
test "$(readlink "$stage/usr/bin/orca-cli")" = ../lib/orca-ade/bin/orca-cli
test -x "$stage/usr/bin/orca-cli"
for obsolete in "$stage/usr/bin/orca-ide" "$resources/bin/orca-ide"; do
  [[ ! -e $obsolete && ! -L $obsolete ]]
done
[[ ! -e $stage/usr/bin/orca && ! -L $stage/usr/bin/orca ]]
[[ $(cat "$resources/package-type") == pacman ]]
for forbidden in electron chrome-sandbox orca-ide bin/node bin/bun runtime/node app-update.yml orcad-template; do
  [[ ! -e $resources/$forbidden && ! -L $resources/$forbidden ]]
done
test -s "$resources/app.asar"
test -s "$resources/node_modules/node-pty/build/Release/pty.node"
test -s "$resources/node_modules/transcribe-cpp/dist/index.js"
test -s "$resources/node_modules/koffi/package.json"
for helper in orca-sidecar orca-terminal-host journal-file-lock orca-worktree-cow-clone orca-wayland-clipboard orca-provider-exec; do
  test -x "$resources/bin/$helper"
done
test -x "$resources/agent-browser-linux-x64"
test -x "$resources/runtime/bun-aot/orca-runtime"

export HOME="$stage/home" XDG_CONFIG_HOME="$stage/config" XDG_CACHE_HOME="$stage/cache"
export XDG_DATA_HOME="$stage/data" XDG_RUNTIME_DIR="$stage/ipc"
export ORCA_USER_DATA_PATH="$stage/profile" LANG=C.UTF-8 LIBGL_ALWAYS_SOFTWARE=1
mkdir -p "$HOME" "$ORCA_USER_DATA_PATH"
mkdir -m700 "$XDG_RUNTIME_DIR"
unset NODE_PATH NODE_OPTIONS ELECTRON_RUN_AS_NODE BUN_BE_BUN ORCA_CLI_COMMAND ORCA_CLI_HANDOFF
version=$(/usr/bin/node -p 'require(process.argv[1]).version' "$source_dir/package.json")
cli="$stage/usr/bin/orca-cli"
timeout 30s "$cli" --version | grep -Fx "$version"
timeout 30s "$cli" --help | grep -Fi 'Usage: orca-cli '
timeout 30s "$cli" serve --help | grep -Fi 'Usage: orca-cli serve'
grep -F 'use `orca-cli`' "$source_dir/skills/orchestration/SKILL.md"
timeout 30s "$resources/runtime/bun-aot/orca-runtime" --version | grep -Fx "$version"

/usr/bin/node "$source_dir/arch-linux/ssh-template.cjs" verify-installed "$resources/ssh-template"
diff -qr "$source_dir/.build/arch-ssh-template" "$resources/ssh-template"
/usr/bin/node "$source_dir/arch-linux/verify-local.cjs" "$resources"
python "$smoke_dir/smoke-serve.py" "$stage"
(
  cd "$stage"
  timeout 80s /usr/bin/node "$smoke_dir/smoke-runtime.cjs" "$resources" "$source_dir"
  ELECTRON_RUN_AS_NODE=1 timeout 30s /usr/bin/electron "$smoke_dir/smoke-runtime.cjs" "$resources"
)

export ORCA_SMOKE_STAGE="$stage"
export ORCA_SMOKE_DIR="$smoke_dir"
dbus-run-session -- xvfb-run -a -s '-screen 0 1440x900x24' bash -euo pipefail <<'SMOKE'
  openbox >"$ORCA_SMOKE_STAGE/wm.log" 2>&1 &
  wm=$!
  "$ORCA_SMOKE_STAGE/usr/bin/orca-ade" --no-sandbox --disable-gpu --ozone-platform=x11 \
    --remote-debugging-address=127.0.0.1 --remote-debugging-port=0 \
    --user-data-dir="$ORCA_USER_DATA_PATH" >"$ORCA_SMOKE_STAGE/gui.log" 2>&1 &
  gui=$!
  trap 'kill "$gui" "$wm" 2>/dev/null || true; wait "$gui" "$wm" 2>/dev/null || true' EXIT
  deadline=$((SECONDS+75))
  until window=$(xdotool search --onlyvisible --limit 1 --pid "$gui"); do
    kill -0 "$gui" || { echo 'Orca exited before opening its window' >&2; exit 1; }
    (( SECONDS < deadline )) || { echo 'Orca window timed out' >&2; exit 1; }
    sleep 0.5
  done
  electron=$(readlink -f "/proc/$gui/exe")
  [[ $electron == "$(readlink -f /usr/lib/electron/electron)" ]]
  test -x "${electron%/*}/chrome_crashpad_handler"
  echo "System Electron window $window using $electron"
  xdotool getwindowname "$window"
  xdotool getwindowgeometry "$window"
  timeout 45s /usr/bin/node "$ORCA_SMOKE_DIR/smoke-renderer.mjs" "$ORCA_USER_DATA_PATH"
  timeout 30s "$ORCA_SMOKE_STAGE/usr/bin/orca-cli" repo list --json >"$ORCA_SMOKE_STAGE/rpc.json"
  /usr/bin/node -e 'const {ok,result}=require(process.argv[1]); if (!ok || !Array.isArray(result?.repos)) process.exit(1)' \
    "$ORCA_SMOKE_STAGE/rpc.json"
  kill -0 "$gui"
SMOKE
echo 'Orca Arch package passed CLI, PTY, watcher, SSH deployment template and X11 renderer smoke checks'
