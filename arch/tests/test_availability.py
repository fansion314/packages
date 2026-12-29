"""Outages defer only affected packages, with verified originals and fresh retries."""
import contextlib
import hashlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mirror
import repository
import upstream


class AvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.settings = {'architecture': 'x86_64', 'mirror': {'repository': 'test/mirror'}}
        self.state = {'repository': 'test/mirror', 'objects': {},
                      'snapshots': {'old': {'verified': True, 'routes': {}}}}

    def package(self, name, version='1.0.0', external=False):
        filename = f'{name}-{version}-1-any.pkg.tar.zst'
        package = {'project': name, 'repository': 'test/'+name, 'tag': 'v'+version,
                   'name': name, 'version': version+'-1', 'architecture': 'any', 'filename': filename,
                   'url': 'https://github.com/test/'+name+'/releases/download/v'+version+'/'+filename,
                   'signature_url': 'https://github.com/test/'+name+'/releases/download/v'+version+'/'+filename+'.sig',
                   'sha256': hashlib.sha256((name+version).encode()).hexdigest(),
                   'signature_sha256': hashlib.sha256((name+version+'sig').encode()).hexdigest()}
        if external:
            package.update(upstream=name, project=name, repository='upstream/'+name)
        return package

    def preserve(self, package):
        for suffix, prefix in [('', ''), ('.sig', 'signature_')]:
            item = {'tag': package['tag'], 'filename': package['filename']+suffix,
                    'sha256': package[prefix+'sha256']}
            self.state['snapshots']['old']['routes']['/x86_64/'+package['filename']+suffix] = item
            self.state['objects'][mirror.location('test/mirror', item['tag'], item['filename'])] = dict(item, size=1)

    def project(self, name):
        return {'id': name, 'repository': 'test/'+name, 'packages': [name], 'tag_pattern': r'^v\d+\.\d+\.\d+$'}

    def release(self, package, signed=True):
        return {'draft': False, 'tag_name': package['tag'], 'assets': [
            {'name': package['filename']+suffix, 'digest': 'sha256:'+package[prefix+'sha256'],
             'browser_download_url': package[prefix+'url']}
            for suffix, prefix in ([('', ''), ('.sig', 'signature_')] if signed else [('', '')])]}

    def test_api_and_incomplete_release_defer_old_package_and_next_sync_selects_new(self):
        old, new, normal = self.package('foo'), self.package('foo', '2.0.0'), self.package('bar', '3.0.0')
        self.preserve(old)
        settings = dict(self.settings, projects=[self.project('foo'), self.project('bar')])
        for failure in ['api', 'incomplete']:
            def github(path):
                if 'test/foo/' in path:
                    if failure == 'api':
                        raise subprocess.CalledProcessError(1, ['gh', 'api'])
                    return [[self.release(new, signed=False)]]
                return [[self.release(normal)]]
            summary = io.StringIO()
            with self.subTest(failure=failure), patch.object(repository, 'github', side_effect=github), \
                    contextlib.redirect_stdout(summary):
                selected = repository.discover(settings, {'packages': [old]}, self.state)
            frozen = next(p for p in selected if p['name'] == 'foo')
            self.assertEqual(frozen['version'], old['version'])
            self.assertTrue(frozen['archive_url'].startswith('https://cnb.cool/'))
            self.assertIn(normal, selected)
            self.assertIn('next sync retries', summary.getvalue())
        with patch.object(repository, 'github', side_effect=lambda path: [[self.release(new if 'test/foo/' in path else normal)]]):
            selected = repository.discover(settings, {'packages': [frozen]}, self.state)
        self.assertIn(new, selected)
        self.assertNotIn('archive_url', next(p for p in selected if p['name'] == 'foo'))

    def test_new_failed_package_is_skipped_but_bad_digest_or_foreign_url_is_not_an_outage(self):
        package = self.package('foo')
        settings = dict(self.settings, projects=[self.project('foo')])
        with patch.object(repository, 'github', return_value=[[self.release(package, signed=False)]]), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(repository.discover(settings), [])
        for field, value in [('digest', 'sha256:not-a-hash'), ('browser_download_url', 'https://evil.example/foo')]:
            release = self.release(package)
            release['assets'][0][field] = value
            with self.subTest(field=field), patch.object(repository, 'github', return_value=[[release]]), \
                    self.assertRaises(ValueError):
                repository.discover(settings)

    def test_download_outage_keeps_verified_old_input_while_other_packages_validate(self):
        old, new, normal = self.package('foo'), self.package('foo', '2.0.0'), self.package('bar')
        self.preserve(old)
        def download(url, path, expected):
            if url == new['url']:
                raise urllib.error.HTTPError(url, 503, 'unavailable', {}, None)
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(b'fixture')
            return path
        with tempfile.TemporaryDirectory() as temporary, patch.object(repository, 'ROOT', Path(temporary)/'arch'), \
                patch.object(repository, 'download', side_effect=download), \
                patch.object(repository, 'verify_package') as verify, contextlib.redirect_stdout(io.StringIO()):
            selected = repository.acquire_packages([new, normal], {'packages': [old]}, self.settings, self.state)
        self.assertEqual(selected[0]['sha256'], old['sha256'])
        self.assertTrue(selected[0]['signature_archive_url'].startswith('https://cnb.cool/'))
        self.assertEqual(selected[1], normal)
        self.assertEqual(verify.call_args.args[0], normal)
        with patch.object(repository, 'download', side_effect=ValueError('checksum mismatch')), self.assertRaisesRegex(ValueError, 'checksum'):
            repository.acquire_packages([new], {'packages': [old]}, self.settings, self.state)
        with tempfile.TemporaryDirectory() as temporary, patch.object(repository, 'ROOT', Path(temporary)/'arch'), \
                patch.object(repository, 'download', side_effect=download), \
                patch.object(repository, 'verify_package', side_effect=subprocess.CalledProcessError(1, ['gpgv'])), \
                self.assertRaises(subprocess.CalledProcessError):
            repository.acquire_packages([normal], None, self.settings, self.state)

    def test_missing_original_receipts_never_become_a_trusted_fallback(self):
        old = self.package('foo')
        self.preserve(old)
        self.state['snapshots']['old']['verified'] = False
        with self.assertRaisesRegex(ValueError, 'No verified immutable'):
            repository.defer_packages(self.settings, self.state, [old], 'foo', TimeoutError())

    def test_upstream_database_and_signature_outages_are_scoped_and_retry_next_run(self):
        source = {'id': 'foo', 'server': 'https://upstream.example/$arch',
                  'key': 'upstream-keys/foo.asc', 'fingerprint': 'A'*40}
        old, new = self.package('foo', external=True), self.package('foo', '2.0.0', external=True)
        new['signature_url'] = 'https://upstream.example/foo.sig'
        settings = dict(self.settings, upstreams=[source])
        for failed in ['database', 'signature']:
            def fetch(url, *args):
                if (failed == 'database' and url.endswith('.db')) or url == new['signature_url']:
                    raise urllib.error.HTTPError(url, 503, 'unavailable', {}, None)
                return b'fixture'
            with self.subTest(failed=failed), patch.object(upstream, 'fetch', side_effect=fetch), \
                    patch.object(upstream, 'verify'), patch.object(upstream, 'parse_database', return_value=[new]), \
                    patch.object(upstream.hashlib, 'sha256') as sha:
                sha.return_value.hexdigest.return_value = new['signature_sha256']
                deferred = []
                def defer(source_id, name, error):
                    deferred.append((source_id, name))
                    return [old]
                self.assertEqual(upstream.discover(settings, [], defer), [old])
                self.assertEqual(deferred, [('foo', None if failed == 'database' else 'foo')])
        with patch.object(upstream, 'fetch', return_value=b'fixture'), patch.object(upstream, 'verify'), \
                patch.object(upstream, 'parse_database', return_value=[new]):
            selected = upstream.discover(settings, [], lambda *_: self.fail('healthy source must retry normally'))
        self.assertEqual(selected[0]['version'], '2.0.0-1')

    def rename_project(self, project_id='motrix', package='motrix', previous_package='motrix-electron',
                       repo='fansion314/packages'):
        return {'id': project_id, 'repository': repo, 'packages': [package],
                'previous_package': previous_package,
                'tag_pattern': rf'^{project_id}-v\d+\.\d+\.\d+-\d+$'}

    def project_package(self, project_id, name, version='2.7.1-1', tag=None, repo='fansion314/packages',
                        arch='x86_64'):
        tag = tag or f'{project_id}-v{version}'
        filename = f'{name}-{version}-{arch}.pkg.tar.zst'
        url = f'https://github.com/{repo}/releases/download/{tag}/{filename}'
        return {'project': project_id, 'repository': repo, 'tag': tag,
                'name': name, 'version': version, 'architecture': arch, 'filename': filename,
                'url': url, 'signature_url': url+'.sig',
                'sha256': hashlib.sha256((repo+tag+filename).encode()).hexdigest(),
                'signature_sha256': hashlib.sha256((repo+tag+filename+'sig').encode()).hexdigest()}

    def test_rename_defers_old_package_until_new_name_is_released_and_recovers(self):
        project = self.rename_project()
        old = self.project_package('motrix', 'motrix-electron', '2.7.1-1')
        new = self.project_package('motrix', 'motrix', '2.7.1-2')
        peer = self.package('bar', '3.0.0')
        self.preserve(old)
        settings = dict(self.settings, projects=[project, self.project('bar')])
        # Only old-name release exists, or new-name release is unsigned, or a
        # higher tag only carries the previous package name.
        for case, motrix_releases in [
            ('new-name-missing', [self.release(old)]),
            ('new-name-unsigned', [self.release(old), self.release(new, signed=False)]),
            ('previous-name-only-higher', [self.release(old), self.release(
                self.project_package('motrix', 'motrix-electron', '2.7.1-2'))]),
        ]:
            def github(path, releases=motrix_releases):
                return [releases if 'fansion314/packages' in path else [self.release(peer)]]
            with self.subTest(case=case), patch.object(repository, 'github', side_effect=github), \
                    contextlib.redirect_stdout(io.StringIO()):
                selected = repository.discover(settings, {'packages': [old]}, self.state)
            kept = next(p for p in selected if p['project'] == 'motrix')
            self.assertEqual(kept['name'], 'motrix-electron')
            self.assertEqual(kept['version'], old['version'])
            self.assertEqual(kept['sha256'], old['sha256'])
            self.assertTrue(kept['archive_url'].startswith('https://cnb.cool/'))
            self.assertIn(peer, selected)
        # Eventual recovery selects the new name and drops archive_url.
        with patch.object(repository, 'github', side_effect=lambda path: [
                [self.release(old), self.release(new)] if 'fansion314/packages' in path else [self.release(peer)]]):
            recovered = repository.discover(settings, {'packages': [kept]}, self.state)
        renamed = next(p for p in recovered if p['project'] == 'motrix')
        self.assertEqual(renamed, new)
        self.assertNotIn('archive_url', renamed)
        # Once renamed, a higher previous-name-only release cannot supersede the new name.
        self.preserve(new)
        newer_old_name = self.project_package('motrix', 'motrix-electron', '2.7.1-3')
        with patch.object(repository, 'github', side_effect=lambda path: [
                [self.release(old), self.release(new), self.release(newer_old_name)]
                if 'fansion314/packages' in path else [self.release(peer)]]), \
                contextlib.redirect_stdout(io.StringIO()):
            after = repository.discover(settings, {'packages': [new]}, self.state)
        retained = next(p for p in after if p['project'] == 'motrix')
        self.assertEqual(retained['name'], 'motrix')
        self.assertEqual(retained['version'], new['version'])

    def test_rename_download_outage_defers_to_previous_name_and_integrity_errors_remain_fatal(self):
        project = self.rename_project()
        old = self.project_package('motrix', 'motrix-electron', '2.7.1-1')
        new = self.project_package('motrix', 'motrix', '2.7.1-2')
        peer = self.project_package('mygo-music', 'mygo-music', '1.0.0-1')
        peer_project = {'id': 'mygo-music', 'repository': 'fansion314/packages',
                        'packages': ['mygo-music'], 'tag_pattern': r'^mygo-music-v\d+\.\d+\.\d+-\d+$'}
        self.preserve(old)
        settings = dict(self.settings, projects=[project, peer_project])

        def download(url, path, expected):
            if url == new['url']:
                raise urllib.error.HTTPError(url, 503, 'unavailable', {}, None)
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(b'fixture')
            return path

        with tempfile.TemporaryDirectory() as temporary, patch.object(repository, 'ROOT', Path(temporary)/'arch'), \
                patch.object(repository, 'download', side_effect=download), \
                patch.object(repository, 'verify_package') as verify, contextlib.redirect_stdout(io.StringIO()):
            selected = repository.acquire_packages([new, peer], {'packages': [old]}, settings, self.state)
        self.assertEqual([p['name'] for p in selected], ['motrix-electron', 'mygo-music'])
        self.assertEqual(selected[0]['sha256'], old['sha256'])
        self.assertTrue(selected[0]['archive_url'].startswith('https://cnb.cool/'))
        self.assertEqual(verify.call_args.args[0], peer)

        # Checksum mismatch, bad .PKGINFO metadata, and bad signature are fatal.
        with patch.object(repository, 'download', side_effect=ValueError('checksum mismatch')), \
                self.assertRaisesRegex(ValueError, 'checksum'):
            repository.acquire_packages([new], {'packages': [old]}, settings, self.state)
        for error in [ValueError('Package metadata mismatch: pkgname'),
                      subprocess.CalledProcessError(1, ['gpgv'])]:
            with self.subTest(error=type(error).__name__), tempfile.TemporaryDirectory() as temporary, \
                    patch.object(repository, 'ROOT', Path(temporary)/'arch'), \
                    patch.object(repository, 'download', side_effect=lambda u, p, e: (
                        Path(p).parent.mkdir(parents=True, exist_ok=True), Path(p).write_bytes(b'x'), p)[2]), \
                    patch.object(repository, 'verify_package', side_effect=error), \
                    self.assertRaises(type(error)):
                repository.acquire_packages([new], {'packages': [old]}, settings, self.state)

    def test_rename_rejects_wrong_provider_in_previous_and_blocks_upstream_hijack(self):
        project = self.rename_project()
        settings = dict(self.settings, projects=[project])
        old_release = self.release(self.project_package('motrix', 'motrix-electron', '2.7.1-1'))
        for label, wrong in [
            ('wrong-project', self.project_package('other', 'motrix-electron', '2.7.1-1')),
            ('wrong-repo', self.project_package('motrix', 'motrix-electron', '2.7.1-1', repo='evil/packages')),
            ('upstream', dict(self.project_package('motrix', 'motrix-electron', '2.7.1-1'), upstream='ext')),
        ]:
            self.preserve(wrong)
            with self.subTest(phase='discover', label=label), \
                    patch.object(repository, 'github', return_value=[[old_release]]), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(repository.discover(settings, {'packages': [wrong]}, self.state), [])
            new = self.project_package('motrix', 'motrix', '2.7.1-2')
            with self.subTest(phase='acquire', label=label), \
                    patch.object(repository, 'download', side_effect=urllib.error.HTTPError(
                        new['url'], 503, 'unavailable', {}, None)), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(repository.acquire_packages([new], {'packages': [wrong]}, settings, self.state), [])

        # While new-name release is missing, occupied names block upstreams from hijacking motrix or motrix-electron.
        old = self.project_package('motrix', 'motrix-electron', '2.7.1-1')
        self.preserve(old)
        settings_with_upstream = dict(settings, upstreams=[{
            'id': 'ext', 'server': 'https://upstream.example/$arch',
            'key': 'upstream-keys/ext.asc', 'fingerprint': 'A'*40}])
        seen_occupied = []
        def fake_upstream_discover(_settings, occupied, _defer):
            seen_occupied.append(set(occupied))
            return []
        with patch.object(repository, 'github', return_value=[[old_release]]), \
                patch.object(upstream, 'discover', side_effect=fake_upstream_discover), \
                contextlib.redirect_stdout(io.StringIO()):
            repository.discover(settings_with_upstream, {'packages': [old]}, self.state)
        self.assertTrue({'motrix', 'motrix-electron'}.issubset(seen_occupied[0]))


if __name__ == '__main__':
    unittest.main()
