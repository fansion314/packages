"""Exercise cache planning with a fake builder. No dependency install or build."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class BuilderCacheTests(unittest.TestCase):
    def plan(self, project, toolchain='stable'):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            fake = work/'pacman'
            fake.write_text('#!/bin/sh\necho "$TOOLCHAIN $*"\n')
            fake.chmod(0o755)
            envfile, output = work/'env', work/'out'
            envfile.touch()
            output.touch()
            env = dict(os.environ, PATH=str(work)+':'+os.environ['PATH'], TOOLCHAIN=toolchain,
                       GITHUB_ENV=str(envfile), GITHUB_OUTPUT=str(output), GITHUB_WORKSPACE=str(ROOT))
            subprocess.run(['bash', 'scripts/build-cache.sh', project], check=True, cwd=ROOT, env=env)
            return output.read_text(), envfile.read_text()

    def test_project_and_toolchain_isolation(self):
        output, env = self.plan('motrix')
        self.assertIn('/home/builder/.cache/sccache', output)
        self.assertIn('/home/builder/.cargo/registry/cache', output)
        self.assertIn(str(ROOT/'.pnpm-store'), output)
        self.assertIn(f'pnpm_config_store_dir={ROOT}/.pnpm-store', env)
        self.assertNotIn('credentials', output)
        self.assertNotIn('node_modules', output)
        self.assertNotEqual(output.splitlines()[0], self.plan('motrix', 'new')[0].splitlines()[0])
        self.assertNotEqual(output.splitlines()[0], self.plan('orca-ade')[0].splitlines()[0])

    def test_native_and_binary_paths(self):
        self.assertIn('/home/builder/go/pkg/mod', self.plan('mygo-music')[0])
        self.assertNotIn('pnpm', self.plan('pura')[0])
        self.assertEqual(self.plan('longbridge'), ('', ''))
