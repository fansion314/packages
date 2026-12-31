#!/usr/bin/env bash
# Only in a disposable native Arch CI container, never on the maintainer host.
set -euo pipefail
[[ ${CI:-} == true && $(uname -sm) == 'Linux x86_64' ]] || exit 2
server=${1:?repository server URL}
targets=${2:?accepted package selection}
SECONDS=0
pacman-key --init
pacman-key --add arch/keys/fansionia.asc
fingerprint=$(cat arch/keys/fingerprint.txt)
pacman-key --lsign-key "$fingerprint"
python - "$server" <<'PYTHON'
from pathlib import Path
import sys
config = Path('/etc/pacman.conf')
text = config.read_text()
assert text.count('\n[extra]\n') == 1 and '\n[fansionia]\n' not in text
repo = f'\n[fansionia]\nSigLevel = Required TrustedOnly\nServer = {sys.argv[1]}\n'
config.write_text(text.replace('\n[extra]\n', repo+'\n[extra]\n'))
PYTHON
# Bootstrap only the keyring before a full upgrade can encounter upstream keys.
pacman -Sy --noconfirm fansionia/fansionia-keyring
pacman -Syu --noconfirm
if [[ -n ${CANDIDATE:-} && ${ORIGIN:-} == primary ]]; then
  python arch/verify-install.py upgrades
fi
pacman -Fy --noconfirm
available_names=$(pacman -Slq fansionia)
mapfile -t available <<< "$available_names"
mapfile -t selected < "$targets"
has_package() { [[ " ${selected[*]} " == *" $1 "* ]]; }
for package in "${selected[@]}"; do
  if [[ " ${available[*]} " != *" $package "* ]]; then
    echo "Expected package missing from the signed database: $package" >&2
    exit 1
  fi
done

python - "$targets" <<'PYTHON'
import json
from pathlib import Path
import subprocess
import sys

settings = json.loads(Path('arch/sources.json').read_text())
internal = {name for project in settings['projects'] for name in project['packages']}
internal.update(p['previous_package'] for p in settings['projects'] if 'previous_package' in p)
selected = set(Path(sys.argv[1]).read_text().splitlines())
# Use separate transactions because independently maintained upstream packages
# may conflict. Their dependencies are resolved by pacman from the live DB.
for package in sorted(selected - internal):
    subprocess.run(['pacman', '-S', '--noconfirm', 'fansionia/'+package], check=True)
    subprocess.run(['pacman', '-Qk', package], check=True)
    subprocess.run(['pacman', '-Rns', '--noconfirm', package], check=True)
PYTHON
# The DNR variants conflict with each other and with the standard runtime.
for package in dnr-cef dnr-webview; do
  if has_package "$package"; then
    pacman -S --noconfirm "fansionia/$package"
    dnr --version
    pacman -Qk "$package"
    pacman -R --noconfirm "$package"
  fi
done
# Accept all Droidloom packages together, including the GUI on current snapshots.
if has_package droidloom-runtime || has_package droidloom-image || has_package droidloom-base || has_package droidloom-gui; then
  droidloom=(droidloom-runtime droidloom-image droidloom-base)
  if has_package droidloom-gui; then
    droidloom+=(droidloom-gui)
  fi
  pacman -S --noconfirm "${droidloom[@]/#/fansionia/}"
  pacman -Qk "${droidloom[@]}"
  if has_package droidloom-gui; then
    test -x /usr/bin/droidloom-gui
    test -r /usr/share/applications/org.droidloom.Droidloom.desktop
  fi
fi
applications=()
for package in dnr dnc pi-dnr etcher-dnr motrix dsh bitwarden obsidian orca-ade \
    motrix-electron dsh-electron bitwarden-electron obsidian-electron \
    mygo-music longbridge pura shotori clash-momo mihomomo microsoft-edge python-pptx; do
  if has_package "$package"; then applications+=("$package"); fi
done
if ((${#applications[@]})); then
  pacman -S --needed --noconfirm "${applications[@]/#/fansionia/}"
fi
# A targeted -Q also resolves provides. Use literal names to detect stale installs.
installed_names=$(pacman -Qq)
for package in motrix dsh bitwarden obsidian orca-ade; do
  if has_package "$package"; then
    expected=$(pacman -Sl fansionia | awk -v n="$package" '$2==n { print $2 " " $3 }')
    [[ $(pacman -Q "$package") == "$expected" ]]
    LC_ALL=C pacman -Qi "$package" | grep -F 'Fansionia Packages <packages@fansionia.world>'
    for variant in "$package-electron" "$package-electron-bin"; do
      if grep -Fxq "$variant" <<< "$installed_names"; then
        echo "Unexpected installed variant alongside $package: $variant" >&2
        exit 1
      fi
    done
  fi
done
if has_package orca-ade; then
  pacman -S --needed --noconfirm extra/orca
  [[ $(pacman -Qqo /usr/bin/orca) == orca ]]
  orca_release=$(pacman -Q orca-ade | cut -d ' ' -f2)
  orca_cli=/usr/bin/orca-cli
  # Previously signed snapshots still have the original launcher.
  if [[ $orca_release == 1.4.326-1 ]]; then
    orca_cli=/usr/bin/orca-ide
  else
    [[ ! -e /usr/bin/orca-ide && ! -L /usr/bin/orca-ide ]]
  fi
  [[ $(pacman -Qqo "$orca_cli") == orca-ade ]]
  test -x "$orca_cli"
  [[ $(pacman -Qqo /usr/bin/orca-ade) == orca-ade ]]
  test -s /usr/share/applications/orca-ide.desktop
  # Check the final extracted files independently of the build runner's fakeroot state.
  python - <<'PYTHON'
from pathlib import Path
import stat
import subprocess

files = subprocess.check_output(['pacman', '-Qlq', 'orca-ade'], text=True).splitlines()
checked = 0
for name in files:
    info = Path(name).lstat()
    if stat.S_ISDIR(info.st_mode) and not name.startswith('/usr/lib/orca-ade/'):
        continue
    if info.st_uid or info.st_gid or (not stat.S_ISLNK(info.st_mode) and info.st_mode & 0o6022):
        raise SystemExit(f'Unexpected Orca owner or permissions: {name} {info.st_uid}:{info.st_gid} {oct(info.st_mode)}')
    checked += 1
print(f'ORCA_OWNERSHIP_OK {checked} installed paths')
PYTHON
  useradd -m orca-check
  orca_version=${orca_release%-*}
  for executable in "$orca_cli" /usr/lib/orca-ade/runtime/bun-aot/orca-runtime; do
    runuser -u orca-check -- timeout 30s "$executable" --version | grep -Fx "$orca_version"
  done
  if [[ $orca_cli == /usr/bin/orca-cli ]]; then
    runuser -u orca-check -- timeout 30s "$orca_cli" --help | grep -Fi 'Usage: orca-cli '
  fi
fi
if has_package longbridge; then
test -x /usr/bin/longbridge-desktop
test -r /usr/share/applications/longbridge-desktop.desktop
grep -Fx 'Exec=longbridge-desktop' /usr/share/applications/longbridge-desktop.desktop
grep -Fx 'StartupWMClass=com.longbridge.app.desktop' /usr/share/applications/longbridge-desktop.desktop
test -s /usr/share/icons/hicolor/512x512/apps/longbridge.png
ldd /usr/lib/longbridge/longbridge.app/bin/longbridge > /tmp/longbridge-ldd.txt
! grep -F 'not found' /tmp/longbridge-ldd.txt
fi
if has_package pura; then
  [[ $(pacman -Qqo /usr/bin/pura) == pura ]]
  pura_release=$(pacman -Q pura | cut -d ' ' -f2)
  useradd -m pura-check
  runuser -u pura-check -- timeout 30s /usr/bin/pura --version | grep -F -- "pura v${pura_release%-*} "
fi
if has_package shotori; then
  shotori_bin=/usr/bin/shotori
  shotori_desktop=/usr/share/applications/shotori.desktop
  [[ $(pacman -Qqo "$shotori_bin") == shotori ]]
  [[ $(pacman -Qqo "$shotori_desktop") == shotori ]]
  grep -Fx 'X-KDE-DBUS-Restricted-Interfaces=org.kde.KWin.ScreenShot2' "$shotori_desktop"
  shotori_release=$(pacman -Q shotori | cut -d ' ' -f2)
  useradd -m shotori-check
  runuser -u shotori-check -- timeout 30s "$shotori_bin" --version | grep -F -- "${shotori_release%-*}"
fi
if has_package microsoft-edge; then
  edge_launcher=/usr/bin/microsoft-edge-stable
  test "$(pacman -Qqo "$edge_launcher")" = microsoft-edge
  edge_version=$(pacman -Q microsoft-edge)
  edge_version=${edge_version#microsoft-edge }
  "$edge_launcher" --version | grep -F -- "${edge_version%-*}"
fi
if has_package mihomomo; then
mihomomo -v
getcap /usr/bin/mihomomo | grep -F 'cap_net_bind_service,cap_net_admin,cap_net_raw=ep'
test ! -u /usr/bin/mihomomo
fi
if has_package dnr; then dnr --version; fi
if has_package dnc; then dnc --version; fi
if has_package pi-dnr; then pi --help >/dev/null; fi
if has_package python-pptx; then
python - <<'PY'
from pptx import Presentation
import io
presentation = Presentation()
presentation.slides.add_slide(presentation.slide_layouts[6])
stream = io.BytesIO()
presentation.save(stream)
stream.seek(0)
assert len(Presentation(stream).slides) == 1
PY
fi
for package in "${applications[@]}" fansionia-keyring; do
  pacman -Q "$package"
  pacman -Qk "$package"
done

python - <<'PYTHON'
from pathlib import Path
import os
import subprocess

output = subprocess.check_output(['pacman', '-Sl', 'fansionia'], text=True)
archives = list(Path('/var/cache/pacman/pkg').glob('*.pkg.tar.*'))
packages = {tuple(line.split()[1:3]) for line in output.splitlines()}
size = sum(path.stat().st_size for path in archives if any(
    path.name.removeprefix(name+'-').startswith(version+'-') and path.name.startswith(name+'-')
    for name, version in packages))
message = f'Package bytes downloaded from the repository: {size}'
print(message)
if os.environ.get('GITHUB_STEP_SUMMARY'):
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        summary.write(message+'\n')
PYTHON
message="Install acceptance completed in ${SECONDS}s"
echo "$message"
if [[ -n ${GITHUB_STEP_SUMMARY:-} ]]; then echo "$message" >> "$GITHUB_STEP_SUMMARY"; fi
