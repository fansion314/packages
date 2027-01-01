"""Exercise the final launchers without a display, user links or an existing profile."""
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').digest()


def check(stage, home):
    cli = stage / 'usr/bin/orca-cli'
    resources = stage / 'usr/lib/orca-ade'
    app = resources / 'app.asar.unpacked'
    env = dict(HOME=str(home), PATH='/usr/bin:/bin', SHELL='/bin/bash',
               LANG='C.UTF-8', ORCA_SERVE_RUNTIME='orcad')
    project = home / 'project'
    project.mkdir()

    def rpc(*args, code=None):
        client = env.copy()
        if code:
            client['ORCA_USER_DATA_PATH'] = str(home / 'client')
            client['ORCA_PAIRING_CODE'] = code
        # Never print the offer, argv or environment on a failing pairing test.
        try:
            proc = subprocess.run([cli, *args, '--json'], cwd=project, env=client,
                                  capture_output=True, timeout=30)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f'{args[0]} timed out') from None
        if proc.returncode:
            raise RuntimeError(f'{args[0]} exited {proc.returncode}')
        response = json.loads(proc.stdout)
        assert response['ok'], args[0]
        return response['result']

    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    with (home / 'serve.log').open('w') as log:
        server = subprocess.Popen([cli, 'serve', '--supervise', '--no-pairing', '--bind',
                                   '127.0.0.1', '--port', str(port), '--refuse-public'],
                                  cwd=project, env=env, stdout=log, stderr=log)
    try:
        deadline = time.monotonic() + 60
        while server.poll() is None and time.monotonic() < deadline:
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=1):
                    break
            except OSError:
                time.sleep(0.2)
        else:
            raise RuntimeError('Supervised serve failed to listen')
        children = Path(f'/proc/{server.pid}/task/{server.pid}/children').read_text().split()
        executables = [Path(f'/proc/{pid}/exe').resolve() for pid in children]
        runtime, = [path for path in executables if path.name == 'orcad']
        assert runtime.is_relative_to(home)
        assert digest(runtime) == digest(resources / 'runtime/bun-aot/orca-runtime')
        assert not any(home.rglob('.runtime-node')) and not any(home.rglob('node'))
        print('Supervised server runs the packaged AOT in a fresh HOME', flush=True)

        offer = rpc('pair', '--address', '127.0.0.1')
        code = offer['pairingUrl']
        assert code and rpc('status', code=code)['runtime']['state'] == 'ready'
        rpc('repo', 'add', '--path', project, '--kind', 'folder', code=code)
        term = rpc('terminal', 'create', '--worktree', f'path:{project}', code=code)
        handle = term['terminal']['handle']
        try:
            rpc('terminal', 'send', '--terminal', handle, '--text',
                'printf "ORCA_PTY_%s\\n" "$((6*7))"', '--enter', code=code)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                output = rpc('terminal', 'read', '--terminal', handle, '--screen', code=code)
                if 'ORCA_PTY_42' in json.dumps(output):
                    break
                time.sleep(0.2)
            else:
                raise RuntimeError('Paired PTY did not return the computed answer')
        finally:
            rpc('terminal', 'close', '--terminal', handle, code=code)
        print('Second profile paired and read ORCA_PTY_42 over the terminal RPC')
    finally:
        server.terminate()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
            raise

    selection = app / 'out/main/orcad/orcad-local-serve-selection-entry.js'
    result = subprocess.check_output(
        [resources / 'bin/orca-ade', selection, '--user-data', home, '--app-root', app],
        env={**env, 'ORCA_SERVE_RUNTIME': 'electron', 'ELECTRON_RUN_AS_NODE': '1'},
        cwd=project, timeout=15, text=True)
    assert json.loads(result.split('ORCA_SERVE_RUNTIME ')[-1]) == {'kind': 'electron', 'reason': None}
    print('Explicit Electron selection passed')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='orca-') as directory:
        check(Path(sys.argv[1]).resolve(), Path(directory))
