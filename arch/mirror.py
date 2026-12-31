#!/usr/bin/env python3
"""Mirror immutable pacman bytes to CNB Releases; prune only after acceptance."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from repository import ROOT, canonical, download, write_json
from sign import checksum

API = 'https://api.cnb.cool'
OWNER = 'Managed by fansion314/packages arch/mirror.py (schema 1).'
STATE = 'mirror-state.json'
HEAD_WORKERS = 4


def quote(value):
    return urllib.parse.quote(value, safe='')


def location(repository, tag, filename):
    return f'https://cnb.cool/{repository}/-/releases/download/{quote(tag)}/{quote(filename)}'


# Keep the public arch interface and ownership marker stable for existing releases.
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from cnb_release import Client as ReleaseClient, NoRedirect


class Client(ReleaseClient):
    def __init__(self, repository, token=None):
        super().__init__(repository, token, owner=OWNER, user_agent='fansionia-pacman-mirror')


def read_state(site, settings):
    path = Path(site)/STATE
    if path.exists():
        state = json.loads(path.read_text())
        if state['schema'] != 1 or state['repository'] != settings['mirror']['repository']:
            raise ValueError('CNB mirror state identity changed')
        return state
    return {'schema': 1, 'repository': settings['mirror']['repository'], 'successful': [],
            'pending': '', 'cleanup_pending': False, 'snapshots': {}, 'objects': {}, 'keys': {}}


def existing_tag(objects, legacy, readable):
    # Already-uploaded attachments keep their exact URLs. A title-only PATCH
    # improves old releases without copying bytes or changing immutable tags.
    return legacy if any(o['tag'] == legacy for o in objects.values()) else readable


def archived_urls(state, settings, package):
    """Locate both original objects in a previously verified mirror snapshot."""
    if state.get('repository') != settings.get('mirror', {}).get('repository'):
        raise ValueError('No verified immutable mirror repository for upstream rebuild: '+package['name'])
    result = {}
    for suffix, prefix in [('', ''), ('.sig', 'signature_')]:
        path = '/'+settings['architecture']+'/'+package['filename']+suffix
        for snapshot in state.get('snapshots', {}).values():
            item = snapshot['routes'].get(path)
            if not snapshot['verified'] or not item or item['sha256'] != package[prefix+'sha256']:
                continue
            url = location(state['repository'], item['tag'], item['filename'])
            ledger = state['objects'].get(url)
            if ledger and all(ledger[k] == item[k] for k in ['tag', 'filename', 'sha256']):
                result[prefix+'archive_url'] = url
                break
        else:
            raise ValueError('No verified immutable mirror copy for upstream rebuild: '+package['name'])
    return result


def snapshot_plan(site, settings, snapshot, objects=None):
    if not re.fullmatch(r'[0-9a-f]{32}', snapshot):
        raise ValueError('Invalid mirror snapshot identity')
    base = Path(site)/'snapshots'/snapshot
    manifest = json.loads((base/'manifest.json').read_text())
    objects = objects or {}
    snapshot_tag = existing_tag(objects, 'pacman-snapshot-'+snapshot, 'snapshot-'+snapshot)
    snapshot_title = '仓库快照 · '+snapshot[:12]
    result = {}
    for package in manifest['packages']:
        project = package.get('project', package['repository'].rsplit('/', 1)[-1])
        identity = hashlib.sha256(canonical([package['repository'], package['tag']])).hexdigest()[:32]
        readable = project+'-'+package['tag'] if package['tag'].startswith('v') else package['tag']
        tag = existing_tag(objects, 'pacman-package-'+identity, readable)
        members = sorted(p['name'] for p in manifest['packages']
                         if (p['repository'], p['tag']) == (package['repository'], package['tag']))
        title = f'{project} {package["version"]} · '+', '.join(members)
        for suffix, prefix in [('', ''), ('.sig', 'signature_')]:
            name = package['filename']+suffix
            # CNB rejects ':' in attachment names, while pacman permits epoch
            # colons in filenames. Only the storage name changes; route, bytes,
            # package metadata and signature retain their upstream identity.
            attachment = name.replace(':', '_')
            result['/'+settings['architecture']+'/'+name] = {
                'tag': tag, 'title': title, 'filename': attachment, 'sha256': package[prefix+'sha256'],
                'source': package[prefix+'url']}
    for filename, digest in manifest['files'].items():
        name = Path(filename).name
        if filename != settings['architecture']+'/'+name:
            raise ValueError('Unexpected database path')
        result['/'+filename] = {'tag': snapshot_tag, 'title': snapshot_title, 'filename': name,
            'sha256': digest, 'local': str(base/filename)}
    # Keep the exact source manifest with the snapshot, but do not expose it as
    # a flat pacman route. It is also included in garbage-collection references.
    result['/manifest.json'] = {'tag': snapshot_tag, 'title': snapshot_title, 'filename': 'manifest.json',
        'sha256': checksum(base/'manifest.json'), 'local': str(base/'manifest.json')}
    return result


def origin_unavailable(url):
    """Detect an unavailable origin; recovery still requires verified original bytes."""
    from upstream import unavailable
    request = urllib.request.Request(url, method='HEAD', headers={
        'User-Agent': 'fansionia-pacman-mirror', 'Cache-Control': 'no-cache'})
    try:
        with urllib.request.urlopen(request, timeout=20):
            return False
    except urllib.error.HTTPError as error:
        removed = unavailable(error)
        error.close()
        return removed
    except Exception as error:
        if not unavailable(error):
            raise
        return True


def recover_unavailable_upstreams(site, settings, state, candidate):
    """Journal verified archive routes without changing the signed snapshot."""
    recovered = set(state.get('pinned', {}))
    snapshots = {candidate}
    snapshots.update(name for name, record in state['snapshots'].items() if record['verified'])
    packages = {}
    for snapshot in sorted(snapshots):
        manifest = json.loads((Path(site)/'snapshots'/snapshot/'manifest.json').read_text())
        for package in manifest['packages']:
            packages[(package['filename'], package['sha256'], package['signature_sha256'])] = package
    for package in packages.values():
        path = '/'+settings['architecture']+'/'+package['filename']
        if not package.get('upstream') or path in recovered or package.get('archive_url'):
            continue
        if not any(origin_unavailable(package[prefix+'url']) for prefix in ['', 'signature_']):
            continue
        # Both bytes and the original signature must have a verified snapshot
        # receipt and an exact immutable object ledger entry before using them.
        archived_urls(state, settings, package)
        recovered.update([path, path+'.sig'])
        message = ('Routing unavailable upstream '+package['name']+' '+package['version']+
                   ' to its verified immutable mirror copy')
        print('WARNING:', message)
        if os.environ.get('GITHUB_STEP_SUMMARY'):
            with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
                summary.write(message+'\n\n')
    return recovered


def pinned_plan(site, settings, objects, recovered=()):
    """Protect archived original bytes for every retained primary database."""
    index = Path(site)/'snapshots.json'
    snapshots = json.loads(index.read_text()) if index.exists() else []
    result = {}
    for snapshot in snapshots:
        manifest = json.loads((Path(site)/'snapshots'/snapshot/'manifest.json').read_text())
        pinned = [p for p in manifest['packages'] if p.get('archive_url') or
                  (p.get('upstream') and '/'+settings['architecture']+'/'+p['filename'] in recovered)]
        if not pinned:
            continue
        plan = snapshot_plan(site, settings, snapshot, objects)
        for package in pinned:
            for suffix, prefix in [('', ''), ('.sig', 'signature_')]:
                path = '/'+settings['architecture']+'/'+package['filename']+suffix
                item = dict(plan[path])
                url = location(settings['mirror']['repository'], item['tag'], item['filename'])
                if package.get('archive_url') and url != package[prefix+'archive_url']:
                    raise ValueError('Pinned upstream archive location changed')
                ledger = objects.get(url)
                if not ledger or any(ledger[k] != item[k] for k in ['tag', 'filename', 'sha256']):
                    raise ValueError('Pinned upstream has no matching immutable mirror object')
                item['source'] = url
                if path in result and result[path] != item:
                    raise ValueError('Conflicting pinned upstream archive')
                result[path] = item
    return result


def key_plan(site, objects=None):
    keys = {p.name: checksum(p) for p in (Path(site)/'keys').iterdir() if p.is_file()}
    identity = hashlib.sha256(canonical(keys)).hexdigest()[:32]
    tag = existing_tag(objects or {}, 'pacman-keys-'+identity, 'keys-'+identity)
    return {'/keys/'+name: {'tag': tag, 'title': 'Fansionia 签名公钥 · '+identity[:12],
                          'filename': name, 'sha256': digest,
                          'local': str(Path(site)/'keys'/name)} for name, digest in keys.items()}


def stage(site, settings, active, candidate):
    state = read_state(site, settings)
    if state['pending'] and state['pending'] != candidate:
        raise ValueError('Finish the pending mirror publication before staging another snapshot')
    if not state['successful'] and active:
        # Bootstrap by mirroring the currently accepted primary database too.
        state['successful'] = [active]
    if active and active not in [*state['successful'], state['pending']]:
        raise ValueError('Live snapshot is missing from protected mirror state')
    state['pending'] = candidate
    retained = list(dict.fromkeys([*state['successful'], candidate]))
    if len(state['successful']) > 2 or len(retained) > 3:
        raise ValueError('Mirror snapshot retention exceeded')
    recovered = recover_unavailable_upstreams(site, settings, state, candidate)
    state['snapshots'] = {s: {'verified': False, 'routes': snapshot_plan(site, settings, s, state['objects'])}
                          for s in retained}
    state['keys'] = key_plan(site, state['objects'])
    state['pinned'] = pinned_plan(site, settings, state['objects'], recovered)
    write_json(Path(site)/STATE, state)
    return state


def references(state):
    result = {}
    for routes in [state['keys'], *(s['routes'] for s in state['snapshots'].values()), state.get('pinned', {})]:
        for item in routes.values():
            url = location(state['repository'], item['tag'], item['filename'])
            if url in result and result[url]['sha256'] != item['sha256']:
                raise ValueError('Conflicting immutable mirror reference')
            result[url] = item
    return result


def verify_remote(url, expected, expected_size):
    request = urllib.request.Request(url, headers={'User-Agent': 'fansionia-pacman-mirror'})
    # Deliberately anonymous and uncached. Check all bytes, including on retries.
    transferred = 0
    for attempt in range(4):
        try:
            digest = hashlib.sha256()
            received = 0
            with urllib.request.urlopen(request, timeout=90) as response:
                declared = response.headers.get('Content-Length')
                while block := response.read(1024*1024):
                    received += len(block)
                    transferred += len(block)
                    digest.update(block)
                # HTTPResponse.read(amt) can return EOF without raising when
                # the connection closes before Content-Length is satisfied.
                # Retry that incomplete transfer, never a complete bad digest.
                if declared is not None and received < int(declared):
                    raise http.client.IncompleteRead(b'', int(declared)-received)
            if received != expected_size:
                raise ValueError('CNB anonymous download size mismatch: '+url.rsplit('/', 1)[-1])
            if digest.hexdigest() != expected:
                raise ValueError('CNB anonymous download SHA-256 mismatch: '+url.rsplit('/', 1)[-1])
            return transferred
        except (OSError, http.client.IncompleteRead):
            if attempt == 3:
                raise RuntimeError('CNB anonymous download failed') from None
            print(f'CNB anonymous read retry {attempt+1}, {transferred} bytes transferred', flush=True)
            time.sleep(2**attempt)


def attachment_identity(asset):
    """Bind a full-byte receipt to the server's stable attachment identity."""
    if not asset or not asset.get('id'):
        return None
    return {key: asset.get(key) for key in ['id', 'name', 'size', 'hash_algo', 'hash_value']}


def verify_available(url, size):
    request = urllib.request.Request(url, method='HEAD', headers={
        'User-Agent': 'fansionia-pacman-mirror', 'Cache-Control': 'no-cache'})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                length = response.headers.get('Content-Length')
                if length is not None and int(length) != size:
                    raise ValueError('CNB anonymous attachment size changed')
            return
        except OSError:
            if attempt == 3:
                raise RuntimeError('CNB anonymous attachment is unavailable') from None
            print(f'CNB HEAD retry {attempt+1}', flush=True)
            time.sleep(2**attempt)


def log_summary(message):
    print(message)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as output:
            output.write(message+'\n\n')


@contextmanager
def timed_phase(name):
    started = time.monotonic()
    try:
        yield
    finally:
        log_summary(f'CNB mirror {name}: {time.monotonic()-started:.1f}s')


def report(stats):
    log_summary(('CNB mirror: uploaded {uploaded} attachments, reused {reused} verified receipts, '
                 'verified {verified} full attachments ({bytes} bytes)').format(**stats))
    return stats


def plan_verification(state, client, full):
    reusable = {}
    pending = []
    for url, item in references(state).items():
        before = state['objects'].get(url)
        asset = None
        if before is not None and any(before[k] != item[k] for k in ['tag', 'filename', 'sha256']):
            raise ValueError('Refusing to replace an immutable mirrored object')
        if before is not None:
            # Read serially so the client's per-tag cache is shared across the
            # scan without any upload invalidating it midway through planning.
            asset = client.asset(dict(item, size=before['size']))
            identity = attachment_identity(asset)
            if (not full and identity and before.get('verified') ==
                    {'sha256': item['sha256'], 'attachment': identity}):
                reusable[url] = before['size']
                continue
        pending.append((url, item, before, asset))
    return reusable, pending


def verify_receipts(reusable):
    if not reusable:
        return
    with ThreadPoolExecutor(max_workers=HEAD_WORKERS) as pool:
        checks = [pool.submit(verify_available, url, size) for url, size in reusable.items()]
        try:
            for check in as_completed(checks):
                check.result()
        finally:
            for check in checks:
                check.cancel()


def sync_pending(site, settings, state, client, pending, stats):
    for url, item, before, asset in pending:
        if asset is not None:
            with timed_phase(f"read {before['size']} bytes"):
                transferred = verify_remote(url, item['sha256'], before['size'])
            identity = attachment_identity(asset)
            if identity:
                before['verified'] = {'sha256': item['sha256'], 'attachment': identity}
            write_json(site/STATE, state)
            stats['verified'] += 1
            stats['bytes'] += transferred if isinstance(transferred, int) else before['size']
            continue
        if 'source' in item:
            cache = ROOT.parent/'.cache/pacman-downloads'/item['sha256']
            # Reuse permanent mirror bytes, even if the upstream has removed
            # or rebuilt an old package. A journal may precede the first upload;
            # only a missing attachment can fall back to the original source.
            try:
                source = download(url if before else item['source'], cache, item['sha256'])
            except urllib.error.HTTPError as error:
                if not before or error.code != 404 or item['source'] == url:
                    raise
                source = download(item['source'], cache, item['sha256'])
        else:
            source = Path(item['local'])
        if checksum(source) != item['sha256']:
            raise ValueError('Mirror source checksum mismatch')
        record = {k: item[k] for k in ['tag', 'filename', 'sha256']}
        record['size'] = source.stat().st_size
        if before is not None and any(before[k] != record[k] for k in record):
            raise ValueError('Refusing to replace an immutable mirrored object')
        # A conservative repository budget leaves room for other shared
        # organization objects. The platform's free quota remains the hard
        # limit; this workflow never enables billing or changes its budget.
        projected = sum(o['size'] for o in state['objects'].values())+(0 if before else record['size'])
        if projected > settings['mirror']['max_bytes']:
            raise ValueError('Mirror storage budget exceeded; protected files will not be deleted')
        state['objects'][url] = record
        write_json(site/STATE, state)  # journal before any external write
        with timed_phase(f"upload {record['size']} bytes"):
            if client.upload(dict(record, title=item.get('title')), source):
                stats['uploaded'] += 1
        with timed_phase(f"read {record['size']} bytes"):
            transferred = verify_remote(url, item['sha256'], record['size'])
        identity = attachment_identity(client.asset(record))
        if identity:
            record['verified'] = {'sha256': item['sha256'], 'attachment': identity}
        write_json(site/STATE, state)
        stats['verified'] += 1
        stats['bytes'] += transferred if isinstance(transferred, int) else record['size']
        print('Verified CNB attachment:', item['filename'])


def sync(site, settings, client=None, full=False):
    site = Path(site)
    state = read_state(site, settings)
    if not state['pending']:
        raise ValueError('Stage a mirror candidate before syncing')
    client = client or Client(state['repository'])
    stats = {'uploaded': 0, 'reused': 0, 'verified': 0, 'bytes': 0}
    with timed_phase('attachment metadata'):
        reusable, pending = plan_verification(state, client, full)
    with timed_phase('receipt HEAD checks'):
        verify_receipts(reusable)
        stats['reused'] = len(reusable)
    with timed_phase('uploads and full-byte checks'):
        sync_pending(site, settings, state, client, pending, stats)
    for snapshot in state['snapshots'].values():
        snapshot['verified'] = True
    # Local paths belong to the snapshot job, not to later artifact consumers.
    for mapping in [state['keys'], *(s['routes'] for s in state['snapshots'].values())]:
        for item in mapping.values():
            item.pop('local', None)
    write_json(site/STATE, state)
    return report(stats)


def audit(site, settings, active, client=None, public=None):
    """Read every retained object without staging, uploading or changing state."""
    from state import public_status
    state = read_state(site, settings)
    public = public if public is not None else public_status()
    if not active or state['pending'] or state['cleanup_pending'] or not state['successful'] or \
            state['successful'][-1] != active or public.get('active') != active or \
            public.get('phase') != 'active' or public.get('mirror', {}).get('active') != active:
        raise ValueError('Full audit requires the healthy active snapshot without pending publication')
    routes(site, settings, active)
    client = client or Client(state['repository'])
    stats = {'uploaded': 0, 'reused': 0, 'verified': 0, 'bytes': 0}
    for url, item in references(state).items():
        record = state['objects'][url]
        if any(record[k] != item[k] for k in ['tag', 'filename', 'sha256']):
            raise ValueError('Mirror object ledger does not match audit input')
        if client.asset(record) is None:
            raise ValueError('CNB audit attachment is missing')
        transferred = verify_remote(url, record['sha256'], record['size'])
        stats['verified'] += 1
        stats['bytes'] += transferred if isinstance(transferred, int) else record['size']
    return report(stats)


def routes(site, settings, selected):
    state = read_state(site, settings)
    if selected not in state['snapshots'] or any(not s['verified'] for s in state['snapshots'].values()):
        raise ValueError('Mirror is not fully verified for the selected snapshot')
    assets = {}
    retained = list(dict.fromkeys([*state['successful'], *([state['pending']] if state['pending'] else [])]))
    if set(retained) != set(state['snapshots']):
        raise ValueError('Mirror retained snapshot references changed')
    for snapshot in retained:
        record = state['snapshots'][snapshot]
        manifest = json.loads((Path(site)/'snapshots'/snapshot/'manifest.json').read_text())
        expected = {}
        for package in manifest['packages']:
            for suffix, prefix in [('', ''), ('.sig', 'signature_')]:
                expected['/'+settings['architecture']+'/'+package['filename']+suffix] = package[prefix+'sha256']
        if snapshot == selected:
            expected.update({'/'+p: digest for p, digest in manifest['files'].items()})
        for path, digest in expected.items():
            item = record['routes'][path]
            if item['sha256'] != digest:
                raise ValueError('Mirror verification receipt does not match snapshot')
            url = location(state['repository'], item['tag'], item['filename'])
            if state['objects'][url]['sha256'] != digest:
                raise ValueError('Mirror object ledger does not match snapshot')
            path = '/mirror'+path
            if path in assets and assets[path] != url:
                raise ValueError('Conflicting immutable mirror mapping')
            assets[path] = url
    for path, item in state['keys'].items():
        if item['sha256'] != checksum(Path(site)/path.lstrip('/')):
            raise ValueError('Mirror public key verification receipt changed')
        assets['/mirror'+path] = location(state['repository'], item['tag'], item['filename'])
    pinned = pinned_plan(site, settings, state['objects'], state.get('pinned', {}))
    if pinned != state.get('pinned', {}):
        raise ValueError('Pinned upstream mirror references do not match retained databases')
    for path, item in pinned.items():
        url = location(state['repository'], item['tag'], item['filename'])
        if state['objects'][url]['sha256'] != item['sha256']:
            raise ValueError('Pinned upstream mirror receipt changed')
        # Both primary and mirror clients must get the original signed bytes.
        # The mutable upstream URL no longer represents this database entry.
        assets[path] = url
    return assets, retained


def finish(site, settings, candidate, public=None, acceptance=None):
    from state import public_status
    public = public if public is not None else public_status()
    state = read_state(site, settings)
    if public.get('active') != candidate or public.get('phase') != 'active' or \
            public.get('mirror', {}).get('active') != candidate:
        raise ValueError('Both public origins must serve the accepted candidate before retention changes')
    if state['pending'] != candidate:
        if (not state['pending'] and state['cleanup_pending'] and state['successful'] and
                state['successful'][-1] == candidate and acceptance is not None and
                state.get('accepted_install') == acceptance):
            return
        raise ValueError('Both public origins must serve the accepted candidate before retention changes')
    if not state['snapshots'][candidate]['verified']:
        raise ValueError('Unverified mirror candidate')
    if acceptance is not None:
        if acceptance.get('snapshot') != candidate:
            raise ValueError('Installation acceptance does not match the candidate snapshot')
        state['accepted_install'] = acceptance
    successful = [s for s in state['successful'] if s != candidate]+[candidate]
    state['successful'] = successful[-2:]
    state['pending'] = ''
    state['cleanup_pending'] = True
    state['snapshots'] = {s: state['snapshots'][s] for s in state['successful']}
    write_json(Path(site)/STATE, state)


def prune(site, settings, client=None, public=None):
    from state import public_status
    state = read_state(site, settings)
    message = 'Refusing cleanup before the retained public mirror mappings are deployed'
    if state['pending'] or not state['successful']:
        raise ValueError(message)
    def ready(status):
        return status.get('phase') == 'active' and \
            status.get('active') == state['successful'][-1] and \
            status.get('mirror', {}).get('active') == state['successful'][-1] and \
            status.get('mirror', {}).get('snapshots') == state['successful']
    if public is None:
        # The preceding deployment check and this request can reach different
        # edges. Wait for the exact retained mappings; never delete early.
        for attempt in range(12):
            public = public_status()
            if ready(public):
                break
            if attempt < 11:
                time.sleep(5)
    if not ready(public):
        raise ValueError(message)
    client = client or Client(state['repository'])
    protected = references(state)
    for url, item in list(state['objects'].items()):
        if url in protected:
            continue
        client.delete(item)
        del state['objects'][url]
        write_json(Path(site)/STATE, state)
        print('Removed unreferenced CNB attachment:', item['filename'])
    state['cleanup_pending'] = False
    write_json(Path(site)/STATE, state)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['stage', 'sync', 'finish', 'prune', 'audit'])
    parser.add_argument('--site', default='.work/pacman-site')
    parser.add_argument('--active', default='')
    parser.add_argument('--candidate', default='')
    parser.add_argument('--full', action='store_true')
    parser.add_argument('--acceptance', type=Path)
    args = parser.parse_args()
    settings = json.loads((ROOT/'sources.json').read_text())
    if args.command == 'stage':
        stage(args.site, settings, args.active, args.candidate)
    elif args.command == 'sync':
        sync(args.site, settings, full=args.full)
    elif args.command == 'finish':
        acceptance = json.loads(args.acceptance.read_text()) if args.acceptance else None
        finish(args.site, settings, args.candidate, acceptance=acceptance)
    elif args.command == 'audit':
        audit(args.site, settings, args.active)
    else:
        prune(args.site, settings)
