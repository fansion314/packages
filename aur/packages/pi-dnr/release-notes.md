# Pi DNR 1.8.0-1

Synchronizes the DNR fork with upstream Pi v1.8.0 at
`867444aa64f64a5dd69efe74a620530fa5fd37ea`. Use dnr 0.4.0 or newer.

- Adds stateless MCP 2026-07-28, an `mcp.json` schema, and `pi.appendUsage()`
  for extension usage accounting. `/model` can list unloaded llama.cpp models.
- Upgrades from 1.6 include changes to notice settings, session storage for
  resumed sessions, and custom OpenRouter image API names. Review the upstream
  breaking changes before upgrading extensions or custom models.
- Preserves DeepSeek Responses (`deepseek`) and Chat Completions
  (`deepseek-completions`) using `DEEPSEEK_API_KEY`.
- Keeps Azure Foundry DeepSeek on Chat Completions with Azure-specific thinking
  levels, alongside the separate DeepSeek Responses provider.
- Retains DNP v4 with Linux x64 and macOS ARM64 native helpers, the DNR ESM
  launcher, schemas, resources, and the self-contained Codemode worker.

See the [upstream 1.8.0](https://github.com/earendil-works/pi/releases/tag/v1.8.0)
and [1.7.0](https://github.com/earendil-works/pi/releases/tag/v1.7.0) release notes.

GitHub Actions builds the Arch package, cross-platform `pi.dnp`, and macOS ARM64
Homebrew archive. The Arch package installs verified Linux groups under
`/usr/lib/pi`; `/usr/bin/pi` is a relative symlink. Runtime installation remains
separate. Checksums, signatures, and build records accompany the release assets.

The Arch build records `Fansionia Packages <packages@fansionia.world>` as its
packager and checks the value before publication.

The DNR-only tag is `pi-dnr-v1.8.0-1`.
