#!/usr/bin/env python3
"""Warm the slow archive dependency using the pinned mock database digest."""
import hashlib
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile


def fixture(databases):
    for database in databases:
        with tarfile.open(database) as archive:
            for member in archive:
                if not member.name.startswith('jq-') or not member.name.endswith('/desc'):
                    continue
                fields = archive.extractfile(member).read().decode().splitlines()
                if fields[fields.index('%NAME%')+1] != 'jq':
                    continue
                name = fields[fields.index('%FILENAME%')+1]
                digest = fields[fields.index('%SHA256SUM%')+1]
                if not re.fullmatch(r'jq-[\w.+:-]+\.pkg\.tar\.(zst|xz)', name) or not re.fullmatch('[a-f0-9]{64}', digest):
                    raise ValueError('Invalid mock package identity')
                return name, digest
    raise ValueError('Missing jq in the pinned mock repositories')


def seed():
    name, digest = fixture(sorted(Path('testdata/db/sync').glob('*.db')))
    cache = Path('target/mock-pkg')
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as directory:
        path = Path(directory)/name
        subprocess.run(['curl', '--fail', '--location', '--silent', '--show-error',
                        '--connect-timeout', '15', '--max-time', '90', '--retry', '3', '--retry-all-errors',
                        '--output', path, 'https://archive.archlinux.org/packages/j/jq/'+name], check=True)
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError('Mock package does not match the pinned repository')
        path.replace(cache/name)
    print('Verified mock input:', name)


if __name__ == '__main__':
    seed()
