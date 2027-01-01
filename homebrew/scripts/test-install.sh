#!/usr/bin/env bash
set -euo pipefail
projects=("$@")
if (( ${#projects[@]} == 0 )); then
  projects=(dnr pi-dnr etcher-dnr bw-agent)
fi
for project in "${projects[@]}"; do
  case $project in
    dnr|pi-dnr|etcher-dnr|bw-agent) ;;
    *) echo "Unknown project: $project" >&2; exit 1 ;;
  esac
done
[[ ${GITHUB_ACTIONS:-} == true && $(uname -sm) == 'Darwin arm64' ]]
# Keep Homebrew's sandboxed test path within bw-agent's UNIX socket length limit.
export HOMEBREW_TEMP=/private/tmp
brew tap fansionia/tap "${HOMEBREW_TAP_URL:-https://github.com/fansion314/packages.git}"
brew trust fansionia/tap
tap=$(brew --repository fansionia/tap)
if [[ ${HOMEBREW_VERIFY_PUBLISHED:-0} != 1 ]]; then
  candidate=${HOMEBREW_CANDIDATE_ROOT:-.}
  mkdir -p "$tap/Formula" "$tap/Casks"
  [[ ! -e "$candidate/Formula/mihomomo.rb" && ! -L "$candidate/Formula/mihomomo.rb" ]]
  cp "$candidate"/Formula/{dnr,pi-dnr,bw-agent}.rb "$tap/Formula/"
  cp "$candidate/Casks/etcher-dnr.rb" "$tap/Casks/"
  rm -f "$tap/Formula/mihomomo.rb"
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
    bw-agent)
      if [[ ${HOMEBREW_VERIFY_PUBLISHED:-0} == 1 && ${FULL_VERIFY:-0} != 1 &&
            ${HOMEBREW_TAP_URL:-} == https://cnb.cool/fansionia/packages ]]; then
        python3 "$(dirname "$0")/switch_cache.py" seed "$tap"
      fi
      # Exercise an actual upgrade using the same verified archive under an older
      # synthetic version; the tap is disposable CI state.
      (
        formula=fansionia/tap/bw-agent
        recipe="$tap/Formula/bw-agent.rb"
        saved=$(mktemp "$RUNNER_TEMP/bw-agent-formula.XXXXXXXX")
        cp "$recipe" "$saved"
        trap 'cp "$saved" "$recipe"; rm -f "$saved"' EXIT
        version=$(awk -F'"' '/^  version "/ {print $2}' "$saved")
        revision=$(awk '/^  revision / {print $2}' "$saved")
        [[ -n $version && -n $revision ]]
        sed -i '' 's/^  version ".*"/  version "0.0.0"/' "$recipe"
        brew install --formula "$formula"
        brew list --versions "$formula" | tr ' ' '\n' | grep -Fx "0.0.0_$revision"
        cp "$saved" "$recipe"
        brew upgrade --formula "$formula"
        brew list --versions "$formula" | tr ' ' '\n' | grep -Fx "${version}_$revision"
        opt=$(brew --prefix "$formula")
        cellar=$(brew --cellar "$formula")
        [[ "$opt/bin/bw-agent" -ef "$cellar/${version}_$revision/bin/bw-agent" ]]
        brew test "$formula"
      )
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
