#!/usr/bin/env python3
"""Select a trusted CI build and verify the complete unsigned input before signing."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

import package

REPO = 'fansion314/packages'


def api(path):
    return json.loads(subprocess.check_output([
        'gh', 'api', '-H', 'Cache-Control: no-cache', f'repos/{REPO}/{path}']))


def timestamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def trusted_artifact(run, project, commit):
    """Bind an artifact to the successful build job, including partial reruns."""
    if (run['path'] != '.github/workflows/ci.yml' or run['event'] != 'push'
            or run['head_branch'] != 'main' or run['head_sha'] != commit
            or run['repository']['full_name'] != REPO or run['head_repository']['full_name'] != REPO
            or run['head_repository']['id'] != run['repository']['id']):
        raise ValueError('Unexpected CI source')
    if run['status'] != 'completed' or run['conclusion'] != 'success':
        raise ValueError('The matching main CI must pass before publication')
    prefix = f"actions/runs/{run['id']}"
    jobs = api(prefix+'/jobs?filter=latest&per_page=100')
    if jobs['total_count'] != len(jobs['jobs']):
        raise ValueError('Incomplete CI job inventory')
    name = f'packages ({project}) / '
    builds = [j for j in jobs['jobs'] if j['name'] == name+'build']
    if not builds:
        return None
    if len(builds) != 1 or builds[0]['conclusion'] != 'success':
        raise ValueError('Expected exactly one successful package build')
    if project == 'deepseek-harness':
        checks = [j for j in jobs['jobs'] if j['name'] == name+'quality']
        if len(checks) != 1 or checks[0]['conclusion'] != 'success':
            raise ValueError('Missing DSH quality gate')
    job = builds[0]
    page = api(prefix+'/artifacts?per_page=100')
    if page['total_count'] != len(page['artifacts']):
        raise ValueError('Incomplete artifact inventory')
    candidates = []
    for artifact in page['artifacts']:
        match = re.fullmatch(r'arch-'+re.escape(project)+r'-v2-([1-9]\d*)', artifact['name'])
        if not match or artifact['expired']:
            continue
        # GitHub can carry successful jobs over to later attempts, rewriting
        # run_attempt on the job. Only trust uploads within that job's lifetime.
        created = timestamp(artifact['created_at'])
        if not timestamp(job['started_at']) <= created <= timestamp(job['completed_at']):
            continue
        identity = artifact['workflow_run']
        if (identity['id'] != run['id'] or identity['head_sha'] != commit
                or identity['head_branch'] != 'main'
                or identity['repository_id'] != run['repository']['id']
                or identity['head_repository_id'] != run['repository']['id']
                or int(match[1]) > run['run_attempt']
                or not re.fullmatch(r'sha256:[a-f0-9]{64}', artifact.get('digest') or '')
                or type(artifact['id']) is not int or artifact['id'] <= 0):
            raise ValueError('Artifact provenance or digest mismatch')
        candidates.append(artifact)
    if len(candidates) > 1:
        raise ValueError('Ambiguous CI artifacts')
    return candidates[0] if candidates else None


def select(project, commit):
    if not re.fullmatch(r'[a-f0-9]{40}', commit) or project not in package.IDS:
        raise ValueError('Invalid release input')
    runs = api('actions/workflows/ci.yml/runs?branch=main&event=push&head_sha='+commit+'&per_page=1')
    if not runs['workflow_runs']:
        return None
    run = runs['workflow_runs'][0]
    artifact = trusted_artifact(run, project, commit)
    if artifact is None:
        return None
    print(f"CI {run['id']} / {artifact['name']} / {artifact['id']} / {artifact['digest']}")
    return run['id'], artifact['id']


def published(project, commit, keys):
    """A retry of a completed public release must never generate new bytes."""
    info = package.manifest(project)
    tag = package.tag(info)
    result = subprocess.run(['gh', 'api', '-H', 'Cache-Control: no-cache',
                             f'repos/{REPO}/releases/tags/{tag}'], capture_output=True)
    if result.returncode:
        if b'HTTP 404' in result.stderr:
            return False
        raise RuntimeError('Cannot establish current release status')
    release = json.loads(result.stdout)
    if release['draft']:
        return False
    if release['tag_name'] != tag or api('commits/'+tag)['sha'] != commit:
        raise ValueError('Public release tag moved')
    # Reuse original bytes on the read-only runner, including the signature.
    # No access to private keys or release write permissions is needed here.
    archive, bundle = filenames(info)
    signature = archive+'.sig'
    expected = {archive, bundle, signature, 'SHA256SUMS', 'build-info.json'}
    assets = {a['name']: a['digest'] for a in release['assets']}
    if set(assets) != expected or len(assets) != len(release['assets']):
        raise ValueError('Incomplete public release')
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)/'public'
        directory.mkdir()
        args = ['gh', 'release', 'download', tag, '--repo', REPO, '--dir', str(directory)]
        for name in sorted(expected):
            args.extend(['--pattern', name])
        subprocess.run(args, check=True)
        for name, digest in assets.items():
            if digest != 'sha256:'+package.digest(directory/name):
                raise ValueError('Public release digest mismatch')
        signers = json.loads((keys/'signers.json').read_text())
        status = subprocess.check_output(['gpgv', '--status-fd', '1', '--keyring',
                                          str((keys/'fansionia.gpg').resolve()),
                                          directory/signature, directory/archive], text=True)
        if not any(line.startswith('[GNUPG:] VALIDSIG '+signers[REPO]+' ') for line in status.splitlines()):
            raise ValueError('Unexpected public release signing subkey')
        (directory/signature).rename(Path(temp)/signature)
        (directory/'notes.md').write_text(release.get('body') or '')
        verify(project, commit, directory)
    print('Verified existing public release without rebuilding or signing:', tag)
    return True


def fields(data):
    result = {}
    for line in data.decode().splitlines():
        if ' = ' in line and not line.startswith('#'):
            key, value = line.lstrip().split(' = ', 1)
            result.setdefault(key, []).append(value)
    return result


def check_bundle(info, bundle, archive, checksum):
    """Compare all files with the pinned templates without running makepkg."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)/'aur'
        package.recipes(info['id'], root, checksum)
        expected = {f'aur/{path.relative_to(root)}': path.read_bytes()
                    for path in root.rglob('*') if path.is_file()}
        recipes = {p.name for p in root.iterdir()}
    metadata = {}
    with tarfile.open(bundle, 'r:gz') as source:
        for item in source:
            if item.isdir() and item.name in {'aur', *('aur/'+r for r in recipes)}:
                continue
            if not item.isfile() or item.size > 8*1024*1024:
                raise ValueError('Invalid recipe bundle member')
            data = source.extractfile(item).read()
            if item.name in expected:
                if expected.pop(item.name) != data:
                    raise ValueError('Recipe differs from tagged template')
                continue
            name = item.name.split('/')[1] if '/' in item.name else ''
            if name not in recipes or item.name != f'aur/{name}/.SRCINFO' or name in metadata:
                raise ValueError('Unexpected or duplicate recipe file')
            metadata[name] = fields(data)
    if expected or set(metadata) != recipes:
        raise ValueError('Missing recipe files')
    for name, meta in metadata.items():
        if (meta.get('pkgname') != [name] or meta.get('pkgbase') != [name]
                or meta.get('pkgver') != [info['version'].replace('-', '')]
                or meta.get('pkgrel') != [str(info['pkgrel'])] or meta.get('arch') != ['x86_64']):
            raise ValueError('Invalid recipe identity')
        sources = meta.get('source', []) + meta.get('source_x86_64', [])
        if name.endswith('-bin'):
            url = f'https://github.com/{REPO}/releases/download/{package.tag(info)}/{archive}'
            if sources != [url] or meta.get('sha256sums', [])+meta.get('sha256sums_x86_64', []) != [checksum]:
                raise ValueError('Binary recipe does not bind the signed archive')
        elif 'upstream' in info:
            if (f'packaging::git+https://github.com/{REPO}.git#tag={package.tag(info)}' not in sources
                    or not any(s.endswith('#commit='+info['upstream']['commit']) for s in sources)):
                raise ValueError('Unexpected source recipe reference')


def filenames(info):
    version = info['version'].replace('-', '')+'-'+str(info['pkgrel'])
    return (f"{info['package']}-{version}-x86_64.pkg.tar.zst",
            f"{info['id']}-{info['version']}-{info['pkgrel']}-aur.tar.gz")


def verify(project, commit, directory):
    info = package.manifest(project)
    version = info['version'].replace('-', '')+'-'+str(info['pkgrel'])
    archive, bundle = filenames(info)
    assets = {archive, bundle, 'build-info.json'}
    required = assets | {'notes.md', 'SHA256SUMS'}
    files = list(directory.iterdir())
    if {p.name for p in files} != required or any(p.is_symlink() or not p.is_file() for p in files):
        raise ValueError('Unexpected unsigned artifact files')
    sums = {}
    for line in (directory/'SHA256SUMS').read_text().splitlines():
        checksum, name = line.split()
        if name not in assets or name in sums or package.digest(directory/name) != checksum:
            raise ValueError('Invalid or duplicate release digest')
        sums[name] = checksum
    if set(sums) != assets:
        raise ValueError('Incomplete checksum manifest')
    build = json.loads((directory/'build-info.json').read_text())
    if build['package'] != info or build['packaging_commit'] != commit:
        raise ValueError('Artifact manifest or commit differs')
    if hasattr(package, 'build_inputs') and build['inputs'] != package.build_inputs(project):
        raise ValueError('Build inputs do not match the tagged checkout')
    pkginfo = fields(subprocess.check_output(['tar', '--zstd', '-xOf', directory/archive, '.PKGINFO']))
    if (pkginfo.get('pkgname') != [info['package']] or pkginfo.get('pkgver') != [version]
            or pkginfo.get('arch') != ['x86_64']
            or pkginfo.get('packager') != ['Fansionia Packages <packages@fansionia.world>']):
        raise ValueError('Wrong pacman package identity')
    check_bundle(info, directory/bundle, archive, sums[archive])
    print(f"Verified {archive} sha256={sums[archive]} from {commit}")


def resume_artifact(artifact_id, tag):
    """A failed-job rerun can inherit an artifact ID that expired meanwhile."""
    if not re.fullmatch('[1-9][0-9]*', artifact_id):
        raise ValueError('Missing release artifact ID')
    try:
        current = api('actions/artifacts/'+artifact_id)
    except subprocess.CalledProcessError:
        current = None
    if not current or current['expired']:
        raise ValueError(f'Cannot reuse the previous input. Re-dispatch release.yml from main '
                         f'with release_tag={tag} to resolve a fresh build. Do not move the tag.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['select', 'resume', 'check', 'check-ci', 'rehearse', 'check-public'])
    parser.add_argument('project', choices=package.IDS)
    args = parser.parse_args()
    commit = package.run('git', 'rev-parse', 'HEAD')
    if os.environ['GITHUB_REPOSITORY'] != REPO or commit != os.environ['SOURCE_COMMIT']:
        raise ValueError('Unexpected repository or checkout')
    if args.action == 'check-public':
        if not published(args.project, commit, Path(os.environ['RUNNER_TEMP'])/'release-trust'):
            raise ValueError('No completed public release for this version')
        return
    if args.action in ('select', 'resume'):
        tag = package.tag(package.manifest(args.project))
        if tag != os.environ['RELEASE_TAG'] or package.run('git', 'rev-parse', 'refs/tags/'+tag+'^{commit}') != commit:
            raise ValueError('Unexpected local release tag')
        if published(args.project, commit, Path(os.environ['RUNNER_TEMP'])/'release-trust'):
            with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                output.write('published=true\n')
            return
        if args.action == 'resume':
            resume_artifact(os.environ['ARTIFACT_ID'], tag)
            return
    if args.action in ('select', 'rehearse'):
        # Historical tags predate the verified build contract. Never reuse
        # legacy CI artifacts from a different packaging reference.
        match = select(args.project, commit) if hasattr(package, 'build_inputs') else None
        if not match:
            if args.action == 'rehearse':
                raise ValueError('No trusted CI artifact found')
            print('No eligible CI artifact for this package, using a clean Arch builder')
            return
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            output.write(f'run={match[0]}\nartifact={match[1]}\n')
        return
    if args.action == 'check':
        tag = package.tag(package.manifest(args.project))
        if (tag != os.environ['RELEASE_TAG'] or api('commits/'+tag)['sha'] != commit
                or package.run('git', 'rev-parse', 'refs/tags/'+tag+'^{commit}') != commit):
            raise ValueError('Tag does not point at the verified source')
    verify(args.project, commit, Path('dist')/args.project)


if __name__ == '__main__':
    main()
