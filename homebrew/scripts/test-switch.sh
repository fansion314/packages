#!/usr/bin/env bash
# Exercise documented source switching on a disposable hosted runner.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && $(uname -sm) == 'Darwin arm64' ]]
# Keep Homebrew's sandboxed test path within bw-agent's UNIX socket length limit.
export HOMEBREW_TEMP=/private/tmp
tap_name=fansionia/tap
brew tap "$tap_name" https://github.com/fansion314/packages.git
tap=$(brew --repository "$tap_name")
brew trust "$tap_name"
export HOMEBREW_CACHE="$(mktemp -d "$RUNNER_TEMP/fansionia-switch-cache.XXXXXXXX")"
brew install --formula "$tap_name/bw-agent"
for origin in cnb github cnb; do
  if [[ $origin == cnb ]]; then
    remote=https://cnb.cool/fansionia/packages
    prefix=https://cnb.cool/fansionia/packages/-/releases/download/
  else
    remote=https://github.com/fansion314/packages.git
    prefix=https://github.com/
  fi
  brew tap --custom-remote "$tap_name" "$remote"
  brew update-reset "$tap"
  test "$(git -C "$tap" remote get-url origin)" = "$remote"
  brew trust "$tap_name"
  test ! -e "$tap/Casks/clash-momo.rb"
  brew info --json=v2 "$tap_name/dnr" "$tap_name/pi-dnr" "$tap_name/bw-agent" > "$RUNNER_TEMP/formula-info.json"
  brew info --json=v2 --cask "$tap_name/etcher-dnr" > "$RUNNER_TEMP/cask-info.json"
  PYTHONPATH="$(dirname "$0")" python3 - "$origin" "$prefix" "$RUNNER_TEMP" "$tap" <<'PY'
import json, pathlib, sys
import mirror

origin, prefix = sys.argv[1:3]
directory, tap = map(pathlib.Path, sys.argv[3:])
records = mirror.source_records(mirror.ROOT)
if origin == 'cnb':
    files, retired = mirror.managed_files(records), mirror.RETIRED
else:
    files = dict(mirror.sync.render(project, record) for project, record in records.items())
    for project in records:
        relative = f'homebrew/releases/{project}.json'
        files[relative] = (mirror.ROOT/relative).read_text()
    retired = mirror.sync.RETIRED
if not mirror.exact_files(tap, files) or any(mirror.sync.path_exists(tap, path) for path in retired):
    raise SystemExit(f'Unexpected {origin} Homebrew recipes or release records')
formulae = json.loads((directory/'formula-info.json').read_text())['formulae']
casks = json.loads((directory/'cask-info.json').read_text())['casks']
assert len(formulae) == 3 and len(casks) == 1
for item in formulae:
    assert item['urls']['stable']['url'].startswith(prefix), item['name']
for item in casks:
    assert item['url'].startswith(prefix), item['token']
PY
  brew deps --full-name "$tap_name/pi-dnr" | grep -Fx "$tap_name/dnr"
  # Reinstall an existing package after each switch, forcing a fresh download.
  export HOMEBREW_CACHE="$(mktemp -d "$RUNNER_TEMP/fansionia-switch-cache.XXXXXXXX")"
  brew reinstall --formula "$tap_name/bw-agent"
  brew test "$tap_name/bw-agent"
done
if [[ ${FULL_VERIFY:-0} != 1 ]]; then
  python3 "$(dirname "$0")/switch_cache.py" capture "$tap"
fi
brew uninstall --formula "$tap_name/bw-agent"
