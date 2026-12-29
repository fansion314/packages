# Orca ADE on Arch Linux

- Signed pacman package `orca-ade`.
- paru source package `orca-ade-electron` and prebuilt package `orca-ade-electron-bin`.
- Launch the desktop with `orca-ade` and use `orca-cli --help` for the CLI.
- Starting in `1.4.326-2`, update scripts that call `orca-ide` to use `orca-cli`. The desktop ID and upstream DEB filename stay unchanged.

The application uses system Electron, Node.js 24 or newer, Git, SSH and ripgrep. The desktop file is `orca-ide.desktop` and handles `orca://` links. The package uses Orca’s upstream application and profile identity. Update through pacman or paru.

## Build

The source recipe runs on native x86-64 Arch with `base-devel`, Node.js 24 LTS, pnpm 12.18 or newer, Bun 1.5 or newer, Rust and sccache. It installs the root and mobile dependency graphs from their upstream lockfiles. Electron’s installed version selects the native-addon build and validation runtime. The packaged CLI and PTY addon are checked with system Node. The release builds Orca’s own Bun AOT binary, the desktop and its browser and mobile web assets, and the native terminal host, watcher, clipboard, journal lock, copy-on-write and provider execution helpers.

The source commit and official DEB digest are recorded in [manifest.json](manifest.json). The DEB supplies the SSH deployment template and only the resources referenced by its manifest, including references shared with the official desktop. The recipe verifies the DEB before extraction, validates the selected archive paths, then uses Orca’s own verifier for the resource inventory, payload hashes, platform markers and remote binary formats. The isolated template lives under `/usr/lib/orca-ade/ssh-template`. Orca discovers it through `ORCA_ORCAD_TEMPLATE_PATH`. The local `orca-cli serve` launcher uses the source-built desktop and its own web client.

The Arch build passes `--no-trim` to the upstream AOT builder because the distribution Bun binary lacks a trim table. This keeps the compiled runtime slightly larger. The full AOT smoke suite remains enabled.

## Acceptance

Run `bash packages/orca-ade/smoke.sh PACKAGE UPSTREAM_SOURCE_DIR` on native Arch as the build user after makepkg. Provide `desktop-file-utils`, `dbus`, `xorg-server-xvfb`, `xorg-xauth`, `xdotool`, Openbox and a software graphics stack in CI. The script checks the final archive, CLI version and help, the Bun AOT entry, Linux x86-64 helpers and their linkage, PTY and watcher events under Node and Electron, and the packaged SSH template. It opens a window in Xvfb, waits for the application renderer to mount, and makes an actual CLI RPC call to the isolated profile. The recipe’s makepkg checks also use `xclip` to validate the X11 clipboard helper.
