"""Rename-safe pacman publication, orca-ade registration, monotonicity, and Worker instructions."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

ARCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ARCH))
import mirror
import repository


def simple_vercmp(a, b):
    ka, kb = repository.version_key('v'+a), repository.version_key('v'+b)
    return (ka > kb) - (ka < kb)


class RenamePublicationTests(unittest.TestCase):
    def setUp(self):
        self.settings = {'architecture': 'x86_64', 'repository': 'fansionia',
                         'pages_url': 'https://pages.example', 'public_url': 'https://packages.example',
                         'keep_snapshots': 32,
                         'mirror': {'repository': 'test/mirror', 'max_bytes': 1024*1024}}
        self.state = {'repository': 'test/mirror', 'objects': {},
                      'snapshots': {'old': {'verified': True, 'routes': {}}}}

    def project(self, project_id='motrix', package='motrix', previous_package='motrix-electron',
                repo='fansion314/packages'):
        item = {'id': project_id, 'repository': repo, 'packages': [package],
                'tag_pattern': rf'^{project_id}-v([0-9]+)\.([0-9]+)\.([0-9]+)-([0-9]+)$'}
        if previous_package is not None:
            item['previous_package'] = previous_package
        return item

    def package(self, project_id, name, version='2.7.1-1', tag=None, repo='fansion314/packages',
                arch='x86_64'):
        tag = tag or f'{project_id}-v{version}'
        filename = f'{name}-{version}-{arch}.pkg.tar.zst'
        url = f'https://github.com/{repo}/releases/download/{tag}/{filename}'
        return {'project': project_id, 'repository': repo, 'tag': tag,
                'name': name, 'version': version, 'architecture': arch, 'filename': filename,
                'url': url, 'signature_url': url+'.sig',
                'sha256': hashlib.sha256((repo+tag+filename).encode()).hexdigest(),
                'signature_sha256': hashlib.sha256((repo+tag+filename+'sig').encode()).hexdigest()}

    def release(self, package, signed=True):
        assets = [{'name': package['filename'], 'digest': 'sha256:'+package['sha256'],
                   'browser_download_url': package['url']}]
        if signed:
            assets.append({'name': package['filename']+'.sig',
                           'digest': 'sha256:'+package['signature_sha256'],
                           'browser_download_url': package['signature_url']})
        return {'draft': False, 'tag_name': package['tag'], 'assets': assets}

    def preserve(self, package):
        for suffix, prefix in [('', ''), ('.sig', 'signature_')]:
            item = {'tag': package['tag'], 'filename': package['filename']+suffix,
                    'sha256': package[prefix+'sha256']}
            self.state['snapshots']['old']['routes']['/x86_64/'+package['filename']+suffix] = item
            self.state['objects'][mirror.location('test/mirror', item['tag'], item['filename'])] = dict(item, size=1)

    def test_sources_json_registers_renames_and_orca_ade(self):
        sources = json.loads((ARCH/'sources.json').read_text())
        projects = {p['id']: p for p in repository.validate_projects(sources)}
        expected_renames = {
            'motrix': ('motrix', 'motrix-electron'),
            'deepseek-harness': ('dsh', 'dsh-electron'),
            'bitwarden': ('bitwarden', 'bitwarden-electron'),
            'obsidian': ('obsidian', 'obsidian-electron'),
        }
        for project_id, (package, previous_package) in expected_renames.items():
            self.assertEqual(projects[project_id]['repository'], 'fansion314/packages')
            self.assertEqual(projects[project_id]['packages'], [package])
            self.assertEqual(projects[project_id]['previous_package'], previous_package)

        orca = projects['orca-ade']
        self.assertEqual(orca['repository'], 'fansion314/packages')
        self.assertEqual(orca['packages'], ['orca-ade'])
        self.assertNotIn('previous_package', orca)
        self.assertIsNotNone(re.fullmatch(orca['tag_pattern'], 'orca-ade-v1.4.326-1'))
        self.assertIsNotNone(re.fullmatch(orca['tag_pattern'], 'orca-ade-v1.4.326-2'))
        self.assertIsNone(re.fullmatch(orca['tag_pattern'], 'orca-ade-v1.4.326-rc.1-1'))
        self.assertIsNone(re.fullmatch(orca['tag_pattern'], 'orca-ade-v1.4.326-beta.1-1'))
        self.assertLess(repository.version_key('orca-ade-v1.4.326-1'),
                        repository.version_key('orca-ade-v1.4.326-2'))

        # First run skips missing orca-ade cleanly; once published it is selected.
        orca_pkg = self.package('orca-ade', 'orca-ade', '1.4.326-1')
        settings = dict(self.settings, projects=[orca])
        with patch.object(repository, 'github', return_value=[[]]), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(repository.discover(settings, {'packages': []}, self.state), [])
        with patch.object(repository, 'github', return_value=[[self.release(orca_pkg)]]):
            self.assertEqual(repository.discover(settings, {'packages': []}, self.state), [orca_pkg])

    def test_invalid_previous_package_configuration_fails_closed(self):
        for bad in [
            [dict(self.project(), previous_package='')],
            [dict(self.project(), previous_package=['motrix-electron'])],
            [dict(self.project(), previous_package='motrix')],
            [dict(self.project(), packages=['motrix', 'motrix-extra'], previous_package='motrix-electron')],
            [self.project('motrix', 'motrix', 'motrix-electron'),
             self.project('other', 'other', 'motrix-electron')],
            [self.project('motrix', 'motrix', 'motrix-electron'),
             self.project('other', 'motrix-electron', None)],
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                repository.validate_projects({'projects': bad})

    def test_monotonicity_across_rename_rejects_downgrade_same_version_and_regression(self):
        project = self.project()
        settings = dict(self.settings, projects=[project])
        old = self.package('motrix', 'motrix-electron', '2.7.1-1')
        upgraded = self.package('motrix', 'motrix', '2.7.1-2')
        same_version = self.package('motrix', 'motrix', '2.7.1-1')
        downgrade = self.package('motrix', 'motrix', '2.7.0-1')

        # Strictly higher version across rename succeeds.
        repository.ensure_monotonic([upgraded], {'packages': [old]}, simple_vercmp, settings=settings)

        # Deferred exact previous package succeeds when pre-rename.
        deferred_old = dict(old, archive_url='https://cnb.cool/test/mirror/-/releases/download/t/f',
                            signature_archive_url='https://cnb.cool/test/mirror/-/releases/download/t/f.sig')
        repository.ensure_monotonic([deferred_old], {'packages': [old]}, simple_vercmp, settings=settings)

        # Same version and downgrade across rename must fail.
        with self.assertRaisesRegex(ValueError, 'same-version'):
            repository.ensure_monotonic([same_version], {'packages': [old]}, simple_vercmp, settings=settings)
        with self.assertRaisesRegex(ValueError, 'downgrade'):
            repository.ensure_monotonic([downgrade], {'packages': [old]}, simple_vercmp, settings=settings)

        # Newer or altered previous-name package must never be admitted.
        newer_old = self.package('motrix', 'motrix-electron', '2.7.1-2')
        altered_old = dict(old, sha256='0'*64)
        for bad in [newer_old, altered_old]:
            with self.subTest(bad=bad['version']+'-'+bad['sha256'][:6]), \
                    self.assertRaisesRegex(ValueError, 'previous-name'):
                repository.ensure_monotonic([bad], {'packages': [old]}, simple_vercmp, settings=settings)

        # Unverified previous-name package when absent from previous fails.
        with self.assertRaisesRegex(ValueError, 'unverified previous-name'):
            repository.ensure_monotonic([old], {'packages': []}, simple_vercmp, settings=settings)

        # Once renamed, previous-name package cannot reappear at any version.
        for candidate in [old, newer_old, self.package('motrix', 'motrix-electron', '9.0.0-1')]:
            with self.subTest(after_rename=candidate['version']), \
                    self.assertRaisesRegex(ValueError, 'previous-name package after rename'):
                repository.ensure_monotonic([candidate], {'packages': [upgraded]}, simple_vercmp, settings=settings)

        # Wrong provider for configured new or previous name fails.
        for wrong in [
            self.package('other', 'motrix', '2.7.1-2'),
            self.package('motrix', 'motrix', '2.7.1-2', repo='evil/packages'),
            dict(upgraded, upstream='ext'),
            self.package('motrix', 'motrix-electron', '2.7.1-1', repo='evil/packages'),
            dict(old, upstream='ext'),
        ]:
            with self.subTest(wrong=wrong['name']+'-'+wrong['repository']), \
                    self.assertRaisesRegex(ValueError, 'Unexpected provider'):
                repository.ensure_monotonic([wrong], {'packages': [old]}, simple_vercmp, settings=settings)

    def test_malformed_previous_metadata_and_ambiguous_history_fail_closed(self):
        project = self.project()
        old = self.package('motrix', 'motrix-electron', '2.7.1-1')
        new = self.package('motrix', 'motrix', '2.7.1-2')
        settings = dict(self.settings, projects=[project])
        old_release = self.release(old)

        for label, bad_previous in [
            ('ambiguous-both', [old, new]),
            ('bad-filename', [dict(old, filename='wrong-name.pkg.tar.zst')]),
            ('bad-sha256', [dict(old, sha256='not-hex')]),
            ('missing-url', [dict(old, url='')]),
        ]:
            with self.subTest(label=label), \
                    patch.object(repository, 'github', return_value=[[old_release]]), \
                    self.assertRaises(ValueError):
                repository.discover(settings, {'packages': bad_previous}, self.state)

    def test_incremental_repo_remove_and_cnb_mirror_routes_across_rename(self):
        project = self.project()
        settings = dict(self.settings, projects=[project])
        old = self.package('motrix', 'motrix-electron', '2.7.1-1')
        new = self.package('motrix', 'motrix', '2.7.1-2')

        with tempfile.TemporaryDirectory() as temporary:
            site = Path(temporary)/'site'
            (site/'keys').mkdir(parents=True)
            (site/'keys/fansionia.asc').write_text('public key')
            # Seed snapshot S1 with old motrix-electron and real files for mirror.
            s1 = '1'*32
            s1_dir = site/'snapshots'/s1/'x86_64'
            s1_dir.mkdir(parents=True)
            for name in ('fansionia.db.tar.gz', 'fansionia.db.tar.gz.sig',
                         'fansionia.files.tar.gz', 'fansionia.files.tar.gz.sig',
                         'fansionia.db', 'fansionia.db.sig', 'fansionia.files', 'fansionia.files.sig'):
                (s1_dir/name).write_text('db-'+name)
            s1_files = {str(p.relative_to(site/'snapshots'/s1)): repository.checksum(p)
                        for p in s1_dir.iterdir() if p.is_file()}
            old_body = site/old['filename']
            old_sig = Path(str(old_body)+'.sig')
            old_body.write_bytes(b'old-pkg-bytes')
            old_sig.write_bytes(b'old-sig-bytes')
            old['sha256'] = repository.checksum(old_body)
            old['signature_sha256'] = repository.checksum(old_sig)
            new_body = site/new['filename']
            new_sig = Path(str(new_body)+'.sig')
            new_body.write_bytes(b'new-pkg-bytes')
            new_sig.write_bytes(b'new-sig-bytes')
            new['sha256'] = repository.checksum(new_body)
            new['signature_sha256'] = repository.checksum(new_sig)

            repository.write_json(site/'snapshots'/s1/'manifest.json', {
                'schema': 1, 'packages': [old], 'generator': 'g',
                'keyring': 'k', 'trust': 'trust-v1', 'files': s1_files})
            repository.write_json(site/'snapshots.json', [s1])

            # Stage and sync S1 into CNB mirror state.
            sources = {old['url']: old_body, old['signature_url']: old_sig,
                       new['url']: new_body, new['signature_url']: new_sig}
            uploaded = {}
            deleted = []
            class FakeClient:
                def upload(self, item, source):
                    uploaded[(item['tag'], item['filename'])] = dict(item, source=source)
                    return True
                def asset(self, item, refresh=False):
                    saved = uploaded.get((item['tag'], item['filename']))
                    if not saved:
                        return None
                    return {'id': item['tag']+'/'+item['filename'], 'name': item['filename'],
                            'size': saved['size'], 'hash_algo': 'sha256', 'hash_value': saved['sha256']}
                def delete(self, item):
                    deleted.append(item.copy())
                    uploaded.pop((item['tag'], item['filename']), None)
            client = FakeClient()
            def mirror_download(url, dest, digest):
                for (tag, fname), saved in uploaded.items():
                    if mirror.location('test/mirror', tag, fname) == url:
                        return saved['source']
                return sources[url]
            mirror.stage(site, settings, '', s1)
            with patch.object(mirror, 'download', side_effect=mirror_download), \
                    patch.object(mirror, 'verify_remote'), patch.object(mirror, 'verify_available'), \
                    contextlib.redirect_stdout(io.StringIO()):
                mirror.sync(site, settings, client)
                mirror.finish(site, settings, s1, {'active': s1, 'phase': 'active',
                                                   'mirror': {'active': s1, 'snapshots': [s1]}})
                mirror.prune(site, settings, client, {'active': s1, 'phase': 'active',
                                                      'mirror': {'active': s1, 'snapshots': [s1]}})

            class FakeSigner:
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False
                def sign(self, path):
                    Path(str(path)+'.sig').write_text('sig')

            real_monotonic = repository.ensure_monotonic
            def run_build(active, discovered_packages):
                commands = []
                def fake_run(cmd, check=False):
                    commands.append(cmd)
                def fake_prepare(pkg, directory):
                    dest = Path(directory)/pkg['filename']
                    dest.write_bytes(sources[pkg['url']].read_bytes())
                    Path(str(dest)+'.sig').write_bytes(sources[pkg['signature_url']].read_bytes())
                    return dest
                with patch.object(repository, 'trust_policy', return_value='trust-v1'), \
                        patch.object(repository, 'discover', return_value=discovered_packages), \
                        patch.object(repository, 'seed_database', side_effect=lambda st, se, ac, pr, db: (
                            db.write_text('db'), (db.parent/'fansionia.files.tar.gz').write_text('files'))), \
                        patch.object(repository, 'prepare_archive', side_effect=fake_prepare) as prep, \
                        patch.object(repository, 'verify_package') as verify, \
                        patch.object(repository, 'Signer', FakeSigner), \
                        patch.object(repository.subprocess, 'run', side_effect=fake_run), \
                        patch.object(repository, 'ensure_monotonic',
                                     side_effect=lambda p, pr, settings=None: real_monotonic(
                                         p, pr, simple_vercmp, settings=settings)), \
                        contextlib.redirect_stdout(io.StringIO()):
                    repository.build(site, settings, active)
                return json.loads((site/'snapshots.json').read_text())[-1], commands, prep, verify

            # Step 1: Deferred old package keeps archive_identity reuse, no repo-remove, no re-download.
            mstate = mirror.read_state(site, settings)
            deferred = dict(old, **mirror.archived_urls(mstate, settings, old))
            s2, cmds_s2, prep_s2, _ = run_build(s1, [deferred])
            self.assertNotEqual(s2, s1)
            self.assertFalse(any(cmd[0] == 'repo-remove' for cmd in cmds_s2))
            self.assertFalse(any(cmd[0] == 'repo-add' for cmd in cmds_s2))
            prep_s2.assert_not_called()

            mirror.stage(site, settings, s1, s2)
            with patch.object(mirror, 'download', side_effect=mirror_download), \
                    patch.object(mirror, 'verify_remote'), patch.object(mirror, 'verify_available'), \
                    contextlib.redirect_stdout(io.StringIO()):
                mirror.sync(site, settings, client)
                mirror.finish(site, settings, s2, {'active': s2, 'phase': 'active',
                                                   'mirror': {'active': s2, 'snapshots': [s1, s2]}})
                mirror.prune(site, settings, client, {'active': s2, 'phase': 'active',
                                                      'mirror': {'active': s2, 'snapshots': [s1, s2]}})

            # Step 2: Renamed package triggers download+verify, repo-remove of old name, repo-add of new name.
            s3, cmds_s3, prep_s3, verify_s3 = run_build(s2, [new])
            self.assertNotEqual(s3, s2)
            self.assertEqual(prep_s3.call_count, 1)
            self.assertEqual(verify_s3.call_count, 1)
            remove_cmds = [cmd for cmd in cmds_s3 if cmd[0] == 'repo-remove']
            add_cmds = [cmd for cmd in cmds_s3 if cmd[0] == 'repo-add']
            self.assertEqual(len(remove_cmds), 1)
            self.assertIn('motrix-electron', remove_cmds[0])
            self.assertEqual(len(add_cmds), 1)
            self.assertTrue(any(arg.endswith(new['filename']) for arg in add_cmds[0]))

            # Step 3: CNB mirror + Worker serve new package AND keep retained pinned old package routes.
            mirror.stage(site, settings, s2, s3)
            with patch.object(mirror, 'download', side_effect=mirror_download), \
                    patch.object(mirror, 'verify_remote'), patch.object(mirror, 'verify_available'), \
                    contextlib.redirect_stdout(io.StringIO()):
                mirror.sync(site, settings, client)
            output = site/'worker.mjs'
            repository.worker(site, settings, s2, s3, 'active', output)
            config = json.loads(output.with_suffix('.json').read_text())
            self.assertEqual(config['assets']['/x86_64/'+new['filename']], new['url'])
            self.assertTrue(config['assets']['/mirror/x86_64/'+new['filename']].startswith('https://cnb.cool/'))
            self.assertEqual(config['assets']['/x86_64/'+old['filename']], deferred['archive_url'])
            self.assertTrue(config['assets']['/mirror/x86_64/'+old['filename']].startswith('https://cnb.cool/'))

    def test_worker_instructions_use_short_names_orca_ade_prefixes_and_extra_priority_note(self):
        settings = {'architecture': 'x86_64', 'repository': 'fansionia',
                    'pages_url': 'https://pages.example', 'public_url': 'https://packages.example'}
        snapshot = 'a'*32
        pkg = self.package('orca-ade', 'orca-ade', '1.4.326-1')
        with tempfile.TemporaryDirectory() as temporary:
            site = Path(temporary)
            (site/'keys').mkdir()
            (site/'keys/fansionia.asc').write_text('public')
            repository.write_json(site/'snapshots.json', [snapshot])
            repository.write_json(site/'snapshots'/snapshot/'manifest.json', {
                'packages': [pkg], 'files': {'x86_64/fansionia.db': 'a'*64}})
            output = site/'worker.mjs'
            repository.worker(site, settings, '', snapshot, 'active', output)
            instructions = json.loads(output.with_suffix('.json').read_text())['instructions']

        for expected in ['fansionia/motrix', 'fansionia/dsh', 'fansionia/bitwarden',
                         'fansionia/obsidian', 'fansionia/orca-ade', 'above [extra]']:
            self.assertIn(expected, instructions)
        for retired in ['motrix-electron', 'dsh-electron', 'bitwarden-electron', 'obsidian-electron']:
            self.assertNotIn(retired, instructions)
        self.assertIn('same-named', instructions)


if __name__ == '__main__':
    unittest.main()
