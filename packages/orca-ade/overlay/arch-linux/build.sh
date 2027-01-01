#!/usr/bin/bash
set -euo pipefail

[[ $(uname -sm) == 'Linux x86_64' ]]
node -e 'if (process.versions.node.split(".")[0] !== "24") throw Error("Build requires system Node.js 24")'

# Keep upstream dependency/patch resolution, but own the lifecycle steps that select runtimes.
export ELECTRON_SKIP_BINARY_DOWNLOAD=1 ORCA_PNPM_GLOBAL_VIRTUAL_STORE=0 HUSKY=0
export npm_config_manage_package_manager_versions=false
export ORCAD_BUN_EXECUTABLE=/usr/bin/bun
export RUSTC_WRAPPER="${RUSTC_WRAPPER:-sccache}"
export CI=true
pnpm install --frozen-lockfile --ignore-scripts
pnpm rebuild @ast-grep/cli esbuild @parcel/watcher
(
  cd mobile
  pnpm install --frozen-lockfile --ignore-scripts
  pnpm rebuild esbuild
  pnpm run postinstall
)

# Keep npm's pinned Electron types and lockfile. Build headers and executable probes
# must follow the actual system binary (upstream 45.8.2, Arch 44 at introduction).
electron_info=$(env -u NODE_OPTIONS ELECTRON_RUN_AS_NODE=1 /usr/bin/electron -p 'process.execPath')
export ELECTRON_OVERRIDE_DIST_PATH="${electron_info%/*}"
electron_version=$(cat "$ELECTRON_OVERRIDE_DIST_PATH/version")
electron_version=${electron_version#v}
[[ $electron_version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
node arch-linux/configure-electron.cjs "$ELECTRON_OVERRIDE_DIST_PATH" "$electron_version"

# Regenerate the installed skill instructions from the Arch CLI resolution stub.
pnpm run generate:bundled-skill-guides
pnpm run generate:skill-bundle-manifest
pnpm run build:packages
node config/scripts/native-build/node-addons/rebuild-native-deps.mjs --force
pnpm run ensure:electron-runtime
export ORCA_REUSE_PREPARED_NATIVE_RUNTIME=1

# All desktop helpers use native Arch libc. The imported SSH deployment template
# has its own upstream portability checks and is never used as a desktop build input.
for native_helper in journal-file-lock worktree-cow-clone wayland-clipboard; do
  install -d "native/$native_helper/.build/x64"
done
cc -O2 -Wall -Wextra -Werror -fstack-protector-strong -D_FORTIFY_SOURCE=2 \
  -fPIE -pie -Wl,-z,relro,-z,now native/journal-file-lock/main.c \
  -o native/journal-file-lock/.build/x64/journal-file-lock
cc -O2 -std=c11 -Wall -Wextra -Werror -pthread -fstack-protector-strong -D_FORTIFY_SOURCE=2 \
  -fPIE -pie -Wl,-z,relro,-z,now native/worktree-cow-clone/main.c \
  -o native/worktree-cow-clone/.build/x64/orca-worktree-cow-clone
cc -O2 -Wall -Wextra -Werror -fstack-protector-strong -D_FORTIFY_SOURCE=2 \
  -fPIE -pie -Wl,-z,relro,-z,now native/wayland-clipboard/{wayland-clipboard,x11-clipboard-publisher}.c \
  -ldl -o native/wayland-clipboard/.build/x64/orca-wayland-clipboard
node config/scripts/native-build/posix/build-provider-exec.mjs --target linux-x64 --host-compiler
for rust_helper in orca-sidecar orca-terminal-host; do
  cargo build --manifest-path "native/$rust_helper/Cargo.toml" --target-dir "native/$rust_helper/target" --locked --release
  install -Dm755 "native/$rust_helper/target/release/$rust_helper" \
    "native/$rust_helper/.build/linux-x64/$rust_helper"
done

pnpm run build:wsl-guest
# Upstream prepare:cli-output also registers a checkout-local dev command.
node config/scripts/cli-build/build-cli.mjs
node config/scripts/cli-build/verify-cli-bin.mjs --fix-executable --fix-package-json
pnpm run build:electron-vite
pnpm run verify:built-skills-cli
pnpm run build:web-from-renderer:manifest
pnpm run build:mobile-web
install -Dm644 arch-linux/desktop-entry.cjs out/arch-desktop-entry.cjs
# Arch's Bun lacks a trim table. Keep AOT and its runtime smoke tests enabled.
pnpm run build:desktop:bun-aot --no-trim --smoke
ORCA_REQUIRE_BUNDLED_BUN_AOT_RUNTIME=1 \
  ORCA_BUNDLED_BUN_AOT_RUNTIME="$PWD/out/desktop-bun-aot/orca-runtime" \
  pnpm exec electron-builder --config config/electron-builder.config.cjs --linux dir --x64 \
    --publish never --config.electronDist="$ELECTRON_OVERRIDE_DIST_PATH" \
    --config.electronVersion="$electron_version"

# electron-builder stages system Electron only to assemble the resource tree.
# Exclude its own publisher config, and ensure standalone Node can read plugin authoring resources.
resources=dist/linux-unpacked/resources
rm -f "$resources/app-update.yml"
plugins="$resources/app.asar.unpacked/resources/plugins"
install -d "$plugins"
cp -a resources/plugins/{declarative,types} "$plugins/"
rm -f "$resources/node_modules/ssh2/util/pagent.exe"
rm -rf "$resources/node_modules/serve-sim/Sources"
rm -f "$resources/node_modules/serve-sim/bin/serve-sim-bin" \
  "$resources/node_modules/serve-sim/dist/simcam/"{libSimCameraInjector.dylib,serve-sim-camera-helper}

# Build after electron-builder so the local template cannot leak into app.asar.
# Use the exact desktop helpers. Only this machine runs this Arch glibc slot.
install -d .build/arch-helpers/linux-x64-glibc
for helper in orca-terminal-host orca-sidecar journal-file-lock orca-provider-exec orca-worktree-cow-clone; do
  ln -f "$resources/bin/$helper" ".build/arch-helpers/linux-x64-glibc/$helper"
done
ORCAD_RUST_BIN_DIR="$PWD/.build/arch-helpers" ORCAD_OMIT_AGENT_BROWSER=0 \
  node config/scripts/orcad-distribution/template/build-orcad-template.mjs \
    --standalone-bun --targets linux-x64-glibc --arch-local
