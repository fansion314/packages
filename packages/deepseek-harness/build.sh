#!/usr/bin/env bash

build_package() {
  prepare_recipes
  make_archive --nodeps
  (
    cd "$recipe_dir/src/deepseek-harness"
    if [[ ${DSH_SEPARATE_QUALITY:-0} != 1 ]]; then
      bash "$package_dir/quality.sh"
    fi
    # System-runtime tests import the Python providers installed for packaging.
    node --test aur/system-runtime.test.mjs
    node --test aur/smoke-window.test.mjs
    node aur/smoke-cli.mjs
    dbus-run-session -- xvfb-run -a -s '-screen 0 1920x1080x24' node aur/smoke-shell.mjs
    desktop-file-validate aur/dsh-electron.desktop
  )
}
