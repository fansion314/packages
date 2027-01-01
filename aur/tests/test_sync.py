import importlib.util
import hashlib
import io
import json
import sys
import tarfile
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('sync', Path(__file__).parents[1]/'scripts/sync.py')
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


class SyncTests(unittest.TestCase):
    def test_maintenance_project_keeps_frozen_state_without_reading_upstream(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root/'state').mkdir()
            state = {'repository': 'fansion314/dnr', 'packages': {'dnr-bin': {'version': '0:0.5.6-1'}}}
            (root/'state/dnr.json').write_text(json.dumps(state))
            project = {'id': 'dnr', 'repository': 'fansion314/dnr', 'maintenance': True,
                       'packages': {'dnr-bin': 'packaging/aur/dnr-bin'}}
            with patch.object(sync, 'ROOT', root), patch.object(sync, 'recipe_files') as recipe_files:
                self.assertEqual(sync.sync(project, object()), [])
            recipe_files.assert_not_called()

    def test_reject_escaping_paths(self):
        for value in ['../secret', '/root/file', 'app/../../secret', '']:
            with self.assertRaises(ValueError):
                sync.safe_path(value)

    def test_source_alias_and_arch_version(self):
        self.assertEqual(sync.source_name('app.tar.gz::https://example.com/download'), ('app.tar.gz', 'https://example.com/download'))
        self.assertEqual(sync.version(sync.metadata('pkgver = 2.0.0beta.41\npkgrel = 2\n')), '0:2.0.0beta.41-2')

    def test_missing_local_companion_fails(self):
        with self.assertRaisesRegex(ValueError, 'Missing recipe companion'):
            sync.check_local_sources({'.SRCINFO': b'source = launcher.sh\nsha256sums = SKIP\n'})

    def test_local_companion_digest_is_checked(self):
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            sync.check_local_sources({'.SRCINFO': b'source = launcher.sh\nsha256sums = bad\n', 'launcher.sh': b'changed'})

    def test_binary_sources_cannot_escape_project(self):
        with self.assertRaisesRegex(ValueError, 'this project'):
            sync.GitHub().asset('fansion314/dnr', 'https://example.com/app.tar.gz')

    def test_skip_is_replaced_with_verified_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory)/'app.tar.gz'
            file.write_bytes(b'archive')
            digest = hashlib.sha256(file.read_bytes()).hexdigest()
            class FakeGitHub:
                def asset(self, repository, url):
                    return {'name': file.name, 'digest': 'sha256:' + digest, 'size': file.stat().st_size}
                def download(self, url, expected):
                    return file
            files = {'PKGBUILD': b'pkgname=app-bin\nsha256sums=(SKIP)\n', '.SRCINFO': b'source = https://github.com/fansion314/app/releases/download/v1/app.tar.gz\nsha256sums = SKIP\n'}
            sync.pin_binary(files, 'fansion314/app', FakeGitHub())
            self.assertEqual(sync.metadata(files['.SRCINFO'].decode())['sha256sums'], [digest])
            self.assertIn(digest.encode(), files['PKGBUILD'])
            files['.SRCINFO'] = files['.SRCINFO'].replace(digest.encode(), b'0'*64)
            with self.assertRaisesRegex(ValueError, 'disagrees'):
                sync.pin_binary(files, 'fansion314/app', FakeGitHub())


class IncrementalBinaryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.archive = Path(self.temporary.name)/'app.tar.gz'
        self.archive.write_bytes(b'verified archive')
        self.url = 'https://github.com/fansion314/app/releases/download/v1/app.tar.gz'
        self.digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.files = {'PKGBUILD': b'pkgname=app-bin\nsha256sums=(SKIP)\n',
                      '.SRCINFO': ('pkgver = 1.0.0\npkgrel = 1\nsource = '+self.url+'\nsha256sums = SKIP\n').encode()}
        self.downloads = []
        test = self

        class FakeGitHub:
            def asset(self, repository, url):
                return {'name': test.archive.name, 'digest': 'sha256:'+test.digest,
                        'size': test.archive.stat().st_size}

            def download(self, url, expected):
                test.downloads.append(url)
                return test.archive

        self.github = FakeGitHub()
        pinned = dict(self.files)
        assets = sync.pin_binary(pinned, 'fansion314/app', self.github)
        self.receipt = {'version': '0:1.0.0-1', 'files': sync.file_hashes(pinned), 'assets': assets}
        self.downloads.clear()

    def test_unchanged_generated_recipe_uses_api_digests_without_body_downloads(self):
        files = dict(self.files)
        self.assertEqual(sync.pin_binary(files, 'fansion314/app', self.github, self.receipt),
                         self.receipt['assets'])
        self.assertEqual(self.downloads, [])
        self.assertEqual(sync.file_hashes(files), self.receipt['files'])

    def test_full_verification_and_changed_recipe_read_assets(self):
        sync.pin_binary(dict(self.files), 'fansion314/app', self.github, self.receipt, full=True)
        self.assertEqual(self.downloads, [self.url])
        self.downloads.clear()
        files = {**self.files, 'PKGBUILD': self.files['PKGBUILD']+b'# launcher fix\n'}
        sync.pin_binary(files, 'fansion314/app', self.github, self.receipt)
        self.assertEqual(self.downloads, [self.url])

    def test_same_version_asset_change_fails_before_downloading(self):
        self.digest = 'f'*64
        with self.assertRaisesRegex(ValueError, 'Same-version binary assets changed'):
            sync.pin_binary(dict(self.files), 'fansion314/app', self.github, self.receipt)
        self.assertEqual(self.downloads, [])

    def test_new_checksum_companion_must_match_downloaded_archive(self):
        companion = Path(self.temporary.name)/'app.tar.gz.sha256'
        companion.write_text('0'*64+'  app.tar.gz\n')
        companion_url = self.url+'.sha256'
        files = dict(self.files)
        files['.SRCINFO'] += ('source = '+companion_url+'\nsha256sums = SKIP\n').encode()
        original_asset = self.github.asset
        original_download = self.github.download

        def asset(repository, url):
            if url == companion_url:
                return {'name': companion.name, 'digest': 'sha256:'+hashlib.sha256(companion.read_bytes()).hexdigest(),
                        'size': companion.stat().st_size}
            return original_asset(repository, url)

        def download(url, expected):
            return companion if url == companion_url else original_download(url, expected)

        with patch.object(self.github, 'asset', side_effect=asset), \
             patch.object(self.github, 'download', side_effect=download), \
             self.assertRaisesRegex(ValueError, 'companion checksum mismatch'):
            sync.pin_binary(files, 'fansion314/app', self.github)


class DownloadTests(unittest.TestCase):
    def test_reuses_verified_bytes_and_repairs_corrupt_cache(self):
        archive = b'known bytes'
        digest = hashlib.sha256(archive).hexdigest()
        url = 'https://github.com/fansion314/app/releases/download/v1/app.tar.gz'

        def curl(args, **kwargs):
            Path(args[args.index('--output') + 1]).write_bytes(archive)

        with tempfile.TemporaryDirectory() as temporary, patch.object(sync, 'ROOT', Path(temporary)), \
                patch.object(sync.subprocess, 'run', side_effect=curl) as fetch:
            github = sync.GitHub()
            cached = github.download(url, digest)
            self.assertEqual(cached, github.download(url+'.same-bytes', digest))
            fetch.assert_called_once()
            cached.write_bytes(b'corrupt')
            self.assertEqual(github.download(url, digest).read_bytes(), archive)
            self.assertEqual(fetch.call_count, 2)
            with self.assertRaisesRegex(ValueError, 'Checksum mismatch'):
                github.download(url, '0'*64)
            self.assertEqual(list(cached.parent.iterdir()), [cached])


if __name__ == '__main__':
    unittest.main()

class MultiPackageReleaseTests(unittest.TestCase):
    def setUp(self):
        self.settings = {'tag_pattern': r'^motrix-v([0-9]+)\.([0-9]+)\.([0-9]+)(?:-(alpha|beta|rc)\.([0-9]+))?-([1-9][0-9]*)$'}

    def test_numeric_version_and_prerelease_order(self):
        values = ['motrix-v2.0.0-beta.9-2', 'motrix-v2.0.0-beta.10-1', 'motrix-v2.0.0-1', 'motrix-v2.0.0-2', 'motrix-v2.0.1-alpha.1-1']
        self.assertEqual(sorted(reversed(values), key=lambda t: sync.release_key(self.settings, t)), values)

    def test_mygo_release_pattern_matches_the_sort_key_contract(self):
        sources = json.loads((Path(__file__).parents[1]/'sources.json').read_text())
        project = next(p for p in sources['projects'] if p['id'] == 'mygo-music')
        self.assertEqual(sync.release_key(project['release_bundle'], 'mygo-music-v0.1.20-1'),
                         (0, 1, 20, 3, 0, 1))

    def test_orca_release_bundle_is_stable_and_preserves_electron_recipe_names(self):
        sources = json.loads((Path(__file__).parents[1]/'sources.json').read_text())
        project = next(p for p in sources['projects'] if p['id'] == 'orca-ade')
        self.assertEqual(project['packages'], {name: 'aur/'+name for name in
                                              ('orca-ade-electron', 'orca-ade-electron-bin')})
        self.assertEqual(sync.release_key(project['release_bundle'], 'orca-ade-v1.4.326-1'),
                         (1, 4, 326, 3, 0, 1))
        with self.assertRaises(ValueError):
            sync.release_key(project['release_bundle'], 'orca-ade-v1.4.327-beta.1-1')

    def test_other_packages_are_not_candidates(self):
        with self.assertRaises(ValueError):
            sync.release_key(self.settings, 'obsidian-v2.0.0-1')


class FirstReleaseCases:
    tag_template = '{project}-v{version}-{revision}'

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        patcher = patch.object(sync, 'ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        sources = json.loads((Path(__file__).parents[1]/'sources.json').read_text())
        self.project = next(project for project in sources['projects'] if project['id'] == self.project_id)
        self.tag = self.tag_template.format(project=self.project_id, version=self.pkgver, revision=self.pkgrel)
        self.releases = [
            {'tag_name': self.tag, 'draft': True, 'assets': []},
            {'tag_name': f'{self.project_id}-v9.0.0-beta.1-1', 'draft': False, 'assets': []},
            {'tag_name': f'{self.project_id}-v9.0.0-0', 'draft': False, 'assets': []},
            {'tag_name': f'{self.project_id}-v9.0-1', 'draft': False, 'assets': []},
        ]
        self.github = sync.GitHub()

    def test_full_sync_continues_before_publication_then_adds_both_recipes(self):
        self.assertEqual(self.project['packages'], {name: f'aur/{name}' for name in self.package_names})
        frozen = {'id': 'dnr', 'repository': 'fansion314/dnr', 'maintenance': True,
                  'packages': {'dnr-bin': 'packaging/aur/dnr-bin'}}
        state = self.root/'state'
        state.mkdir()
        (state/'dnr.json').write_text(json.dumps({'repository': frozen['repository'], 'packages': frozen['packages']}))
        (self.root/'sources.json').write_text(json.dumps({'projects': [self.project, frozen]}))
        bundle = self.root/f'{self.project_id}-{self.pkgver}-{self.pkgrel}-aur.tar.gz'
        with tarfile.open(bundle, 'w:gz') as archive:
            for name, directory in self.project['packages'].items():
                entries = {
                    'PKGBUILD': f'pkgname={name}\n',
                    '.SRCINFO': (f'pkgbase = {name}\npkgname = {name}\npkgver = {self.pkgver}\n'
                                 f'pkgrel = {self.pkgrel}\narch = x86_64\n'),
                }
                for filename, contents in entries.items():
                    data = contents.encode()
                    info = tarfile.TarInfo(f'{directory}/{filename}')
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
        url = f'https://github.com/{self.project["repository"]}/releases/download/{self.tag}/{bundle.name}'
        digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
        changed_file = self.root/'.cache/changed.json'
        receipt = state/f'{self.project_id}.json'
        with patch.object(sync, 'GitHub', return_value=self.github), \
                patch.object(self.github, 'releases', return_value=self.releases), \
                patch.object(self.github, 'download', return_value=bundle) as download, \
                patch.object(sys, 'argv', ['sync.py', '--full']):
            sync.main()
            self.assertEqual(json.loads(changed_file.read_text()), ['dnr-bin'])
            self.assertFalse(receipt.exists())
            for name in self.package_names:
                self.assertFalse((self.root/'packages'/name).exists())
            download.assert_not_called()

            self.releases.append({'tag_name': self.tag, 'draft': False, 'assets': [
                {'name': bundle.name, 'browser_download_url': url, 'digest': 'sha256:'+digest},
            ]})
            sync.main()

        self.assertEqual(json.loads(changed_file.read_text()), [*self.package_names, 'dnr-bin'])
        generated = json.loads(receipt.read_text())
        self.assertEqual(generated['reference'], self.tag)
        self.assertEqual(set(generated['packages']), set(self.package_names))
        for name in self.package_names:
            self.assertEqual(generated['packages'][name]['version'], f'0:{self.pkgver}-{self.pkgrel}')
            self.assertTrue((self.root/'packages'/name/'PKGBUILD').is_file())
        download.assert_called_once_with(url, digest)

    def test_matching_release_with_missing_bundle_still_fails(self):
        self.releases.append({'tag_name': self.tag, 'draft': False, 'assets': []})
        with patch.object(self.github, 'releases', return_value=self.releases), \
                self.assertRaisesRegex(ValueError, 'Latest matching release has no recipe bundle'):
            sync.sync(self.project, self.github)

    def test_absence_after_publication_and_unconfigured_absence_still_fail(self):
        bundle = {key: value for key, value in self.project['release_bundle'].items() if key != 'allow_unreleased'}
        with patch.object(self.github, 'releases', return_value=self.releases):
            with self.assertRaises(sync.NoPublishedRecipeBundle):
                sync.sync(dict(self.project, release_bundle=bundle), self.github)
            (self.root/'packages'/self.package_names[0]).mkdir(parents=True)
            with self.assertRaises(sync.NoPublishedRecipeBundle):
                sync.sync(self.project, self.github)
            (self.root/'packages'/self.package_names[0]).rmdir()
            (self.root/'state').mkdir()
            (self.root/'state'/f'{self.project_id}.json').write_text('{}')
            with self.assertRaises(sync.NoPublishedRecipeBundle):
                sync.sync(self.project, self.github)


class PuraFirstReleaseTests(FirstReleaseCases, unittest.TestCase):
    project_id = 'pura'
    package_names = ('pura', 'pura-bin')
    pkgver = '2.2.1'
    pkgrel = '1'


class ShotoriFirstReleaseTests(FirstReleaseCases, unittest.TestCase):
    project_id = 'shotori'
    package_names = ('shotori-kwin', 'shotori-kwin-bin')
    pkgver = '0.23.0'
    pkgrel = '2'


class BwAgentFirstReleaseTests(FirstReleaseCases, unittest.TestCase):
    project_id = 'bw-agent'
    package_names = ('bw-agent', 'bw-agent-bin')
    pkgver = '0.1.0'
    pkgrel = '1'
    tag_template = 'v{version}'

    def test_prerelease_marked_with_bare_tag_is_not_stable(self):
        release = dict(tag_name=self.tag, draft=False, prerelease=True, assets=[])
        with patch.object(self.github, 'releases', return_value=[release]), \
                self.assertRaises(sync.NoPublishedRecipeBundle):
            sync.recipe_files(self.project, self.github)

    def test_bare_tag_sorting_keeps_packaging_revision(self):
        settings = self.project['release_bundle']
        self.assertEqual(sync.release_key(settings, self.tag), (0, 1, 0, 3, 0, 1))
        self.assertGreater(sync.release_key(settings, 'v0.1.10'), sync.release_key(settings, 'v0.1.9'))
        for tag in ('v0.1.1-1', 'v0.1.1-rc.1', 'bw-agent-v0.1.1-1'):
            with self.subTest(tag=tag), self.assertRaisesRegex(ValueError, 'Unexpected release tag'):
                sync.release_key(settings, tag)

    def test_latest_bundle_requires_exact_name_and_origin(self):
        filename = 'bw-agent-0.1.0-1-aur.tar.gz'
        url = f'https://github.com/fansion314/bw-agent/releases/download/{self.tag}/{filename}'
        for asset in [dict(name='bw-agent-0.1.0-2-aur.tar.gz', browser_download_url=url),
                      dict(name=filename, browser_download_url=url.replace('fansion314', 'other'))]:
            releases = self.releases + [{'tag_name': self.tag, 'draft': False, 'assets': [asset]}]
            with self.subTest(asset=asset), patch.object(self.github, 'releases', return_value=releases), \
                    patch.object(self.github, 'download') as download, \
                    self.assertRaisesRegex(ValueError, 'Unexpected recipe bundle asset'):
                sync.sync(self.project, self.github)
            download.assert_not_called()

    def test_mismatched_binary_recipe_version_prevents_writing_either_recipe(self):
        files = {}
        for name in self.package_names:
            revision = '2' if name.endswith('-bin') else self.pkgrel
            files[f'aur/{name}/PKGBUILD'] = b'# fixture\n'
            files[f'aur/{name}/.SRCINFO'] = (f'pkgbase = {name}\npkgname = {name}\npkgver = {self.pkgver}\n'
                                           f'pkgrel = {revision}\narch = x86_64\n').encode()
        with patch.object(sync, 'recipe_files', return_value=(self.tag, files)), \
                self.assertRaisesRegex(ValueError, 'recipe version does not match release tag'):
            sync.sync(self.project, self.github)
        self.assertFalse((self.root/'packages').exists())
        self.assertFalse((self.root/'state').exists())


class SharedMomoReleaseTests(unittest.TestCase):
    def test_each_project_selects_its_own_release_bundle(self):
        sources = json.loads((Path(__file__).parents[1]/'sources.json').read_text())
        projects = [p for p in sources['projects'] if p['id'] in ('clash-momo', 'mihomomo')]
        self.assertEqual({p['id'] for p in projects}, {'clash-momo', 'mihomomo'})
        with tempfile.TemporaryDirectory() as temporary:
            files = {}
            releases = []
            for name, version in [('clash-momo', '0.1.0'), ('mihomomo', '0.1.0'),
                                  ('clash-momo', '0.2.0')]:
                tag = f'{name}-v{version}-1'
                archive = Path(temporary)/f'{tag}.tar.gz'
                with tarfile.open(archive, 'w:gz') as bundle:
                    content = f'pkgver={version}\n'.encode()
                    info = tarfile.TarInfo(f'aur/{name}/PKGBUILD')
                    info.size = len(content)
                    bundle.addfile(info, io.BytesIO(content))
                url = f'https://github.com/fansion314/momo/releases/download/{tag}/{name}-aur.tar.gz'
                files[url] = archive
                releases.append({'tag_name': tag, 'draft': False, 'assets': [{
                    'name': f'{name}-aur.tar.gz', 'browser_download_url': url,
                    'digest': 'sha256:'+hashlib.sha256(archive.read_bytes()).hexdigest()}]})
            releases.append({'tag_name': 'mihomomo-v9.0.0-1', 'draft': True, 'assets': []})

            class FakeGitHub:
                def releases(self, repository):
                    assert repository == 'fansion314/momo'
                    return releases

                def download(self, url, digest):
                    file = files[url]
                    assert hashlib.sha256(file.read_bytes()).hexdigest() == digest
                    return file

            selected = {p['id']: sync.recipe_files(p, FakeGitHub()) for p in projects}
            self.assertEqual(selected['clash-momo'][0], 'clash-momo-v0.2.0-1')
            self.assertEqual(selected['mihomomo'][0], 'mihomomo-v0.1.0-1')
            for project in projects:
                self.assertEqual(set(selected[project['id']][1]),
                                 {f'aur/{project["id"]}/PKGBUILD'})


class RetiredProjectTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.patcher = patch.object(sync, 'ROOT', self.root)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.project = {'id': 'mygo-music', 'repository': 'fansion314/packages',
                        'packages': {'mygo-music': 'aur/mygo-music'},
                        'retires': [{'id': 'mygo-cloudmusic',
                                     'packages': ['mygo-cloudmusic', 'mygo-cloudmusic-bin']}]}
        (self.root/'state').mkdir()
        records = {}
        for name in self.project['retires'][0]['packages']:
            directory = self.root/'packages'/name
            directory.mkdir(parents=True)
            content = ('pkgname='+name+'\n').encode()
            (directory/'PKGBUILD').write_bytes(content)
            records[name] = {'files': {'PKGBUILD': hashlib.sha256(content).hexdigest()}}
        self.state = self.root/'state/mygo-cloudmusic.json'
        self.state.write_text(json.dumps({'repository': 'fansion314/packages', 'packages': records}))

    def assert_old_exists(self):
        self.assertTrue(self.state.is_file())
        for name in self.project['retires'][0]['packages']:
            self.assertTrue((self.root/'packages'/name/'PKGBUILD').is_file())

    def test_explicit_retirement_removes_only_owned_outputs_and_is_idempotent(self):
        unrelated = self.root/'packages/unrelated'
        unrelated.mkdir()
        (unrelated/'PKGBUILD').write_text('keep me')
        sync.retire_projects(self.project, [self.project])
        self.assertFalse(self.state.exists())
        for name in self.project['retires'][0]['packages']:
            self.assertFalse((self.root/'packages'/name).exists())
        self.assertEqual((unrelated/'PKGBUILD').read_text(), 'keep me')
        sync.retire_projects(self.project, [self.project])

    def test_active_ownership_cannot_be_retired(self):
        for active in [{'id': 'mygo-cloudmusic', 'packages': {}},
                       {'id': 'unrelated', 'packages': {'mygo-cloudmusic-bin': ''}}]:
            with self.subTest(active=active), self.assertRaisesRegex(ValueError, 'active'):
                sync.retire_projects(self.project, [self.project, active])
            self.assert_old_exists()

    def test_unrecorded_or_modified_files_prevent_all_cleanup(self):
        directory = self.root/'packages/mygo-cloudmusic-bin'
        for file, content in [('notes.txt', 'handwritten'), ('PKGBUILD', 'modified')]:
            with self.subTest(file=file):
                target = directory/file
                old = target.read_bytes() if target.exists() else None
                target.write_text(content)
                with self.assertRaisesRegex(ValueError, 'differs from recorded'):
                    sync.retire_projects(self.project, [self.project])
                self.assert_old_exists()
                if old is None:
                    target.unlink()
                else:
                    target.write_bytes(old)

    def test_missing_or_different_state_is_not_ownership(self):
        original = self.state.read_bytes()
        self.state.unlink()
        with self.assertRaisesRegex(ValueError, 'Missing ownership'):
            sync.retire_projects(self.project, [self.project])
        self.state.write_text(json.dumps({'repository': 'someone/else', 'packages': {}}))
        with self.assertRaisesRegex(ValueError, 'ownership differs'):
            sync.retire_projects(self.project, [self.project])
        self.state.write_bytes(original)
        self.assert_old_exists()

    def test_unsafe_names_and_symlinks_do_not_delete_outputs(self):
        for name in ['../mygo-cloudmusic', 'nested/name', '/mygo-cloudmusic']:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'Unsafe'):
                sync.retire_projects({**self.project, 'retires': [{'id': name, 'packages': ['old']}]}, [self.project])
        directory = self.root/'packages/mygo-cloudmusic-bin'
        (directory/'external').symlink_to(self.root/'state')
        with self.assertRaisesRegex(ValueError, 'Unsafe retired package entry'):
            sync.retire_projects(self.project, [self.project])
        self.assert_old_exists()

    def run_main(self, arguments, result=None, error=None):
        (self.root/'sources.json').write_text(json.dumps({'projects': [self.project]}))
        with patch('sys.argv', ['sync.py', *arguments]), \
             patch.object(sync, 'sync', return_value=result or [], side_effect=error) as synchronize:
            sync.main()
        return synchronize

    def test_targeted_and_full_sync_retire_after_success_even_when_unchanged(self):
        self.run_main(['mygo-music'])
        self.assertFalse(self.state.exists())
        # A later full sync sees the declaration and safely does nothing.
        self.run_main([])
        self.assertEqual(json.loads((self.root/'.cache/changed.json').read_text()), [])

    def test_manual_full_mode_validates_unchanged_selected_recipes(self):
        synchronize = self.run_main(['--full', 'mygo-music'])
        self.assertTrue(synchronize.call_args.kwargs['full'])
        self.assertEqual(json.loads((self.root/'.cache/changed.json').read_text()), ['mygo-music'])

    def test_failed_successor_sync_keeps_old_recipes_and_state(self):
        for error in [ValueError('no published bundle'), ValueError('checksum mismatch')]:
            with self.subTest(error=str(error)), self.assertRaises(ValueError):
                self.run_main(['mygo-music'], error=error)
            self.assert_old_exists()
            self.assertFalse((self.root/'.cache/changed.json').exists())


class IncompleteReleaseTests(unittest.TestCase):
    # The latest release must finish publishing before recipes can move forward.
    def test_missing_latest_bundle_cannot_fall_back_to_an_older_release(self):
        class FakeGitHub:
            def releases(self, repository):
                return [{'tag_name': 'mygo-music-v0.1.22-1', 'draft': False, 'assets': []},
                        {'tag_name': 'mygo-music-v0.1.21-1', 'draft': False, 'assets': [
                            {'name': 'old-aur.tar.gz'}]}]
        sources = json.loads((Path(__file__).parents[1]/'sources.json').read_text())
        project = next(p for p in sources['projects'] if p['id'] == 'mygo-music')
        with self.assertRaisesRegex(ValueError, 'Latest matching release has no recipe bundle'):
            sync.recipe_files(project, FakeGitHub())
