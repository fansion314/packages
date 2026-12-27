This community Arch build follows [DeepSeek Harness 0.4.0-rc.1](https://github.com/deepseek-ai/deepseek-harness/releases/tag/dsh-v0.4.0-rc.1).
It adds full-text session search, per-task auxiliary models and workspaces with multiple local directories.
Review the [upgrade guides](https://github.com/deepseek-ai/deepseek-harness/tree/dsh-v0.4.0-rc.1/docs/upgrade-guide)
if you have custom model, context compression or tool settings.
The upstream Computer Use desktop plugin is available on macOS and Windows only.

The package keeps system Electron, Linux tray controls, persistent interface scale and window state.
The title-bar close button hides the window when a tray indicator is available and minimizes it otherwise.
It uses system libvips and Python packages including pypdf. Linux sandbox support includes bubblewrap
and the upstream Landlock launcher. Update through pacman or paru.
