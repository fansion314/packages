import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    'ci_packages', Path(__file__).resolve().parents[1]/'scripts/ci-packages.py')
ci = importlib.util.module_from_spec(spec)
# The CLI imports the sibling package module.
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
spec.loader.exec_module(ci)


class BuildScopeTests(unittest.TestCase):
    def test_application_patch_does_not_rebuild_unrelated_apps(self):
        self.assertEqual(ci.affected([
            'packages/mygo-music/patches/0001.patch', 'README.md',
            '.github/workflows/ci.yml', 'scripts/ci-packages.py',
        ]), ['mygo-music'])

    def test_multiple_apps_are_selected_once(self):
        self.assertEqual(ci.affected([
            'packages/motrix/manifest.json', 'packages/mygo-music/manifest.json',
            'packages/motrix/recipes/PKGBUILD',
        ]), ['motrix', 'mygo-music'])

    def test_shared_build_changes_exercise_every_app(self):
        for path in ci.SHARED_BUILD_INPUTS:
            with self.subTest(path=path):
                self.assertEqual(ci.affected([path, 'packages/mygo-music/manifest.json']), list(ci.IDS))

    def test_package_specific_ci_inputs_select_their_owners(self):
        for path, project in [('scripts/dsh-quality.sh', 'deepseek-harness'),
                              ('scripts/prefetch-orca.sh', 'orca-ade'),
                              ('packages/deepseek-harness/quality.sh', 'deepseek-harness')]:
            with self.subTest(path=path):
                self.assertEqual(ci.affected([path]), [project])

    def test_runtime_verifiers_only_select_the_apps_that_use_them(self):
        self.assertEqual(ci.affected(['scripts/verify-native.py']), ['bitwarden', 'obsidian'])
        self.assertEqual(ci.affected(['scripts/verify-variants.py']),
                         ['bitwarden', 'deepseek-harness', 'motrix', 'obsidian', 'orca-ade', 'shotori'])

    def test_new_manifest_is_discovered_without_a_shared_package_list(self):
        import package
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = root/'packages/new-app'
            app.mkdir(parents=True)
            (app/'manifest.json').write_text('{}')
            (app.parent/'no-manifest').mkdir()
            self.assertEqual(package.discover_packages(root), ('new-app',))
            with patch.object(ci, 'IDS', package.discover_packages(root)):
                self.assertEqual(ci.affected(['packages/new-app/recipes/new-app/PKGBUILD']), ['new-app'])

    def test_manual_selection_is_limited_to_known_projects(self):
        self.assertEqual(ci.manual_projects("pura, deepseek-harness,pura"), ["deepseek-harness", "pura"])
        for value in ("unknown", "motrix,", "../scripts", ""):
            with self.assertRaises(ValueError):
                ci.manual_projects(value)

    def test_distribution_and_static_tests_need_no_application_build(self):
        self.assertEqual(ci.affected(['arch/sources.json', 'aur/scripts/sync.py', 'tests/test_package.py']), [])
