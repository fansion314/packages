This community Arch build follows [DeepSeek Harness 0.3.0-rc.4](https://github.com/deepseek-ai/deepseek-harness/releases/tag/dsh-v0.3.0-rc.4).
It allows the Bash tool to omit `description` when executing commands, and includes the 0.3.0-rc.3
fix preventing Chat mode from bringing in unexpected extra tools when plugins are enabled.
The upstream Computer Use desktop plugin is available on macOS and Windows only.

The package keeps system Electron, Linux tray controls, persistent interface scale and window state.
It uses system libvips and Python packages including pypdf. Linux sandbox support includes bubblewrap
and the upstream Landlock launcher. Update through pacman or paru.
