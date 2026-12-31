#!/usr/bin/env bash
set -euo pipefail
project=${1:?package id required}
if [[ $project == longbridge ]]; then
  pacman -Syu --noconfirm --needed base-devel git python nodejs pnpm \
    desktop-file-utils xorg-server-xvfb xorg-xauth dbus xdg-utils xdotool \
    openbox mesa vulkan-swrast ttf-dejavu
  source packages/longbridge/recipes/longbridge/PKGBUILD
  pacman -S --noconfirm --needed "${depends[@]}"
  exit 0
fi
node=nodejs
if [[ $project == orca-ade ]]; then node=nodejs-lts-krypton; fi
if [[ $project == shotori ]]; then
  pacman -Syu --noconfirm --needed base-devel git python rust sccache nodejs dbus desktop-file-utils \
    gst-plugins-base gst-plugins-good gst-plugins-bad gst-plugins-ugly gst-plugin-pipewire \
    sway swaybg ttf-dejavu python-pillow
elif [[ $project == pura ]]; then
  pacman -Syu --noconfirm --needed base-devel git python rust sccache
else
  pacman -Syu --noconfirm --needed base-devel git python "$node" npm pnpm electron asar rust sccache \
    gnome-keyring desktop-file-utils xorg-server-xvfb xorg-xauth dbus xdg-utils
fi
if [[ $project == orca-ade ]]; then
  pacman -S --noconfirm --needed bun xdotool openbox mesa vulkan-swrast ttf-dejavu xorg-xwininfo
fi
if [[ $project == mygo-music ]]; then
  pacman -S --noconfirm --needed xdotool
fi
# Expand the same metadata that the unprivileged builder will use.
metadata=$(mktemp -d)
python scripts/package.py recipes "$project" "$metadata" --pacman
recipe=$(find "$metadata" -mindepth 2 -maxdepth 2 -name PKGBUILD ! -path '*-bin/*' -print -quit)
source "$recipe"
packages=()
for dependency in "${depends[@]}" "${makedepends[@]:-}" "${checkdepends[@]:-}"; do
  if [[ -n $dependency && $dependency != org.freedesktop.secrets && $dependency != python-pptx ]]; then
    pkg=${dependency%%[<>=]*}
    if [[ $pkg == nodejs ]]; then pkg=$node; fi
    packages+=("$pkg")
  fi
done
pacman -S --noconfirm --needed "${packages[@]}"
if [[ $project == deepseek-harness ]]; then
  pacman -S --noconfirm --needed python-build python-installer python-setuptools python-wheel python-pyparsing python-pytest
  git clone https://aur.archlinux.org/python-pptx.git /tmp/python-pptx
  git -C /tmp/python-pptx checkout 74f6b47a97b0f8c476b64db9ad7fdc0f443a69c8
  chown -R builder:builder /tmp/python-pptx
  runuser -u builder -- bash -c 'cd /tmp/python-pptx && makepkg --noconfirm'
  pacman -U --noconfirm /tmp/python-pptx/python-pptx-*.pkg.tar.zst
fi
