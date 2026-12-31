#!/usr/bin/env bash
# Native Arch CI only; no application builds run on the maintainer's machine.
set -euo pipefail
project=${1:?package id required}
root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
(( EUID != 0 )) || { echo 'Run builds as an unprivileged builder.' >&2; exit 1; }

export ELECTRON_SKIP_BINARY_DOWNLOAD=1
export PACKAGER='Fansionia Packages <packages@fansionia.world>'
commit=$(git rev-parse HEAD)
release_tag=${RELEASE_TAG:-}
if [[ -z $release_tag && ${GITHUB_REF_TYPE:-} == tag ]]; then release_tag=$GITHUB_REF_NAME; fi
if [[ -n $release_tag ]]; then
  [[ $(python scripts/package.py resolve "$release_tag") == "$project" ]]
  [[ $(git rev-parse "refs/tags/$release_tag^{commit}") == "$commit" ]]
fi
names=$(python scripts/package.py names "$project")
read -r name pacman_name <<< "$names"
work="$root/.work/$project"
recipe_dir="$work/recipes/$name"
package_dir="$root/packages/$project"

prepare_recipes() {
  python scripts/package.py recipes "$project" "$work/recipes" \
    --packaging-ref "commit=$commit" --metadata --pacman
}

make_archive() {
  (cd "$recipe_dir" && makepkg --noconfirm "$@")
  archive=$(cd "$recipe_dir" && makepkg --packagelist)
}

prepare_official_recipes() {
  python scripts/package.py prepare "$project" "$work/app"
  recipe_dir="$work/app/$name"
  local dir
  for dir in "$recipe_dir" "$recipe_dir-bin"; do
    (cd "$dir" && makepkg --printsrcinfo > .SRCINFO)
  done
}

# The package build sets archive and may override recipe_dir for repackaging.
source "$package_dir/build.sh"
build_package
bsdtar -xOf "$archive" .PKGINFO | grep -Fx "packager = $PACKAGER"
bsdtar -xOf "$archive" .PKGINFO | grep -Fx "pkgname = $pacman_name"
python scripts/package.py finalize "$project" "$archive" "$root/dist/$project"

# Exercise the exact published recipe with the already-built input as source cache.
bin_dir="$root/dist/$project/aur/$name-bin"
cp "$archive" "$bin_dir/"
(cd "$bin_dir" && makepkg --nodeps --noconfirm)
if declare -F verify_binary_package > /dev/null; then
  verify_binary_package "$bin_dir"
fi
if [[ $pacman_name != "$name" ]]; then
  # Exercise the source recipe's package() against that same compiled tree.
  cp "$root/dist/$project/aur/$name/PKGBUILD" "$recipe_dir/PKGBUILD.aur"
  (cd "$recipe_dir" && makepkg --nodeps --noconfirm --repackage -p PKGBUILD.aur)
  python scripts/verify-variants.py "$project" "$archive" "$recipe_dir" "$root/dist/$project/aur"
fi
