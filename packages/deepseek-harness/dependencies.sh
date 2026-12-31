#!/usr/bin/env bash

extra_dependencies=(
  npm sccache libatomic desktop-file-utils dbus xorg-server-xvfb xorg-xauth
  python-build python-installer python-setuptools python-wheel python-pyparsing python-pytest
)
# Installed from the pinned AUR revision after the repository dependencies.
dependency_providers[python-pptx]=''

install_extra_dependencies() (
  local_checkout=$(mktemp -d)
  trap 'rm -rf "$local_checkout"' EXIT
  git clone https://aur.archlinux.org/python-pptx.git "$local_checkout"
  git -C "$local_checkout" checkout 74f6b47a97b0f8c476b64db9ad7fdc0f443a69c8
  chown -R builder:builder "$local_checkout"
  (cd "$local_checkout" && runuser -u builder -- makepkg --noconfirm)
  pacman -U --noconfirm "$local_checkout"/python-pptx-*.pkg.tar.zst
)
