#!/usr/bin/env bash

build_package() {
  prepare_official_recipes
  (
    cd "$work/app"
    makepkg --printsrcinfo > .SRCINFO
    bash .github/scripts/build.sh
  )
  archive=$(find "$work/app/dist/release" -name '*.pkg.tar.zst' -print -quit)
  python scripts/verify-native.py "$project" "$archive"
}
