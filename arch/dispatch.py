#!/usr/bin/env python3
"""Notify distribution, restoring only GitHub's automatic inactivity disable."""
import argparse
import json
import os
import re
import subprocess
import time

TARGET = 'fansion314/packages'


def group_uploads(commit, current_run):
    """Allow simultaneous tag uploads to enter the same signed snapshot.

    Jobs already notifying distribution never wait on one another. Every tag
    still dispatches its own AUR sync and the serialized pacman probe.
    """
    if not re.fullmatch('[a-f0-9]{40}', commit):
        raise ValueError('Invalid maintenance commit')

    def query(endpoint):
        return json.loads(subprocess.check_output(
            ['gh', 'api', f'repos/{TARGET}/actions/{endpoint}'], timeout=6, stderr=subprocess.DEVNULL))

    try:
        active = query(f'workflows/release.yml/runs?head_sha={commit}&status=in_progress&per_page=30')
        peers = [r['id'] for r in active['workflow_runs']
                 if str(r['id']) != current_run and r['head_sha'] == commit and r['event'] == 'push']
        deadline = time.monotonic()+40
        while peers and time.monotonic() < deadline:
            pending = []
            for run in peers:
                if time.monotonic() >= deadline:
                    return
                jobs = query(f'runs/{run}/jobs?filter=latest&per_page=100')['jobs']
                if any(j['name'] == 'publish' and j['status'] == 'in_progress' for j in jobs):
                    pending.append(run)
            peers = pending
            if peers:
                print('Coalescing concurrent release uploads:', len(peers), flush=True)
                time.sleep(min(6, max(0, deadline-time.monotonic())))
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError):
        print('Release timing unavailable. Dispatching this project immediately.')


def dispatch(project, platform):
    workflow = json.loads(subprocess.check_output(
        ['gh', 'api', f'repos/{TARGET}/actions/workflows/downstream.yml'], text=True))
    state = workflow['state']
    if state == 'disabled_inactivity':
        subprocess.run(['gh', 'workflow', 'enable', 'downstream.yml', '-R', TARGET], check=True)
    elif state != 'active':
        raise RuntimeError('Distribution workflow was intentionally disabled or is unavailable; leaving it unchanged')
    subprocess.run(['gh', 'workflow', 'run', 'downstream.yml', '-R', TARGET, '--ref', 'main',
                    '-f', 'project='+project, '-f', 'platform='+platform], check=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', choices=['motrix', 'deepseek-harness', 'bitwarden', 'obsidian',
                                          'python-pptx', 'fansionia-keyring', 'clash-momo', 'mihomomo', 'bw-agent',
                                          'mygo-music', 'longbridge', 'pura', 'shotori', 'microsoft-edge', 'orca-ade'])
    parser.add_argument('platform', choices=['arch', 'macos'])
    args = parser.parse_args(argv)
    if args.platform == 'macos' and args.project != 'bw-agent':
        parser.error('Only bw-agent publishes Homebrew updates')
    if args.platform == 'arch' and os.environ.get('BATCH_COMMIT'):
        group_uploads(os.environ['BATCH_COMMIT'], os.environ['GITHUB_RUN_ID'])
    dispatch(args.project, args.platform)


if __name__ == '__main__':
    main()
