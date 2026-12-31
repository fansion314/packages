#!/usr/bin/env bash

build_package() {
  prepare_recipes
  bash "$root/scripts/prefetch-orca.sh" "$recipe_dir"
  make_archive --holdver
  bash "$package_dir/smoke.sh" "$archive" "$recipe_dir/src/orca"
}
