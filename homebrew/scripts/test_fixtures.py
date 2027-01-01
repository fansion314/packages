"""Release metadata for tests that run before the first generated bw-agent recipe."""
import hashlib


def release_records():
    records = {}
    for project, repository, version, tag, release, revision in (
        ('dnr', 'fansion314/dnr', '0.5.6', 'v0.5.6', 0, 0),
        ('pi-dnr', 'fansion314/pi', '1.10.0', 'pi-dnr-v1.10.0-1', 1, 1),
        ('etcher-dnr', 'fansion314/etcher', '2.1.9', 'v2.1.9-dnr.1', 1, 1),
        ('bw-agent', 'fansion314/bw-agent', '0.1.0', 'v0.1.0', 0, 1),
    ):
        package_release = f'-{release}' if release else ''
        mac_revision = f'-r{revision}' if revision else ''
        asset = f'{project}-{version}{package_release}-macos-arm64{mac_revision}.tar.gz'
        sha256 = hashlib.sha256(project.encode()).hexdigest()
        records[project] = {
            'repository': repository, 'tag': tag, 'version': version, 'release': release,
            'revision': revision, 'asset': asset, 'sha256': sha256, 'github_digest': 'sha256:'+sha256,
            'url': f'https://github.com/{repository}/releases/download/{tag}/{asset}',
            'key': [*map(int, version.split('.')), release, revision],
        }
    records['bw-agent']['source_sha'] = '1'*40
    return records
