#!/usr/bin/env bash
# Called by the native Arch runner after dependencies have been installed.
set -euo pipefail
project=${1:?package id required}
home=/home/builder
paths=()
tools=()
case $project in
  mygo-music)
    paths+=("$home/go/pkg/mod" "$home/.cache/go-build")
    tools+=(go)
    ;;
  motrix|deepseek-harness|orca-ade|pura|shotori)
    paths+=("$home/.cargo/registry/cache" "$home/.cargo/git/db" "$home/.cache/sccache")
    tools+=(rust sccache)
    case $project in
      motrix|deepseek-harness|orca-ade)
        # pnpm chooses a version-specific subdirectory of the store.
        store=$(runuser -u builder -- pnpm store path)
        [[ $store == "$home"/* && $store != *$'\n'* ]]
        paths+=("$store")
        tools+=(pnpm)
        if [[ $project == orca-ade ]]; then tools+=(nodejs-lts-krypton bun); else tools+=(nodejs); fi
        ;;
    esac
    ;;
  *) exit 0 ;;
esac
if [[ ${2:-} == stats ]]; then
  if [[ $project != mygo-music ]]; then
    runuser -u builder -- sccache --show-stats
  fi
  for path in "${paths[@]}"; do
    if [[ -d $path ]]; then du -sh "$path"; fi
  done
  exit 0
fi
# The pinned upstream commit covers upstream lockfiles (not present yet).
# Include patches/overlays that can change them. Use the compatible toolchain
# prefix across version updates, leaving lockfile enforcement to package tools.
toolchain=$(pacman -Q "${tools[@]}" | sha256sum | cut -d' ' -f1)
inputs=$(git -c safe.directory="$GITHUB_WORKSPACE" rev-parse "HEAD:packages/$project")
prefix="builder-v1-$(uname -m)-$project-$toolchain-"
{
  echo "prefix=$prefix"
  echo "key=$prefix$inputs"
  echo 'paths<<CACHE_PATHS'
  printf '%s\n' "${paths[@]}"
  echo 'CACHE_PATHS'
} >> "$GITHUB_OUTPUT"
