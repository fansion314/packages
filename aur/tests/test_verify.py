import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]/'scripts'))
import toolchain
import verify


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        self.root = self.repo/'aur'
        (self.root/'scripts').mkdir(parents=True)
        (self.root/'scripts/validate.py').write_text('# policy\n')
        (self.root/'.cache').mkdir()
        (self.root/'.cache/changed.json').write_text('[]')
        for name in verify.POLICY_FILES:
            file = self.repo/name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text('# policy\n')
        self.manifest = {'projects': [self.project('app'), self.project('frozen', maintenance=True)]}
        self.write_manifest()
        self.write_recipe('app')
        self.write_recipe('frozen')
        self.image = f'{toolchain.IMAGE}@sha256:{"a"*64}'
        self.arch = {'image': self.image, 'installed': 'b'*64, 'databases': 'c'*64, 'packages': 'bash,git'}
        self.receipt_file = self.repo/verify.RECEIPT
        self.accepted = {**verify.candidate_receipt(self.root, self.manifest, verify.validator_identity(self.root)),
                         'arch': dict(self.arch)}
        self.committed = self.mock('committed_receipt', self.accepted)
        self.synchronize = self.mock('synchronize_projects', None)
        self.native = self.mock('run_native', dict(self.arch))
        self.resolve = self.mock('resolve_image', self.image)
        self.databases = self.mock('rolling_databases', self.arch['databases'])

    def mock(self, name, value):
        patcher = patch.object(verify, name, return_value=value)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def project(self, name, **fields):
        return {'id': name, 'packages': {name+'-bin': ''}, **fields}

    def write_manifest(self):
        (self.root/'sources.json').write_text(json.dumps(self.manifest))

    def write_recipe(self, name, version=1):
        path = self.root/'packages'/f'{name}-bin'
        path.mkdir(parents=True, exist_ok=True)
        (path/'PKGBUILD').write_text(f'pkgver={version}\n')
        (path/'.SRCINFO').write_text(f'pkgname = {name}-bin\npkgver = {version}\n')

    def add_pi_smoke_inputs(self):
        repository = 'fansion314/dnr'
        dnr = self.project('dnr', repository=repository, maintenance=True)
        dnr['packages'].update({'dnc-bin': '', 'dnr-cef-bin': ''})
        pi = {'id': 'pi', 'packages': {'pi-dnr-bin': ''}, 'maintenance': True}
        self.manifest['projects'].extend([dnr, pi])
        self.write_manifest()
        for name in ('dnr', 'dnc', 'dnr-cef', 'pi-dnr'):
            self.write_recipe(name)
        state = {'repository': repository,
                 'packages': {name: {'version': '0:1-1'} for name in dnr['packages']}}
        state_path = self.root/'state/dnr.json'
        state_path.parent.mkdir()
        state_path.write_text(json.dumps(state))
        self.committed.return_value = {
            **verify.candidate_receipt(self.root, self.manifest, verify.validator_identity(self.root)),
            'arch': dict(self.arch),
        }
        return state_path

    def test_exact_trusted_inputs_skip_container_after_upstream_sync(self):
        verify.verify(self.root)
        self.synchronize.assert_called_once_with(self.manifest['projects'], set(), False)
        self.databases.assert_called_once_with('bash,git')
        self.native.assert_not_called()
        self.assertFalse(self.receipt_file.exists())

    def test_forged_working_file_and_empty_changed_list_require_validation(self):
        self.receipt_file.write_text(json.dumps(self.accepted))
        self.committed.return_value = {}
        verify.verify(self.root)
        self.synchronize.assert_called_once_with(self.manifest['projects'], set(), True)
        self.native.assert_called_once_with(self.root, self.image, None, {'app-bin', 'frozen-bin'}, '')

    def test_added_unreleased_project_keeps_unrelated_binary_proofs(self):
        self.manifest['projects'].append(self.project('pending', release_bundle={'allow_unreleased': True}))
        self.write_manifest()
        verify.verify(self.root)
        self.native.assert_called_once_with(self.root, self.image, None, set(), self.arch['installed'])
        self.assertIn('pending', json.loads(self.receipt_file.read_text())['projects'])
        self.write_recipe('pending')
        self.committed.return_value = json.loads(self.receipt_file.read_text())
        self.native.reset_mock()
        verify.verify(self.root)
        self.native.assert_called_once_with(self.root, self.image, None, {'pending-bin'}, self.arch['installed'])

    def test_real_file_and_mode_changes_are_visible_despite_empty_changed_list(self):
        recipe = self.root/'packages/app-bin/PKGBUILD'
        for change in (lambda: recipe.chmod(0o755), lambda: self.write_recipe('app', 2)):
            self.native.reset_mock()
            change()
            verify.verify(self.root)
            self.native.assert_called_once_with(self.root, self.image, None, {'app-bin'}, self.arch['installed'])

    def test_restoring_older_verified_tree_still_runs_downgrade_gate(self):
        self.write_recipe('app', 2)
        self.synchronize.side_effect = lambda *args: self.write_recipe('app')
        self.native.side_effect = subprocess.CalledProcessError(1, 'downgrade gate')
        with self.assertRaises(subprocess.CalledProcessError):
            verify.verify(self.root)
        self.native.assert_called_once_with(self.root, self.image, None, {'app-bin'}, self.arch['installed'])
        self.assertFalse(self.receipt_file.exists())

    def test_retirement_changes_successor_without_rebuilding_unrelated_binary(self):
        retired = self.project('retired')
        self.manifest['projects'].append(retired)
        self.write_manifest()
        self.write_recipe('retired')
        verify.verify(self.root)
        self.committed.return_value = json.loads(self.receipt_file.read_text())
        self.native.reset_mock()
        self.manifest['projects'].remove(retired)
        self.manifest['projects'][0]['retires'] = [{'id': 'retired', 'packages': ['retired-bin']}]
        self.write_manifest()
        path = self.root/'packages/retired-bin'
        for file in path.iterdir():
            file.unlink()
        path.rmdir()
        verify.verify(self.root)
        self.native.assert_called_once_with(self.root, self.image, None, {'app-bin'}, self.arch['installed'])
        self.assertNotIn('retired', json.loads(self.receipt_file.read_text())['projects'])

    def test_validation_policy_changes_and_manual_full_force_rebuild(self):
        verify.verify(self.root, 'app', full=True)
        self.synchronize.assert_called_once_with(self.manifest['projects'], {'app'}, True)
        self.native.assert_called_once_with(self.root, self.image, 'app', {'app-bin'}, '')
        self.native.reset_mock()
        (self.root/'scripts/validate.py').write_text('# changed validation policy\n')
        verify.verify(self.root)
        self.native.assert_called_once_with(self.root, self.image, None, {'app-bin', 'frozen-bin'}, '')

    def test_rolling_database_change_runs_native_with_prior_toolchain(self):
        self.databases.return_value = 'd'*64
        self.native.return_value = {**self.arch, 'databases': 'd'*64}
        verify.verify(self.root)
        self.native.assert_called_once_with(self.root, self.image, None, set(), self.arch['installed'])
        self.assertEqual(json.loads(self.receipt_file.read_text())['arch']['databases'], 'd'*64)

    def test_image_resolution_failure_enters_native_rolling_container(self):
        self.resolve.side_effect = OSError('registry unavailable')
        self.native.return_value = {**self.arch, 'image': None}
        verify.verify(self.root)
        self.native.assert_called_once_with(self.root, None, None, set(), self.arch['installed'])
        self.databases.assert_not_called()

    def test_database_probe_failure_enters_native_using_the_resolved_image(self):
        self.databases.side_effect = subprocess.CalledProcessError(22, 'curl')
        verify.verify(self.root)
        self.native.assert_called_once_with(self.root, self.image, None, set(), self.arch['installed'])

    def test_targeted_run_drops_unrelated_proofs_from_old_toolchain(self):
        new_image = f'{toolchain.IMAGE}@sha256:{"e"*64}'
        self.resolve.return_value = new_image
        self.native.return_value = {**self.arch, 'image': new_image, 'installed': 'f'*64}
        verify.verify(self.root, 'app')
        self.native.assert_called_once_with(self.root, new_image, 'app', set(), self.arch['installed'])
        self.assertEqual(set(json.loads(self.receipt_file.read_text())['projects']), {'app'})
        self.databases.assert_not_called()

    def test_failed_native_validation_leaves_receipt_unchanged(self):
        self.receipt_file.write_text(json.dumps(self.accepted))
        self.write_recipe('app', 2)
        self.native.side_effect = subprocess.CalledProcessError(1, 'docker')
        with self.assertRaises(subprocess.CalledProcessError):
            verify.verify(self.root)
        self.assertEqual(json.loads(self.receipt_file.read_text()), self.accepted)

    def test_changes_during_native_validation_cannot_receive_a_receipt(self):
        self.write_recipe('app', 2)

        def native(*args):
            self.write_recipe('app', 3)
            return self.arch

        self.native.side_effect = native
        with self.assertRaisesRegex(ValueError, 'inputs changed'):
            verify.verify(self.root)
        self.assertFalse(self.receipt_file.exists())

    def test_pi_receipt_requires_successful_targeted_native_validation(self):
        self.add_pi_smoke_inputs()
        self.write_recipe('pi-dnr', 2)
        self.native.side_effect = subprocess.CalledProcessError(1, 'Pi smoke')
        with self.assertRaises(subprocess.CalledProcessError):
            verify.verify(self.root, 'pi')
        self.native.assert_called_once_with(self.root, self.image, 'pi', {'pi-dnr-bin'}, self.arch['installed'])
        self.assertFalse(self.receipt_file.exists())

    def test_dependency_recipe_or_record_change_invalidates_pi_receipt(self):
        state_path = self.add_pi_smoke_inputs()
        prior_pi = self.committed.return_value['projects']['pi']
        self.write_recipe('dnc', 2)
        verify.verify(self.root, 'pi')
        self.native.assert_called_once_with(self.root, self.image, 'pi', {'pi-dnr-bin'}, self.arch['installed'])
        updated = json.loads(self.receipt_file.read_text())
        self.assertNotEqual(prior_pi, updated['projects']['pi'])
        self.committed.return_value = updated
        self.native.reset_mock()
        state = json.loads(state_path.read_text())
        state['packages']['dnr-bin']['version'] = '0:2-1'
        state_path.write_text(json.dumps(state))
        verify.verify(self.root, 'dnr')
        self.assertNotIn('pi', json.loads(self.receipt_file.read_text())['projects'])
        self.assertNotIn('pi-dnr-bin', self.native.call_args.args[3])

    def test_unrelated_dnr_variant_does_not_invalidate_pi_receipt(self):
        self.add_pi_smoke_inputs()
        self.write_recipe('dnr-cef', 2)
        verify.verify(self.root, 'pi')
        self.native.assert_called_once_with(self.root, self.image, 'pi', set(), self.arch['installed'])
        self.assertEqual(json.loads(self.receipt_file.read_text())['projects']['pi'],
                         self.committed.return_value['projects']['pi'])


class ToolchainTests(unittest.TestCase):
    def test_only_installed_packages_invalidate_the_toolchain(self):
        def index(tool=b'10', other=b'abc'):
            data = io.BytesIO()
            with tarfile.open(fileobj=data, mode='w:gz') as archive:
                for name, value in [('pkgconf', tool), ('linux-firmware', other)]:
                    member = tarfile.TarInfo(f'{name}-1.0-1/desc')
                    member.size = len(value)
                    archive.addfile(member, io.BytesIO(value))
            return toolchain.installed_index(data.getvalue(), {'pkgconf'})
        self.assertEqual(index(), index(other=b'def'))
        self.assertNotEqual(index(), index(tool=b'11'))
        with self.assertRaises(ValueError):
            toolchain.installed_index(b'bad', {'pkgconf'})

    def test_ghcr_manifest_is_verified_without_an_image_download(self):
        token = io.BytesIO(b'{"token":"example"}')
        body = b'{"schemaVersion":2}'
        digest = 'sha256:' + hashlib.sha256(body).hexdigest()
        manifest = io.BytesIO(body)
        manifest.headers = {'Docker-Content-Digest': digest}
        with patch.object(toolchain, 'urlopen', side_effect=[token, manifest]) as request:
            self.assertEqual(toolchain.resolve_image(), f'{toolchain.IMAGE}@{digest}')
        self.assertEqual(request.call_args.args[0].full_url,
                         'https://ghcr.io/v2/archlinux/archlinux/manifests/base-devel')

    def test_docker_receives_the_verified_image_and_no_github_token(self):
        image = f'{toolchain.IMAGE}@sha256:{"a"*64}'
        installed, databases = 'b'*64, 'c'*64
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(verify.subprocess, 'check_output', return_value=f'{installed} {databases} bash,git\n') as docker:
            self.assertEqual(verify.run_native(Path(directory), image, 'app', {'app-bin'}, installed),
                             {'image': image, 'installed': installed, 'databases': databases, 'packages': 'bash,git'})
        args = docker.call_args.args[0]
        self.assertIn(image, args)
        self.assertNotIn(toolchain.ROLLING_IMAGE, args)
        self.assertNotIn('GH_TOKEN', ' '.join(args))
        self.assertEqual(args[-2:], ['app', 'app-bin'])
