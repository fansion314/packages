#!/usr/bin/env bash
# Native Arch CI only; no application builds run on the maintainer's machine.
set -euo pipefail
project=${1:?package id required}
root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
(( EUID != 0 )) || { echo 'Run builds as an unprivileged builder.' >&2; exit 1; }
export ELECTRON_SKIP_BINARY_DOWNLOAD=1
export MOTRIX_SKIP_ELECTRON_REBUILD=1
export MOTRIX_SKIP_ENGINE_FETCH=1
export PACKAGER='Fansionia Packages <packages@fansionia.world>'
packaging_ref="commit=$(git rev-parse HEAD)"
release_tag=${RELEASE_TAG:-}
if [[ -z $release_tag && ${GITHUB_REF_TYPE:-} == tag ]]; then release_tag=$GITHUB_REF_NAME; fi
if [[ -n $release_tag ]]; then
  [[ $(python scripts/package.py resolve "$release_tag") == "$project" ]]
  [[ $(git rev-parse "refs/tags/$release_tag^{commit}") == $(git rev-parse HEAD) ]]
  packaging_ref="tag=$release_tag"
fi
work="$root/.work/$project"
mkdir -p "$work"
python scripts/package.py recipes "$project" "$work/recipes" --packaging-ref "$packaging_ref" --metadata --pacman
read -r name pacman_name < <(python -c 'import sys; sys.path.insert(0,"scripts"); import package; info=package.manifest(sys.argv[1]); print(info.get("aur_package", info["package"]), info["package"])' "$project")
recipe_dir="$work/recipes/$name"
case "$project" in
  shotori)
    (cd "$recipe_dir" && makepkg --noconfirm)
    archive=$(cd "$recipe_dir" && makepkg --packagelist)
    bash packages/shotori/smoke.sh "$archive" "$recipe_dir/src/shotori"
    ;;
  pura)
    (cd "$recipe_dir" && PURA_RUN_MOCK_TESTS=1 makepkg --noconfirm)
    archive=$(cd "$recipe_dir" && makepkg --packagelist)
    bash packages/pura/smoke.sh "$archive" "$recipe_dir/src/pura"
    ;;
  orca-ade)
    (cd "$recipe_dir" && makepkg --noconfirm)
    archive=$(find "$recipe_dir" -maxdepth 1 -name 'orca-ade-*.pkg.tar.zst' -print -quit)
    bash packages/orca-ade/smoke.sh "$archive" "$recipe_dir/src/orca"
    ;;
  longbridge)
    (cd "$work/recipes/$name" && makepkg --noconfirm --nodeps)
    archive=$(find "$work/recipes/$name" -maxdepth 1 -name '*.pkg.tar.zst' -print -quit)
    bash packages/longbridge/smoke.sh "$archive"
    ;;
  motrix|deepseek-harness)
    (cd "$work/recipes/$name" && makepkg --noconfirm --nodeps)
    source_dir="$work/recipes/$name/src/$([[ $project == motrix ]] && echo Motrix || echo deepseek-harness)"
    cd "$source_dir"
    if [[ $project == motrix ]]; then
      pnpm run check:boundaries
      pnpm run lint
      pnpm exec tsc --noEmit
      pnpm run check:file-names
      pnpm run check:i18n
      pnpm exec vitest run tests/scripts/arch-package.test.ts tests/scripts/stage-electron-app.test.ts tests/scripts/postinstall-flow.test.ts src/core/settings/settings-manager.test.ts src/shared/schemas/app-settings.test.ts src/main/window/window-manager.test.ts src/main/platform/tray-icon.test.ts src/main/platform/tray.test.ts src/renderer/routes/settings/cards/appearance-dialog.test.tsx
      pnpm exec vitest run src/core/task/direct-task-retry.test.ts src/core/engine/aria2/aria2-sqlite-recovery.test.ts src/core/engine/aria2/aria2-session-identity-recovery.test.ts src/renderer/routes/downloads/inspector/retry-parameters-dialog-host.test.tsx
      MOTRIX_REQUIRE_HTTP_RETRY_TEST=1 pnpm exec vitest run src/core/task/direct-task-retry.integration.test.ts src/core/engine/aria2/aria2-session-identity-recovery.integration.test.ts
      desktop-file-validate build/arch/motrix.desktop
      dbus-run-session -- xvfb-run -a pnpm run verify:arch -- release/*.asar --smoke
    else
      pnpm run lint
      pnpm exec vitest run apps/desktop/tests/interface-scale.spec.ts apps/desktop/tests/window-state.spec.ts apps/desktop/tests/termination.spec.ts apps/desktop/tests/tray.spec.ts apps/desktop/tests/linux-tray.spec.ts apps/desktop/tests/linux-caption.client.spec.ts apps/desktop/tests/main-startup.spec.ts apps/desktop/tests/platform-view.spec.ts packages/client/ui-settings-general/tests/desktop-scale.client.spec.tsx packages/client/ui-sidebar/tests/sidebar-snapshot.client.spec.tsx
      node --test aur/system-runtime.test.mjs
      node --test aur/smoke-window.test.mjs
      node aur/smoke-cli.mjs
      dbus-run-session -- xvfb-run -a -s '-screen 0 1920x1080x24' node aur/smoke-shell.mjs
      desktop-file-validate aur/dsh-electron.desktop
    fi
    cd "$root"
    archive=$(find "$work/recipes/$name" -maxdepth 1 -name '*.pkg.tar.zst' -print -quit)
    ;;
  mygo-music)
    (cd "$work/recipes/$name" && makepkg --noconfirm --nodeps)
    source_dir="$work/recipes/$name/src/mygo-music"
    archive=$(find "$work/recipes/$name" -maxdepth 1 -name '*.pkg.tar.zst' -print -quit)
    bash packages/mygo-music/smoke.sh "$archive"
    ;;
  bitwarden|obsidian)
    python scripts/package.py prepare "$project" "$work/app"
    recipe_dir="$work/app/$name"
    cd "$work/app"
    for dir in "$name" "$name-bin"; do
      (cd "$dir" && makepkg --printsrcinfo > .SRCINFO)
    done
    if [[ $project == bitwarden ]]; then
      makepkg --printsrcinfo > .SRCINFO
      bash .github/scripts/build.sh
      archive=$(find "$PWD/dist/release" -name '*.pkg.tar.zst' -print -quit)
    else
      bash ci/build.sh
      archive=$(find "$PWD/dist/x86_64" -name '*.pkg.tar.zst' -print -quit)
    fi
    cd "$root"
    ;;
  *) echo 'Unknown package' >&2; exit 1 ;;
esac
if [[ $project == bitwarden || $project == obsidian ]]; then
  python scripts/verify-native.py "$project" "$archive"
fi
bsdtar -xOf "$archive" .PKGINFO | grep -Fx "packager = $PACKAGER"
bsdtar -xOf "$archive" .PKGINFO | grep -Fx "pkgname = $pacman_name"
python scripts/package.py finalize "$project" "$archive" "$root/dist/$project"
# Exercise the exact published recipe with the already-built input as source cache.
cp "$archive" "$root/dist/$project/aur/$name-bin/"
(cd "$root/dist/$project/aur/$name-bin" && makepkg --nodeps --noconfirm)
if [[ $project == pura ]]; then
  bin_dir="$root/dist/$project/aur/$name-bin"
  bin_archive=$(cd "$bin_dir" && makepkg --packagelist)
  bash packages/pura/smoke.sh "$bin_archive" "$recipe_dir/src/pura"
fi
if [[ $pacman_name != "$name" ]]; then
  # Exercise the source recipe's package() against that same compiled tree.
  cp "$root/dist/$project/aur/$name/PKGBUILD" "$recipe_dir/PKGBUILD.aur"
  (cd "$recipe_dir" && makepkg --nodeps --noconfirm --repackage -p PKGBUILD.aur)
  python scripts/verify-variants.py "$project" "$archive" "$recipe_dir" "$root/dist/$project/aur"
fi
