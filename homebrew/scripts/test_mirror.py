"""Test immutable attachment publication and the exact candidate-to-Git boundary."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_fixtures import release_records

spec = importlib.util.spec_from_file_location('homebrew_mirror', Path(__file__).with_name('mirror.py'))
mirror = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mirror)


class FakeClient:
    def __init__(self):
        self.uploads = []
        self.assets = {}

    def upload(self, item, source):
        self.uploads.append((item.copy(), Path(source).read_bytes()))
        self.assets[(item['tag'], item['filename'])] = {
            'id': len(self.uploads), 'name': item['filename'], 'size': item['size'],
            'hash_algo': 'sha256', 'hash_value': item['sha256'],
        }
        return True

    def asset(self, item, refresh=False):
        return self.assets.get((item['tag'], item['filename']))

    def public_assets(self, tag):
        return [asset for (asset_tag, _), asset in self.assets.items() if asset_tag == tag]


class HomebrewMirrorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root/'source'
        self.remote = self.root/'remote.git'
        self.candidate = self.root/'candidate'
        self.source.mkdir()
        self.run_git(self.source, 'init', '--initial-branch=main')
        self.records = release_records()
        for project, info in self.records.items():
            mirror.write_json(self.source/'homebrew/releases'/f'{project}.json', info)
        self.run_git(self.source, 'add', '.')
        self.run_git(self.source, 'commit', '-m', 'maintenance')
        self.run_git(self.root, 'init', '--bare', '--initial-branch=main', str(self.remote))
        initial = self.root/'initial'
        self.run_git(self.root, 'clone', str(self.remote), str(initial))
        (initial/'README.md').write_text('# Fansionia pacman mirror\n')
        (initial/'unrelated.txt').write_text('keep me')
        self.run_git(initial, 'add', '.')
        self.run_git(initial, 'commit', '-m', 'seed')
        self.run_git(initial, 'push', 'origin', 'main')
        self.base = self.run_git(initial, 'rev-parse', 'HEAD')
        self.client = FakeClient()
        public = patch.object(mirror, 'public_release_assets', side_effect=self.client.public_assets)
        self.public_assets = public.start()
        self.addCleanup(public.stop)

    def run_git(self, path, *args):
        return subprocess.check_output(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                                        '-C', str(path), *args], text=True, stderr=subprocess.DEVNULL).strip()

    def files(self, info, directory):
        project = next(p for p, record in self.records.items() if record['asset'] == info['asset'])
        archive = directory/info['asset']
        archive.write_bytes(project.encode())
        checksum = directory/(info['asset']+'.sha256')
        checksum.write_text(info['sha256']+'  '+info['asset']+'\n')
        return archive, checksum

    def prepare(self, verified=8):
        with patch.object(mirror, 'source_files', side_effect=self.files), patch.object(mirror, 'verify_remote') as verify, patch.object(mirror, 'public_object'):
            mirror.prepare(self.candidate, self.source, str(self.remote), self.client)
        self.assertEqual(verify.call_count, verified)

    def publish(self):
        with patch.object(mirror, 'REMOTE', str(self.remote)), patch.dict(os.environ, CNB_MIRROR_TOKEN='test-only'):
            mirror.publish(self.candidate)

    def test_full_snapshot_preserves_history_and_unrelated_files(self):
        self.prepare()
        self.assertEqual(len(self.client.uploads), 8)
        for item, data in self.client.uploads:
            self.assertTrue(item['tag'].startswith('homebrew-'))
            self.assertNotIn('pacman-', item['tag'])
            self.assertEqual(item['size'], len(data))
        self.publish()
        self.assertEqual(self.run_git(self.remote, 'show', 'main:unrelated.txt'), 'keep me')
        self.assertEqual(self.run_git(self.remote, 'rev-parse', 'main^'), self.base)
        for project in mirror.sync.PROJECTS:
            state = json.loads(self.run_git(self.remote, 'show', f'main:homebrew/releases/{project}.json'))
            self.assertEqual(state['sha256'], self.records[project]['sha256'])
            self.assertTrue(state['url'].startswith('https://cnb.cool/fansionia/packages/-/releases/download/homebrew-'))
        dnr = self.run_git(self.remote, 'show', 'main:Formula/dnr.rb')
        self.assertIn('https://cnb.cool/', dnr)
        pi = self.run_git(self.remote, 'show', 'main:Formula/pi-dnr.rb')
        self.assertIn('fansionia/tap/dnr', pi)

    def test_retirement_removes_only_known_files_from_published_tree(self):
        self.prepare()
        self.publish()
        retired = ['Formula/mihomomo.rb', 'homebrew/releases/mihomomo.json']
        for relative in retired:
            (self.candidate/relative).write_text('old content')
        provenance = json.loads((self.candidate/mirror.PROVENANCE).read_text())
        old_tag = 'homebrew-mihomomo-v1.19.36-1'
        provenance['objects']['historical-cnb-url'] = {'tag': old_tag}
        mirror.write_json(self.candidate/mirror.PROVENANCE, provenance)
        self.client.assets[(old_tag, 'historical-attachment')] = {'id': 99}
        self.run_git(self.candidate, 'add', *retired, mirror.PROVENANCE)
        self.run_git(self.candidate, 'commit', '-m', 'old core')
        self.run_git(self.candidate, 'push', 'origin', 'main')
        self.candidate = self.root/'retired'
        with self.assertRaisesRegex(ValueError, 'Unrecognized retired'):
            self.prepare()
        self.candidate = self.root/'known'
        with patch.dict(mirror.RETIRED, {path: mirror.digest(self.root/'candidate'/path) for path in retired}):
            self.prepare(verified=0)
            self.publish()
        for relative in retired:
            self.assertEqual(self.run_git(self.remote, 'ls-tree', 'main', relative), '')
            self.assertEqual(self.run_git(self.remote, 'show', f'main^:{relative}'), 'old content')
        self.assertNotIn('historical-cnb-url', self.run_git(self.remote, 'show', f'main:{mirror.PROVENANCE}'))
        self.assertIn((old_tag, 'historical-attachment'), self.client.assets)
        self.assertEqual(self.run_git(self.remote, 'show', 'main:unrelated.txt'), 'keep me')

    def test_tampered_candidate_cannot_publish(self):
        self.prepare()
        (self.candidate/'Formula/dnr.rb').write_text('tampered')
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.publish()
        self.assertEqual(self.run_git(self.remote, 'rev-parse', 'main'), self.base)

    def test_concurrent_remote_update_is_never_overwritten(self):
        self.prepare()
        other = self.root/'other'
        self.run_git(self.root, 'clone', str(self.remote), str(other))
        (other/'unrelated.txt').write_text('new user content')
        self.run_git(other, 'add', '.')
        self.run_git(other, 'commit', '-m', 'user change')
        self.run_git(other, 'push', 'origin', 'main')
        tip = self.run_git(self.remote, 'rev-parse', 'main')
        with self.assertRaisesRegex(RuntimeError, 'remote main advanced'):
            self.publish()
        self.assertEqual(self.run_git(self.remote, 'rev-parse', 'main'), tip)

    def test_same_version_cannot_change_digest_or_source(self):
        current = {**self.records['dnr'], 'upstream_url': self.records['dnr']['url']}
        for field in ('sha256', 'upstream_url', 'source_sha'):
            previous = {**current, field: 'different'}
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'immutable'):
                mirror.compare(previous, current)
        previous = {**current, 'key': [999, 0, 0, 0, 0]}
        with self.assertRaisesRegex(ValueError, 'downgrade'):
            mirror.compare(previous, current)

    def test_anonymous_verification_failure_never_changes_public_main(self):
        with patch.object(mirror, 'source_files', side_effect=self.files), \
                patch.object(mirror, 'verify_remote', side_effect=ValueError('bad bytes')):
            with self.assertRaisesRegex(ValueError, 'bad bytes'):
                mirror.prepare(self.candidate, self.source, str(self.remote), self.client)
        self.assertFalse((self.candidate/'.git'/mirror.RECEIPT).exists())
        self.assertEqual(self.run_git(self.remote, 'rev-parse', 'main'), self.base)

    def test_original_checksum_is_checked_before_upload(self):
        info = self.records['dnr']
        directory = self.root/'downloads'
        directory.mkdir()
        self.files(info, directory)
        (directory/info['asset']).write_text('corrupt')
        with patch.object(mirror.subprocess, 'run'), self.assertRaisesRegex(ValueError, 'mismatch'):
            mirror.source_files(info, directory)

    def test_release_record_cannot_redirect_to_another_host(self):
        with self.assertRaisesRegex(ValueError, 'URL'):
            mirror.validate_info('dnr', {**self.records['dnr'], 'url': 'https://evil.invalid/asset'})

    def test_bw_agent_release_record_requires_exact_identity(self):
        info = self.records['bw-agent']
        for altered in ({'source_sha': 'HEAD'}, {'github_digest': None}, {'version': '0.1.1'},
                        {'revision': 2}, {'asset': 'bw-agent-0.1.0-macos-arm64.tar.gz'},
                        {'tag': 'bw-agent-v0.1.0'}):
            with self.subTest(altered=altered), self.assertRaises(ValueError):
                mirror.validate_info('bw-agent', {**info, **altered})

    def test_second_identical_snapshot_is_noop(self):
        self.prepare()
        self.publish()
        tip = self.run_git(self.remote, 'rev-parse', 'main')
        self.candidate = self.root/'second'
        self.prepare(verified=0)
        self.publish()
        self.assertEqual(self.run_git(self.remote, 'rev-parse', 'main'), tip)

    def test_unrelated_staged_file_is_not_published(self):
        self.prepare()
        (self.candidate/'unrelated.txt').write_text('unexpected')
        self.run_git(self.candidate, 'add', 'unrelated.txt')
        with self.assertRaisesRegex(ValueError, 'Unrelated'):
            self.publish()
        self.assertEqual(self.run_git(self.remote, 'rev-parse', 'main'), self.base)

    def test_missing_code_permission_stops_before_download_or_upload(self):
        with patch.object(mirror, 'authenticated_push', side_effect=RuntimeError('needs repo-code:rw')) as preflight, \
                patch.object(mirror, 'source_files') as download, patch.object(mirror, 'Client') as client:
            with self.assertRaisesRegex(RuntimeError, 'repo-code:rw'):
                mirror.prepare(self.candidate, self.source, str(self.remote))
        preflight.assert_called_once_with(self.candidate.resolve(), dry_run=True)
        download.assert_not_called()
        client.assert_not_called()
        self.assertEqual(self.run_git(self.remote, 'rev-parse', 'main'), self.base)

    def test_public_acceptance_skips_unchanged_archives_and_unrelated_commits(self):
        self.prepare()
        self.publish()
        identity = json.loads((self.candidate/mirror.PROVENANCE).read_text())['identity']
        with patch.object(mirror, 'REMOTE', str(self.remote)), patch.dict(os.environ, CNB_MIRROR_TOKEN='test-only'):
            mirror.accept(self.candidate, identity)
        (self.source/'unrelated.txt').write_text('maintenance only')
        self.run_git(self.source, 'add', '.')
        self.run_git(self.source, 'commit', '-m', 'unrelated')
        with patch.object(mirror, 'source_files') as source, patch.object(mirror, 'verify_remote') as verify, \
                patch.object(mirror, 'public_object') as public:
            result = mirror.prepare(self.root/'accepted', self.source, str(self.remote), self.client)
        self.assertFalse(result['needed'])
        self.assertEqual(public.call_count, 8)
        source.assert_not_called()
        verify.assert_not_called()

    def test_accepted_snapshot_with_missing_public_attachment_needs_repair(self):
        self.prepare()
        self.publish()
        identity = json.loads((self.candidate/mirror.PROVENANCE).read_text())['identity']
        with patch.object(mirror, 'REMOTE', str(self.remote)), patch.dict(os.environ, CNB_MIRROR_TOKEN='test-only'):
            mirror.accept(self.candidate, identity)
        missing = self.records['bw-agent']['asset']
        del self.client.assets[(mirror.sync.cnb_tag('bw-agent', self.records['bw-agent']), missing)]

        def public(url, size):
            if url.endswith('/'+missing):
                raise OSError('missing attachment')

        with patch.object(mirror, 'source_files', side_effect=self.files), \
                patch.object(mirror, 'verify_remote') as verify, patch.object(mirror, 'public_object', side_effect=public):
            result = mirror.prepare(self.root/'repair', self.source, str(self.remote), self.client)
        self.assertTrue(result['needed'])
        verify.assert_called_once_with(mirror.sync.cnb_url('bw-agent', self.records['bw-agent']),
                                       self.records['bw-agent']['sha256'])

    def test_public_failure_keeps_retry_required_but_reuses_verified_attachments(self):
        self.prepare()
        self.publish()
        with patch.object(mirror, 'source_files') as source, patch.object(mirror, 'public_object'):
            result = mirror.prepare(self.root/'retry', self.source, str(self.remote), self.client)
        self.assertTrue(result['needed'])
        self.assertEqual(set(result['projects']), set(mirror.sync.PROJECTS))
        source.assert_not_called()

    def test_replaced_attachment_is_fully_verified_before_receipt_changes(self):
        self.prepare()
        self.publish()
        identity = json.loads((self.candidate/mirror.PROVENANCE).read_text())['identity']
        with patch.object(mirror, 'REMOTE', str(self.remote)), patch.dict(os.environ, CNB_MIRROR_TOKEN='test-only'):
            mirror.accept(self.candidate, identity)
        item = self.client.assets[next(iter(self.client.assets))]
        item['id'] = 999
        with patch.object(mirror, 'source_files', side_effect=self.files), patch.object(mirror, 'public_object'), \
                patch.object(mirror, 'verify_remote') as verify:
            result = mirror.prepare(self.root/'retry', self.source, str(self.remote), self.client)
        self.assertTrue(result['needed'])
        self.assertEqual(verify.call_count, 1)

    def test_accepted_attachment_with_same_id_and_size_but_new_digest_is_not_reused(self):
        self.prepare()
        self.publish()
        identity = json.loads((self.candidate/mirror.PROVENANCE).read_text())['identity']
        with patch.object(mirror, 'REMOTE', str(self.remote)), patch.dict(os.environ, CNB_MIRROR_TOKEN='test-only'):
            mirror.accept(self.candidate, identity)
        self.client.public_assets(mirror.sync.cnb_tag('bw-agent', self.records['bw-agent']))[0]['hash_value'] = 'f'*64
        with patch.object(mirror, 'source_files', side_effect=self.files), patch.object(mirror, 'public_object'), \
                patch.object(mirror, 'verify_remote', side_effect=ValueError('CNB anonymous download SHA-256 mismatch')):
            with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
                mirror.prepare(self.root/'retry', self.source, str(self.remote), self.client)
        self.assertFalse((self.root/'retry'/'.git'/mirror.RECEIPT).exists())

    def test_full_verification_rechecks_accepted_archives(self):
        self.prepare()
        self.publish()
        identity = json.loads((self.candidate/mirror.PROVENANCE).read_text())['identity']
        with patch.object(mirror, 'REMOTE', str(self.remote)), patch.dict(os.environ, CNB_MIRROR_TOKEN='test-only'):
            mirror.accept(self.candidate, identity)
        with patch.object(mirror, 'source_files', side_effect=self.files), patch.object(mirror, 'verify_remote') as verify:
            result = mirror.prepare(self.root/'full', self.source, str(self.remote), self.client, full=True)
        self.assertTrue(result['needed'])
        self.assertEqual(verify.call_count, 8)
        self.assertEqual(set(result['projects']), set(mirror.sync.PROJECTS))

    def test_acceptance_rejects_changed_managed_content(self):
        self.prepare()
        self.publish()
        identity = json.loads((self.candidate/mirror.PROVENANCE).read_text())['identity']
        (self.candidate/'Formula/dnr.rb').write_text('modified')
        with patch.object(mirror, 'REMOTE', str(self.remote)), self.assertRaisesRegex(ValueError, 'changed'):
            mirror.accept(self.candidate, identity)

    def test_dry_run_authenticates_without_updating_refs(self):
        self.run_git(self.root, 'clone', str(self.remote), str(self.candidate))
        (self.candidate/'new-file').write_text('not published')
        self.run_git(self.candidate, 'add', 'new-file')
        self.run_git(self.candidate, 'commit', '-m', 'candidate')
        with patch.dict(os.environ, CNB_MIRROR_TOKEN='test-only'):
            mirror.authenticated_push(self.candidate, dry_run=True)
        self.assertEqual(self.run_git(self.remote, 'rev-parse', 'main'), self.base)

    def test_permission_failure_explains_scope_without_remote_diagnostics(self):
        result = subprocess.CompletedProcess([], 128, '', 'HTTP 403 forbidden SECRET_REMOTE_DIAGNOSTIC')
        with patch.dict(os.environ, CNB_MIRROR_TOKEN='test-only'), \
                patch.object(mirror.subprocess, 'run', return_value=result) as run:
            with self.assertRaisesRegex(RuntimeError, 'repo-code:rw') as error:
                mirror.authenticated_push(self.root, dry_run=True)
        self.assertNotIn('SECRET_REMOTE_DIAGNOSTIC', str(error.exception))
        self.assertIn('--dry-run', run.call_args.args[0])

    def test_cli_error_is_concise_without_traceback(self):
        result = subprocess.run([sys.executable, str(Path(mirror.__file__)), 'publish',
                                 '--output-root', str(self.root/'missing')], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('CNB Homebrew mirror:', result.stderr)
        self.assertNotIn('Traceback', result.stderr)
