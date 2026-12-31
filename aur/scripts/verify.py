#!/usr/bin/env python3
"""Synchronize recipes and reuse native verification recorded on main."""
import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

from sync import ROOT, sha256_file, synchronize_projects
from toolchain import DIGEST, ROLLING_IMAGE, fingerprint, resolve_image, rolling_databases
from validate import PI_BINARY, PI_SMOKE_DEPS, inventory, pi_smoke_controls

RECEIPT = 'aur/verification.json'
POLICY_FILES = ('.github/workflows/sync-aur.yml', 'scripts/sync.sh', 'scripts/commit-generated.sh')


def recipe_tree(path):
    """Hash the real generated files and executable bits as tracked by Git."""
    if path.is_symlink():
        raise ValueError(f'Unexpected symlink in AUR outputs: {path}')
    if path.is_dir():
        children = {child.name: recipe_tree(child) for child in path.iterdir()}
        # Empty directories have no representation in the committed recipe tree.
        return {name: entry for name, entry in children.items() if entry != {}}
    mode = path.stat().st_mode
    if not stat.S_ISREG(mode):
        raise ValueError(f'Unexpected file type in AUR outputs: {path}')
    return [bool(mode & stat.S_IXUSR), sha256_file(path)]


def validator_identity(root):
    scripts = (path for path in (root/'scripts').rglob('*')
               if path.is_file() and '__pycache__' not in path.parts)
    policy = [root.parent/file for file in POLICY_FILES]
    return fingerprint({str(path.relative_to(root.parent)): sha256_file(path) for path in [*scripts, *policy]})


def candidate_receipt(root, manifest, validator):
    recipes, states = (recipe_tree(path) if path.exists() or path.is_symlink() else {}
                       for path in (root/'packages', root/'state'))
    identities = {}
    for project in manifest['projects']:
        project_id = project['id']
        names = list(project['packages'])
        state_ids = [project_id]
        for retired in project.get('retires', []):
            state_ids.append(retired['id'])
            names.extend(retired['packages'])
        inputs = {
            'source': project,
            'recipes': {name: recipes.get(name) for name in names},
            'state': {name: states.get(f'{name}.json') for name in state_ids},
        }
        if PI_BINARY in project['packages']:
            inputs['smoke_dependencies'] = {
                'controls': pi_smoke_controls(manifest['projects'], root),
                'recipes': {name: recipes.get(name) for name in PI_SMOKE_DEPS},
            }
        identities[project_id] = fingerprint(inputs)
    return {
        'schema': 1,
        'validator': validator,
        'manifest': sha256_file(root/'sources.json'),
        'outputs': fingerprint([recipes, states]),
        'projects': identities,
    }


def committed_receipt(root):
    # A previous attempt's uncommitted output or .cache/changed.json cannot
    # attest to validation. CI checks out main and retries from origin/main.
    result = subprocess.run(['git', 'show', f'HEAD:{RECEIPT}'], cwd=root.parent,
                            text=True, capture_output=True)
    if result.returncode == 0:
        try:
            receipt = json.loads(result.stdout)
            if (isinstance(receipt, dict) and receipt.get('schema') == 1
                    and isinstance(receipt.get('projects'), dict) and isinstance(receipt.get('arch'), dict)
                    and DIGEST.fullmatch(str(receipt['arch'].get('installed', '')))):
                return receipt
        except ValueError:
            pass
    return {}


def run_native(root, image, project, binaries, previous_toolchain):
    cache = root/'.cache'
    if cache.is_symlink():
        raise ValueError(f'Unsafe AUR build directory: {cache}')
    cache.mkdir(exist_ok=True)
    args = ['docker', 'run', '--rm', '--platform', 'linux/amd64',
            '--pull', 'missing' if image else 'always',
            '--volume', f'{root.parent}:/repo:ro', '--volume', f'{cache}:/repo/aur/.cache',
            '--workdir', '/repo/aur', '--env', f'BUILD_UID={os.getuid()}',
            '--env', f'PREVIOUS_TOOLCHAIN={previous_toolchain}', image or ROLLING_IMAGE,
            'bash', 'scripts/ci-validate.sh', project or '', *sorted(binaries)]
    observed = subprocess.check_output(args, cwd=root.parent, text=True).split()
    if len(observed) != 3 or any(not DIGEST.fullmatch(value) for value in observed[:2]):
        raise ValueError('Missing or invalid native Arch toolchain report')
    return {'image': image, 'installed': observed[0], 'databases': observed[1], 'packages': observed[2]}


def verify(root, project=None, full=False):
    manifest = json.loads((root/'sources.json').read_text())
    projects = manifest['projects']
    selected = [p for p in projects if not project or p['id'] == project]
    if not selected:
        raise ValueError(f'Unknown AUR project: {project}')
    accepted = committed_receipt(root)
    validator = validator_identity(root)
    current_policy = accepted.get('validator') == validator
    before_sync = candidate_receipt(root, manifest, validator)
    # Recheck upstream release digests even for an otherwise unchanged tree.
    synchronize_projects(projects, {project} if project else set(), full or not current_policy)
    candidate = candidate_receipt(root, manifest, validator)
    configured, actual, selected_recipes = inventory(projects, root, project)
    arch = accepted.get('arch', {})
    image = None
    try:
        image = resolve_image()
        if (not full and configured == actual and before_sync == candidate and {**candidate, 'arch': arch} == accepted
                and image == arch.get('image') and rolling_databases(arch['packages']) == arch.get('databases')):
            print('AUR recipes, manifest and Arch validation inputs match main; skipping native validation', flush=True)
            return
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError):
        print('Could not confirm the rolling Arch toolchain before native validation', flush=True)

    verified = {name: identity for name, identity in candidate['projects'].items()
                if current_policy and accepted['projects'].get(name) == before_sync['projects'][name] == identity}
    binaries = {name for p in selected if full or p['id'] not in verified
                for name in p['packages'] if name.endswith('-bin') and name in selected_recipes}
    previous_toolchain = arch['installed'] if current_policy and not full else ''
    observed = run_native(root, image, project, binaries, previous_toolchain)

    if candidate_receipt(root, manifest, validator_identity(root)) != candidate:
        raise ValueError('AUR inputs changed during native validation')
    # Carry forward only still-matching proofs and add the ones checked in this
    # run. A targeted run cannot attest to a missing proof for another project.
    if arch.get('installed') != observed['installed']:
        verified.clear()
    verified.update({p['id']: candidate['projects'][p['id']] for p in selected})
    candidate['projects'] = verified
    candidate['arch'] = observed
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        temp = Path(temporary)/'verification.json'
        temp.write_text(json.dumps(candidate, indent=2, sort_keys=True) + '\n')
        temp.replace(root.parent/RECEIPT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', nargs='?')
    parser.add_argument('--full', action='store_true')
    args = parser.parse_args()
    verify(ROOT, args.project, args.full)


if __name__ == '__main__':
    main()
