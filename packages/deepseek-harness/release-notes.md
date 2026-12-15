This community Arch build follows [DeepSeek Harness 0.3.0-rc.2](https://github.com/deepseek-ai/deepseek-harness/releases/tag/dsh-v0.3.0-rc.2).
It fixes startup failures with deprecated `agents` configuration in legacy profiles, fixes unexpected
session panel expansion behavior, and ships the `cua-mcp` profile template (`dsh --profile cua-mcp`).
The upstream Computer Use desktop plugin is available on macOS and Windows only.

The package keeps system Electron, Linux tray controls, persistent interface scale and window state.
It uses system libvips and Python packages including pypdf. Linux sandbox support includes bubblewrap
and the upstream Landlock launcher. Update through pacman or paru.
