#!/usr/bin/env bash
# Keep unrelated concurrent commits; reject changed inputs/outputs so the caller regenerates.
set -euo pipefail
kind=${1:?homebrew or aur}
case "$kind" in
  homebrew)
    paths=(Formula/dnr.rb Formula/pi-dnr.rb Formula/bw-agent.rb Formula/mihomomo.rb Casks/etcher-dnr.rb
           homebrew/releases/{dnr,pi-dnr,bw-agent,mihomomo,etcher-dnr}.json homebrew/verification.json)
    inputs=(homebrew/scripts homebrew/templates scripts/cnb_release.py scripts/commit-generated.sh scripts/sync.sh
            .github/workflows/sync-homebrew.yml)
    ;;
  aur) paths=(aur/packages aur/state aur/verification.json); inputs=(aur/sources.json aur/scripts scripts .github/workflows/sync-aur.yml) ;;
  *) exit 2 ;;
esac
if [[ -z $(git status --porcelain -- "${paths[@]}") ]]; then exit 0; fi
base=$(git rev-parse HEAD)
if [[ $kind == homebrew ]]; then
  if ! git diff --cached --quiet; then
    echo 'Unexpected staged changes before generating the Homebrew commit.' >&2
    exit 1
  fi
  changed=()
  for path in "${paths[@]}"; do
    if [[ -n $(git status --porcelain -- "$path") ]]; then changed+=("$path"); fi
  done
  git add -- "${changed[@]}"
else
  git add -- "${paths[@]}"
fi
git -c user.name='github-actions[bot]' -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
  commit -m "chore: update verified $kind packages"
for attempt in 1 2 3 4 5; do
  git fetch origin main
  remote=$(git rev-parse origin/main)
  if [[ $base != "$remote" ]]; then
    if ! git diff --quiet "$base" "$remote" -- "${inputs[@]}" "${paths[@]}"; then
      echo 'Synchronization inputs or outputs advanced; regenerate against latest main.' >&2
      exit 75
    fi
    git -c user.name='github-actions[bot]' -c user.email='41898282+github-actions[bot]@users.noreply.github.com' rebase origin/main
    base=$remote
  fi
  auth=$(printf 'x-access-token:%s' "$GH_TOKEN" | base64 | tr -d '\n')
  if git -c "http.https://github.com/.extraheader=AUTHORIZATION: basic $auth" push origin HEAD:main; then exit 0; fi
done
exit 1
