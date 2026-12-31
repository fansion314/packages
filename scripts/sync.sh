#!/usr/bin/env bash
# Retry from the latest branch when another validated sync changes shared outputs.
set -euo pipefail
kind=${1:?homebrew or aur}
project=${2:-}
if [[ $kind == homebrew ]]; then
  case $project in
    '') homebrew_project= ;;
    mihomomo) homebrew_project=$project ;;
    *) echo "Unknown Homebrew project: $project" >&2; exit 2 ;;
  esac
fi
for attempt in 1 2 3 4 5; do
  if [[ $kind == homebrew ]]; then
    python3 homebrew/scripts/sync.py ${homebrew_project:+"$homebrew_project"}
    python3 homebrew/scripts/sync.py --validate
  else
    aur_args=()
    if [[ ${FULL_VERIFY:-false} == true ]]; then aur_args+=(--full); fi
    python3 -u aur/scripts/verify.py "${aur_args[@]}" ${project:+"$project"}
  fi
  result=0
  bash scripts/commit-generated.sh "$kind" || result=$?
  if (( result == 0 )); then exit 0; fi
  if (( result != 75 )); then exit "$result"; fi
  # The checkout is disposable CI state. Keep the validated candidate in its local commit.
  git checkout --detach origin/main
 done
exit 1
