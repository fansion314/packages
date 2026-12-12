# Pi DNR 1.10.0-1

Synchronizes the DNR fork with upstream Pi v1.10.0 at
`23b38e60d3506a7fefc2b31db65e680f4d7a8350`. Use dnr 0.4.0 or newer.

- Improves redraw performance in long sessions.
- Extensions using `codemode.reachesTools` to advertise tools registered later
  should migrate to `pi.registerPendingNamespace()` before upgrading.
- Preserves DeepSeek Responses (`deepseek`) and Chat Completions
  (`deepseek-completions`) using `DEEPSEEK_API_KEY`.
- Keeps Azure Foundry DeepSeek on Chat Completions with Azure-specific thinking
  levels, alongside the separate DeepSeek Responses provider.
- Retains DNP v4 with Linux x64 and macOS ARM64 native helpers, the DNR ESM
  launcher, schemas, resources, and the self-contained Codemode worker.

See the [upstream 1.10.0](https://github.com/earendil-works/pi/releases/tag/v1.10.0)
and [1.9.0](https://github.com/earendil-works/pi/releases/tag/v1.9.0) release notes.

GitHub Actions builds the Arch package, cross-platform `pi.dnp`, and macOS ARM64
Homebrew archive. The Arch package installs verified Linux groups under
`/usr/lib/pi`; `/usr/bin/pi` is a relative symlink. Runtime installation remains
separate. Checksums, signatures, and build records accompany the release assets.

The Arch build records `Fansionia Packages <packages@fansionia.world>` as its
packager and checks the value before publication.

The DNR-only tag is `pi-dnr-v1.10.0-1`.
