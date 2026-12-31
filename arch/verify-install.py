#!/usr/bin/env python3
"""Select and verify the packages covered by pacman publication acceptance."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import errno
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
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


def install_fingerprints(settings, packages, root=ROOT):
    common = [root/name for name in ['test-install.sh', 'verify-install.py', 'worker.mjs', 'serve.mjs',
                                     'keys/fingerprint.txt', 'keys/fansionia.asc']]
    common.append(root.parent/'.github/workflows/publish-pacman.yml')
    endpoints = [settings[key] for key in ['repository', 'architecture', 'public_url', 'pages_url']]
    global_policy = hashlib.sha256(canonical([
        trust_policy(), endpoints, settings['mirror']['repository'],
        [hashlib.sha256(path.read_bytes()).hexdigest() for path in common],
    ])).hexdigest()
    memberships = {}
    for project in settings['projects']:
        previous = project.get('previous_package')
        for name in project['packages']:
            memberships[name] = [project['id'], project['repository'], previous]
        if previous:
            memberships[previous] = [project['id'], project['repository'], project['packages']]
    package_policy = {}
    for name in packages:
        if not re.fullmatch(r'[A-Za-z0-9_@+][A-Za-z0-9_@+.-]*', name):
            raise ValueError('Invalid package name in installation policy')
        path = root/'install-checks'/f'{name}.sh'
        smoke = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        membership = memberships.get(name)
        if smoke is not None or membership is not None:
            package_policy[name] = hashlib.sha256(canonical([membership, smoke])).hexdigest()
    return global_policy, package_policy


def selected_packages(current, previous, full=False):
    packages = current['packages']
    package_policy = current.get('package_policy', {})
    previous_policy = previous.get('package_policy', {}) if previous else {}
    if (full or not previous or current['policy'] != previous['policy'] or
            previous['packages'].get(KEYRING) != packages.get(KEYRING) or
            previous_policy.get(KEYRING) != package_policy.get(KEYRING)):
        return sorted(packages)
    selected = {name for name, record in packages.items() if previous['packages'].get(name) != record}
    selected.update(name for name in packages if previous_policy.get(name) != package_policy.get(name))
    if selected & DROIDLOOM:
        selected.update(packages.keys() & DROIDLOOM)
    return sorted(selected | {KEYRING})


def accepted_install(state):
    previous = state.get('accepted_install')
    if previous and state['successful'] and previous['snapshot'] == state['successful'][-1]:
        return previous
    return None


def policy_changed(settings, state, snapshot):
    previous = accepted_install(state)
    if not previous or previous['snapshot'] != snapshot:
        return True
    policy, package_policy = install_fingerprints(settings, previous['packages'])
    return (policy, package_policy) != (previous['policy'], previous.get('package_policy', {}))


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
    policy, package_policy = install_fingerprints(settings, packages)
    acceptance = {'snapshot': snapshot, 'policy': policy, 'package_policy': package_policy, 'packages': packages}
    selected = selected_packages(acceptance, accepted_install(state), full)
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


RETRY_DELAYS = (1, 2, 4, 8)
TRANSIENT_HTTP = {408, 429, 500, 502, 503, 504}
TRANSIENT_ERRNO = {errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ETIMEDOUT}


class RetryRoute(Exception):
    """A verified stale response or a transient failure with a safe diagnostic."""


def transient_network(error):
    if isinstance(error, urllib.error.URLError):
        error = error.reason
    if isinstance(error, socket.gaierror):
        return error.errno == socket.EAI_AGAIN
    return (isinstance(error, (TimeoutError, ConnectionError, http.client.IncompleteRead)) or
            isinstance(error, OSError) and error.errno in TRANSIENT_ERRNO)


def retry_route(request, label):
    for attempt in range(len(RETRY_DELAYS)+1):
        try:
            return request()
        except RetryRoute as error:
            reason = str(error)
        except urllib.error.HTTPError as error:
            error.close()
            if error.code not in TRANSIENT_HTTP:
                raise ValueError(f'{label}: unexpected HTTP {error.code}') from None
            reason = f'transient HTTP {error.code}'
        except (OSError, http.client.HTTPException) as error:
            reason = type(error).__name__
            if not transient_network(error):
                raise RuntimeError(f'{label}: network check failed ({reason})') from None
        if attempt == len(RETRY_DELAYS):
            raise RuntimeError(f'{label}: {reason} after {attempt+1} attempts') from None
        time.sleep(RETRY_DELAYS[attempt])


def stale_status(status, config):
    known = config['snapshots']
    active, candidate, phase = (status.get(key) for key in ['active', 'candidate', 'phase'])
    if active not in known or candidate not in known:
        return False
    if phase not in ('active', 'prepare') or (phase == 'active' and active != candidate):
        return False
    mirror = status.get('mirror')
    if mirror is not None:
        if not isinstance(mirror, dict) or mirror.get('repository') != config.get('mirror', {}).get('repository'):
            return False
        retained = mirror.get('snapshots')
        if (mirror.get('active') != active or not isinstance(retained, list) or active not in retained or
                any(snapshot not in known for snapshot in retained)):
            return False
    return active != config['active'] or phase == 'prepare'


def stale_targets(site, settings, config, manifest, origin):
    from mirror import location
    state = json.loads((site/'mirror-state.json').read_text())
    targets = {}
    for snapshot in config['snapshots']:
        if snapshot == config['active']:
            continue
        if origin == 'primary':
            previous = previous_manifest(site, snapshot)
            for filename in manifest['files'].keys() & previous['files'].keys():
                url = f'{settings["pages_url"]}/snapshots/{snapshot}/{filename}'
                targets.setdefault('/'+filename, set()).add(url)
        else:
            previous = state['snapshots'].get(snapshot)
            if not previous or not previous['verified']:
                continue
            for filename in manifest['files']:
                item = previous['routes'].get('/'+filename)
                if item:
                    url = location(state['repository'], item['tag'], item['filename'])
                    targets.setdefault('/mirror/'+filename, set()).add(url)
    previous = accepted_install(state)
    if previous and previous['snapshot'] in config['snapshots']:
        prefix = '/mirror' if origin == 'mirror' else ''
        for record, primary, primary_sig, mirror, mirror_sig in previous['packages'].values():
            path = prefix+'/'+settings['architecture']+'/'+record['filename']
            targets.setdefault(path, set()).add(mirror if prefix else primary)
            targets.setdefault(path+'.sig', set()).add(mirror_sig if prefix else primary_sig)
    return targets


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
    old_targets = stale_targets(site, settings, config, manifest, origin)
    status_path = prefix+'/status.json'
    status_request = urllib.request.Request(server+status_path, headers={'Cache-Control': 'no-cache'})

    def check_status():
        try:
            with urllib.request.build_opener(NoRedirect).open(status_request, timeout=10) as response:
                status = json.load(response)
        except ValueError:
            raise ValueError(f'{origin} {status_path}: invalid status document') from None
        if isinstance(status, dict):
            if all(status.get(key) == config.get(key) for key in ('active', 'candidate', 'phase', 'mirror')):
                return
            if stale_status(status, config):
                raise RetryRoute('serving a previously retained snapshot or the prepare phase')
        raise ValueError(f'{origin} {status_path}: unexpected snapshot status')

    def check(path):
        target = config['assets'][path]
        request = urllib.request.Request(server+urllib.parse.quote(path, safe='/'), method='HEAD',
                                         headers={'Cache-Control': 'no-cache'})

        def check_redirect():
            try:
                with urllib.request.build_opener(NoRedirect).open(request, timeout=15) as response:
                    raise ValueError(f'{origin} {path}: unexpected HTTP {response.status}')
            except urllib.error.HTTPError as error:
                if error.code != 302:
                    raise
                with error:
                    location = error.headers.get('Location')
                    if location == target:
                        return
                    if location in old_targets.get(path, ()):
                        raise RetryRoute('redirect points to a previously retained target') from None
                    raise ValueError(f'{origin} {path}: unexpected redirect target') from None

        retry_route(check_redirect, f'{origin} {path}')

    started = time.monotonic()
    retry_route(check_status, f'{origin} {status_path}')
    status_elapsed = time.monotonic()-started
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(check, expected))
    message = (f'Verified {origin} status in {status_elapsed:.1f}s and {len(expected)} '
               f'redirects in {time.monotonic()-started:.1f}s')
    print(message)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
            summary.write(message+'\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['prepare', 'routes', 'upgrades', 'check-policy'])
    parser.add_argument('--site', type=Path, default=Path('.work/pacman-site'))
    parser.add_argument('--snapshot')
    parser.add_argument('--full', action='store_true')
    parser.add_argument('--server')
    parser.add_argument('--origin', choices=['primary', 'mirror'])
    args = parser.parse_args()
    settings = json.loads((ROOT/'sources.json').read_text())
    if args.command == 'prepare':
        prepare(args.site, settings, args.snapshot, args.full)
    elif args.command == 'check-policy':
        state = json.loads((args.site/'mirror-state.json').read_text())
        changed = policy_changed(settings, state, args.snapshot)
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            output.write(f'changed={str(changed).lower()}\n')
    elif args.command == 'upgrades':
        if os.environ.get('CI') != 'true' or not os.environ.get('CANDIDATE'):
            parser.error('Upgrade tests require an isolated candidate installation')
        verify_upgrades(args.site, settings)
    else:
        verify_routes(args.site, settings, args.server, args.origin)


if __name__ == '__main__':
    main()
