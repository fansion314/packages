#!/usr/bin/env bash
# Seed makepkg's bare source, never a patched checkout or the published recipe.
set -euo pipefail
recipe_dir=${1:?recipe path required}
commit=$(python -c 'import sys; sys.path.insert(0,"scripts"); import package; print(package.manifest("orca-ade")["upstream"]["commit"])')
url=https://github.com/stablyai/orca.git
target="$recipe_dir/orca"
[[ ! -e $target && ! -L $target ]]
# Keep a failed fetch out of SRCDEST. makepkg can still clone missing sources
# with --holdver. A mismatched object must always stop the build.
temp=$(mktemp -d "$recipe_dir/.orca-source.XXXXXXXX")
git init --bare --initial-branch=pinned "$temp"
git -C "$temp" remote add origin "$url"
if ! git -C "$temp" fetch --depth=1 --no-tags origin "$commit:refs/heads/pinned"; then
  echo '::warning::Orca shallow fetch unavailable, using the original makepkg source'
  exit 0
fi
[[ $(git -C "$temp" rev-parse 'HEAD^{commit}') == "$commit" ]]
[[ $(git -C "$temp" remote get-url origin) == "$url" ]]
mv "$temp" "$target"
echo "Orca source $commit prepared in ${SECONDS}s"
