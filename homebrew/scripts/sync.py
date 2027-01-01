#!/usr/bin/env python3
"""Import only checksum-verified stable release assets from the fixed project allowlist."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
TAP_ROOT = ROOT.parent
PROJECTS = {
    "bw-agent": ("fansion314/bw-agent", r"v(\d+\.\d+\.\d+)", r"bw-agent-{version}-macos-arm64-r([1-9]\d*)\.tar\.gz"),
    "dnr": ("fansion314/dnr", r"v(\d+\.\d+\.\d+)", r"dnr-{version}-macos-arm64(?:-r([1-9]\d*))?\.tar\.gz"),
    "pi-dnr": ("fansion314/pi", r"pi-dnr-v(\d+\.\d+\.\d+)-(\d+)", r"pi-dnr-{version}-{release}-macos-arm64-r([1-9]\d*)\.tar\.gz"),
    "etcher-dnr": ("fansion314/etcher", r"v(\d+\.\d+\.\d+)-dnr\.(\d+)", r"etcher-dnr-{version}-{release}-macos-arm64-r([1-9]\d*)\.tar\.gz"),
}
MAINTENANCE = {'dnr', 'pi-dnr', 'etcher-dnr'}
ACTIVE_PROJECT = 'bw-agent'
# GitHub public main at 09fb0f3f5ecfa6a220add529b937c1840500f1ac.
RETIRED = {
    'Formula/mihomomo.rb': '9be24dc7228687fc4b37d94efec8ef45597892d03a5cf4c039bf937d115093cf',
    'homebrew/releases/mihomomo.json': 'de4557c2119217f0479a01e2572ef6871be3260b61119db11be2a7ced4641820',
}


class AwaitingFirstRelease(Exception):
    pass


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def candidates(project, releases):
    repository, tag_pattern, asset_pattern = PROJECTS[project]
    found = []
    strict = project == ACTIVE_PROJECT
    matching = []
    incomplete = []
    for release in releases:
        if release['draft'] or release['prerelease']:
            continue
        match = re.fullmatch(tag_pattern, release['tag_name'])
        if not match:
            continue
        version = match[1]
        packaging = int(match[2]) if match.lastindex > 1 else 0
        names = {asset['name']: asset for asset in release['assets']}
        matching.append(([*map(int, version.split('.')), packaging], release['tag_name']))
        matched_assets = []
        if strict:
            for name in names:
                if name.endswith('.sha256') and re.fullmatch(asset_pattern.format(version=re.escape(version), release=packaging), name[:-7]) and name[:-7] not in names:
                    incomplete.append(([*map(int, version.split('.')), packaging], name))
        for name, asset in names.items():
            m = re.fullmatch(asset_pattern.format(version=re.escape(version), release=packaging), name)
            if not m:
                continue
            revision = int(m[1] or 0)
            matched_assets.append((revision, name, name + '.sha256' in names))
            if name + '.sha256' not in names:
                continue
            url = f"https://github.com/{repository}/releases/download/{release['tag_name']}/{name}"
            if asset['browser_download_url'] != url:
                raise ValueError('Unexpected release asset URL')
            key = [*map(int, version.split('.')), packaging, revision]
            found.append((key, {'repository': repository, 'tag': release['tag_name'], 'version': version,
                                'release': packaging, 'revision': revision, 'asset': name, 'url': url,
                                'github_digest': asset.get('digest')}))
        if strict and matched_assets:
            revision, name, complete = max(matched_assets)
            if not complete:
                incomplete.append(([*map(int, version.split('.')), packaging], name))
    if strict and matching:
        latest = max(matching)[0]
        if any(key == latest for key, _ in incomplete):
            raise ValueError('Latest macOS asset is missing its checksum')
        if not any(key[:4] == latest for key, _ in found):
            raise ValueError(f'Latest {project} release has no complete macOS asset')
    return sorted(found, key=lambda item: item[0])


def verified_digest(info):
    with tempfile.TemporaryDirectory(prefix='dnr-tap-') as directory:
        args = ['gh', 'release', 'download', info['tag'], '--repo', info['repository'],
                '--pattern', info['asset'] + '.sha256', '--dir', directory]
        github_digest = info.get('github_digest')
        if github_digest is not None and not re.fullmatch(r'sha256:[a-f0-9]{64}', github_digest):
            raise ValueError('Invalid GitHub release asset digest')
        if not github_digest:
            args.extend(['--pattern', info['asset']])
        subprocess.run(args, check=True)
        fields = (Path(directory)/(info['asset']+'.sha256')).read_text().split()
        if len(fields) != 2 or fields[1] != info['asset'] or not re.fullmatch('[a-f0-9]{64}', fields[0]):
            raise ValueError('Invalid checksum file')
        if github_digest:
            actual = github_digest.removeprefix('sha256:')
        else:
            with (Path(directory)/info['asset']).open('rb') as stream:
                actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        if actual != fields[0]:
            raise ValueError('Release checksum mismatch')
        return actual


def cnb_tag(project, info):
    """Keep Homebrew attachments separate from pacman's managed release tags."""
    if project not in PROJECTS:
        raise ValueError('Unsupported Homebrew project')
    version = info['version']
    release = info['release']
    if not re.fullmatch(r'\d+\.\d+\.\d+', version) or type(release) is not int or release < 0:
        raise ValueError('Invalid mirrored release identity')
    return f'homebrew-{project}-v{version}' + (f'-{release}' if release else '')


def cnb_url(project, info):
    tag = cnb_tag(project, info)
    asset = info['asset']
    if not asset or Path(asset).name != asset or asset in {'.', '..'}:
        raise ValueError('Invalid mirrored release asset')
    return f'https://cnb.cool/fansionia/packages/-/releases/download/{quote(tag, safe="")}/{quote(asset, safe="")}'


def render(project, info, source='github'):
    if project not in PROJECTS:
        raise ValueError('Unsupported Homebrew project')
    if source not in {'github', 'cnb'}:
        raise ValueError('Unsupported Homebrew source')
    url = info['url'] if source == 'github' else cnb_url(project, info)
    version, revision = info['version'], info['revision']
    if project == 'dnr':
        text = (ROOT/'templates/dnr.rb.in').read_text()
        values = {'REPOSITORY': info['repository'], 'VERSION': version, 'SHA256': info['sha256'],
                  'URL': url, 'REVISION': f'\n  revision {revision}' if revision else ''}
        for key, value in values.items():
            text = text.replace('@' + key + '@', value)
        return 'Formula/dnr.rb', text
    if project == ACTIVE_PROJECT:
        text = (ROOT/'templates/bw-agent.rb.in').read_text()
        for key, value in {'URL': url, 'VERSION': version, 'REVISION': str(revision), 'SHA256': info['sha256']}.items():
            text = text.replace('@' + key + '@', value)
        return 'Formula/bw-agent.rb', text
    if project == 'pi-dnr':
        return 'Formula/pi-dnr.rb', f'''class PiDnr < Formula
  desc "Pi coding agent for the shared dnr runtime"
  homepage "https://github.com/fansion314/pi"
  url "{url}"
  version "{version}-{info['release']}"
  revision {revision}
  sha256 "{info['sha256']}"
  license "MIT"

  depends_on arch: :arm64
  depends_on macos: :sequoia
  depends_on "fansionia/tap/dnr"
  depends_on "fd"
  depends_on "ripgrep"

  def install
    system Formula["fansionia/tap/dnr"].opt_bin/"dnc", "install", "pi.dnp", libexec/"app"
    (bin/"pi").write <<~SH
      #!/bin/sh
      exec "#{{Formula["fansionia/tap/dnr"].opt_bin}}/dnr" "#{{libexec}}/app/pi.dnp" "$@"
    SH
  end

  test do
    ENV["PI_OFFLINE"] = "1"
    ENV["PI_TELEMETRY"] = "0"
    ENV["PI_CODING_AGENT_DIR"] = (testpath/"config").to_s
    assert_equal "{version}", shell_output("#{{bin}}/pi --version").strip
    assert_match "Usage:", shell_output("#{{bin}}/pi --help")
  end
end
'''
    app = 'balenaEtcher.app'
    name = 'balenaEtcher (dnr)'
    description = 'Flash OS images using the shared dnr runtime'
    cask_version = f"{version}-dnr.{info['release']},{revision}"
    return f'Casks/{project}.rb', f'''cask "{project}" do
  version "{cask_version}"
  sha256 "{info['sha256']}"

  url "{url}"
  name "{name}"
  desc "{description}"
  homepage "https://github.com/{info['repository']}"

  depends_on arch: :arm64
  depends_on macos: :sequoia
  depends_on formula: "fansionia/tap/dnr"

  app "{app}"

  preflight_steps do
    run "/usr/bin/codesign",
        args: ["--verify", "--deep", "--strict", "{{{{staged_path}}}}/{app}"]
  end

  postflight_steps do
    # Explicit policy of this personal tap: approve only this installed app.
    run "/usr/bin/xattr",
        args: ["-dr", "com.apple.quarantine", "{{{{appdir}}}}/{app}"]
  end

  caveats <<~EOS
    This app is ad-hoc signed and is not notarized by Apple.
    This tap removes the quarantine attribute from this app only after installation.
    macOS Gatekeeper settings and application data are left unchanged.
  EOS
end
'''


def release_record(project, current, *, require_asset_digest=False):
    repository = PROJECTS[project][0]
    # Paginate so unrelated releases cannot hide a supported stable release.
    pages = json.loads(run('gh', 'api', '--paginate', '--slurp', f'repos/{repository}/releases?per_page=100'))
    available = candidates(project, [release for page in pages for release in page])
    if not available:
        if project == ACTIVE_PROJECT and current is None:
            raise AwaitingFirstRelease('Waiting for the first stable bw-agent Homebrew Release.')
        raise ValueError(f'No complete stable macOS release for {project}')
    key, info = available[-1]
    if current and key < current['key']:
        raise ValueError('Refusing to downgrade an installed tap release')
    if project == ACTIVE_PROJECT:
        commit = json.loads(run('gh', 'api', f'repos/{repository}/commits/{info["tag"]}'))['sha']
        if not re.fullmatch(r'[a-f0-9]{40}', commit):
            raise ValueError('Invalid source commit SHA')
        info['source_sha'] = commit
        if current and (key == current['key'] or current['tag'] == info['tag']) and current.get('source_sha') != commit:
            raise ValueError('Refusing to replace immutable source commit')
    if (require_asset_digest or project == ACTIVE_PROJECT) and not info.get('github_digest'):
        raise ValueError('Missing GitHub asset digest')
    info['sha256'] = verified_digest(info)
    info['key'] = key
    if current and key == current['key'] and (info['sha256'], info['url']) != (current['sha256'], current['url']):
        raise ValueError('Refusing to replace an immutable release; increase revision')
    return info


def recorded_release(root, project):
    relative = f'homebrew/releases/{project}.json'
    if regular_file(root, relative):
        record = json.loads((root/relative).read_text())
        if not isinstance(record, dict) or not record:
            raise ValueError(f'Invalid Homebrew release record for {project}')
        return record
    recipe = f'Formula/{project}.rb'
    if (path_exists(root, relative) or path_exists(root, recipe)
            or project in accepted_projects(root/'homebrew/verification.json')):
        raise ValueError(f'Missing regular Homebrew release record for {project}')
    return None


def sync(project):
    state_path = ROOT/'releases'/f'{project}.json'
    if project in MAINTENANCE:
        if not state_path.is_file():
            raise ValueError(f'Missing frozen Homebrew state for {project}')
        print(f'{project}: frozen maintenance package')
        return
    info = release_record(project, recorded_release(TAP_ROOT, project))
    retired = retired_files(TAP_ROOT, RETIRED)
    path, content = render(project, info)
    if has_symlink(TAP_ROOT, path):
        raise ValueError(f'Unexpected symlink in Homebrew recipe: {path}')
    (TAP_ROOT/path).parent.mkdir(exist_ok=True)
    (TAP_ROOT/path).write_text(content)
    state_path.parent.mkdir(exist_ok=True)
    state_path.write_text(json.dumps(info, indent=2) + '\n')
    for relative in retired:
        (TAP_ROOT/relative).unlink()
    print(f'{project}: {info["tag"]} revision {info["revision"]}, sha256 {info["sha256"]}')


PRIMARY_POLICY = (
    '.github/workflows/sync-homebrew.yml', 'scripts/sync.sh', 'scripts/commit-generated.sh',
    'homebrew/scripts/sync.py', 'homebrew/scripts/preflight.py',
    'homebrew/scripts/test-install.sh', 'homebrew/scripts/switch_cache.py',
    'homebrew/templates/bw-agent.rb.in',
)


def policy_hash(paths):
    files = {path: hashlib.sha256((TAP_ROOT/path).read_bytes()).hexdigest() for path in paths}
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def has_symlink(root, relative):
    relative = Path(relative)
    return any((root/part).is_symlink() for part in (relative, *relative.parents))


def regular_file(root, relative):
    return not has_symlink(root, relative) and (root/relative).is_file()


def path_exists(root, relative):
    return has_symlink(root, relative) or (root/relative).exists()


def retired_files(root, allowlist):
    retired = []
    for relative, expected in allowlist.items():
        if not path_exists(root, relative):
            continue
        if not regular_file(root, relative) or hashlib.sha256((root/relative).read_bytes()).hexdigest() != expected:
            raise ValueError(f'Unrecognized retired Homebrew file: {relative}')
        retired.append(relative)
    return retired


def validation_inputs(root=TAP_ROOT):
    root = Path(root)
    policy = policy_hash(PRIMARY_POLICY)
    inputs = {}
    for project in PROJECTS:
        record = json.loads((root/'homebrew/releases'/f'{project}.json').read_text())
        relative, _ = render(project, record)
        inputs[project] = hashlib.sha256(json.dumps({
            'release': record, 'recipe': (root/relative).read_text(),
            'policy': policy}, sort_keys=True).encode()).hexdigest()
    return inputs


def validation_projects(current, accepted, full=False):
    changed = set(current) if full else {p for p in current if accepted.get(p) != current[p]}
    if 'dnr' in changed:
        changed.update(['pi-dnr', 'etcher-dnr'])
    return [p for p in ['dnr', 'pi-dnr', 'etcher-dnr', ACTIVE_PROJECT] if p in changed]


def install(projects):
    started = time.monotonic()
    subprocess.run(['bash', str(Path(__file__).with_name('test-install.sh')), *projects], check=True)
    origin = os.environ.get('HOMEBREW_TAP_URL', 'https://github.com/fansion314/packages.git')
    message = f'Homebrew installation from {origin} passed for {", ".join(projects)} in {time.monotonic()-started:.1f}s'
    print(message)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as stream:
            stream.write(message+'\n')


def validate():
    receipt = ROOT/'verification.json'
    current = validation_inputs()
    previous = accepted_projects(receipt)
    projects = validation_projects(current, previous, os.environ.get('FULL_VERIFY') == '1')
    if projects:
        install(projects)
    else:
        print('Homebrew primary recipes already accepted')
    if projects or current != previous:
        receipt.write_text(json.dumps({'schema': 1, 'projects': current}, indent=2, sort_keys=True)+'\n')
    return projects


def accepted_projects(receipt):
    try:
        record = json.loads(receipt.read_text())
    except (FileNotFoundError, ValueError):
        return {}
    if (not isinstance(record, dict) or type(record.get('schema')) is not int
            or record['schema'] != 1 or not isinstance(record.get('projects'), dict)):
        return {}
    return record['projects']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('projects', nargs='*', metavar='PROJECT')
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--validate', action='store_true')
    actions.add_argument('--install', action='store_true')
    args = parser.parse_args()
    if unknown := set(args.projects)-PROJECTS.keys():
        parser.error('unknown Homebrew project: '+', '.join(sorted(unknown)))
    if args.validate:
        validate()
    elif args.install:
        install(args.projects or list(PROJECTS))
    else:
        try:
            for project in args.projects or PROJECTS:
                sync(project)
        except AwaitingFirstRelease as error:
            parser.exit(78, f'{error}\n')
