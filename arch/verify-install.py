#!/usr/bin/env python3
"""Select and verify the packages covered by pacman publication acceptance."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from repository import (ROOT, canonical, prepare_archive, previous_manifest, trust_policy,
                        verify_package, worker, write_json)

DROIDLOOM = {'droidloom-base', 'droidloom-gui', 'droidloom-image', 'droidloom-runtime'}
KEYRING = 'fansionia-keyring'


def selected_packages(current, previous, full=False):
    packages = current['packages']
    if (full or not previous or current['policy'] != previous['policy'] or
            previous['packages'].get(KEYRING) != packages.get(KEYRING)):
        return sorted(packages)
    selected = {name for name, record in packages.items() if previous['packages'].get(name) != record}
    if selected & DROIDLOOM:
        selected.update(packages.keys() & DROIDLOOM)
    return sorted(selected | {KEYRING})


def prepare(site, settings, snapshot, full):
    manifest = previous_manifest(site, snapshot)
    destination = site/'verification/worker.mjs'
    worker(site, settings, '', snapshot, 'active', destination)
    config = json.loads(destination.with_suffix('.json').read_text())
    state = json.loads((site/'mirror-state.json').read_text())
    assets = config['assets']
    packages = {}
    for record in manifest['packages']:
        path = '/'+settings['architecture']+'/'+record['filename']
        packages[record['name']] = [
            record, assets[path], assets[path+'.sig'], assets['/mirror'+path], assets['/mirror'+path+'.sig']]
    policy = hashlib.sha256(canonical([
        trust_policy(), (ROOT/'test-install.sh').read_text(), Path(__file__).read_text(),
    ])).hexdigest()
    acceptance = {'snapshot': snapshot, 'policy': policy, 'packages': packages}
    previous = state.get('accepted_install')
    if previous and (not state['successful'] or previous['snapshot'] != state['successful'][-1]):
        previous = None
    selected = selected_packages(acceptance, previous, full)
    write_json(site/'acceptance.json', acceptance)
    (site/'install-targets.txt').write_text(''.join(name+'\n' for name in selected))
    print(f'Install acceptance for {snapshot}: {", ".join(selected)}')
    return config


def rename_pairs(settings, previous, candidate):
    """Only exercise migrations actually crossing the last accepted snapshot."""
    for project in settings['projects']:
        old = project.get('previous_package')
        # The package keeps its name when its installed CLI changes.
        if project['id'] == 'orca-ade' and 'orca-ade' in previous and 'orca-ade' in candidate:
            if (previous['orca-ade'][0]['version'] == '1.4.326-1'
                    and candidate['orca-ade'][0]['version'] != '1.4.326-1'):
                old = 'orca-ade'
        if not old or old not in previous:
            continue
        new, = project['packages']
        if new not in candidate:
            continue
        old_record, new_record = previous[old][0], candidate[new][0]
        for name, record in [(old, old_record), (new, new_record)]:
            if record.get('upstream') or (record['name'], record['project'], record['repository']) != (
                    name, project['id'], project['repository']):
                raise ValueError('Unexpected migration source: '+name)
        yield old_record, new_record


def verify_upgrades(site, settings):
    from mirror import archived_urls
    state = json.loads((site/'mirror-state.json').read_text())
    accepted = state.get('accepted_install') or {}
    if accepted and (not state['successful'] or accepted['snapshot'] != state['successful'][-1]):
        raise ValueError('Stale previous installation receipt')
    before = accepted.get('packages', {})
    candidate = json.loads((site/'acceptance.json').read_text())
    if candidate['snapshot'] != os.environ['CANDIDATE']:
        raise ValueError('Wrong candidate installation receipt')
    after = candidate['packages']
    pairs = list(rename_pairs(settings, before, after))
    if not pairs:
        return
    with tempfile.TemporaryDirectory() as directory:
        archives = []
        for old, new in pairs:
            pinned = dict(old, **archived_urls(state, settings, old))
            archive = prepare_archive(pinned, directory)
            verify_package(old, archive, ROOT/'keys/fansionia.gpg', settings)
            archives.append(str(archive))
        subprocess.run(['pacman', '-U', '--noconfirm', *archives], check=True)
        subprocess.run(['pacman', '-Q', *[old['name'] for old, _ in pairs]], check=True)
        # Let pacman choose the upgrades and replacements without explicit package targets.
        if any(old['name'] == 'orca-ade' for old, _ in pairs):
            if not os.access('/usr/bin/orca-ide', os.X_OK):
                raise ValueError('Previous Orca CLI missing before upgrade')
        subprocess.run(['pacman', '-Syu', '--noconfirm'], check=True)
        installed = set(subprocess.check_output(['pacman', '-Q'], text=True).splitlines())
        for old, new in pairs:
            stale = old['name'] != new['name'] and any(p.startswith(old['name']+' ') for p in installed)
            if stale or new['name']+' '+new['version'] not in installed:
                raise ValueError('Failed pacman upgrade from '+old['name'])
            if new['name'] == 'orca-ade':
                if os.path.lexists('/usr/bin/orca-ide') or not os.access('/usr/bin/orca-cli', os.X_OK):
                    raise ValueError('Orca upgrade did not replace the CLI launcher')
                print('ORCA_CLI_RENAME_OK orca-ide -> orca-cli')
            subprocess.run(['pacman', '-Qk', new['name']], check=True)
            print('PACMAN_RENAME_OK', old['name'], old['version'], '->', new['name'], new['version'])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def verify_routes(site, settings, server, origin):
    config = json.loads((site/'verification/worker.json').read_text())
    manifest = previous_manifest(site, config['active'])
    prefix = '/mirror' if origin == 'mirror' else ''
    base = '/'+settings['architecture']+'/'
    expected = [prefix+'/'+name for name in manifest['files']]
    for record in manifest['packages']:
        path = prefix+base+record['filename']
        expected.extend([path, path+'.sig'])
    expected.append(prefix+'/keys/fansionia.asc')
    request = urllib.request.Request(server+prefix+'/status.json', headers={'Cache-Control': 'no-cache'})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                status = json.load(response)
            if all(status.get(key) == config.get(key) for key in ('active', 'phase', 'mirror')):
                break
        except OSError:
            if attempt == 4:
                raise
        time.sleep(2)
    else:
        raise ValueError('Install endpoint is not serving the requested active snapshot')

    def check(path):
        target = config['assets'][path]
        request = urllib.request.Request(server+urllib.parse.quote(path, safe='/'), method='HEAD',
                                         headers={'Cache-Control': 'no-cache'})
        try:
            with urllib.request.build_opener(NoRedirect).open(request, timeout=15):
                pass
        except urllib.error.HTTPError as error:
            with error:
                if error.code == 302 and error.headers.get('Location') == target:
                    return
        raise ValueError('Unexpected install redirect for '+path)

    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(check, expected))
    print(f'Verified {len(expected)} {origin} redirects in {time.monotonic()-started:.1f}s')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['prepare', 'routes', 'upgrades'])
    parser.add_argument('--site', type=Path, default=Path('.work/pacman-site'))
    parser.add_argument('--snapshot')
    parser.add_argument('--full', action='store_true')
    parser.add_argument('--server')
    parser.add_argument('--origin', choices=['primary', 'mirror'])
    args = parser.parse_args()
    settings = json.loads((ROOT/'sources.json').read_text())
    if args.command == 'prepare':
        prepare(args.site, settings, args.snapshot, args.full)
    elif args.command == 'upgrades':
        if os.environ.get('CI') != 'true' or not os.environ.get('CANDIDATE'):
            parser.error('Upgrade tests require an isolated candidate installation')
        verify_upgrades(args.site, settings)
    else:
        verify_routes(args.site, settings, args.server, args.origin)


if __name__ == '__main__':
    main()
