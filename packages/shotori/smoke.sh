#!/usr/bin/env bash
# Run only as the unprivileged native Arch builder.
set -euo pipefail
archive=${1:?archive}
source_dir=${2:?source checkout}
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
bsdtar -xf "$archive" -C "$scratch" usr .PKGINFO
app=$scratch/usr/bin/shotori
desktop=$scratch/usr/share/applications/shotori.desktop
version=$(awk '$1 == "pkgver" {print $3}' "$scratch/.PKGINFO")
[[ -x $app && -n $version ]]
cmp "$app" "$source_dir/target/release/shotori"
cmp "$desktop" "$source_dir/assets/shotori.desktop"
cmp "$scratch/usr/share/licenses/shotori/LICENSE" "$source_dir/LICENSE"
cmp "$scratch/usr/share/icons/hicolor/scalable/apps/shotori.svg" "$source_dir/assets/app/shotori.svg"
for file in "$source_dir"/assets/app/shotori-*.png; do
  size=${file##*/shotori-}
  size=${size%.png}
  cmp "$scratch/usr/share/icons/hicolor/${size}x${size}/apps/shotori.png" "$file"
done
desktop-file-validate "$desktop"
grep -Fx 'Exec=/usr/bin/shotori tray' "$desktop"
grep -Fx 'Exec=/usr/bin/shotori capture' "$desktop"
grep -Fx 'X-KDE-DBUS-Restricted-Interfaces=org.kde.KWin.ScreenShot2' "$desktop"
ldd "$app" | tee "$scratch/ldd"
if grep -Fq 'not found' "$scratch/ldd"; then exit 1; fi
timeout 20 "$app" --version | grep -Fx "shotori ${version%-*}"
timeout 20 "$app" record --help > "$scratch/help"
grep -F -- '--portal' "$scratch/help"

cd "$source_dir"
node --test crates/wayland/src/windowsnap/kwin.test.js
export CARGO_TARGET_DIR="$PWD/target" CARGO_PROFILE_TEST_DEBUG=0
suite=(cargo test --locked --lib -p wayland -p record -p desktop -p cli -p shotori-nsh -p shotori)
"${suite[@]}"
for element in pipewiresrc videoconvert h264parse x264enc mp4mux; do
  gst-inspect-1.0 "$element" >/dev/null
done
# Reuse the same feature set and check each ignored test by name.
integration=(competing_connections_wait_for_script_unload_or_time_out
             first_and_resumed_packets_contain_independent_idrs
             synthetic_probe_rejects_empty_and_stalled_output_and_can_retry)
dbus-run-session -- bash -ec 'export SHOTORI_TEST_BUS=$DBUS_SESSION_BUS_ADDRESS; exec "$@"' \
  test "${suite[@]}" -- --ignored "${integration[@]}" | tee "$scratch/integration.log"
for name in "${integration[@]}"; do
  grep -F "::$name ... ok" "$scratch/integration.log"
done

# Private headless Wayland session, single synthetic solid-colour output.
unset DISPLAY WAYLAND_DISPLAY SWAYSOCK DBUS_SESSION_BUS_ADDRESS
export HOME=$scratch XDG_RUNTIME_DIR=$scratch WLR_BACKENDS=headless
export WLR_HEADLESS_OUTPUTS=1 WLR_LIBINPUT_NO_DEVICES=1 WLR_RENDERER=pixman
printf '%s\n' 'output HEADLESS-1 mode --custom 800x600@60Hz' 'output HEADLESS-1 bg #ff00ff solid_color' > "$scratch/sway.conf"
# Arch's sway may carry file capabilities outside Docker's bounding set.
# Headless pixman needs none. Leave the system binary untouched.
install -m755 /usr/bin/sway "$scratch/sway"
"$scratch/sway" -c "$scratch/sway.conf" > "$scratch/sway.log" 2>&1 &
compositor=$!
cleanup() {
  kill "$compositor" 2>/dev/null || true
  wait "$compositor" || true
  cat "$scratch/sway.log"
  rm -rf "$scratch"
}
trap cleanup EXIT
for _ in {1..100}; do
  for socket in "$scratch"/wayland-*; do
    if [[ -S $socket ]]; then export WAYLAND_DISPLAY=${socket##*/}; break 2; fi
  done
  kill -0 "$compositor"
  sleep .1
done
: "${WAYLAND_DISPLAY:?no isolated display}"
timeout 30 "$app" full --delay 1 --no-notify --path "$scratch/frame.png"
python -c '
from PIL import Image
import sys
image = Image.open(sys.argv[1]).convert("RGB")
assert image.size == (800, 600), image.size
assert image.getpixel((100, 100)) == (255, 0, 255), image.getpixel((100, 100))
print("SHOTORI_CAPTURE_OK", image.size, image.getpixel((100, 100)))
' "$scratch/frame.png"
