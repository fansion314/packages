import hashlib
import io
from pathlib import Path
import runpy
import tarfile
import tempfile
import unittest

fixture = runpy.run_path(str(Path(__file__).resolve().parents[1]/'packages/pura/seed-mock.py'))['fixture']


class MockArchiveTests(unittest.TestCase):
    def test_only_use_the_hash_and_filename_from_the_pinned_database(self):
        digest = hashlib.sha256(b'fixture').hexdigest()
        for name in ('jq-1.6-4-x86_64.pkg.tar.zst', 'jq-../../other.pkg.tar.zst'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                db = Path(tmp)/'community.db'
                with tarfile.open(db, 'w:gz') as archive:
                    record = f'%NAME%\njq\n\n%FILENAME%\n{name}\n\n%SHA256SUM%\n{digest}\n'.encode()
                    entry = tarfile.TarInfo('jq-1.6-4/desc')
                    entry.size = len(record)
                    archive.addfile(entry, io.BytesIO(record))
                if '/' in name:
                    with self.assertRaises(ValueError):
                        fixture([db])
                else:
                    self.assertEqual(fixture([db]), (name, digest))
