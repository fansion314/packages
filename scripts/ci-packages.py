#!/usr/bin/env python3
"""Choose application builds affected by a maintenance diff (static checks always run)."""
import json
import os
from pathlib import PurePosixPath
import subprocess
import sys

from package import IDS, SHARED_BUILD_INPUTS, project_build_inputs


def affected(paths):
    paths = set(paths)
    if paths & SHARED_BUILD_INPUTS:
        return list(IDS)
    selected = set()
    for path in paths:
        parts = PurePosixPath(path).parts
        if len(parts) >= 2 and parts[0] == 'packages' and parts[1] in IDS:
            selected.add(parts[1])
    return [project for project in IDS if project in selected or paths.intersection(project_build_inputs(project))]


def manual_projects(value):
    wanted = {name.strip() for name in value.split(',')}
    if not wanted <= set(IDS):
        raise ValueError('Unknown application ID in manual selection')
    return [project for project in IDS if project in wanted]


def main(base, head):
    if os.getenv('GITHUB_EVENT_NAME') == 'workflow_dispatch' and os.getenv('CI_PROJECTS'):
        projects = manual_projects(os.environ['CI_PROJECTS'])
    elif not base or set(base) == {'0'}:
        projects = list(IDS)  # Manual runs and new branches exercise every app.
    else:
        paths = subprocess.check_output(
            ['git', 'diff', '--no-renames', '--name-only', '-z', base, head], text=True).split('\0')
        projects = affected(paths)
    print('matrix='+json.dumps({'package': projects}))
    print('has_packages='+str(bool(projects)).lower())


if __name__ == '__main__':
    main(*sys.argv[1:])
