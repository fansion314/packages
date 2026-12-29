#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
root=$PWD
case ${1:-} in
    ''|--source-only) ;;
    *) echo 'Usage: ci/build.sh [--source-only]' >&2; exit 1 ;;
esac
if (( EUID == 0 )); then
    echo 'Run this script as an unprivileged makepkg user.' >&2
    exit 1
fi
source_recipe=obsidian-electron
source "./$source_recipe/PKGBUILD"
source_package=$pkgname
[[ $source_package == obsidian ]]
version="${pkgver}-${pkgrel}"
if [[ ${GITHUB_REF_TYPE:-} == tag && ${GITHUB_REF_NAME:-} != "obsidian-v${version}" ]]; then
    echo "Release tag must be obsidian-v${version}, matching PKGBUILD." >&2
    exit 1
fi
outdir="$root/dist/x86_64"
mkdir -p "$outdir" "$root/.cache/sources"
metadata=$(mktemp)
config=$(mktemp)
trap 'rm -f "$metadata" "$config"' EXIT
cat > "$config" <<EOF
source /etc/makepkg.conf
SRCDEST='$root/.cache/sources'
PKGDEST='$outdir'
EOF

build_recipe() (
    local package_name=$1
    local recipe_dir=$2
    cd "$root/$recipe_dir"
    bash -n PKGBUILD
    makepkg --printsrcinfo > "$metadata"
    diff -u .SRCINFO "$metadata"
    grep -Fx "pkgname = $package_name" "$metadata"
    grep -Fx $'\tarch = x86_64' "$metadata"
    grep -Fx $'\tdepends = electron' "$metadata"
    if [[ $package_name == "$source_package" ]]; then
        makepkg --config "$config" --cleanbuild --force --noconfirm
    else
        makepkg --config "$config" --cleanbuild --force --noconfirm --noarchive
    fi
    local pkgroot="pkg/$package_name"
    local appdir="$pkgroot/usr/lib/obsidian-electron"
    test -s "$appdir/app.asar"
    test -s "$appdir/obsidian.asar"
    desktop-file-validate "$appdir/md.obsidian.Obsidian.desktop"
    [[ $(readlink "$pkgroot/usr/bin/obsidian") == /usr/lib/obsidian-electron/obsidian ]]
    [[ $(readlink "$pkgroot/usr/share/applications/md.obsidian.Obsidian.desktop") == /usr/lib/obsidian-electron/md.obsidian.Obsidian.desktop ]]
    [[ $(readlink "$pkgroot/usr/share/licenses/$package_name/LICENSE-Obsidian") == /usr/lib/obsidian-electron/LICENSE-Obsidian ]]
    for addon in btime get-fonts; do
        readelf -h "$appdir/app.asar.unpacked/node_modules/$addon/binding.node" | grep -F 'Advanced Micro Devices X86-64'
    done
)

bash -n "$source_recipe/obsidian.sh"
build_recipe "$source_package" "$source_recipe"

payload="${source_package}-${version}-x86_64.pkg.tar.zst"
test -s "$outdir/$payload"
bsdtar -tf "$outdir/$payload" | grep -Fx 'usr/lib/obsidian-electron/app.asar'
sha256sum "$outdir/$payload"
digest=$(sha256sum "$outdir/$payload" | cut -d ' ' -f 1)
mkdir -p dist/bin-recipe
sed "s/^sha256sums_x86_64=.*/sha256sums_x86_64=('$digest')/" \
    obsidian-electron-bin/PKGBUILD > dist/bin-recipe/PKGBUILD
(cd dist/bin-recipe && makepkg --printsrcinfo > .SRCINFO)

# Maintainers can build this payload first when updating the -bin checksum.
[[ ${1:-} != --source-only ]] || exit 0
# makepkg still verifies the pinned GitHub source hash, using this CI-built
# archive as its source cache until the matching release has been published.
cp "$outdir/$payload" "$root/.cache/sources/$payload"
build_recipe obsidian-electron-bin dist/bin-recipe
source_appdir="$root/$source_recipe/pkg/$source_package/usr/lib/obsidian-electron"
diff -r "$source_appdir" \
    dist/bin-recipe/pkg/obsidian-electron-bin/usr/lib/obsidian-electron
# GitHub's disposable Docker runner blocks Chromium's user namespace sandbox.
# Limit this test-only switch to CI; the installed launcher keeps its defaults.
[[ ${CI:-} == true && ${GITHUB_ACTIONS:-} == true ]]
smoke_home=$(mktemp -d)
trap 'rm -f "$metadata" "$config"; rm -rf "$smoke_home"' EXIT
python3 - "$smoke_home/package.json" "$pkgver" "$root/ci/smoke.cjs" <<'PY'
import json
from pathlib import Path
import sys
Path(sys.argv[1]).write_text(json.dumps({'name': 'obsidian', 'version': sys.argv[2], 'main': sys.argv[3]}))
PY
HOME="$smoke_home" XDG_CONFIG_HOME="$smoke_home/config" XDG_CACHE_HOME="$smoke_home/cache" \
    OBSIDIAN_SMOKE_APPDIR="$source_appdir" \
    timeout --kill-after=10s 90s dbus-run-session -- xvfb-run -a /usr/bin/electron --no-sandbox "$smoke_home"
printf 'Built one release payload and verified both recipes for %s\n' "$version"
