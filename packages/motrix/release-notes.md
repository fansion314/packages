## Motrix 2.5.2 upgrade notes

Motrix refreshes the running engine's cached DNS after a network or resolver
change. New Task can preview supported video pages and offers setup guidance
when the optional yt-dlp tool is unavailable. See the [upstream release
notes](https://github.com/agalwood/Motrix/releases/tag/v2.5.2) and
[media download guide](https://github.com/agalwood/Motrix/blob/v2.5.2/docs/ytdlp-media-downloads.md).

This package uses system Electron and bundles the pinned Motrix aria2
1.37.0-motrix.27 engine. Native modules are rebuilt and tested against the
system Electron installed in the Arch build environment; its actual version is
recorded in build-info.json. No Electron runtime is bundled.

Back up your profile and download files before upgrading. The bundled engine
uses SQLite schema 6. When upgrading an older engine database, retain its
complete pre-upgrade backup: older engines cannot open schema 6. Stop all
engines before restoring a verified backup to a separate path for a downgrade.
Do not reset or delete the upgraded database as a substitute for recovery.

Users migrating from Motrix v1 should follow the
[upstream migration guide](https://github.com/agalwood/Motrix/blob/v2.5.2/docs/legacy-migration.md)
and retain their original profile and engine database backups.
