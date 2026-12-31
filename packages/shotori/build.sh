#!/usr/bin/env bash

build_package() {
  prepare_recipes
  make_archive
  bash "$package_dir/smoke.sh" "$archive" "$recipe_dir/src/shotori"
}
