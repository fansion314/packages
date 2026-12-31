#!/usr/bin/env bash

build_package() {
  prepare_official_recipes
  (cd "$work/app" && bash ci/build.sh)
  archive=$(find "$work/app/dist/x86_64" -name '*.pkg.tar.zst' -print -quit)
  python scripts/verify-native.py "$project" "$archive"
}
