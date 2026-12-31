#!/usr/bin/env python3
"""Compare actual pacman, local-build and binary recipe output on Arch CI."""
from collections import defaultdict
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tarfile

from package import manifest, project_extension


def inspect_package(path, name, version, runtime='system-electron', validate_runtime=None):
    fields = defaultdict(list)
    payload = {}
    with subprocess.Popen(['zstd', '-dc', str(path)], stdout=subprocess.PIPE) as process:
        with tarfile.open(fileobj=process.stdout, mode='r|') as tar:
            for entry in tar:
                if entry.name == '.PKGINFO':
                    for line in tar.extractfile(entry).read().decode().splitlines():
                        if ' = ' in line and not line.startswith('#'):
                            key, value = line.split(' = ', 1)
                            fields[key].append(value)
                    continue
                if entry.name in ('.MTREE', '.BUILDINFO'):
                    continue
                filename = entry.name.replace('usr/share/licenses/'+name+'/', 'usr/share/licenses/APP/')
                if entry.isdir():
                    continue
                if not filename.startswith('usr/') or filename in payload:
                    raise ValueError(f'Unexpected archive member: {filename}')
                if entry.isfile():
                    content = hashlib.file_digest(tar.extractfile(entry), 'sha256').hexdigest()
                elif entry.issym() or entry.islnk():
                    content = entry.linkname
                else:
                    raise ValueError(f'Unexpected archive entry type: {filename}')
                payload[filename] = (entry.type, entry.mode, content)
        # tarfile stops at the first end marker. Drain padding before waiting for zstd.
        while process.stdout.read(65536):
            pass
        if process.wait():
            raise ValueError('Could not decompress '+str(path))
    dependencies = {re.split(r'[<>=]', d, maxsplit=1)[0] for d in fields['depend']}
    valid_runtime = (runtime == 'system-electron' and 'electron' in fields['depend']) or (
        runtime == 'native-rust' and 'electron' not in dependencies)
    if validate_runtime:
        valid_runtime = valid_runtime and validate_runtime(dependencies)
    if (fields['pkgname'] != [name] or fields['pkgver'] != [version] or
            fields['arch'] != ['x86_64'] or not valid_runtime or not payload):
        raise ValueError('Wrong package identity, runtime or empty payload: '+str(path))
    return fields, payload


def verify(project, archive, directory, aur):
    info = manifest(project)
    short, source = info['package'], info['aur_package']
    version = info['version'].replace('-', '')+'-'+str(info['pkgrel'])
    binary = source+'-bin'
    paths = {short: Path(archive), source: Path(directory)/f'{source}-{version}-x86_64.pkg.tar.zst',
             binary: Path(aur)/binary/f'{binary}-{version}-x86_64.pkg.tar.zst'}
    baseline = None
    validate_runtime = project_extension(project, 'validate_variant_runtime')
    for name, path in paths.items():
        fields, payload = inspect_package(path, name, version, info.get('runtime', 'system-electron'), validate_runtime)
        expected = {source+'='+v for v in info.get('legacy_versions', [])} if name == short else set()
        conflicts = set(paths).difference([name]) | set(info['conflicts'])
        if set(fields['replaces']) != expected or set(fields['conflict']) != conflicts:
            raise ValueError(f'Incorrect conflicts or replacement metadata: {name}')
        provides = {n+'='+info['version'].replace('-', '') for n in
                    {short, source, *info.get('aliases', [])} if n != name}
        if set(fields['provides']) != provides:
            raise ValueError(f'Incorrect provides metadata: {name}')
        dependencies = {k: sorted(fields[k]) for k in ('depend', 'optdepend', 'license')}
        if baseline is None:
            baseline = (payload, dependencies)
        elif (payload, dependencies) != baseline:
            changed = [k for k in sorted(payload.keys() | baseline[0].keys())
                       if payload.get(k) != baseline[0].get(k)]
            raise ValueError(f'{name} differs from {short}: files={changed[:20]}, '
                             f'metadata={dependencies} vs {baseline[1]}')
    print(f'PACKAGE_VARIANTS_OK {" ".join(paths)} {version} ({len(baseline[0])} files each)')


if __name__ == '__main__':
    verify(*sys.argv[1:])
