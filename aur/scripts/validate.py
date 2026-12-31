#!/usr/bin/env python3
"""Validate recipe metadata, and package selected binaries without installing them."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from sync import ROOT, awaiting_first_release, download_path, metadata, sha256_file, source_name, version

PI_BINARY = 'pi-dnr-bin'
PI_SMOKE_DEPS = frozenset({'dnr-bin', 'dnc-bin'})


def command(*args, **kwargs):
    return subprocess.check_output(args, text=True, **kwargs)


def validate_recipe(path):
    subprocess.run(['bash', '-n', 'PKGBUILD'], cwd=path, check=True)
    work = ROOT/'.cache/metadata'/path.name
    if work.exists():
        shutil.rmtree(work)
    shutil.copytree(path, work)
    generated = metadata(command('makepkg', '--printsrcinfo', cwd=work))
    recorded = metadata((path/'.SRCINFO').read_text())
    if generated != recorded:
        raise ValueError(f'{path.name}: PKGBUILD and .SRCINFO disagree')
    previous = subprocess.run(['git', 'show', f'HEAD:aur/packages/{path.name}/.SRCINFO'], cwd=ROOT,
                              capture_output=True, text=True)
    if previous.returncode == 0:
        comparison = command('vercmp', version(recorded), version(metadata(previous.stdout))).strip()
        if int(comparison) < 0:
            raise ValueError(f'{path.name}: refusing version downgrade')
    for key in ['source', 'source_x86_64']:
        for entry in recorded.get(key, []):
            filename, url = source_name(entry)
            if '://' not in url and not (path/filename).is_file():
                raise ValueError(f'{path.name}: missing local source {filename}')
    print(f'METADATA_OK {path.name} {version(recorded)}', flush=True)


def pinned_downloads(meta):
    for key in ['source', 'source_x86_64']:
        sums = meta.get(key.replace('source', 'sha256sums', 1), [])
        for entry, digest in zip(meta.get(key, []), sums):
            filename, url = source_name(entry)
            if '://' in url and re.fullmatch(r'[a-f0-9]{64}', digest):
                yield filename, digest


def stage_downloads(meta, work):
    for filename, digest in pinned_downloads(meta):
        cached = download_path(ROOT, digest)
        if cached.is_file():
            target = work/filename
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(cached, target)


def retain_downloads(meta, work):
    # Frozen packages and toolchain-triggered rebuilds can download directly
    # through makepkg. Keep verified bytes available if CI retries this sync.
    for filename, digest in pinned_downloads(meta):
        downloaded = work/filename
        cached = download_path(ROOT, digest)
        if not cached.exists() and not downloaded.is_symlink() and downloaded.is_file():
            if sha256_file(downloaded) == digest:
                cached.parent.mkdir(parents=True, exist_ok=True)
                downloaded.replace(cached)


def package_binary(path):
    # Never build into the versioned recipe directory, nor reuse an old pkg/ tree.
    work = ROOT/'.cache/build'/path.name
    if work.exists():
        shutil.rmtree(work)
    shutil.copytree(path, work)
    meta = metadata((path/'.SRCINFO').read_text())
    stage_downloads(meta, work)
    subprocess.run(['makepkg', '--force', '--nodeps', '--noconfirm'], cwd=work, check=True)
    packages = [Path(name) for name in command('makepkg', '--packagelist', cwd=work).splitlines() if Path(name).is_file()]
    if len(packages) != 1:
        raise ValueError(f'{path.name}: expected exactly one binary package, got {packages}')
    package = packages[0]
    info = metadata(command('bsdtar', '-xOf', str(package), '.PKGINFO'))
    if info['pkgname'] != [path.name] or info['arch'] != ['x86_64']:
        raise ValueError(f'{path.name}: wrong output identity')
    expected = meta['pkgver'][0] + '-' + meta['pkgrel'][0]
    if meta.get('epoch', ['0'])[0] != '0':
        expected = meta['epoch'][0] + ':' + expected
    if info['pkgver'] != [expected]:
        raise ValueError(f'{path.name}: wrong output version')
    entries = command('bsdtar', '-tf', str(package)).splitlines()
    if not any(entry.startswith(('usr/', 'opt/')) for entry in entries):
        raise ValueError(f'{path.name}: empty application payload')
    retain_downloads(meta, work)
    print(f'PACKAGE_OK {package.name}', flush=True)
    return package


def pi_smoke_controls(projects, root):
    owners = [{
        'id': project['id'],
        'repository': project.get('repository'),
        'maintenance': project.get('maintenance'),
        'packages': {name: project['packages'][name] for name in PI_SMOKE_DEPS & project['packages'].keys()},
    } for project in projects if PI_SMOKE_DEPS & project['packages'].keys()]
    state_path = root/'state/dnr.json'
    try:
        state = json.loads(state_path.read_text()) if not state_path.is_symlink() else {}
    except (FileNotFoundError, ValueError):
        state = {}
    if not isinstance(state, dict) or not isinstance(state.get('packages'), dict):
        state = {}
    return {'owners': owners, 'repository': state.get('repository'),
            'records': {name: state.get('packages', {}).get(name) for name in PI_SMOKE_DEPS}}


def validate_pi_smoke_dependencies(projects, root):
    controls = pi_smoke_controls(projects, root)
    repository = controls['repository']
    owners = controls['owners']
    if (len(owners) != 1 or owners[0]['id'] != 'dnr' or owners[0]['maintenance'] is not True
            or not repository or owners[0]['repository'] != repository or owners[0]['packages'].keys() != PI_SMOKE_DEPS):
        raise ValueError('Pi smoke requires DNR and DNC from the declared frozen DNR project')

    for name in sorted(PI_SMOKE_DEPS):
        path = root/'packages'/name
        record = controls['records'][name]
        if not isinstance(record, dict) or path.is_symlink() or not path.is_dir():
            raise ValueError(f'{name}: missing frozen Pi smoke dependency')
        files = {}
        for file in path.rglob('*'):
            if file.is_symlink() or not (file.is_dir() or file.is_file()):
                raise ValueError(f'{name}: unsafe frozen recipe entry: {file}')
            if file.is_file():
                files[file.relative_to(path).as_posix()] = sha256_file(file)
        if not {'PKGBUILD', '.SRCINFO'} <= files.keys() or files != record.get('files'):
            raise ValueError(f'{name}: Pi smoke recipe differs from frozen state')
        meta = metadata((path/'.SRCINFO').read_text())
        if (meta['pkgbase'] != [name] or meta['pkgname'] != [name] or meta['arch'] != ['x86_64']
                or version(meta) != record.get('version')):
            raise ValueError(f'{name}: Pi smoke recipe identity differs from frozen state')
        validate_frozen_sources(name, meta, repository, record.get('assets', []))


def validate_frozen_sources(name, meta, repository, assets):
    pinned = {}
    for key, checksums in [('source', 'sha256sums'), ('source_x86_64', 'sha256sums_x86_64')]:
        sums = meta.get(checksums, [])
        sources = meta.get(key, [])
        if len(sources) != len(sums):
            raise ValueError(f'{name}: Pi smoke requires a SHA-256 for each frozen source')
        for entry, digest in zip(sources, sums):
            _, url = source_name(entry)
            if '://' not in url:
                continue
            if (not url.startswith(f'https://github.com/{repository}/releases/download/')
                    or not re.fullmatch(r'[a-f0-9]{64}', digest)):
                raise ValueError(f'{name}: unpinned or foreign Pi smoke source: {url}')
            if url in pinned:
                raise ValueError(f'{name}: duplicate Pi smoke source: {url}')
            pinned[url] = digest
    frozen = {asset['url']: asset['sha256'] for asset in assets}
    # The historical DNC record omits its checksum companion, whose digest is
    # nevertheless pinned by the frozen .SRCINFO and verified by makepkg.
    if (not any(url.endswith('.pkg.tar.zst') for url in frozen) or len(frozen) != len(assets)
            or not frozen.items() <= pinned.items()
            or any(not url.endswith('.sha256') or url.removesuffix('.sha256') not in frozen
                   for url in pinned.keys() - frozen.keys())):
        raise ValueError(f'{name}: Pi smoke binaries differ from frozen release assets')


def smoke(packages):
    if not PI_SMOKE_DEPS <= packages.keys():
        if PI_BINARY in packages:
            raise ValueError('Pi smoke requires prepared dnr-bin and dnc-bin')
        return
    stage = ROOT/'.cache/tool-smoke'
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir()
    for name in ('dnr-bin', 'dnc-bin'):
        subprocess.run(['bsdtar', '-xf', str(packages[name]), '-C', str(stage)], check=True)
    dnr, dnc = stage/'usr/bin/dnr', stage/'usr/bin/dnc'
    subprocess.run([str(dnr), '--version'], check=True)
    subprocess.run([str(dnc), '--version'], check=True)
    app = stage/'app'
    app.mkdir()
    (app/'main.ts').write_text('const value: string = "AUR_RUNTIME_OK"; console.log(value);\n')
    subprocess.run([str(dnc), str(app), '--entry', 'main.ts', '-o', str(stage/'test.dnp')], check=True)
    if command(str(dnr), str(stage/'test.dnp')).strip() != 'AUR_RUNTIME_OK':
        raise ValueError('DNR/DNC smoke returned unexpected output')
    if PI_BINARY in packages:
        subprocess.run(['bsdtar', '-xf', str(packages[PI_BINARY]), '-C', str(stage)], check=True)
        subprocess.run([str(dnr), str(stage/'usr/lib/pi/pi.dnp'), '--version'],
                       env={**os.environ, 'PI_OFFLINE': '1', 'PI_TELEMETRY': '0', 'PI_CODING_AGENT_DIR': str(stage/'pi-config')}, check=True)
    print('DNR_DNC_PI_SMOKE_OK', flush=True)


def inventory(projects, root, project_id=None):
    projects = [p for p in projects if not awaiting_first_release(p, root)]
    configured = {name for p in projects for name in p['packages']}
    actual = {p.name for p in (root/'packages').glob('*') if (p/'PKGBUILD').is_file()}
    selected = {name for p in projects if not project_id or p['id'] == project_id for name in p['packages']}
    return configured, actual, selected


def main():
    projects = json.loads((ROOT/'sources.json').read_text())['projects']
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--build-bins', action='store_true')
    scope.add_argument('--build-bin', action='append', default=[])
    parser.add_argument('--changed-only', action='store_true')
    parser.add_argument('--project', choices=[p['id'] for p in projects])
    args = parser.parse_args()
    if sys.platform != 'linux' or os.geteuid() == 0:
        parser.error('Run as an unprivileged user in Arch Linux x86_64')
    configured, actual, selected = inventory(projects, ROOT, args.project)
    if (not args.project and configured != actual) or (args.project and not selected <= actual):
        raise ValueError('Package inventory differs from sources.json')
    binaries = set(args.build_bin)
    selected_bins = {name for name in selected if name.endswith('-bin')}
    if not binaries <= selected_bins:
        raise ValueError('Binary validation plan differs from the selected inventory')
    if args.build_bins:
        changed_file = ROOT/'.cache/changed.json'
        changed = set(json.loads(changed_file.read_text())) if args.changed_only else configured
        binaries = selected_bins & changed
    if PI_BINARY in binaries:
        validate_pi_smoke_dependencies(projects, ROOT)
        binaries |= PI_SMOKE_DEPS
    packages = {}
    for name in sorted(selected | binaries):
        path = ROOT/'packages'/name
        validate_recipe(path)
        if name in binaries:
            packages[name] = package_binary(path)
    smoke(packages)


if __name__ == '__main__':
    main()
