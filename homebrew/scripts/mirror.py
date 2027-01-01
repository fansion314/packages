#!/usr/bin/env python3
"""Publish a verified Homebrew distribution snapshot and its immutable CNB assets."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'scripts'))
from cnb_release import API, Client, NoRedirect, location, quote

spec = importlib.util.spec_from_file_location('homebrew_sync', Path(__file__).with_name('sync.py'))
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

REPOSITORY = 'fansionia/packages'
REMOTE = 'https://cnb.cool/'+REPOSITORY
OWNER = 'Managed by fansion314/packages homebrew/scripts/mirror.py (schema 1).'
RECEIPT = 'homebrew-candidate.json'
PROVENANCE = 'homebrew/mirror.json'
ACCEPTANCE = 'homebrew/accepted.json'
# Only retire the last generated CNB files. Refuse to delete local replacements.
RETIRED = {
    'Casks/clash-momo.rb': 'c89979d25293b02d9d9b3ed79887a10f1684b7cd20f7491e1fdced2cda7e061e',
    'homebrew/releases/clash-momo.json': 'dafb9f5e35121ea29b6802a98ac88b99ad4c6fb56496454fe64d785127e0e762',
    # CNB public main at 32ddd094413f04f91d50b7fa1d63213b84523e2b.
    'Formula/mihomomo.rb': '586f0aab99bb2a203b6d7077750a64cd8c7d19abbee17debef507ec319ef6d09',
    'homebrew/releases/mihomomo.json': '90a8243b0c617d14a42a5b0ac939627c46ce7522a54b9d6f60613ecb1db10116',
}


def git(directory, *args, env=None):
    return subprocess.check_output(['git', '-c', 'core.hooksPath=/dev/null', '-C', str(directory), *args],
                                   text=True, env=env).strip()


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True)+'\n')


def verify_remote(url, expected):
    # No authorization and no local cache: validate the public object's bytes.
    for attempt in range(4):
        try:
            request = urllib.request.Request(url, headers={'User-Agent': 'fansionia-homebrew-mirror'})
            with urllib.request.urlopen(request, timeout=90) as response:
                actual = hashlib.sha256()
                while chunk := response.read(1024*1024):
                    actual.update(chunk)
            if actual.hexdigest() != expected:
                raise ValueError('CNB anonymous download SHA-256 mismatch')
            return
        except OSError:
            if attempt == 3:
                raise RuntimeError('CNB anonymous download failed') from None
            time.sleep(2**attempt)


def validate_info(project, info):
    repository, tag_pattern, asset_pattern = sync.PROJECTS[project]
    if info['repository'] != repository:
        raise ValueError('Unexpected Homebrew upstream repository')
    tag = re.fullmatch(tag_pattern, info['tag'])
    if not tag or tag[1] != info['version'] or (int(tag[2]) if tag.lastindex > 1 else 0) != info['release']:
        raise ValueError('Unexpected Homebrew upstream tag')
    if not re.fullmatch(r'[a-f0-9]{64}', info['sha256']):
        raise ValueError('Invalid Homebrew SHA-256')
    archive = re.fullmatch(asset_pattern.format(version=re.escape(info['version']), release=info['release']), info['asset'])
    if not archive or int(archive[1] or 0) != info['revision']:
        raise ValueError('Invalid Homebrew archive filename')
    expected = f"https://github.com/{info['repository']}/releases/download/{info['tag']}/{info['asset']}"
    if info['url'] != expected:
        raise ValueError('Unexpected Homebrew upstream URL')
    if info.get('github_digest') not in (None, 'sha256:'+info['sha256']):
        raise ValueError('Inconsistent GitHub asset digest')
    if project == sync.ACTIVE_PROJECT:
        if not has_source_sha(info):
            raise ValueError('Invalid Homebrew source commit SHA')
        if info.get('github_digest') is None:
            raise ValueError('Missing GitHub asset digest')
    key = [*map(int, info['version'].split('.')), info['release'], info['revision']]
    if info['key'] != key:
        raise ValueError('Inconsistent Homebrew version key')
    return info


def compare(previous, current):
    if current['key'] < previous['key']:
        raise ValueError('Refusing to downgrade CNB Homebrew release')
    if previous.get('tag') == current.get('tag') and previous.get('source_sha') != current.get('source_sha'):
        raise ValueError('Refusing to replace immutable CNB Homebrew source commit')
    if current['key'] == previous['key']:
        for field in ('sha256', 'upstream_url', 'url', 'asset', 'source_sha'):
            if previous.get(field) != current.get(field):
                raise ValueError('Refusing to replace immutable CNB Homebrew release')


def source_files(info, directory):
    subprocess.run(['gh', 'release', 'download', info['tag'], '--repo', info['repository'],
                    '--pattern', info['asset'], '--pattern', info['asset']+'.sha256',
                    '--dir', str(directory)], check=True)
    archive = directory/info['asset']
    checksum = directory/(info['asset']+'.sha256')
    fields = checksum.read_text().split()
    if fields != [info['sha256'], info['asset']] or digest(archive) != info['sha256']:
        raise ValueError('Original Homebrew archive/checksum mismatch')
    return archive, checksum


def readme():
    return '''# Fansionia package mirror

This repository distributes Homebrew recipes and immutable package attachments.
Development and publishing workflows: https://github.com/fansion314/packages.

## Homebrew

Apple Silicon and macOS 15 or later:

```sh
brew tap fansionia/tap https://cnb.cool/fansionia/packages
brew install fansionia/tap/dnr fansionia/tap/pi-dnr fansionia/tap/bw-agent
brew install --cask fansionia/tap/etcher-dnr
```

Recipes and their shared runtime dependencies download verified macOS archives
from this repository's public CNB Release attachments.

To switch an existing `fansionia/tap` to this mirror:

```sh
brew tap --custom-remote fansionia/tap https://cnb.cool/fansionia/packages
brew update-reset "$(brew --repository fansionia/tap)"
```

The second command resets only this tap checkout, removing manual changes within
it. Installed applications and their data are retained. To switch back, use
`https://github.com/fansion314/packages.git` in the first command and repeat the
second command. Daily updates use `brew update` and `brew upgrade`.

## Signed pacman mirror

Release attachments also contain unmodified Arch packages, signatures and
database snapshots. Use `Server = https://packages.fansionia.world/mirror/$arch`
in the `[fansionia]` section of pacman.conf, with
`SigLevel = Required TrustedOnly`. Follow the authoritative repository for
signing-key verification and setup.
'''


def authenticated_push(output, dry_run=False):
    token = os.environ.get('CNB_MIRROR_TOKEN')
    if not token:
        raise ValueError('CNB_MIRROR_TOKEN is required')
    # Supply credentials only through an ephemeral askpass process environment.
    with tempfile.TemporaryDirectory(prefix='fansionia-cnb-auth-') as tmp:
        askpass = Path(tmp)/'askpass'
        askpass.write_text('#!/bin/sh\ncase "$1" in\n  *Username*) printf "%s\\n" cnb ;;\n  *Password*) printf "%s\\n" "$CNB_MIRROR_TOKEN" ;;\n  *) exit 1 ;;\nesac\n')
        askpass.chmod(0o700)
        env = {**os.environ, 'GIT_ASKPASS': str(askpass), 'GIT_TERMINAL_PROMPT': '0'}
        result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-C', str(output),
                                 '-c', 'credential.helper=', 'push', *(['--dry-run'] if dry_run else []),
                                 'origin', 'HEAD:refs/heads/main'], env=env, capture_output=True, text=True)
        if result.returncode:
            # Do not echo remote diagnostics, which may contain credential material.
            diagnostic = (result.stderr or '').lower()
            if any(word in diagnostic for word in ('403', '401', 'forbidden', 'denied', 'authentication failed')):
                raise RuntimeError('CNB Git write access denied; CNB_MIRROR_TOKEN needs repo-code:rw '
                                   'for fansionia/packages (Release write access alone is insufficient)')
            operation = 'write preflight' if dry_run else 'publication'
            raise RuntimeError(f'CNB Git {operation} failed; verify connectivity and regenerate the candidate '
                               'if remote main advanced')


def managed_files(records):
    result = {'README.md': readme()}
    for project, info in records.items():
        relative, text = sync.render(project, info, source='cnb')
        result[relative] = text
        result[f'homebrew/releases/{project}.json'] = json.dumps(
            {**info, 'upstream_url': info['url'], 'url': sync.cnb_url(project, info)},
            indent=2, sort_keys=True)+'\n'
    return result


def source_records(source):
    records = {}
    for project in sync.PROJECTS:
        relative = f'homebrew/releases/{project}.json'
        if not sync.regular_file(source, relative):
            raise ValueError('Missing regular Homebrew release record')
        records[project] = validate_info(project, json.loads((source/relative).read_text()))
    return records


def recipe_inputs(records):
    return {p: hashlib.sha256(sync.render(p, info, source='cnb')[1].encode()).hexdigest()
            for p, info in records.items()}


def content_identity(files):
    policy = sync.policy_hash((*sync.PRIMARY_POLICY, 'homebrew/scripts/mirror.py',
                               'homebrew/scripts/test-switch.sh', 'scripts/cnb_release.py'))
    return hashlib.sha256(json.dumps({'files': files, 'policy': policy}, sort_keys=True).encode()).hexdigest()


def exact_files(root, files):
    return all(sync.regular_file(root, path) and (root/path).read_bytes() == text.encode()
               for path, text in files.items())


def snapshot_record(root, relative):
    path = root/relative
    if sync.has_symlink(root, relative):
        raise ValueError('Unexpected symlink in Homebrew snapshot record')
    if not path.exists():
        return {}
    if not sync.regular_file(root, relative):
        raise ValueError('Unexpected Homebrew snapshot record type')
    record = json.loads(path.read_text())
    if not isinstance(record, dict):
        raise ValueError('Invalid Homebrew snapshot record')
    return record


def has_source_sha(provenance):
    sha = provenance.get('source_sha')
    return isinstance(sha, str) and bool(re.fullmatch('[a-f0-9]{40}', sha))


def accepted_snapshot(provenance, accepted, identity, projects):
    return (type(provenance.get('schema')) is int and provenance['schema'] == 1
            and provenance.get('owner') == OWNER
            and provenance.get('repository') == REPOSITORY
            and has_source_sha(provenance)
            and provenance.get('identity') == identity
            and type(accepted.get('schema')) is int
            and accepted == {'schema': 1, 'identity': identity, 'policy': policy_identity(), 'projects': projects})


def object_receipt(objects, project, info, name):
    item = objects.get(location(REPOSITORY, sync.cnb_tag(project, info), name))
    if not isinstance(item, dict):
        return None
    checksum = item.get('sha256')
    if (item.get('tag') != sync.cnb_tag(project, info) or item.get('filename') != name
            or item.get('verified') is not True or not item.get('asset_id')
            or type(item.get('size')) is not int or item['size'] <= 0
            or not isinstance(checksum, str) or not re.fullmatch('[a-f0-9]{64}', checksum)):
        return None
    if name == info['asset'] and item['sha256'] != info['sha256']:
        raise ValueError('Refusing to replace immutable CNB archive receipt')
    return item


def anonymous_metadata(url, accept):
    request = urllib.request.Request(url, headers={
        'Accept': accept, 'User-Agent': 'fansionia-homebrew-mirror', 'Cache-Control': 'no-cache',
    })
    # The server-rendered page and API contain metadata only. Never follow
    # redirects or include response bodies or URLs in diagnostics.
    limit = 2 * 1024 * 1024
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=15) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError('CNB Release metadata exceeds the size limit')
    return data


def public_release_assets(tag):
    try:
        data = anonymous_metadata(f'{API}/{REPOSITORY}/-/releases/tags/{quote(tag)}',
                                  'application/vnd.cnb.api+json')
    except urllib.error.HTTPError as error:
        if error.code not in (401, 403):
            raise
    else:
        release = json.loads(data)
        if (release['tag_name'] != tag or release['body'] != OWNER
                or release['draft'] is not False or release['prerelease'] is not False):
            raise ValueError('Unexpected CNB Release identity')
        return release['assets']

    # OpenAPI currently requires a token even for this public repository.
    # The public release detail page exposes the same attachment identifiers
    # and digests in its server-rendered data.
    page = anonymous_metadata(f'https://cnb.cool/{REPOSITORY}/-/releases/tag/{quote(tag)}', 'text/html')
    matches = re.findall(rb'<script\b[^>]*\sid=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
                         page, re.DOTALL)
    if len(matches) != 1:
        raise ValueError('Missing CNB public Release metadata')
    release = json.loads(matches[0])['props']['pageProps']['releasesDetailData']['release']
    if (release['tagRef'] != 'refs/tags/' + tag or release['body'] != OWNER
            or release['isDraft'] is not False or release['isPrerelease'] is not False):
        raise ValueError('Unexpected CNB public Release identity')
    return [{'id': asset['id'], 'name': asset['name'], 'size': asset['sizeInByte'],
             'hash_algo': asset.get('hashAlgo'), 'hash_value': asset.get('hashValue')}
            for asset in release['assets']]


def attachment_matches(item, asset):
    if not isinstance(asset, dict):
        return False
    identifier, algorithm, checksum = asset.get('id'), asset.get('hash_algo'), asset.get('hash_value')
    return (re.fullmatch('[1-9][0-9]*', str(identifier)) is not None
            and str(identifier) == str(item['asset_id'])
            and asset.get('name') == item['filename']
            and type(asset.get('size')) is int and asset['size'] == item['size']
            and isinstance(algorithm, str) and algorithm.lower().replace('-', '') == 'sha256'
            and isinstance(checksum, str) and checksum.lower() == item['sha256'])


def public_release_matches(tag, receipts):
    assets = public_release_assets(tag)
    if not isinstance(assets, list) or any(not isinstance(asset, dict) for asset in assets):
        return False
    for item in receipts:
        matches = [asset for asset in assets if asset.get('name') == item['filename']]
        if len(matches) != 1 or not attachment_matches(item, matches[0]):
            return False
    return True


def current_objects(objects, records):
    if not isinstance(objects, dict) or any(retired_object(item) for item in objects.values()):
        return False
    receipts = {}
    public = {}
    for project, info in records.items():
        for name in (info['asset'], info['asset']+'.sha256'):
            item = object_receipt(objects, project, info, name)
            if item is None:
                return False
            receipts.setdefault(item['tag'], []).append(item)
            public[location(REPOSITORY, item['tag'], name)] = item['size']
    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            if not all(executor.map(public_release_matches, receipts, receipts.values())):
                return False
            list(executor.map(public_object, public, public.values()))
    except (OSError, ValueError, TypeError, KeyError):
        return False
    return True


def retired_object(item):
    return (isinstance(item, dict) and isinstance(item.get('tag'), str)
            and item['tag'].startswith(('homebrew-clash-momo-v', 'homebrew-mihomomo-v')))


def public_object(url, expected_size):
    request = urllib.request.Request(url, method='HEAD', headers={
        'User-Agent': 'fansionia-homebrew-mirror', 'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(request, timeout=30) as response:
        size = response.headers.get('Content-Length')
        if size is None or int(size) != expected_size:
            raise ValueError('CNB anonymous attachment size changed')


def prepare(output, source=ROOT, remote=REMOTE, client=None, full=False):
    output, source = Path(output).resolve(), Path(source).resolve()
    if output.exists():
        raise ValueError('Candidate directory already exists; use a fresh output directory')
    records = source_records(source)
    source_sha = git(source, 'rev-parse', 'HEAD')
    if not re.fullmatch('[0-9a-f]{40}', source_sha):
        raise ValueError('Invalid maintenance commit')
    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', 'clone', '--single-branch', '--branch', 'main',
                    '--', remote, str(output)], check=True)
    base = git(output, 'rev-parse', 'HEAD')
    previous = snapshot_record(output, PROVENANCE)
    if previous:
        if previous.get('owner') != OWNER or previous.get('repository') != REPOSITORY:
            raise ValueError('CNB Homebrew snapshot is not owned by this publisher')
    elif (not sync.regular_file(output, 'README.md')
          or (output/'README.md').read_text().splitlines()[:1] != ['# Fansionia pacman mirror']):
        raise ValueError('Refusing to adopt an unknown CNB repository')
    files = managed_files(records)
    if any(sync.has_symlink(output, path) for path in files):
        raise ValueError('Unexpected symlink in managed CNB Homebrew content')
    identity = content_identity(files)
    accepted = snapshot_record(output, ACCEPTANCE)
    removed = sync.retired_files(output, RETIRED)
    if removed and not previous:
        raise ValueError('Cannot retire Homebrew files without CNB publisher ownership')
    current = not removed and exact_files(output, files)
    changed = recipe_inputs(records)
    needed = (full or not current or not accepted_snapshot(previous, accepted, identity, changed)
              or not current_objects(previous.get('objects'), records))
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as stream:
            stream.write(f'needed={str(needed).lower()}\nidentity={identity}\n')
    if not needed:
        print('CNB Homebrew content already publicly accepted; skipping downloads and installation')
        return {'needed': False, 'identity': identity, 'projects': []}
    for project in records:
        record = json.loads(files[f'homebrew/releases/{project}.json'])
        path = output/'homebrew/releases'/f'{project}.json'
        if path.exists():
            compare(json.loads(path.read_text()), record)
    accepted_projects = accepted.get('projects')
    if (type(accepted.get('schema')) is not int or accepted['schema'] != 1
            or accepted.get('policy') != policy_identity() or not isinstance(accepted_projects, dict)):
        accepted_projects = {}
    projects = sync.validation_projects(changed, accepted_projects, full)
    if not projects:
        projects = [sync.ACTIVE_PROJECT]
    if client is None:
        authenticated_push(output, dry_run=True)
        client = Client(REPOSITORY, owner=OWNER, user_agent='fansionia-homebrew-mirror')
    previous_objects = previous.get('objects')
    objects = {url: item for url, item in previous_objects.items()
               if isinstance(item, dict) and isinstance(item.get('tag'), str)
               and not retired_object(item)} if isinstance(previous_objects, dict) else {}
    transferred = reused = 0
    for project, info in records.items():
        tag = sync.cnb_tag(project, info)
        names = [info['asset'], info['asset']+'.sha256']
        reusable = []
        for name in names:
            url = location(REPOSITORY, tag, name)
            receipt = object_receipt(objects, project, info, name)
            valid = receipt is not None
            if valid and not full:
                asset = client.asset(receipt)
                valid = attachment_matches(receipt, asset)
                if valid:
                    public_object(url, receipt['size'])
            reusable.append(valid and not full)
        if all(reusable):
            reused += 2
            continue
        with tempfile.TemporaryDirectory(prefix='fansionia-homebrew-assets-') as tmp:
            archive, checksum = source_files(info, Path(tmp))
            for path, reuse in zip((archive, checksum), reusable):
                if reuse:
                    reused += 1
                    continue
                item = {'tag': tag, 'title': f"Homebrew · {project} {info['version']}",
                        'filename': path.name, 'sha256': digest(path), 'size': path.stat().st_size}
                client.upload(item, path)
                url = location(REPOSITORY, tag, path.name)
                verify_remote(url, item['sha256'])
                asset = client.asset(item, refresh=True)
                if asset is None:
                    raise ValueError('CNB attachment disappeared after verification')
                objects[url] = {**item, 'verified': True, 'asset_id': asset['id']}
                transferred += item['size']
    for path in removed:
        (output/path).unlink()
    for relative, text in files.items():
        (output/relative).parent.mkdir(parents=True, exist_ok=True)
        (output/relative).write_text(text)
    write_json(output/PROVENANCE, {'schema': 1, 'owner': OWNER, 'repository': REPOSITORY,
        'source_sha': (previous['source_sha'] if current and previous.get('identity') == identity
                       and has_source_sha(previous) else source_sha),
        'identity': identity, 'objects': objects})
    paths = [*files, PROVENANCE]
    receipt = {'base': base, 'remote': remote, 'source_sha': source_sha, 'identity': identity,
               'projects': projects, 'project_inputs': changed, 'removed': removed,
               'files': {path: digest(output/path) for path in paths}}
    write_json(output/'.git'/RECEIPT, receipt)
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as stream:
            stream.write('projects='+json.dumps(projects)+'\n')
    summary = f'Homebrew CNB downloaded verification bytes {transferred}; reused {reused} attachments'
    print(summary)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as stream:
            stream.write(summary+'\n')
    return {'needed': True, 'identity': identity, 'projects': projects}


def policy_identity():
    return content_identity({})


def accept(output, expected):
    output = Path(output).resolve()
    if git(output, 'remote', 'get-url', 'origin') != REMOTE:
        raise ValueError('Unexpected CNB acceptance remote')
    if git(output, 'diff', '--cached', '--name-only'):
        raise ValueError('Unexpected staged files before recording acceptance')
    provenance = json.loads((output/PROVENANCE).read_text())
    records = {project: json.loads((output/'homebrew/releases'/f'{project}.json').read_text())
               for project in sync.PROJECTS}
    # Convert mirror records back to the exact upstream records used by rendering.
    records = {p: {k: v for k, v in dict(info, url=info['upstream_url']).items() if k != 'upstream_url'}
               for p, info in records.items()}
    files = managed_files(records)
    if (provenance.get('identity') != expected or content_identity(files) != expected or not exact_files(output, files)
            or any(sync.path_exists(output, path) for path in RETIRED)):
        raise ValueError('Public Homebrew content changed after installation tests')
    projects = recipe_inputs(records)
    write_json(output/ACCEPTANCE, {'schema': 1, 'identity': expected, 'policy': policy_identity(), 'projects': projects})
    git(output, 'add', '--', ACCEPTANCE)
    if subprocess.run(['git', '-C', str(output), 'diff', '--cached', '--quiet'], check=False).returncode:
        git(output, '-c', 'user.name=github-actions[bot]', '-c',
            'user.email=41898282+github-actions[bot]@users.noreply.github.com',
            'commit', '-m', 'chore(homebrew): record public installation acceptance')
        authenticated_push(output)


def publish(output):
    output = Path(output).resolve()
    receipt = json.loads((output/'.git'/RECEIPT).read_text())
    if receipt['remote'] != REMOTE or git(output, 'remote', 'get-url', 'origin') != REMOTE:
        raise ValueError('Unexpected CNB publication remote')
    if git(output, 'rev-parse', 'HEAD') != receipt['base']:
        raise ValueError('Candidate base changed after validation')
    for path, expected in receipt['files'].items():
        if digest(output/path) != expected:
            raise ValueError('Candidate files changed after preparation')
    # Never include unrelated user files, test output, credentials or generated caches.
    staged = git(output, 'diff', '--cached', '--name-only').splitlines()
    if any(path not in receipt['files'] for path in staged):
        raise ValueError('Unrelated files staged in candidate')
    for path in receipt['removed']:
        if path not in RETIRED or sync.path_exists(output, path):
            raise ValueError('Unexpected retired path in candidate')
    git(output, 'add', '--', *receipt['files'], *receipt['removed'])
    if subprocess.run(['git', '-C', str(output), 'diff', '--cached', '--quiet'], check=False).returncode == 0:
        print('CNB Homebrew snapshot already current')
        return
    git(output, '-c', 'user.name=github-actions[bot]', '-c', 'user.email=41898282+github-actions[bot]@users.noreply.github.com',
        'commit', '-m', 'chore(homebrew): update verified CNB distribution')
    authenticated_push(output)
    print('Published verified CNB Homebrew snapshot:', git(output, 'rev-parse', 'HEAD'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['prepare', 'publish', 'accept'])
    parser.add_argument('--output-root', type=Path, default=ROOT/'.work/homebrew-cnb')
    parser.add_argument('--identity', default='')
    parser.add_argument('--full', action='store_true')
    args = parser.parse_args()
    try:
        if args.command == 'prepare':
            prepare(args.output_root, full=args.full)
        elif args.command == 'accept':
            accept(args.output_root, args.identity)
        else:
            publish(args.output_root)
    except subprocess.CalledProcessError as error:
        parser.exit(1, f'CNB Homebrew mirror: external command failed (exit {error.returncode})\n')
    except (ValueError, RuntimeError, OSError) as error:
        parser.exit(1, f'CNB Homebrew mirror: {error}\n')
