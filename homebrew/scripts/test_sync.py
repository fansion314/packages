import importlib.util
from pathlib import Path
import unittest
import tempfile
import json
import hashlib
from unittest.mock import patch

from test_fixtures import release_records

spec = importlib.util.spec_from_file_location('sync', Path(__file__).with_name('sync.py'))
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


class ReleaseSelectionTests(unittest.TestCase):
    def fixture(self, revision=1):
        name = f'dnr-0.4.2-macos-arm64-r{revision}.tar.gz'
        return {'tag_name': 'v0.4.2', 'draft': False, 'prerelease': False,
                'assets': [{'name': name, 'browser_download_url': f'https://github.com/fansion314/dnr/releases/download/v0.4.2/{name}'},
                           {'name': name + '.sha256'}]}

    def test_numeric_revisions_and_incomplete_releases(self):
        incomplete = self.fixture(11)
        incomplete['assets'].pop()
        found = sync.candidates('dnr', [self.fixture(2), self.fixture(10), incomplete])
        self.assertEqual(found[-1][1]['revision'], 10)

    def test_drafts_and_prereleases_are_never_imported(self):
        for field in ['draft', 'prerelease']:
            release = self.fixture()
            release[field] = True
            self.assertEqual(sync.candidates('dnr', [release]), [])

    def test_wrong_download_host_is_rejected(self):
        release = self.fixture()
        release['assets'][0]['browser_download_url'] = 'https://example.com/package.tar.gz'
        with self.assertRaises(ValueError):
            sync.candidates('dnr', [release])

    def test_other_project_tags_are_ignored(self):
        release = self.fixture()
        release['tag_name'] = 'songjian-v0.4.2'
        self.assertEqual(sync.candidates('dnr', [release]), [])


if __name__ == '__main__':
    unittest.main()

class NewTapTests(unittest.TestCase):
    def test_shared_runtime_uses_new_tap(self):
        for project in ['pi-dnr', 'etcher-dnr']:
            _, text = sync.render(project, {'version': '1.2.3', 'release': 1, 'revision': 1,
                                           'sha256': 'a'*64, 'url': 'https://example.com/package',
                                           'repository': 'fansion314/etcher'})
            self.assertIn('fansionia/tap/dnr', text)
            self.assertNotIn('fansion314/dnr/dnr', text)


class BwAgentReleaseTests(unittest.TestCase):
    def release(self, version, revision, checksum=True):
        tag = f'v{version}'
        name = f'bw-agent-{version}-macos-arm64-r{revision}.tar.gz'
        assets = [{'name': name, 'browser_download_url': f'https://github.com/fansion314/bw-agent/releases/download/{tag}/{name}',
                   'digest': release_records()['bw-agent']['github_digest']}]
        if checksum:
            assets.append({'name': name + '.sha256'})
        return {'tag_name': tag, 'draft': False, 'prerelease': False, 'assets': assets}

    def test_numeric_selection_and_tag_family(self):
        later = self.release('1.19.10', 2)
        later['assets'] += self.release('1.19.10', 10)['assets']
        releases = [self.release('1.19.9', 10), later,
                    {**self.release('9.0.0', 1), 'tag_name': 'bw-agent-v9.0.0-1'},
                    {**self.release('8.0.0', 1), 'tag_name': 'v8.0.0-rc.1'}]
        self.assertEqual(sync.candidates('bw-agent', releases)[-1][0], [1, 19, 10, 0, 10])

    def test_latest_release_and_revision_fail_closed(self):
        older = self.release('2.0.3', 1)
        latest = self.release('2.0.4', 1)
        latest['assets'] = []
        with self.assertRaises(ValueError):
            sync.candidates('bw-agent', [older, latest])
        latest = self.release('2.0.4', 1)
        latest['assets'] += self.release('2.0.4', 2, False)['assets']
        with self.assertRaises(ValueError):
            sync.candidates('bw-agent', [older, latest])
        self.assertEqual(sync.candidates('bw-agent', [self.release('2.0.2', 1, False), older])[-1][1]['version'], '2.0.3')

    def test_independent_formula(self):
        path, formula = sync.render('bw-agent', release_records()['bw-agent'])
        self.assertEqual(path, 'Formula/bw-agent.rb')
        for field in ('version "0.1.0"', 'revision 1', 'arch: :arm64', 'macos: :sequoia',
                      'bin.install "bw-agent"', 'doc.install "README.md", "LICENSE", "docs"',
                      'Identifier=world\\.fansionia\\.bw-agent', 'Signature=adhoc', '"--data-dir"',
                      '"run/control.sock").to_s.bytesize, :<=, 100', 'deny_network_access! :test'):
            self.assertIn(field, formula)
        self.assertNotIn('service do', formula)

    def test_only_initial_absence_waits(self):
        with patch.object(sync, 'run', return_value='[[]]'):
            with self.assertRaisesRegex(sync.AwaitingFirstRelease, 'first stable bw-agent'):
                sync.release_record('bw-agent', None)
            with self.assertRaisesRegex(ValueError, 'No complete stable macOS release'):
                sync.release_record('bw-agent', release_records()['bw-agent'])
        with patch.object(sync, 'run', return_value=json.dumps([[self.release('0.1.0', 1, False)]])):
            with self.assertRaisesRegex(ValueError, 'missing its checksum'):
                sync.release_record('bw-agent', None)

    def test_source_commit_and_archive_bytes_are_bound_to_release(self):
        current = release_records()['bw-agent']
        for version, revision, sha, error in (
            ('0.0.9', 1, current['source_sha'], 'downgrade'),
            ('0.1.0', 1, 'wrong-sha', 'Invalid source commit SHA'),
            ('0.1.0', 2, '2'*40, 'immutable source commit'),
        ):
            with self.subTest(error=error), \
                    patch.object(sync, 'run', side_effect=[json.dumps([[self.release(version, revision)]]), json.dumps({'sha': sha})]), \
                    patch.object(sync, 'verified_digest') as digest, self.assertRaisesRegex(ValueError, error):
                sync.release_record('bw-agent', current)
            digest.assert_not_called()
        for checksum, error in ((current['sha256'], None), ('4'*64, 'immutable release')):
            with patch.object(sync, 'run', side_effect=[json.dumps([[self.release('0.1.0', 1)]]),
                                                       json.dumps({'sha': current['source_sha']})]), \
                    patch.object(sync, 'verified_digest', return_value=checksum):
                if error:
                    with self.assertRaisesRegex(ValueError, error):
                        sync.release_record('bw-agent', current)
                else:
                    self.assertEqual(sync.release_record('bw-agent', None), current)

    def test_primary_retirement_checks_all_bytes_before_modifying_the_tap(self):
        current = release_records()['bw-agent']
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'Formula').mkdir()
            (root/'homebrew/releases').mkdir(parents=True)
            retired = {relative: hashlib.sha256(relative.encode()).hexdigest() for relative in sync.RETIRED}
            old_formula, old_record = (root/relative for relative in retired)
            old_formula.write_text(str(old_formula.relative_to(root)))
            old_record.write_text('unrecognized bytes')
            unowned = root/'Formula/external.rb'
            unowned.write_text('keep')
            with patch.object(sync, 'TAP_ROOT', root), patch.object(sync, 'ROOT', root/'homebrew'), \
                    patch.object(sync, 'RETIRED', retired), patch.object(sync, 'release_record', return_value=current), \
                    patch.object(sync, 'render', return_value=('Formula/bw-agent.rb', 'new formula')):
                with self.assertRaisesRegex(ValueError, 'Unrecognized retired'):
                    sync.sync('bw-agent')
                self.assertTrue(old_formula.exists())
                self.assertFalse((root/'Formula/bw-agent.rb').exists())
                old_record.write_text(str(old_record.relative_to(root)))
                sync.sync('bw-agent')
                sync.sync('bw-agent')
            self.assertFalse(old_formula.exists())
            self.assertFalse(old_record.exists())
            self.assertEqual(unowned.read_text(), 'keep')
            self.assertEqual(json.loads((root/'homebrew/releases/bw-agent.json').read_text()), current)


class MirrorRenderTests(unittest.TestCase):
    def info(self, project, release=1, revision=2):
        version = '1.2.3'
        filename = f'{project}-{version}' + (f'-{release}' if release else '')
        filename += f'-macos-arm64-r{revision}.tar.gz'
        return {'repository': sync.PROJECTS[project][0], 'tag': 'upstream-tag',
                'version': version, 'release': release, 'revision': revision,
                'asset': filename, 'url': 'https://github.com/example/upstream/archive.tar.gz',
                'sha256': 'a' * 64}

    def test_all_projects_change_only_download_origin(self):
        for project in sync.PROJECTS:
            with self.subTest(project=project):
                info = self.info(project, release=0 if project == 'dnr' else 1)
                original = info.copy()
                github_path, github = sync.render(project, info)
                mirror_path, mirror = sync.render(project, info, source='cnb')
                self.assertEqual(github_path, mirror_path)
                self.assertEqual(mirror, github.replace(info['url'], sync.cnb_url(project, info)))
                self.assertIn('sha256 "' + info['sha256'] + '"', mirror)
                self.assertIn('url "https://cnb.cool/fansionia/packages/-/releases/download/', mirror)
                self.assertNotIn('fansion314/packages/', mirror)
                self.assertNotIn('@URL@', mirror)
                self.assertEqual(info, original)

    def test_tags_separate_projects_and_packaging_releases(self):
        self.assertEqual(sync.cnb_tag('dnr', self.info('dnr', release=0)), 'homebrew-dnr-v1.2.3')
        self.assertEqual(sync.cnb_tag('etcher-dnr', self.info('etcher-dnr')), 'homebrew-etcher-dnr-v1.2.3-1')
        first = self.info('pi-dnr')
        self.assertEqual(sync.cnb_tag('pi-dnr', first), 'homebrew-pi-dnr-v1.2.3-1')
        self.assertNotEqual(sync.cnb_tag('pi-dnr', first), sync.cnb_tag('pi-dnr', {**first, 'release': 2}))
        # macOS revisions have distinct immutable filenames within one version's Release.
        later = self.info('pi-dnr', revision=3)
        self.assertEqual(sync.cnb_tag('pi-dnr', first), sync.cnb_tag('pi-dnr', later))
        self.assertNotEqual(sync.cnb_url('pi-dnr', first), sync.cnb_url('pi-dnr', later))

    def test_internal_dependencies_stay_with_selected_tap(self):
        for source in ('github', 'cnb'):
            for project, dependency in [('pi-dnr', 'dnr'), ('etcher-dnr', 'dnr')]:
                with self.subTest(source=source, project=project):
                    _, recipe = sync.render(project, self.info(project), source=source)
                    self.assertIn(f'fansionia/tap/{dependency}', recipe)
                    self.assertNotIn('fansion314/packages/', recipe)

    def test_invalid_source_and_asset_identity_fail_closed(self):
        info = self.info('dnr')
        with self.assertRaises(ValueError):
            sync.render('dnr', info, source='other')
        with self.assertRaises(ValueError):
            sync.cnb_tag('unknown', info)
        for version, release in [('1.2', 1), ('../1.2.3', 1), ('1.2.3', -1), ('1.2.3', True)]:
            with self.subTest(version=version, release=release), self.assertRaises(ValueError):
                sync.cnb_tag('dnr', {**info, 'version': version, 'release': release})
        for name in ('../archive.tar.gz', '.', ''):
            with self.subTest(name=name), self.assertRaises(ValueError):
                sync.cnb_url('dnr', {**info, 'asset': name})


class VerificationTests(unittest.TestCase):
    def test_github_digest_avoids_downloading_archive(self):
        info = {'asset': 'app.tar.gz', 'tag': 'v1', 'repository': 'test/app', 'github_digest': 'sha256:'+'a'*64}
        def download(args, **kwargs):
            directory = Path(args[args.index('--dir')+1])
            (directory/'app.tar.gz.sha256').write_text('a'*64+'  app.tar.gz\n')
        with patch.object(sync.subprocess, 'run', side_effect=download) as run:
            self.assertEqual(sync.verified_digest(info), 'a'*64)
        self.assertNotIn('app.tar.gz', run.call_args.args[0])

    def test_companion_disagreement_fails_even_with_github_digest(self):
        info = {'asset': 'app.tar.gz', 'tag': 'v1', 'repository': 'test/app', 'github_digest': 'sha256:'+'a'*64}
        def download(args, **kwargs):
            (Path(args[args.index('--dir')+1])/'app.tar.gz.sha256').write_text('b'*64+'  app.tar.gz\n')
        with patch.object(sync.subprocess, 'run', side_effect=download), self.assertRaisesRegex(ValueError, 'mismatch'):
            sync.verified_digest(info)

    def test_dependency_updates_include_consumers(self):
        accepted = {p: 'old' for p in sync.PROJECTS}
        current = {**accepted, 'dnr': 'new'}
        self.assertEqual(sync.validation_projects(current, accepted), ['dnr', 'pi-dnr', 'etcher-dnr'])
        current = {**accepted, 'bw-agent': 'new'}
        self.assertEqual(sync.validation_projects(current, accepted), ['bw-agent'])
        self.assertEqual(sync.validation_projects(accepted, accepted), [])

    def test_failed_primary_install_does_not_record_acceptance(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(sync, 'ROOT', Path(directory)), \
                patch.object(sync, 'validation_inputs', return_value={'dnr': 'identity'}), \
                patch.object(sync.subprocess, 'run', side_effect=RuntimeError('install failed')):
            with self.assertRaisesRegex(RuntimeError, 'install failed'):
                sync.validate()
            self.assertFalse((Path(directory)/'verification.json').exists())
