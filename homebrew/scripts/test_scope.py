import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class ScopedSyncTests(unittest.TestCase):
    def invoke(self, project, generator_exit=0):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            log = directory / "calls"
            for executable in ("python3", "bash"):
                path = directory / executable
                path.write_text('#!/bin/sh\nprintf "%s\\n" "' + executable + ' $*" >> "$CALL_LOG"\n'
                                + (f'exit {generator_exit}\n' if executable == 'python3' else ''))
                path.chmod(0o755)
            outputs = directory/'outputs'
            env = dict(os.environ, PATH=f"{directory}:{os.environ['PATH']}", CALL_LOG=str(log), GITHUB_OUTPUT=str(outputs))
            result = subprocess.run(['/bin/bash', str(ROOT / 'scripts/sync.sh'), 'homebrew', project],
                                    cwd=ROOT, env=env, capture_output=True, text=True)
            return result, log.read_text().splitlines() if log.exists() else [], outputs.read_text() if outputs.exists() else ''

    def test_scoped_projects_forward_to_generator_and_install(self):
        for project, expected in [('bw-agent', 'bw-agent'), ('', '')]:
            with self.subTest(project=project):
                result, calls, _ = self.invoke(project)
                self.assertEqual(result.returncode, 0, result.stderr)
                suffix = f' {expected}' if expected else ''
                self.assertEqual(calls, [f'python3 homebrew/scripts/sync.py{suffix}',
                                         'python3 homebrew/scripts/sync.py --validate',
                                         'bash scripts/commit-generated.sh homebrew'])

    def test_maintenance_project_stops_before_sync(self):
        for project in ['dnr', 'pi', 'etcher', 'clash-momo', 'mihomomo', 'unexpected']:
            result, calls, _ = self.invoke(project)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(calls, [])

    def test_initial_wait_skips_install_and_commit_but_other_errors_fail(self):
        for generator_exit, expected, output in ((78, 0, 'waiting=true\n'), (1, 1, '')):
            result, calls, outputs = self.invoke('bw-agent', generator_exit)
            self.assertEqual(result.returncode, expected, result.stderr)
            self.assertEqual(calls, ['python3 homebrew/scripts/sync.py bw-agent'])
            self.assertEqual(outputs, output)
