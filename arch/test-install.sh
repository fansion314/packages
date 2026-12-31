#!/usr/bin/env bash
# Only in a disposable native Arch CI container, never on the maintainer host.
set -euo pipefail
[[ ${CI:-} == true && $(uname -sm) == 'Linux x86_64' ]] || exit 2
server=${1:?repository server URL}
targets=${2:?accepted package selection}
SECONDS=0
install_checks=$(dirname -- "${BASH_SOURCE[0]}")/install-checks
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
# A targeted -Q also resolves provides. Use literal names to detect stale installs.
check_short_name() {
  local package=$1 expected installed_names variant
  installed_names=$(pacman -Qq)
  expected=$(pacman -Sl fansionia | awk -v n="$package" '$2==n { print $2 " " $3 }')
  [[ $(pacman -Q "$package") == "$expected" ]]
  LC_ALL=C pacman -Qi "$package" | grep -F 'Fansionia Packages <packages@fansionia.world>'
  for variant in "$package-electron" "$package-electron-bin"; do
    if grep -Fxq "$variant" <<< "$installed_names"; then
      echo "Unexpected installed variant alongside $package: $variant" >&2
      exit 1
    fi
  done
}
smoke_package() (
  local check="$install_checks/$1.sh"
  if [[ -f $check ]]; then source "$check"; fi
)
for package in "${selected[@]}"; do
  if [[ " ${available[*]} " != *" $package "* ]]; then
    echo "Expected package missing from the signed database: $package" >&2
    exit 1
  fi
done

internal_names=$(python - <<'PYTHON'
import json
from pathlib import Path

settings = json.loads(Path('arch/sources.json').read_text())
internal = {name for project in settings['projects'] for name in project['packages']}
internal.update(p['previous_package'] for p in settings['projects'] if 'previous_package' in p)
print('\n'.join(sorted(internal)))
PYTHON
)
mapfile -t internal <<< "$internal_names"
applications=()
# Use separate transactions because independently maintained upstream packages
# may conflict. Their dependencies are resolved by pacman from the live DB.
for package in "${selected[@]}"; do
  case "$package" in
    fansionia-keyring|dnr-cef|dnr-webview|droidloom-runtime|droidloom-image|droidloom-base|droidloom-gui)
      continue ;;
  esac
  if [[ " ${internal[*]} " == *" $package "* ]]; then
    applications+=("$package")
  else
    pacman -S --noconfirm "fansionia/$package"
    pacman -Qk "$package"
    smoke_package "$package"
    pacman -Rns --noconfirm "$package"
  fi
done
# The DNR variants conflict with each other and with the standard runtime.
for package in dnr-cef dnr-webview; do
  if has_package "$package"; then
    pacman -S --noconfirm "fansionia/$package"
    smoke_package "$package"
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
  for package in "${droidloom[@]}"; do
    smoke_package "$package"
  done
fi
if ((${#applications[@]})); then
  pacman -S --needed --noconfirm "${applications[@]/#/fansionia/}"
fi
for package in "${applications[@]}"; do
  smoke_package "$package"
done
smoke_package fansionia-keyring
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
