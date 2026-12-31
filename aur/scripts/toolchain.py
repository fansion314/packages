"""Identify the rolling Arch image, repositories and installed toolchain."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
from urllib.request import Request, urlopen

from sync import sha256_file

IMAGE = 'ghcr.io/archlinux/archlinux'
ROLLING_IMAGE = f'{IMAGE}:base-devel'
REGISTRY = 'https://ghcr.io'
MIRROR = 'https://geo.mirror.pkgbuild.com'
REPOSITORIES = ('core', 'extra')
DIGEST = re.compile(r'[a-f0-9]{64}')
MANIFEST_TYPES = ', '.join((
    'application/vnd.oci.image.index.v1+json',
    'application/vnd.oci.image.manifest.v1+json',
    'application/vnd.docker.distribution.manifest.list.v2+json',
    'application/vnd.docker.distribution.manifest.v2+json',
))


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def resolve_image():
    with urlopen(f'{REGISTRY}/token?service=ghcr.io&scope=repository:archlinux/archlinux:pull', timeout=10) as response:
        token = json.load(response)['token']
    request = Request(f'{REGISTRY}/v2/archlinux/archlinux/manifests/base-devel', headers={
        'Accept': MANIFEST_TYPES, 'Authorization': f'Bearer {token}',
    })
    with urlopen(request, timeout=10) as response:
        limit = 1024 * 1024
        manifest = response.read(limit + 1)
        digest = 'sha256:' + hashlib.sha256(manifest).hexdigest()
        if not manifest or len(manifest) > limit or response.headers.get('Docker-Content-Digest') != digest:
            raise ValueError('GHCR manifest content does not match its reported digest')
    return f'{IMAGE}@{digest}'


def installed_index(data, names):
    """Ignore unrelated updates in the rolling repos. Retain every installed
    package's entire signed-package record, including its dependency metadata.
    No files from the downloaded index are extracted to disk or executed.
    """
    selected = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:*') as database:
            for member in database:
                if not member.name.endswith('/desc'):
                    continue
                # Arch pkgver and pkgrel contain no hyphens.
                name = member.name.split('/')[0].rsplit('-', 2)[0]
                if name not in names:
                    continue
                if name in selected or not member.isfile() or member.size > 1024*1024:
                    raise ValueError('Invalid package description in Arch index')
                selected[name] = hashlib.sha256(database.extractfile(member).read()).hexdigest()
    except tarfile.TarError as exc:
        raise ValueError('Cannot read Arch repository index') from exc
    if not selected:
        raise ValueError('No builder packages in Arch repository index')
    return fingerprint(selected)


def rolling_databases(packages):
    # Hash the small repository indexes served over HTTPS by the official
    # Arch mirror. The native run records the DB bytes used by pacman locally.
    names = set(packages.split(','))
    databases = {}
    for repo in REPOSITORIES:
        url = f'{MIRROR}/{repo}/os/x86_64/{repo}.db'
        database = subprocess.check_output(['curl', '--fail', '--silent', '--show-error',
                                            '--connect-timeout', '10', '--max-time', '30',
                                            '--max-filesize', str(20 * 1024 * 1024), url])
        if not database:
            raise ValueError(f'Empty Arch repository database: {repo}')
        databases[repo] = installed_index(database, names)
    return fingerprint(databases)


def native_toolchain():
    env = {**os.environ, 'LC_ALL': 'C'}
    packages = subprocess.check_output(['pacman', '-Q'], env=env, text=True).splitlines()
    repositories = subprocess.check_output(['pacman-conf', '--repo-list'], text=True).splitlines()
    names = {line.split()[0] for line in packages}
    databases = {repo: installed_index((Path('/var/lib/pacman/sync')/f'{repo}.db').read_bytes(), names)
                 for repo in repositories}
    configs = [Path('/etc/makepkg.conf'), Path('/etc/pacman.conf'), *Path('/etc/makepkg.conf.d').glob('*.conf')]
    programs = [Path('/usr/bin')/name for name in ('bash', 'makepkg', 'pacman', 'vercmp')]
    installed = fingerprint([sorted(packages), {str(path): sha256_file(path) for path in [*configs, *programs]}])
    return installed, fingerprint(databases), ','.join(sorted(names))


if __name__ == '__main__':
    print(*native_toolchain())
