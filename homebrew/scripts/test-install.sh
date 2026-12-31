#!/usr/bin/env bash
set -euo pipefail
projects=("$@")
if (( ${#projects[@]} == 0 )); then
  projects=(dnr pi-dnr etcher-dnr mihomomo)
fi
for project in "${projects[@]}"; do
  case $project in
    dnr|pi-dnr|etcher-dnr|mihomomo) ;;
    *) echo "Unknown project: $project" >&2; exit 1 ;;
  esac
done
[[ ${GITHUB_ACTIONS:-} == true && $(uname -sm) == 'Darwin arm64' ]]
brew tap fansionia/tap "${HOMEBREW_TAP_URL:-https://github.com/fansion314/packages.git}"
brew trust fansionia/tap
tap=$(brew --repository fansionia/tap)
if [[ ${HOMEBREW_VERIFY_PUBLISHED:-0} != 1 ]]; then
  candidate=${HOMEBREW_CANDIDATE_ROOT:-.}
  mkdir -p "$tap/Formula" "$tap/Casks"
  cp "$candidate"/Formula/*.rb "$tap/Formula/"
  cp "$candidate"/Casks/*.rb "$tap/Casks/"
fi
# Keep origin tests independent from hosted-runner and earlier-job caches.
export HOMEBREW_CACHE="$(mktemp -d "$RUNNER_TEMP/fansionia-brew-cache.XXXXXXXX")"
for project in "${projects[@]}"; do
  case $project in
    dnr)
      brew install --formula fansionia/tap/dnr
      brew test fansionia/tap/dnr
      ;;
    pi-dnr)
      brew install --formula fansionia/tap/pi-dnr
      brew test fansionia/tap/pi-dnr
      pi --version
      ;;
    mihomomo)
      if [[ ${HOMEBREW_VERIFY_PUBLISHED:-0} == 1 && ${FULL_VERIFY:-0} != 1 &&
            ${HOMEBREW_TAP_URL:-} == https://cnb.cool/fansionia/packages ]]; then
        python3 "$(dirname "$0")/switch_cache.py" seed "$tap"
      fi
      # Exercise an actual upgrade using the same verified archive under an older
      # synthetic version; the tap is disposable CI state.
      cp "$tap/Formula/mihomomo.rb" "$RUNNER_TEMP/mihomomo.rb"
      sed -i '' 's/^  version ".*"/  version "0.0.1"/' "$tap/Formula/mihomomo.rb"
      brew install --formula fansionia/tap/mihomomo
      cp "$RUNNER_TEMP/mihomomo.rb" "$tap/Formula/mihomomo.rb"
      brew upgrade --formula fansionia/tap/mihomomo
      brew test fansionia/tap/mihomomo
      ;;
    etcher-dnr)
      brew install --cask fansionia/tap/etcher-dnr
      app=/Applications/balenaEtcher.app
      codesign --verify --deep --strict "$app"
      test "$(plutil -extract DNRRuntimePath raw -o - "$app/Contents/Info.plist")" = dnr
      test "$(plutil -extract DNRLaunchMode raw -o - "$app/Contents/Info.plist")" = supervised
      if xattr -p com.apple.quarantine "$app" >/dev/null 2>&1; then exit 1; fi
      dnr "$app/Contents/Resources/application.dnp" --self-test
      ;;
  esac
done
