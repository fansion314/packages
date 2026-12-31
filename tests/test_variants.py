"""Exercise triplet checks with tiny in-memory archives, without invoking makepkg."""
import importlib.util
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]/'scripts'
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location('variants', SCRIPTS/'verify-variants.py')
variants = importlib.util.module_from_spec(spec)
spec.loader.exec_module(variants)


@unittest.skipUnless(shutil.which('zstd'), 'requires zstd for archive fixtures')
class ArchiveTests(unittest.TestCase):
    def test_binary_payload_and_relationships_must_match(self):
        info = {'package': 'app', 'aur_package': 'app-electron', 'version': '1.0.0',
                'pkgrel': 2, 'legacy_versions': ['1.0.0-1'], 'conflicts': ['app-bin']}
        names = ['app', 'app-electron', 'app-electron-bin']
        def fixture(folder, name, body=b'app', bad_replace=False, dependencies=('electron',)):
            folder.mkdir(parents=True, exist_ok=True)
            data = BytesIO()
            path = folder/(name+'-1.0.0-2-x86_64.pkg.tar.zst')
            meta = f'pkgname = {name}\npkgver = 1.0.0-2\narch = x86_64\n'
            meta += ''.join(f'depend = {dependency}\n' for dependency in dependencies)
            if name == 'app' or bad_replace:
                meta += 'replaces = app-electron=1.0.0-1\n'
            for other in names+['app-bin']:
                if other != name:
                    meta += 'conflict = '+other+'\n'
                    if other in names[:2]:
                        meta += 'provides = '+other+'=1.0.0\n'
            with tarfile.open(fileobj=data, mode='w') as archive:
                for file, content in [('.PKGINFO', meta.encode()), ('usr/bin/app', body),
                                      ('usr/share/licenses/'+name+'/LICENSE', b'License')]:
                    header = tarfile.TarInfo(file)
                    header.size = len(content)
                    archive.addfile(header, BytesIO(content))
            path.write_bytes(subprocess.check_output(['zstd', '-qc'], input=data.getvalue()))
            return path

        with tempfile.TemporaryDirectory() as directory, patch.object(variants, 'manifest', return_value=info):
            root = Path(directory)
            base = fixture(root, names[0])
            fixture(root, names[1])
            fixture(root/names[2], names[2])
            variants.verify('app', base, root, root)
            fixture(root/names[2], names[2], body=b'wrong')
            with self.assertRaisesRegex(ValueError, 'usr/bin/app'):
                variants.verify('app', base, root, root)
            fixture(root/names[2], names[2], bad_replace=True)
            with self.assertRaisesRegex(ValueError, 'replacement metadata'):
                variants.verify('app', base, root, root)

            validate = variants.project_extension('shotori', 'validate_variant_runtime')
            dependencies = ('gtk4>=4.14', 'gtk4-layer-shell', 'gstreamer', 'gst-plugins-base-libs', 'wayland')
            base = fixture(root, names[0], dependencies=dependencies)
            variants.inspect_package(base, names[0], '1.0.0-2', 'native-rust', validate)
            for wrong in [dependencies[:-1], (*dependencies, 'electron>=44')]:
                with self.subTest(dependencies=wrong):
                    base = fixture(root, names[0], dependencies=wrong)
                    with self.assertRaisesRegex(ValueError, 'Wrong package identity, runtime'):
                        variants.inspect_package(base, names[0], '1.0.0-2', 'native-rust', validate)
