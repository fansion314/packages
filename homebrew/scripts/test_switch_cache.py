import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import switch_cache
from test_fixtures import release_records


class SwitchCacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.tap = self.root/'tap'
        self.switch = self.root/'switch-cache'
        self.public = self.root/'public-cache'
        self.archive = self.switch/'downloads'/'bw-agent.tar.gz'
        self.destination = self.public/'downloads'/self.archive.name
        self.receipt = self.root/'handoff.json'
        self.archive.parent.mkdir(parents=True)
        self.archive.write_bytes(b'bw-agent archive')
        self.identity = {
            'url': 'https://cnb.cool/fansionia/packages/-/releases/download/test/bw-agent.tar.gz',
            'sha256': hashlib.sha256(self.archive.read_bytes()).hexdigest(),
            'commit': 'a'*40,
        }

    def capture(self):
        with patch.object(switch_cache, 'archive_identity', return_value=self.identity), \
                patch.object(switch_cache, 'cache_path', return_value=self.archive):
            switch_cache.capture(self.tap, self.switch, self.receipt)

    def seed(self, identity):
        with patch.object(switch_cache, 'archive_identity', return_value=identity), \
                patch.object(switch_cache, 'cache_path', return_value=self.destination):
            return switch_cache.seed(self.tap, self.public, self.receipt)

    def test_exact_cnb_archive_seeds_only_the_new_download_cache(self):
        (self.switch/'unrelated').write_text('must not copy')
        self.capture()
        self.assertTrue(self.seed(self.identity))
        self.assertEqual(self.destination.read_bytes(), self.archive.read_bytes())
        self.assertFalse((self.public/'unrelated').exists())

    def test_different_source_commit_or_digest_leaves_cache_cold(self):
        self.capture()
        for identity in (
            {**self.identity, 'url': 'https://github.com/fansion314/bw-agent/releases/download/test/bw-agent.tar.gz'},
            {**self.identity, 'commit': 'b'*40}, {**self.identity, 'sha256': 'f'*64},
        ):
            with self.subTest(identity=identity):
                self.assertFalse(self.seed(identity))
                self.assertFalse(self.destination.exists())

    def test_corrupted_source_does_not_seed_archive(self):
        self.capture()
        self.archive.write_bytes(b'different bytes')
        self.assertFalse(self.seed(self.identity))
        self.assertEqual(list(self.destination.parent.iterdir()), [])

    def test_cache_path_must_resolve_inside_the_current_cache(self):
        self.public.mkdir()
        link = self.public/'outside.tar.gz'
        link.symlink_to(self.archive)
        with patch.object(switch_cache.subprocess, 'check_output', return_value=str(link)+'\n'):
            with self.assertRaisesRegex(ValueError, 'outside the isolated cache'):
                switch_cache.cache_path(self.public)

    def test_archive_identity_requires_canonical_public_cnb_recipe(self):
        mirror = switch_cache.mirror
        info = release_records()['bw-agent']
        for name, data in mirror.managed_files({'bw-agent': info}).items():
            path = self.tap/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data)
        with patch.object(mirror, 'git', side_effect=[mirror.REMOTE, self.identity['commit']]):
            identity = switch_cache.archive_identity(self.tap)
        self.assertEqual(identity['url'], mirror.sync.cnb_url('bw-agent', info))
        self.assertEqual(identity['sha256'], info['sha256'])
        self.assertEqual(identity['commit'], self.identity['commit'])
        with patch.object(mirror, 'git', return_value='https://github.com/fansion314/packages.git'):
            with self.assertRaisesRegex(ValueError, 'Unexpected tap remote'):
                switch_cache.archive_identity(self.tap)
