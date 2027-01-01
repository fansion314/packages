#!/usr/bin/env python3
"""Hand off one verified CNB archive from the last public origin switch."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import mirror

PROJECT = mirror.sync.ACTIVE_PROJECT
FORMULA = 'fansionia/tap/'+PROJECT


def archive_identity(tap):
    if mirror.git(tap, 'remote', 'get-url', 'origin') != mirror.REMOTE:
        raise ValueError('Unexpected tap remote')
    record = mirror.snapshot_record(tap, f'homebrew/releases/{PROJECT}.json')
    upstream = {key: value for key, value in record.items() if key != 'upstream_url'}
    upstream['url'] = record['upstream_url']
    info = mirror.validate_info(PROJECT, upstream)
    url = mirror.sync.cnb_url(PROJECT, info)
    relative, recipe = mirror.sync.render(PROJECT, info, source='cnb')
    if record['url'] != url or not mirror.exact_files(tap, {relative: recipe}):
        raise ValueError(f'Unexpected public {PROJECT} recipe')
    return {'url': url, 'sha256': info['sha256'], 'commit': mirror.git(tap, 'rev-parse', 'HEAD')}


def cache_path(cache):
    location = Path(subprocess.check_output(
        ['brew', '--cache', '--formula', '--build-from-source', FORMULA], text=True).strip())
    if not location.is_absolute() or not location.resolve().is_relative_to(cache.resolve()):
        raise ValueError('Homebrew archive path is outside the isolated cache')
    return location


def capture(tap, cache, receipt):
    identity = archive_identity(tap)
    source = cache_path(cache).resolve(strict=True)
    if mirror.digest(source) != identity['sha256']:
        raise ValueError('Unexpected switched archive digest')
    mirror.write_json(receipt, {'archive': str(source), 'identity': identity})


def seed(tap, cache, receipt):
    if not receipt.is_file():
        return False
    handoff = json.loads(receipt.read_text())
    identity = archive_identity(tap)
    source = Path(handoff['archive']).resolve(strict=True)
    if (handoff['identity'] != identity or not source.is_relative_to(receipt.parent.resolve())
            or source.is_relative_to(cache.resolve())):
        return False
    destination = cache_path(cache)
    if destination.exists():
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent) as candidate:
        shutil.copyfile(source, candidate.name)
        if mirror.digest(candidate.name) != identity['sha256']:
            return False
        # Publish the archive only after validation. The temporary path is still
        # owned by the context manager, so link the validated file into place.
        os.link(candidate.name, destination)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['capture', 'seed'])
    parser.add_argument('tap', type=Path)
    args = parser.parse_args()
    cache = Path(os.environ['HOMEBREW_CACHE'])
    receipt = Path(os.environ['RUNNER_TEMP'])/'homebrew-cnb-switch-archive.json'
    try:
        if args.action == 'capture':
            receipt.unlink(missing_ok=True)
            capture(args.tap, cache, receipt)
        elif seed(args.tap, cache, receipt):
            print(f'Reused the verified {PROJECT} archive from the final public CNB switch.')
    except (OSError, ValueError, LookupError, TypeError, subprocess.SubprocessError):
        print('Archive handoff unavailable. Public installation uses its isolated download cache.')


if __name__ == '__main__':
    main()
