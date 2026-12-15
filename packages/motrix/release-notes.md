## Motrix 2.6.1 upgrade notes

This security update applies to the Motrix desktop app that receives downloads
from paired tools. On Desktop, paired CLI and agent downloads must use the
existing default folder in Settings → Downloads and supply a single filename
if they name a download. A local CLI using the machine owner's credential can
still choose a different folder. Upgrade the desktop app to receive the fix.
See the [upstream release notes](https://github.com/agalwood/Motrix/releases/tag/v2.6.1)
for details.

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
[upstream migration guide](https://github.com/agalwood/Motrix/blob/v2.6.1/docs/legacy-migration.md)
and retain their original profile and engine database backups.
