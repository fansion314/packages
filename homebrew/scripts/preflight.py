#!/usr/bin/env python3
"""Check whether the current Homebrew distribution is already accepted at both origins."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

import mirror


def has_retired_files(root):
    return any((root/path).exists() or (root/path).is_symlink() for path in mirror.RETIRED)


def primary_current(root, records):
    recipes = dict(mirror.sync.render(project, record) for project, record in records.items())
    receipt = 'homebrew/verification.json'
    if (not mirror.exact_files(root, recipes) or has_retired_files(root)
            or not mirror.sync.regular_file(root, receipt)):
        return False
    if mirror.sync.accepted_projects(root/receipt) != mirror.sync.validation_inputs(root):
        return False
    for project in mirror.sync.PROJECTS.keys() - mirror.sync.MAINTENANCE:
        current = records[project]
        if mirror.sync.release_record(project, current, require_asset_digest=True) != current:
            return False
    return True


def mirror_current(root, records):
    files = mirror.managed_files(records)
    if not mirror.exact_files(root, files) or has_retired_files(root):
        return False
    provenance = mirror.snapshot_record(root, mirror.PROVENANCE)
    accepted = mirror.snapshot_record(root, mirror.ACCEPTANCE)
    return (mirror.accepted_snapshot(provenance, accepted, mirror.content_identity(files), mirror.recipe_inputs(records))
            and mirror.current_objects(provenance.get('objects'), records))


def current_distribution(source, full=False):
    if full:
        print('The requested full verification requires macOS.')
        return False
    try:
        records = mirror.source_records(source)
        if not primary_current(source, records):
            print('GitHub Homebrew content or acceptance needs macOS verification.')
            return False
    except (OSError, ValueError, LookupError, TypeError, subprocess.SubprocessError):
        print('GitHub Homebrew preflight could not verify the current distribution.')
        return False

    # Fetch public main anonymously into a disposable directory.
    env = {**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_ASKPASS': '/usr/bin/false', 'GIT_TERMINAL_PROMPT': '0'}
    for name in ('CNB_MIRROR_TOKEN', 'GH_TOKEN', 'GITHUB_TOKEN'):
        env.pop(name, None)
    try:
        with tempfile.TemporaryDirectory(prefix='homebrew-preflight-') as temporary:
            output = Path(temporary)/'cnb'
            subprocess.run(['git', '-c', 'credential.helper=', '-c', 'core.hooksPath=/dev/null',
                            'clone', '--depth', '1', '--single-branch', '--branch', 'main',
                            '--', mirror.REMOTE, str(output)],
                           check=True, capture_output=True, env=env, timeout=45)
            if not mirror_current(output, records):
                print('CNB Homebrew content or public acceptance needs macOS verification.')
                return False
    except (OSError, ValueError, LookupError, TypeError, subprocess.SubprocessError):
        print('CNB Homebrew preflight could not verify the current distribution.')
        return False

    print('Both Homebrew origins match the current accepted distribution.')
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', choices=['', 'mihomomo'], default='')
    parser.add_argument('--full', action='store_true')
    args = parser.parse_args()
    current = current_distribution(mirror.ROOT, full=args.full)
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as stream:
            stream.write(f'current={str(current).lower()}\n')


if __name__ == '__main__':
    main()
