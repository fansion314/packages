"""Exercise the read-only Homebrew skip decision with local origin snapshots."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import mirror
import preflight


class PreflightTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.primary = Path(temp.name)/'github'
        self.cnb = Path(temp.name)/'cnb'
        public = patch.object(mirror, 'public_object')
        self.public = public.start()
        self.addCleanup(public.stop)
        self.records = mirror.source_records(mirror.ROOT)
        for project, record in self.records.items():
            mirror.write_json(self.primary/f'homebrew/releases/{project}.json', record)
            path, content = mirror.sync.render(project, record)
            self.write(self.primary/path, content)
        mirror.write_json(self.primary/'homebrew/verification.json', {
            'schema': 1, 'projects': mirror.sync.validation_inputs(self.primary),
        })

        files = mirror.managed_files(self.records)
        for path, content in files.items():
            self.write(self.cnb/path, content)
        self.identity = mirror.content_identity(files)
        objects = {}
        for project, record in self.records.items():
            tag = mirror.sync.cnb_tag(project, record)
            for name in (record['asset'], record['asset']+'.sha256'):
                objects[mirror.location(mirror.REPOSITORY, tag, name)] = {
                    'tag': tag, 'filename': name, 'sha256': record['sha256'], 'size': 100,
                    'verified': True, 'asset_id': len(objects) + 1,
                }
        self.provenance = {
            'schema': 1, 'owner': mirror.OWNER, 'repository': mirror.REPOSITORY, 'source_sha': 'a'*40,
            'identity': self.identity, 'objects': objects,
        }
        self.accepted = {
            'schema': 1, 'identity': self.identity, 'policy': mirror.policy_identity(),
            'projects': mirror.recipe_inputs(self.records),
        }
        mirror.write_json(self.cnb/mirror.PROVENANCE, self.provenance)
        mirror.write_json(self.cnb/mirror.ACCEPTANCE, self.accepted)

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_clean_scope_checks_active_upstream_and_anonymous_cnb(self):
        calls = []

        def clone(args, **kwargs):
            calls.append(args)
            self.assertEqual(args[:2], ['git', '-c'])
            self.assertIn('clone', args)
            self.assertIn('--depth', args)
            self.assertIn(mirror.REMOTE, args)
            for name in ('CNB_MIRROR_TOKEN', 'GH_TOKEN', 'GITHUB_TOKEN'):
                self.assertNotIn(name, kwargs['env'])
            self.assertTrue(kwargs['check'])
            self.assertTrue(kwargs['capture_output'])
            self.cnb.rename(args[-1])

        with patch.object(mirror.sync, 'release_record', return_value=self.records['mihomomo']) as latest, \
                patch.object(preflight.subprocess, 'run', side_effect=clone), \
                patch.dict(os.environ, CNB_MIRROR_TOKEN='never', GITHUB_TOKEN='never', GH_TOKEN='read-only'):
            self.assertTrue(preflight.current_distribution(self.primary))
        latest.assert_called_once_with('mihomomo', self.records['mihomomo'], require_asset_digest=True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.public.call_count, 8)

    def test_full_uses_macos_without_reading_either_origin(self):
        with patch.object(mirror, 'source_records') as records, patch.object(preflight.subprocess, 'run') as clone:
            self.assertFalse(preflight.current_distribution(self.primary, full=True))
        records.assert_not_called()
        clone.assert_not_called()

    def test_primary_drift_never_reaches_mirror(self):
        tampered = self.primary/'Formula/dnr.rb'
        tampered.write_text(tampered.read_text()+'# altered formula\n')
        with patch.object(mirror.sync, 'release_record') as latest, patch.object(preflight.subprocess, 'run') as clone:
            self.assertFalse(preflight.current_distribution(self.primary))
        latest.assert_not_called()
        clone.assert_not_called()

    def test_policy_drift_invalidates_primary_receipt(self):
        with patch.object(mirror.sync, 'policy_hash', return_value='different policy'), \
                patch.object(mirror.sync, 'release_record') as latest:
            self.assertFalse(preflight.primary_current(self.primary, self.records))
        latest.assert_not_called()

    def test_new_or_uncertain_upstream_never_skips(self):
        record = self.records['mihomomo']
        with patch.object(mirror.sync, 'release_record', return_value={**record, 'source_sha': 'b'*40}):
            self.assertFalse(preflight.primary_current(self.primary, self.records))
        with patch.object(mirror.sync, 'release_record', side_effect=ValueError('missing checksum')), \
                patch.object(preflight.subprocess, 'run') as clone:
            self.assertFalse(preflight.current_distribution(self.primary))
        clone.assert_not_called()

    def test_cnb_read_failure_defers_to_macos(self):
        with patch.object(mirror.sync, 'release_record', return_value=self.records['mihomomo']), \
                patch.object(preflight.subprocess, 'run', side_effect=subprocess.TimeoutExpired('git clone', 45)):
            self.assertFalse(preflight.current_distribution(self.primary))

    def test_missing_public_attachment_defers_to_macos(self):
        self.public.side_effect = OSError('CNB attachment unavailable')
        self.assertFalse(preflight.mirror_current(self.cnb, self.records))

    def test_complete_snapshot_requires_every_file_receipt_and_current_policy(self):
        self.assertTrue(preflight.mirror_current(self.cnb, self.records))
        for bad_receipt in (
            {**self.accepted, 'policy': 'old policy'}, {**self.accepted, 'projects': {}},
            {**self.accepted, 'schema': True}, {},
        ):
            with self.subTest(receipt=bad_receipt):
                mirror.write_json(self.cnb/mirror.ACCEPTANCE, bad_receipt)
                self.assertFalse(preflight.mirror_current(self.cnb, self.records))
        mirror.write_json(self.cnb/mirror.ACCEPTANCE, self.accepted)
        with patch.object(mirror, 'policy_identity', return_value='new policy'):
            self.assertFalse(preflight.mirror_current(self.cnb, self.records))
        mirror.write_json(self.cnb/mirror.PROVENANCE, {**self.provenance, 'objects': {}})
        self.assertFalse(preflight.mirror_current(self.cnb, self.records))
        mirror.write_json(self.cnb/mirror.PROVENANCE, self.provenance)
        for path in mirror.managed_files(self.records):
            with self.subTest(path=path):
                target = self.cnb/path
                original = target.read_bytes()
                target.write_bytes(original+b'\n')
                self.assertFalse(preflight.mirror_current(self.cnb, self.records))
                target.write_bytes(original)

    def test_retired_project_and_symlink_force_native_path(self):
        target = self.cnb/'Casks/clash-momo.rb'
        target.write_text('old cask')
        self.assertFalse(preflight.mirror_current(self.cnb, self.records))
        target.unlink()
        target = self.cnb/'Formula/mihomomo.rb'
        copy = target.with_suffix('.copy')
        target.rename(copy)
        target.symlink_to(copy)
        self.assertFalse(preflight.mirror_current(self.cnb, self.records))

    def test_upstream_requires_github_digest_before_downloading(self):
        record = self.records['mihomomo']
        release = {'draft': False, 'prerelease': False, 'tag_name': record['tag'], 'assets': [
            {'name': record['asset'], 'browser_download_url': record['url']},
            {'name': record['asset']+'.sha256'},
        ]}
        with patch.object(mirror.sync, 'run', side_effect=[json.dumps([[release]]),
                                                           json.dumps({'sha': record['source_sha']})]), \
                patch.object(mirror.sync, 'verified_digest') as digest:
            with self.assertRaisesRegex(ValueError, 'Missing GitHub asset digest'):
                mirror.sync.release_record('mihomomo', record, require_asset_digest=True)
        digest.assert_not_called()
