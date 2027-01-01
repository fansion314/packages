#!/usr/bin/env python3
"""Mirror approved PKGBUILD directories; verify and pin published binary assets."""
import argparse
import base64
from collections import defaultdict
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]


class NoPublishedRecipeBundle(ValueError):
    """No public release matches this project's tag pattern."""


def awaiting_first_release(project, root):
    """Require the full inventory when an opted-in project has any generated output."""
    if not project.get('release_bundle', {}).get('allow_unreleased'):
        return False
    state = root/'state'/f'{project["id"]}.json'
    recipes = [root/'packages'/name for name in project['packages']]
    return not any(path.exists() or path.is_symlink() for path in [state, *recipes])


def metadata(text):
    result = defaultdict(list)
    for line in text.splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            key, value = line.strip().split('=', 1)
            result[key.strip()].append(value.strip())
    return result


def version(meta):
    return (meta.get('epoch', ['0'])[0] + ':' + meta['pkgver'][0] + '-' + meta['pkgrel'][0])


def safe_path(value):
    path = PurePosixPath(value)
    if path.is_absolute() or '..' in path.parts or not path.parts:
        raise ValueError(f'Unsafe package path: {value}')
    return path


def source_name(value):
    alias, separator, url = value.partition('::')
    if not separator:
        url = value
        alias = unquote(urlsplit(url).path.rsplit('/', 1)[-1])
    safe_path(alias)
    return alias, url


def download_path(root, digest):
    if not re.fullmatch(r'[a-f0-9]{64}', digest):
        raise ValueError('Invalid download SHA-256')
    return root/'.cache/downloads'/digest


def sha256_file(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class GitHub:
    def __init__(self):
        self.cache = {}

    def api(self, endpoint):
        if endpoint not in self.cache:
            self.cache[endpoint] = json.loads(subprocess.check_output(['gh', 'api', endpoint], text=True))
        return self.cache[endpoint]

    def releases(self, repository):
        result = []
        page = 1
        while True:
            values = self.api(f'repos/{repository}/releases?per_page=100&page={page}')
            result.extend(values)
            if len(values) < 100:
                return result
            page += 1

    def asset(self, repository, url):
        prefix = f'https://github.com/{repository}/releases/download/'
        if not url.startswith(prefix):
            raise ValueError(f'Binary source must be this project\'s GitHub Release: {url}')
        tag, separator, name = url[len(prefix):].partition('/')
        if not separator:
            raise ValueError('Invalid release asset URL')
        release = self.api(f'repos/{repository}/releases/tags/{tag}')
        if release['draft']:
            raise ValueError('Draft binary release')
        matches = [asset for asset in release['assets'] if asset['browser_download_url'] == url]
        if len(matches) != 1:
            raise ValueError(f'Release asset is not available: {url}')
        return matches[0]

    def download(self, url, expected):
        dest = download_path(ROOT, expected)
        if any(path.is_symlink() for path in (dest.parent, dest.parent.parent)):
            raise ValueError('Unsafe release download directory')
        if not dest.is_symlink() and dest.is_file() and sha256_file(dest) == expected:
            return dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as work:
            temp = Path(work)/'download'
            subprocess.run(['curl', '--fail', '--location', '--retry', '3', '--connect-timeout', '20',
                            '--max-time', '600', '--silent', '--show-error', '--output', str(temp), url], check=True)
            if sha256_file(temp) != expected:
                raise ValueError(f'Checksum mismatch: {url}')
            temp.replace(dest)
        return dest


def digest_of_asset(asset):
    value = asset.get('digest') or ''
    if not re.fullmatch('sha256:[a-f0-9]{64}', value):
        raise ValueError(f'GitHub SHA-256 digest missing for {asset["name"]}')
    return value.removeprefix('sha256:')


def release_key(settings, tag):
    match = re.fullmatch(settings['tag_pattern'], tag)
    if not match:
        raise ValueError('Unexpected release tag')
    if len(match.groups()) == 3:
        major, minor, patch = match.groups()
        stage, number, revision = None, None, settings.get('fixed_pkgrel', 1)
    elif len(match.groups()) == 4:  # Stable-only releases have no channel or prerelease number.
        major, minor, patch, revision = match.groups()
        stage, number = None, None
    else:
        major, minor, patch, stage, number, revision = match.groups()
    return (int(major), int(minor), int(patch),
            {'alpha': 0, 'beta': 1, 'rc': 2, None: 3}[stage], int(number or 0), int(revision))


def fixed_release_version(settings, tag):
    return f"{tag.removeprefix('v')}-{settings['fixed_pkgrel']}"


def recipe_files(project, github):
    repository = project['repository']
    if 'release_bundle' in project:
        settings = project['release_bundle']
        releases = [r for r in github.releases(repository) if not r['draft']
                    and not (settings.get('stable_only') and r.get('prerelease'))
                    and re.fullmatch(settings['tag_pattern'], r['tag_name'])]
        # These published recipe bundles intentionally include the beta channel.
        for release in sorted(releases, key=lambda r: release_key(settings, r['tag_name']), reverse=True):
            assets = [a for a in release['assets'] if a['name'].endswith(settings['asset_suffix'])]
            if not assets:
                raise ValueError(f'Latest matching release has no recipe bundle: {release["tag_name"]}')
            if len(assets) != 1:
                raise ValueError('Ambiguous recipe bundle')
            asset = assets[0]
            if 'fixed_pkgrel' in settings:
                release_version = fixed_release_version(settings, release['tag_name'])
                filename = f"{project['id']}-{release_version}{settings['asset_suffix']}"
                url = f"https://github.com/{repository}/releases/download/{release['tag_name']}/{filename}"
                if asset['name'] != filename or asset['browser_download_url'] != url:
                    raise ValueError(f'Unexpected recipe bundle asset: {asset["name"]}')
            file = github.download(asset['browser_download_url'], digest_of_asset(asset))
            files = {}
            with tarfile.open(file) as archive:
                for member in archive:
                    path = str(safe_path(member.name))
                    if member.isdir():
                        continue
                    if not member.isfile() or member.size > 8 * 1024 * 1024 or path in files:
                        raise ValueError(f'Unexpected recipe bundle entry: {path}')
                    files[path] = archive.extractfile(member).read()
            return release['tag_name'], files
        raise NoPublishedRecipeBundle(f'No published recipe bundle for {repository}')

    commit = github.api(f'repos/{repository}/commits/HEAD')['sha']
    tree = github.api(f'repos/{repository}/git/trees/{commit}?recursive=1')
    if tree.get('truncated'):
        raise ValueError('Truncated Git tree')
    files = {}
    for entry in tree['tree']:
        path = entry['path']
        selected = any((path.startswith(directory + '/') if directory else path in ['PKGBUILD', '.SRCINFO'])
                       for directory in project['packages'].values())
        if not selected or entry['type'] == 'tree':
            continue
        safe_path(path)
        if entry['mode'] not in ['100644', '100755'] or entry.get('size', 0) > 8 * 1024 * 1024:
            raise ValueError(f'Unsupported recipe file: {path}')
        blob = github.api(f'repos/{repository}/git/blobs/{entry["sha"]}')
        files[path] = base64.b64decode(blob['content'])
    return commit, files


def pin_binary(files, repository, github, previous=None, full=False):
    srcinfo = files['.SRCINFO'].decode()
    meta = metadata(srcinfo)
    overrides, assets, downloads = {}, [], []
    for key in ['source', 'source_x86_64']:
        if key not in meta:
            continue
        digest_key = key.replace('source', 'sha256sums', 1)
        checksums = meta[digest_key]
        if len(meta[key]) != len(checksums):
            raise ValueError('Every binary source needs a SHA-256 field')
        pinned = []
        sources = {}
        for source, expected in zip(meta[key], checksums):
            filename, url = source_name(source)
            if '://' not in url:
                if filename not in files:
                    raise ValueError(f'Missing local binary recipe source {filename}')
                actual = hashlib.sha256(files[filename]).hexdigest()
            else:
                asset = github.asset(repository, url)
                actual = digest_of_asset(asset)
                sources[filename] = (url, actual)
                assets.append({'url': url, 'sha256': actual, 'size': asset['size']})
            if expected != 'SKIP' and expected != actual:
                raise ValueError(f'Upstream recipe checksum disagrees with released bytes: {source}')
            pinned.append(actual)
        downloads.append(sources)
        if pinned != checksums:
            overrides[digest_key] = pinned
    if overrides:
        files['PKGBUILD'] += b'\n# Pinned by fansion314/packages after verifying the published release bytes.\n'
        for key, values in overrides.items():
            files['PKGBUILD'] += (key + '=(' + ' '.join("'" + value + "'" for value in values) + ')\n').encode()
        indexes = defaultdict(int)
        lines = []
        for line in srcinfo.splitlines():
            key = line.strip().partition(' = ')[0]
            if key in overrides:
                line = '\t' + key + ' = ' + overrides[key][indexes[key]]
                indexes[key] += 1
            lines.append(line)
        files['.SRCINFO'] = ('\n'.join(lines) + '\n').encode()
    identity = {'version': version(meta), 'files': file_hashes(files), 'assets': assets} if previous else None
    if previous and previous['version'] == identity['version'] and previous['assets'] != assets:
        raise ValueError('Same-version binary assets changed; upstream must increment pkgrel')
    # Committed state is written only after the disposable Arch validation job
    # succeeds. Match both generated recipes and current Release API digests.
    if not full and previous is not None and previous == identity:
        print(f"Reused verified binary recipe and {len(assets)} asset digests")
        return assets
    for sources in downloads:
        downloaded = {name: github.download(url, expected) for name, (url, expected) in sources.items()}
        for filename, file in downloaded.items():
            if filename.endswith('.sha256'):
                fields = file.read_text().split()
                if len(fields) != 2 or fields[1] != filename[:-7] or fields[1] not in downloaded:
                    raise ValueError('Invalid release checksum companion')
                if fields[0] != sha256_file(downloaded[fields[1]]):
                    raise ValueError('Release companion checksum mismatch')
    return assets


def file_hashes(files):
    return {path: hashlib.sha256(data).hexdigest() for path, data in sorted(files.items())}


def check_local_sources(files):
    meta = metadata(files['.SRCINFO'].decode())
    for key in ['source', 'source_x86_64']:
        for index, source in enumerate(meta.get(key, [])):
            name, url = source_name(source)
            if '://' in url:
                continue
            if name not in files:
                raise ValueError(f'Missing recipe companion: {name}')
            sums = meta.get(key.replace('source', 'sha256sums', 1), [])
            if index < len(sums) and sums[index] != 'SKIP' and hashlib.sha256(files[name]).hexdigest() != sums[index]:
                raise ValueError(f'Local source checksum mismatch: {name}')


def sync(project, github, full=False):
    proposals, records = {}, {}
    state_path = ROOT/'state'/f'{project["id"]}.json'
    old = json.loads(state_path.read_text()) if state_path.exists() else {}
    if project.get('maintenance'):
        if old.get('repository') != project['repository'] or set(old.get('packages', {})) != set(project['packages']):
            raise ValueError('Missing frozen package state for '+project['id'])
        print(project['id']+': frozen maintenance package')
        return []
    try:
        reference, upstream = recipe_files(project, github)
    except NoPublishedRecipeBundle:
        if not awaiting_first_release(project, ROOT):
            raise
        print(project['id'] + ': awaiting first public recipe bundle')
        return []
    settings = project.get('release_bundle', {})
    expected = '0:'+fixed_release_version(settings, reference) if 'fixed_pkgrel' in settings else None
    for name, directory in project['packages'].items():
        prefix = directory + '/' if directory else ''
        files = {path[len(prefix):]: data for path, data in upstream.items()
                 if path.startswith(prefix) and (directory or path in ['PKGBUILD', '.SRCINFO'])}
        if not {'PKGBUILD', '.SRCINFO'} <= files.keys():
            raise ValueError(f'Missing PKGBUILD/.SRCINFO for {name}')
        meta = metadata(files['.SRCINFO'].decode())
        if meta['pkgbase'] != [name] or meta['pkgname'] != [name] or meta['arch'] != ['x86_64']:
            raise ValueError(f'Unexpected package identity or architecture: {name}')
        if expected is not None and version(meta) != expected:
            raise ValueError(f'{name}: recipe version does not match release tag {reference}')
        check_local_sources(files)
        previous = old.get('packages', {}).get(name) if old.get('repository') == project['repository'] else None
        assets = pin_binary(files, project['repository'], github, previous, full) if name.endswith('-bin') else []
        file_digests = file_hashes(files)
        if previous and previous['version'] == version(meta) and previous['assets'] != assets:
            raise ValueError(f'{name}: same-version binary assets changed; upstream must increment pkgrel')
        records[name] = {'version': version(meta), 'files': file_digests, 'assets': assets}
        proposals[name] = files
    # An unrelated upstream commit should not produce another synchronization commit.
    if old.get('packages') == records:
        print(project['id'] + ': unchanged')
        return []
    changed = []
    for name, files in proposals.items():
        if old.get('packages', {}).get(name) == records[name]:
            continue
        target = ROOT/'packages'/name
        target.mkdir(parents=True, exist_ok=True)
        for path in target.rglob('*'):
            if path.is_file() and str(path.relative_to(target)) not in files:
                path.unlink()
        for path, content in files.items():
            dest = target/str(safe_path(path))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        changed.append(name)
    for retired in set(old.get('packages', {})) - set(proposals):
        safe_path(retired)
        target = ROOT/'packages'/retired
        if target.is_dir():
            shutil.rmtree(target)
    state_path.parent.mkdir(exist_ok=True)
    state_path.write_text(json.dumps({'repository': project['repository'], 'reference': reference, 'packages': records}, indent=2) + '\n')
    print(project['id'] + ': ' + ', '.join(changed))
    return changed


def retire_projects(project, projects):
    """Remove only recorded generated outputs explicitly retired by a successor.

    The caller runs this after every selected successor has synchronized. The
    disposable CI checkout is still validated before any generated commit.
    """
    active_ids = {item['id'] for item in projects}
    active_packages = {name for item in projects for name in item['packages']}
    removals = []
    for retired in project.get('retires', []):
        identifier = retired['id']
        names = retired['packages']
        for name in [identifier, *names]:
            if str(safe_path(name)) != name or len(PurePosixPath(name).parts) != 1:
                raise ValueError(f'Unsafe retired project/package name: {name}')
        if identifier in active_ids or set(names) & active_packages:
            raise ValueError('Cannot retire an active project or package')
        if not names or len(names) != len(set(names)):
            raise ValueError('Retirement requires a nonempty unique package list')
        state_path = ROOT/'state'/f'{identifier}.json'
        targets = [ROOT/'packages'/name for name in names]
        if not state_path.exists() and not state_path.is_symlink():
            if any(target.exists() or target.is_symlink() for target in targets):
                raise ValueError(f'Missing ownership state for retired project: {identifier}')
            continue  # Already retired, including on later targeted syncs.
        if state_path.is_symlink():
            raise ValueError(f'Unsafe retired project state: {identifier}')
        state = json.loads(state_path.read_text())
        if state.get('repository') != project['repository'] or set(state.get('packages', {})) != set(names):
            raise ValueError(f'Retired project ownership differs from declaration: {identifier}')
        for name, target in zip(names, targets):
            if target.is_symlink() or not target.is_dir():
                raise ValueError(f'Unsafe or missing retired package directory: {name}')
            files = {}
            for path in target.rglob('*'):
                if path.is_symlink():
                    raise ValueError(f'Unsafe retired package entry: {path}')
                if path.is_file():
                    files[str(path.relative_to(target))] = hashlib.sha256(path.read_bytes()).hexdigest()
            if files != state['packages'][name].get('files'):
                raise ValueError(f'Retired package differs from recorded generated files: {name}')
        removals.append((identifier, state_path, targets))
    # Validate all declarations before deleting any of their paths.
    for identifier, state_path, targets in removals:
        for target in targets:
            shutil.rmtree(target)
        state_path.unlink()
        print(project['id'] + ': retired ' + identifier)


def synchronize_projects(projects, selected_ids, full=False):
    github = GitHub()
    changed = []
    selected = []
    for project in projects:
        if not selected_ids or project['id'] in selected_ids:
            changed.extend(sync(project, github, full=full))
            if not awaiting_first_release(project, ROOT):
                selected.append(project)
    for project in selected:
        retire_projects(project, projects)
    if full:
        return [name for project in selected for name in project['packages']]
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('projects', nargs='*')
    parser.add_argument('--full', action='store_true', help='Read and verify every selected binary asset')
    args = parser.parse_args()
    projects = json.loads((ROOT/'sources.json').read_text())['projects']
    if set(args.projects) - {p['id'] for p in projects}:
        parser.error('Unknown project')
    changed = synchronize_projects(projects, set(args.projects), args.full)
    cache = ROOT/'.cache'
    cache.mkdir(exist_ok=True)
    (cache/'changed.json').write_text(json.dumps(changed) + '\n')


if __name__ == '__main__':
    main()
