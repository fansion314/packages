#!/usr/bin/env python3
"""Prepare the upstream AUR Microsoft Edge recipe for the Fansionia pacman build."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

AUR_REPOSITORY = 'https://aur.archlinux.org/microsoft-edge-stable-bin.git'
UPSTREAM_PACKAGE = 'microsoft-edge-stable-bin'
PACKAGE = 'microsoft-edge'


def command(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def metadata(srcinfo):
    values = {}
    for line in srcinfo.splitlines():
        if ' = ' in line:
            key, value = line.strip().split(' = ', 1)
            values.setdefault(key, []).append(value)
    return values


def rewrite_pkgbuild(text):
    pattern = rf'(?m)^pkgname={re.escape(UPSTREAM_PACKAGE)}$'
    text, count = re.subn(pattern, f'pkgname={PACKAGE}', text)
    if count != 1:
        raise ValueError('Unexpected upstream pkgname declaration')
    text += ("\n# Fansionia pacman identity migration from the upstream AUR recipe.\n"
             "conflicts+=(\"microsoft-edge-stable-bin\")\n"
             "replaces+=(\"microsoft-edge-stable-bin\")\n")
    return text


def rewrite_srcinfo(text):
    lines = []
    package_fields = 0
    for line in text.splitlines():
        if line in (f'pkgbase = {UPSTREAM_PACKAGE}', f'pkgname = {UPSTREAM_PACKAGE}'):
            line = line.replace(UPSTREAM_PACKAGE, PACKAGE)
            package_fields += 1
        lines.append(line)
    if package_fields != 2:
        raise ValueError('Unexpected upstream .SRCINFO identity')
    lines.extend(['\tconflicts = microsoft-edge-stable-bin',
                  '\treplaces = microsoft-edge-stable-bin'])
    return '\n'.join(lines) + '\n'


def prepare(destination):
    destination = Path(destination).resolve()
    if destination.exists():
        raise ValueError('Destination already exists')
    with tempfile.TemporaryDirectory(prefix='fansionia-edge-') as temporary:
        checkout = Path(temporary)/'aur'
        subprocess.run(['git', 'clone', '--quiet', AUR_REPOSITORY, str(checkout)], check=True)
        commit = command('git', 'rev-parse', 'HEAD', cwd=checkout)
        srcinfo = (checkout/'.SRCINFO').read_text()
        values = metadata(srcinfo)
        if values.get('pkgbase') != [UPSTREAM_PACKAGE] or values.get('pkgname') != [UPSTREAM_PACKAGE]:
            raise ValueError('Unexpected upstream Edge package identity')
        if not re.fullmatch(r'[0-9]+(?:\.[0-9]+){3}', values['pkgver'][0]):
            raise ValueError('Microsoft Edge must use a four-part numeric version')
        shutil.copytree(checkout, destination)
    (destination/'PKGBUILD').write_text(rewrite_pkgbuild((destination/'PKGBUILD').read_text()))
    (destination/'.SRCINFO').write_text(rewrite_srcinfo((destination/'.SRCINFO').read_text()))
    result = {'aur_commit': commit, 'pkgver': values['pkgver'][0], 'pkgrel': values['pkgrel'][0],
              'package': PACKAGE, 'recipe_sha256': digest(destination/'PKGBUILD')}
    (destination/'.fansionia-edge.json').write_text(json.dumps(result, indent=2, sort_keys=True)+'\n')
    print(json.dumps(result, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination')
    args = parser.parse_args()
    prepare(args.destination)


if __name__ == '__main__':
    main()
