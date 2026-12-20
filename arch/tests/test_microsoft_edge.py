import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('microsoft_edge', ROOT/'microsoft-edge.py')
edge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(edge)


class MicrosoftEdgeRecipeTests(unittest.TestCase):
    def test_pkgbuild_identity_and_migration_metadata(self):
        source = "pkgname=microsoft-edge-stable-bin\nprovides=('microsoft-edge-stable' 'edge-stable')\n"
        result = edge.rewrite_pkgbuild(source)
        self.assertIn('pkgname=microsoft-edge\n', result)
        self.assertIn("provides=('microsoft-edge-stable' 'edge-stable')", result)
        self.assertIn('conflicts+=("microsoft-edge-stable-bin")', result)
        self.assertIn('replaces+=("microsoft-edge-stable-bin")', result)

    def test_srcinfo_identity_and_migration_metadata(self):
        source = ('pkgbase = microsoft-edge-stable-bin\n'
                  'pkgname = microsoft-edge-stable-bin\n'
                  'pkgver = 159.0.4402.70\n')
        result = edge.rewrite_srcinfo(source)
        self.assertIn('pkgbase = microsoft-edge\n', result)
        self.assertIn('pkgname = microsoft-edge\n', result)
        self.assertIn('conflicts = microsoft-edge-stable-bin', result)
        self.assertIn('replaces = microsoft-edge-stable-bin', result)


if __name__ == '__main__':
    unittest.main()
