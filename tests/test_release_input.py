"""Trust boundary between the read-only Arch builder and the signing job."""
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
import package
import release_input as gate

SHA = 'a'*40


class ArtifactSelection(unittest.TestCase):
    def setUp(self):
        repo = dict(full_name=gate.REPO, id=101)
        self.run_record = dict(path='.github/workflows/ci.yml', event='push', head_branch='main',
                               head_sha=SHA, head_repository=repo.copy(), repository=repo,
                               id=42, status='completed', conclusion='success', run_attempt=2)
        self.job = dict(name='packages (pura) / build', started_at='2026-12-31T11:00:00Z',
                        completed_at='2026-12-31T11:10:00Z', conclusion='success')
        self.jobs = [self.job]
        self.archive = dict(id=91, name='arch-pura-v2-1', expired=False, digest='sha256:'+'1'*64,
                            created_at='2026-12-31T11:09:57Z',
                            workflow_run=dict(id=42, repository_id=101, head_repository_id=101,
                                              head_sha=SHA, head_branch='main'))
        self.artifacts = [self.archive]

    def api(self, url):
        if url.startswith('actions/workflows/ci.yml/runs?branch=main&event=push&head_sha='+SHA):
            return {'workflow_runs': [self.run_record]}
        if url.startswith('actions/runs/42/jobs?filter=latest'):
            return {'jobs': self.jobs, 'total_count': len(self.jobs)}
        if url.startswith('actions/runs/42/artifacts?'):
            return {'artifacts': self.artifacts, 'total_count': len(self.artifacts)}
        self.fail(url)

    def select(self, project='pura'):
        with patch.object(gate, 'api', side_effect=self.api):
            return gate.select(project, SHA)

    def test_successful_carried_job_keeps_the_original_attempt(self):
        self.assertEqual(self.select(), (42, 91))

    def test_failed_attempt_upload_cannot_substitute_for_later_job(self):
        self.archive['created_at'] = '2026-12-31T10:40:00Z'
        self.assertIsNone(self.select())
        self.artifacts.append(dict(self.archive, name='arch-pura-v2-2', id=92, created_at=self.job['completed_at']))
        self.assertEqual(self.select(), (42, 92))

    def test_missing_project_expiry_and_legacy_contract_rebuild(self):
        self.assertIsNone(self.select('motrix'))
        self.archive['expired'] = True
        self.assertIsNone(self.select())
        self.archive.update(expired=False, name='arch-pura')
        self.assertIsNone(self.select())
        with patch.object(gate, 'api', return_value={'workflow_runs': []}):
            self.assertIsNone(gate.select('pura', SHA))

    def test_failed_or_untrusted_ci_is_rejected(self):
        for field, value in [('head_sha', 'b'*40), ('event', 'pull_request'), ('head_branch', 'topic'),
                             ('conclusion', 'failure'), ('status', 'in_progress'), ('path', 'other.yml'),
                             ('head_repository', dict(full_name='other/packages', id=33))]:
            with self.subTest(field=field), patch.dict(self.run_record, {field: value}), self.assertRaises(ValueError):
                self.select()
        with patch.dict(self.job, conclusion='cancelled'), self.assertRaises(ValueError):
            self.select()

    def test_wrong_artifact_source_or_duplicate_fails_closed(self):
        with patch.dict(self.archive['workflow_run'], id=43), self.assertRaises(ValueError):
            self.select()
        with patch.dict(self.archive, digest=None), self.assertRaises(ValueError):
            self.select()
        self.artifacts.append(dict(self.archive, id=92))
        with self.assertRaises(ValueError):
            self.select()

    def test_dsh_needs_separate_checks(self):
        name = 'deepseek-harness'
        self.job['name'] = f'packages ({name}) / build'
        self.archive['name'] = f'arch-{name}-v2-1'
        with self.assertRaisesRegex(ValueError, 'quality gate'):
            self.select(name)
        self.jobs.append(dict(self.job, name=f'packages ({name}) / quality'))
        self.assertEqual(self.select(name), (42, 91))


class UnsignedInputs(unittest.TestCase):
    def fixture(self, tmp, project, bad_recipe=False):
        info = package.manifest(project)
        version = info['version'].replace('-', '')
        rel = info['pkgrel']
        directory = tmp/'dist'
        directory.mkdir()
        archive = directory/f"{info['package']}-{version}-{rel}-x86_64.pkg.tar.zst"
        archive.write_bytes(b'synthetic archive')
        (directory/'notes.md').write_text('notes')
        checksum = package.digest(archive)
        aur = tmp/'aur'
        package.recipes(project, aur, checksum)
        for recipe in aur.iterdir():
            meta = [f'pkgbase = {recipe.name}', f'pkgname = {recipe.name}', f'pkgver = {version}',
                    f'pkgrel = {rel}', 'arch = x86_64']
            if recipe.name.endswith('-bin'):
                meta.extend([f'source = https://github.com/{gate.REPO}/releases/download/{package.tag(info)}/{archive.name}',
                             'sha256sums = '+checksum])
                if bad_recipe:
                    (recipe/'PKGBUILD').write_text('unexpected')
            elif 'upstream' in info:
                meta.extend([f'source = packaging::git+https://github.com/{gate.REPO}.git#tag={package.tag(info)}',
                             'source = git+https://example.invalid#commit='+info['upstream']['commit']])
            (recipe/'.SRCINFO').write_text('\n'.join(meta))
        bundle = directory/f"{project}-{info['version']}-{rel}-aur.tar.gz"
        with tarfile.open(bundle, 'w:gz') as output:
            output.add(aur, arcname='aur')
        build = directory/'build-info.json'
        build.write_text(json.dumps(dict(package=info, packaging_commit=SHA, inputs=package.build_inputs(project))))
        (directory/'SHA256SUMS').write_text(''.join(f'{package.digest(p)}  {p.name}\n' for p in [archive, bundle, build]))
        pkginfo = (f"pkgname = {info['package']}\npkgver = {version}-{rel}\narch = x86_64\n"
                   "packager = Fansionia Packages <packages@fansionia.world>\n")
        return directory, pkginfo.encode()

    def verify(self, project, commit, directory, pkginfo):
        original = gate.subprocess.check_output

        def command(args, **kwargs):
            if args[0] == 'tar':
                return pkginfo
            return original(args, **kwargs)
        with patch.object(gate.subprocess, 'check_output', side_effect=command):
            gate.verify(project, commit, directory)

    def test_all_project_templates(self):
        for name in package.IDS:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                self.verify(name, SHA, *self.fixture(Path(tmp), name))

    def test_reject_substitution_before_signing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, data = self.fixture(Path(tmp), 'pura')
            with self.assertRaisesRegex(ValueError, 'commit'):
                self.verify('pura', 'b'*40, path, data)
            with self.assertRaisesRegex(ValueError, 'package identity'):
                self.verify('pura', SHA, path, data.replace(b'pura', b'other'))
            with patch.object(package, 'build_inputs', return_value={}), self.assertRaisesRegex(ValueError, 'inputs'):
                self.verify('pura', SHA, path, data)
            sums = path/'SHA256SUMS'
            sums.write_bytes(sums.read_bytes()*2)
            with self.assertRaisesRegex(ValueError, 'digest'):
                self.verify('pura', SHA, path, data)
            (path/'unlisted.pkg.tar.zst').write_bytes(b'extra')
            with self.assertRaisesRegex(ValueError, 'files'):
                self.verify('pura', SHA, path, data)

    def test_reject_tampered_template_even_with_matching_bundle_digest(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, 'template'):
            self.verify('motrix', SHA, *self.fixture(Path(tmp), 'motrix', bad_recipe=True))

    def test_existing_release_reuses_original_signed_bytes_without_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, pkginfo = self.fixture(Path(tmp), 'pura')
            (path/'notes.md').unlink()
            archive, _ = gate.filenames(package.manifest('pura'))
            (path/(archive+'.sig')).write_bytes(b'signature')
            response = dict(tag_name=package.tag(package.manifest('pura')), draft=False,
                            assets=[dict(name=p.name, digest='sha256:'+package.digest(p)) for p in path.iterdir()])

            def run(args, **kwargs):
                if args[:2] == ['gh', 'api']:
                    return gate.subprocess.CompletedProcess(args, 0, json.dumps(response).encode())
                self.assertEqual(args[:3], ['gh', 'release', 'download'])
                destination = Path(args[args.index('--dir')+1])
                for source in path.iterdir():
                    (destination/source.name).write_bytes(source.read_bytes())

            expected = json.loads((ROOT/'arch/keys/signers.json').read_text())[gate.REPO]
            with patch.object(gate.subprocess, 'run', side_effect=run), \
                    patch.object(gate, 'api', return_value={'sha': SHA}), \
                    patch.object(gate, 'verify') as verify, \
                    patch.object(gate.subprocess, 'check_output', return_value='[GNUPG:] VALIDSIG '+expected+' 0') as gpg:
                self.assertTrue(gate.published('pura', SHA, ROOT/'arch/keys'))
                verify.assert_called_once()
                gpg.return_value = '[GNUPG:] VALIDSIG unexpected 0'
                with self.assertRaisesRegex(ValueError, 'subkey'):
                    gate.published('pura', SHA, ROOT/'arch/keys')
                response['assets'][0]['digest'] = 'sha256:'+'0'*64
                with self.assertRaisesRegex(ValueError, 'digest'):
                    gate.published('pura', SHA, ROOT/'arch/keys')

    def test_only_confirmed_absence_allows_a_new_release(self):
        error = gate.subprocess.CompletedProcess([], 1, b'', b'gh: Not Found (HTTP 404)')
        with patch.object(gate.subprocess, 'run', return_value=error):
            self.assertFalse(gate.published('pura', SHA, ROOT/'arch/keys'))
            error.stderr = b'gh: Service Unavailable (HTTP 503)'
            with self.assertRaisesRegex(RuntimeError, 'release status'):
                gate.published('pura', SHA, ROOT/'arch/keys')

    def test_partial_retry_uses_published_release_before_checking_old_artifact(self):
        env = dict(GITHUB_REPOSITORY=gate.REPO, SOURCE_COMMIT=SHA, RELEASE_TAG=package.tag(package.manifest('pura')),
                   ARTIFACT_ID='123', RUNNER_TEMP='/runner')
        with tempfile.TemporaryDirectory() as tmp, patch.dict(gate.os.environ, env, GITHUB_OUTPUT=tmp+'/out'), \
                patch.object(sys, 'argv', ['gate', 'resume', 'pura']), \
                patch.object(package, 'run', return_value=SHA), patch.object(gate, 'published', return_value=True) as public, \
                patch.object(gate, 'api') as check:
            gate.main()
            public.assert_called_once_with('pura', SHA, Path('/runner/release-trust'))
            check.assert_not_called()
            self.assertEqual((Path(tmp)/'out').read_text(), 'published=true\n')
            public.return_value = False
            check.return_value = {'expired': True}
            with self.assertRaisesRegex(ValueError, 'Re-dispatch'):
                gate.main()
            check.return_value = {'expired': False}
            gate.main()
            self.assertEqual(check.call_count, 2)
