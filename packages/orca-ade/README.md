# Orca ADE on Arch Linux

- Signed pacman package `orca-ade`.
- paru source package `orca-ade-electron` and prebuilt package `orca-ade-electron-bin`.
- Launch the desktop with `orca-ade` and use `orca-cli --help` for the CLI.
- Starting in `1.4.326-2`, update scripts that call `orca-ide` to use `orca-cli`. The desktop ID and upstream DEB filename stay unchanged.

The application uses system Electron, Node.js 24 or newer, Git, SSH and ripgrep. The desktop file is `orca-ide.desktop` and handles `orca://` links. The package uses Orca’s upstream application and profile identity. Update through pacman or paru.

## Local serve

For a local server before desktop login, run

```sh
ORCA_SERVE_RUNTIME=orcad orca-cli serve --supervise --no-pairing --bind 127.0.0.1 --port 36772 --refuse-public
```

The CLI supervisor and selection probe use system Node. The server runs as native Bun AOT without a display or a Node download. On first use Orca verifies the package template and materializes a versioned slot in the profile. No manual links or app root overrides are needed. Stop that server before opening the same profile in the desktop app. In a graphical session use `ORCA_SERVE_RUNTIME=electron` to select Electron serve. Profiles managing SSH targets still need Electron for those targets.

## Build

The source recipe runs on native x86-64 Arch with `base-devel`, Node.js 24 LTS, pnpm 12.18 or newer, Bun 1.5 or newer, Rust and sccache. It installs the root and mobile dependency graphs from their upstream lockfiles. Electron’s installed version selects the native-addon build and validation runtime. The packaged CLI and PTY addon are checked with system Node. The release builds Orca’s own Bun AOT binary, the desktop and its browser and mobile web assets, and the native terminal host, watcher, clipboard, journal lock, copy-on-write and provider execution helpers.

The source commit and official DEB digest are recorded in [manifest.json](manifest.json). The DEB supplies the SSH deployment template and only the resources referenced by its manifest, including references shared with the official desktop. The recipe verifies the DEB before extraction, validates the selected archive paths, then uses Orca’s own verifier for the resource inventory, payload hashes, platform markers and remote binary formats. The isolated template lives under `/usr/lib/orca-ade/ssh-template`. Orca discovers it through `ORCA_ORCAD_TEMPLATE_PATH`. The local `orca-cli serve` launcher uses the source-built desktop and its own web client.

The Arch build passes `--no-trim` to the upstream AOT builder because the distribution Bun binary lacks a trim table. This keeps the compiled runtime slightly larger. The full AOT smoke suite remains enabled.

The desktop helper and the local schema 6 `linux-x64-glibc` template share one AOT executable via hard links. Its `orcad` name enters the server after dispatching internal child modes. The template also links the desktop's native helpers and uses the host glibc ABI. It must never be distributed as a portable SSH slot. The official SSH template is separate because the upstream AOT compiler requires a native build for each target and the manifest selects one runtime for the entire template. Remote Node deployment still uses upstream's pinned runtime policy. The Arch package contains no Node executable.

## Acceptance

`smoke-serve.py` takes an extracted package root. It starts the packaged supervisor without a display, checks the running server against the desktop AOT digest, pairs a second profile over loopback, exercises terminal I/O and verifies the explicit Electron selection. It does not open a window.

Run `bash packages/orca-ade/smoke.sh PACKAGE UPSTREAM_SOURCE_DIR` on native Arch as the build user after makepkg. Provide `desktop-file-utils`, `dbus`, `xorg-server-xvfb`, `xorg-xauth`, `xdotool`, Openbox and a software graphics stack in CI. The script checks the final archive, CLI version and help, the Bun AOT entry, Linux x86-64 helpers and their linkage, PTY and watcher events under Node and Electron, and the packaged SSH template. It opens a window in Xvfb, waits for the application renderer to mount, and makes an actual CLI RPC call to the isolated profile. The recipe’s makepkg checks also use `xclip` to validate the X11 clipboard helper.
