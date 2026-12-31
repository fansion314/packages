import importlib.util
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

scripts = Path(__file__).parents[1]/'scripts'
sys.path.insert(0, str(scripts))
spec = importlib.util.spec_from_file_location('validate', scripts/'validate.py')
validate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validate)


class ValidationScopeTests(unittest.TestCase):
    def run_validation(self, *args, missing=(), released_project=None, with_pi=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projects = [
                {'id': 'dnr', 'packages': {'dnr': '', 'dnr-bin': '', 'dnc-bin': ''}},
                {'id': 'other', 'packages': {'other-bin': ''}},
                {'id': 'pura', 'packages': {'pura': '', 'pura-bin': ''},
                 'release_bundle': {'allow_unreleased': True}},
                {'id': 'shotori', 'packages': {'shotori-kwin': '', 'shotori-kwin-bin': ''},
                 'release_bundle': {'allow_unreleased': True}},
            ]
            if with_pi:
                projects.append({'id': 'pi', 'packages': {'pi-dnr': '', 'pi-dnr-bin': ''}})
            (root/'sources.json').write_text(json.dumps({'projects': projects}))
            for project in projects:
                for name in project['packages']:
                    if name in missing:
                        continue
                    path = root/'packages'/name
                    path.mkdir(parents=True)
                    (path/'PKGBUILD').touch()
            if released_project:
                (root/'state').mkdir()
                (root/'state'/f'{released_project}.json').write_text('{}')
            (root/'.cache').mkdir()
            (root/'.cache/changed.json').write_text(json.dumps(['dnr-bin', 'other-bin']))
            with patch.object(validate, 'ROOT', root), \
                    patch.object(sys, 'argv', ['validate.py', *args]), \
                    patch.object(sys, 'platform', 'linux'), \
                    patch.object(validate.os, 'geteuid', return_value=1000), \
                    patch.object(validate, 'validate_recipe') as metadata, \
                    patch.object(validate, 'package_binary') as binary, \
                    patch.object(validate, 'validate_pi_smoke_dependencies') as dependencies, \
                    patch.object(validate, 'smoke') as smoke:
                validate.main()
                if 'pi-dnr-bin' in smoke.call_args.args[0]:
                    dependencies.assert_called_once_with(projects, root)
                else:
                    dependencies.assert_not_called()
                return ([call.args[0].name for call in metadata.call_args_list],
                        [call.args[0].name for call in binary.call_args_list],
                        set(smoke.call_args.args[0]))

    def test_project_limits_metadata_and_binary_packages(self):
        self.assertEqual(self.run_validation('--project', 'dnr', '--build-bins'),
                         (['dnc-bin', 'dnr', 'dnr-bin'], ['dnc-bin', 'dnr-bin'], {'dnc-bin', 'dnr-bin'}))

    def test_project_keeps_changed_only_binary_filter(self):
        self.assertEqual(self.run_validation('--project', 'dnr', '--build-bins', '--changed-only'),
                         (['dnc-bin', 'dnr', 'dnr-bin'], ['dnr-bin'], {'dnr-bin'}))

    def test_native_plan_uses_explicit_binaries(self):
        self.assertEqual(self.run_validation('--project', 'dnr', '--build-bin', 'dnc-bin'),
                         (['dnc-bin', 'dnr', 'dnr-bin'], ['dnc-bin'], {'dnc-bin'}))
        with self.assertRaisesRegex(ValueError, 'Binary validation plan'):
            self.run_validation('--project', 'dnr', '--build-bin', 'other-bin')

    def test_targeted_pi_prepares_only_the_two_frozen_dependencies(self):
        for mode in (('--build-bin', 'pi-dnr-bin'), ('--build-bins',)):
            with self.subTest(mode=mode):
                self.assertEqual(self.run_validation('--project', 'pi', *mode, with_pi=True),
                                 (['dnc-bin', 'dnr-bin', 'pi-dnr', 'pi-dnr-bin'],
                                  ['dnc-bin', 'dnr-bin', 'pi-dnr-bin'], {'dnc-bin', 'dnr-bin', 'pi-dnr-bin'}))

    def test_global_pi_only_incremental_builds_the_two_frozen_dependencies_once(self):
        _, binaries, smoke = self.run_validation('--build-bin', 'pi-dnr-bin', with_pi=True)
        self.assertEqual(binaries, ['dnc-bin', 'dnr-bin', 'pi-dnr-bin'])
        self.assertEqual(smoke, set(binaries))
        _, binaries, smoke = self.run_validation('--build-bins', with_pi=True)
        self.assertEqual(binaries.count('dnr-bin'), 1)
        self.assertEqual(binaries.count('dnc-bin'), 1)
        self.assertEqual(smoke, set(binaries))

    def test_default_keeps_all_metadata_and_binaries(self):
        metadata, binaries, smoke = self.run_validation('--build-bins')
        self.assertEqual(metadata, ['dnc-bin', 'dnr', 'dnr-bin', 'other-bin', 'pura', 'pura-bin',
                                    'shotori-kwin', 'shotori-kwin-bin'])
        self.assertEqual(binaries, ['dnc-bin', 'dnr-bin', 'other-bin', 'pura-bin', 'shotori-kwin-bin'])
        self.assertEqual(smoke, set(binaries))

    def test_first_release_does_not_block_validation_of_other_projects(self):
        missing = ('pura', 'pura-bin', 'shotori-kwin', 'shotori-kwin-bin')
        metadata, _, _ = self.run_validation(missing=missing)
        self.assertEqual(metadata, ['dnc-bin', 'dnr', 'dnr-bin', 'other-bin'])
        for project in ('pura', 'shotori'):
            with self.subTest(project=project):
                self.assertEqual(self.run_validation('--project', project, missing=missing), ([], [], set()))

    def test_partial_or_previous_inventory_is_required(self):
        for project, source in [('pura', 'pura'), ('shotori', 'shotori-kwin')]:
            with self.subTest(project=project):
                with self.assertRaisesRegex(ValueError, 'Package inventory'):
                    self.run_validation(missing=(source+'-bin',))
                with self.assertRaisesRegex(ValueError, 'Package inventory'):
                    self.run_validation(missing=(source, source+'-bin'), released_project=project)

    def test_shotori_builds_only_its_binary_recipe_after_publication(self):
        self.assertEqual(self.run_validation('--project', 'shotori', '--build-bins', with_pi=True),
                         (['shotori-kwin', 'shotori-kwin-bin'], ['shotori-kwin-bin'], {'shotori-kwin-bin'}))

    def test_project_allows_missing_unrelated_recipes(self):
        metadata, _, _ = self.run_validation('--project', 'dnr', missing=('other-bin',))
        self.assertEqual(metadata, ['dnc-bin', 'dnr', 'dnr-bin'])

    def test_missing_selected_or_global_recipe_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Package inventory'):
            self.run_validation('--project', 'dnr', missing=('dnr-bin',))
        with self.assertRaisesRegex(ValueError, 'Package inventory'):
            self.run_validation(missing=('other-bin',))

    def test_unknown_project_is_rejected(self):
        with self.assertRaises(SystemExit) as error:
            self.run_validation('--project', 'unknown')
        self.assertEqual(error.exception.code, 2)


class NativeDownloadTests(unittest.TestCase):
    def test_alias_uses_same_download_in_sync_native_build_and_retry(self):
        payload = b'release bytes'
        digest = hashlib.sha256(payload).hexdigest()
        meta = validate.metadata(f'source_x86_64 = local-name::https://example.com/remote-name\n'
                                 f'sha256sums_x86_64 = {digest}\n')
        with tempfile.TemporaryDirectory() as temporary, patch.object(validate, 'ROOT', Path(temporary)):
            work = Path(temporary)/'build'
            work.mkdir()
            cached = validate.download_path(Path(temporary), digest)
            cached.parent.mkdir(parents=True)
            cached.write_bytes(payload)
            validate.stage_downloads(meta, work)
            self.assertEqual((work/'local-name').read_bytes(), payload)
            cached.unlink()
            validate.retain_downloads(meta, work)
            self.assertEqual(cached.read_bytes(), payload)
            self.assertFalse((work/'local-name').exists())


class PiSmokeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repository = 'fansion314/dnr'
        self.project = {'id': 'dnr', 'repository': self.repository, 'maintenance': True,
                        'packages': {name: f'packaging/aur/{name}' for name in validate.PI_SMOKE_DEPS}}
        self.state = {'repository': self.repository, 'packages': {}}
        for name in validate.PI_SMOKE_DEPS:
            path = self.root/'packages'/name
            path.mkdir(parents=True)
            url = f'https://github.com/{self.repository}/releases/download/v1/{name}.pkg.tar.zst'
            srcinfo = (f'pkgbase = {name}\npkgname = {name}\narch = x86_64\npkgver = 1\npkgrel = 1\n'
                       f'source = {url}\nsha256sums = {"a"*64}\n'
                       f'source = {url}.sha256\nsha256sums = {"b"*64}\n')
            (path/'.SRCINFO').write_text(srcinfo)
            (path/'PKGBUILD').write_text(f'pkgname={name}\n')
            self.state['packages'][name] = {
                'version': '0:1-1', 'files': {file.name: validate.sha256_file(file) for file in path.iterdir()},
                'assets': [{'url': url, 'sha256': 'a'*64}],
            }
        (self.root/'state').mkdir()
        (self.root/'.cache').mkdir()
        self.write_state()

    def write_state(self):
        (self.root/'state/dnr.json').write_text(json.dumps(self.state))

    def test_current_frozen_dependencies_match_their_manifest_and_records(self):
        root = Path(__file__).parents[1]
        projects = json.loads((root/'sources.json').read_text())['projects']
        validate.validate_pi_smoke_dependencies(projects, root)

    def test_uncontrolled_or_missing_frozen_dependencies_fail(self):
        validate.validate_pi_smoke_dependencies([self.project], self.root)
        for bad in ({**self.project, 'maintenance': False}, {**self.project, 'packages': {'dnr-bin': ''}}):
            with self.subTest(project=bad), self.assertRaisesRegex(ValueError, 'declared frozen DNR'):
                validate.validate_pi_smoke_dependencies([bad], self.root)
        with self.assertRaisesRegex(ValueError, 'declared frozen DNR'):
            validate.validate_pi_smoke_dependencies([self.project, {'id': 'other', 'packages': {'dnc-bin': ''}}], self.root)
        (self.root/'state/dnr.json').unlink()
        with self.assertRaisesRegex(ValueError, 'declared frozen DNR'):
            validate.validate_pi_smoke_dependencies([self.project], self.root)

    def test_recorded_assets_and_real_recipe_must_match(self):
        asset = self.state['packages']['dnr-bin']['assets'][0]
        asset['sha256'] = 'c'*64
        self.write_state()
        with self.assertRaisesRegex(ValueError, 'differ from frozen release assets'):
            validate.validate_pi_smoke_dependencies([self.project], self.root)
        asset['sha256'] = 'a'*64
        self.write_state()
        (self.root/'packages/dnr-bin/PKGBUILD').write_text('pkgname=different\n')
        with self.assertRaisesRegex(ValueError, 'recipe differs from frozen state'):
            validate.validate_pi_smoke_dependencies([self.project], self.root)

    def test_smoke_fails_when_a_pi_dependency_is_missing(self):
        with self.assertRaisesRegex(ValueError, 'requires prepared dnr-bin and dnc-bin'):
            validate.smoke({'pi-dnr-bin': Path('pi.pkg'), 'dnr-bin': Path('dnr.pkg')})

    def test_smoke_runs_dnr_dnc_and_pi_and_propagates_pi_failure(self):
        packages = {name: Path(name+'.pkg') for name in ('dnr-bin', 'dnc-bin', 'pi-dnr-bin')}
        stage = self.root/'.cache/tool-smoke'
        pi = [str(stage/'usr/bin/dnr'), str(stage/'usr/lib/pi/pi.dnp'), '--version']

        def run(args, **kwargs):
            if args == pi:
                raise validate.subprocess.CalledProcessError(4, args)

        with patch.object(validate, 'ROOT', self.root), \
                patch.object(validate.subprocess, 'run', side_effect=run) as invoke, \
                patch.object(validate, 'command', return_value='AUR_RUNTIME_OK\n') as runtime, \
                self.assertRaises(validate.subprocess.CalledProcessError):
            validate.smoke(packages)
        runtime.assert_called_once_with(str(stage/'usr/bin/dnr'), str(stage/'test.dnp'))
        self.assertEqual(invoke.call_args_list[-3].args[0],
                         [str(stage/'usr/bin/dnc'), str(stage/'app'), '--entry', 'main.ts',
                          '-o', str(stage/'test.dnp')])
        self.assertEqual(invoke.call_args.args[0], pi)
        self.assertEqual(invoke.call_args.kwargs['env']['PI_OFFLINE'], '1')


if __name__ == '__main__':
    unittest.main()
