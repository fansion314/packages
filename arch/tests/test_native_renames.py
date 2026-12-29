"""Run real libalpm replacement decisions against small signed fixtures on Arch CI."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'scripts'))
from package import manifest, recipes


@unittest.skipUnless(os.environ.get('CI_ARCH_REPOSITORY') == '1' and shutil.which('repo-add'),
                     'requires disposable native Arch CI with repo-add')
class NativeRenameTests(unittest.TestCase):
    def test_versioned_replacements_leave_paru_variants_and_other_builds_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gpg, repo = root/'gpg', root/'repo'
            gpg.mkdir(mode=0o700)
            repo.mkdir()
            env = dict(os.environ, GNUPGHOME=str(gpg), LC_ALL='C')
            def run(*args):
                return subprocess.check_output(args, env=env, cwd=root, text=True).strip()
            run('gpg', '--batch', '--passphrase', '', '--quick-generate-key',
                'Disposable upgrade test', 'ed25519', 'sign', '1d')
            key = root/'test.asc'
            key.write_text(run('gpg', '--armor', '--export')+'\n')
            fingerprint = next(line.split(':')[9] for line in run('gpg', '--with-colons', '--list-keys').splitlines()
                               if line.startswith('fpr:'))
            trust = root/'trust'
            trust.mkdir(mode=0o700)
            for action in [('--init',), ('--add', key), ('--lsign-key', fingerprint)]:
                run('pacman-key', '--gpgdir', trust, *action)

            def fixture(name, version, relations=''):
                path = repo/f'{name}-{version}-any.pkg.tar.zst'
                (root/'.PKGINFO').write_text(f'pkgname = {name}\npkgbase = {name}\npkgver = {version}\n'
                      f'pkgdesc = test\narch = any\nsize = 1\nbuilddate = 1700000000\nlicense = MIT\n{relations}\n')
                (root/name).write_text('x')
                run('bsdtar', '--zstd', '-cf', path, '.PKGINFO', name)
                run('gpg', '--batch', '--detach-sign', path)
                return path

            new, old, local, binary = [], [], [], []
            projects = json.loads((ROOT/'arch/sources.json').read_text())['projects']
            for project in projects:
                if 'previous_package' not in project:
                    continue
                info = manifest(project['id'])
                parent = recipes(project['id'], root/'recipes', pacman=True)
                short, source = info['package'], info['aur_package']
                self.assertEqual(source, project['previous_package'])
                version = info['version'].replace('-', '')+'-'+str(info['pkgrel'])
                fields = run('bash', '-ec', """
                    source "$1"
                    printf 'provides = %s\\n' "${provides[@]}"
                    printf 'conflict = %s\\n' "${conflicts[@]}"
                    printf 'replaces = %s\\n' "${replaces[@]}"
                    """, 'fixture', parent/source/'PKGBUILD')
                new.append(fixture(short, version, fields))
                last = info['legacy_versions'][0]
                old.append(fixture(source, last))
                local.append(fixture(source, version))
                binary.append(fixture(source+'-bin', last, f'provides = {source}={last.split("-")[0]}'))
            self.assertEqual(len(new), 4)
            run('repo-add', '--include-sigs', '--sign', '--key', fingerprint, repo/'test.db.tar.gz', *new)
            config = root/'pacman.conf'
            config.write_text('[options]\nArchitecture = auto\nSigLevel = Required TrustedOnly\n'
                              f'LocalFileSigLevel = Required TrustedOnly\n[test]\nServer = {repo.as_uri()}\n')
            for label, inputs, expected in [('legacy', old, new), ('local', local, local),
                                             ('binary', binary, binary),
                                             ('third-party', [fixture('motrix-electron', '1.8.19-2')], None)]:
                with self.subTest(label=label):
                    system = root/label
                    for folder in ['var/lib/pacman', 'var/cache/pacman/pkg', 'var/log']:
                        (system/folder).mkdir(parents=True)
                    command = ['pacman', '--root', system, '--config', config, '--gpgdir', trust, '--noconfirm']
                    run(*command, '-Sy')
                    run(*command, '-U', *inputs)
                    run(*command, '-Syu')
                    self.assertEqual(set(run(*command, '-Q').splitlines()),
                                     {run(*command, '-Qp', p) for p in expected or inputs})
                    print('PACMAN_RENAME_FIXTURE_OK', label)
            for home in [trust, gpg]:
                run('gpgconf', '--homedir', home, '--kill', 'gpg-agent')
