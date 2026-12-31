#!/usr/bin/env bash
set -euo pipefail
test "$(uname -sm)" = 'Linux x86_64'
test "$EUID" = 0
project=$1
shift
pacman -Syu --noconfirm --needed base-devel git python libarchive asar xz >&2
observed=$(python scripts/toolchain.py)
printf '%s\n' "$observed"
args=()
if [[ -n $project ]]; then args+=(--project "$project"); fi
if [[ ${observed%% *} != "${PREVIOUS_TOOLCHAIN:-}" ]]; then
  args+=(--build-bins)
else
  for name in "$@"; do args+=(--build-bin "$name"); done
fi
useradd --create-home --uid "${BUILD_UID:-1001}" builder >&2
# Stdout is reserved for the root toolchain report. Run recipe code unprivileged and without credentials.
exec runuser -u builder -- env -u GH_TOKEN -u GITHUB_TOKEN python scripts/validate.py "${args[@]}" >&2
