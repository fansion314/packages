#!/usr/bin/env bash
# The CI runner has already upgraded Arch and installed base-devel, Git and Python.
set -euo pipefail
project=${1:?package id required}
cd "$(dirname "$0")/.."
names=$(python scripts/package.py names "$project")
read -r name _ <<< "$names"
metadata=$(mktemp -d)
trap 'rm -rf "$metadata"' EXIT
python scripts/package.py recipes "$project" "$metadata" --pacman
source "$metadata/$name/PKGBUILD"

# Per-package additions cover CI checks, providers and dependencies outside the repos.
extra_dependencies=()
declare -A dependency_providers=()
source "packages/$project/dependencies.sh"
packages=()
declare -A seen=()
for dependency in "${depends[@]}" "${makedepends[@]:-}" "${checkdepends[@]:-}" "${extra_dependencies[@]}"; do
  [[ -n $dependency ]] || continue
  pkg=${dependency%%[<>=]*}
  pkg=${dependency_providers[$pkg]-$pkg}
  if [[ -n $pkg && -z ${seen[$pkg]+yes} ]]; then
    packages+=("$pkg")
    seen[$pkg]=1
  fi
done
pacman -S --noconfirm --needed "${packages[@]}"
if declare -F install_extra_dependencies > /dev/null; then
  install_extra_dependencies
fi
