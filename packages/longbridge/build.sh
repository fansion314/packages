#!/usr/bin/env bash

build_package() {
  prepare_recipes
  make_archive --nodeps
  bash "$package_dir/smoke.sh" "$archive"
}
