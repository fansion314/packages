#!/usr/bin/env bash

build_package() {
  prepare_recipes
  PURA_RUN_MOCK_TESTS=1 make_archive
  bash "$package_dir/smoke.sh" "$archive" "$recipe_dir/src/pura"
}

verify_binary_package() {
  local bin_archive
  bin_archive=$(cd "$1" && makepkg --packagelist)
  bash "$package_dir/smoke.sh" "$bin_archive" "$recipe_dir/src/pura"
}
