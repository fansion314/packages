## Motrix 2.6.0 upgrade notes

Motrix keeps completed task records when their output paths go missing and
restores their completed status when the paths return. Magnet batches keep file
selections as metadata resolves, and engine startup adapts its RPC deadline to
the session workload. See the [upstream release
notes](https://github.com/agalwood/Motrix/releases/tag/v2.6.0) and
[media download guide](https://github.com/agalwood/Motrix/blob/v2.6.0/docs/ytdlp-media-downloads.md).

This package uses system Electron and bundles the pinned Motrix aria2
1.37.0-motrix.28 engine. Native modules are rebuilt and tested against the
system Electron installed in the Arch build environment; its actual version is
recorded in build-info.json. No Electron runtime is bundled.

Back up your profile and download files before upgrading. The bundled engine
uses SQLite schema 6. When upgrading an older engine database, retain its
complete pre-upgrade backup: older engines cannot open schema 6. Stop all
engines before restoring a verified backup to a separate path for a downgrade.
Do not reset or delete the upgraded database as a substitute for recovery.

Users migrating from Motrix v1 should follow the
[upstream migration guide](https://github.com/agalwood/Motrix/blob/v2.6.0/docs/legacy-migration.md)
and retain their original profile and engine database backups.
