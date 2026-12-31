from collections import Counter
import importlib.util
import io
import json
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse

ARCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ARCH))
spec = importlib.util.spec_from_file_location('verify_install', ARCH/'verify-install.py')
verify_install = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify_install)


class InstallSelectionTests(unittest.TestCase):
    def test_orca_upgrade_covers_the_launcher_transition_once(self):
        project = {'id': 'orca-ade', 'repository': 'fansion314/packages', 'packages': ['orca-ade']}
        settings = {'projects': [project]}
        old = dict(project='orca-ade', name='orca-ade', repository=project['repository'], version='1.4.326-1')
        new = dict(old, version='1.4.326-2')
        def pairs(before, after):
            return list(verify_install.rename_pairs(settings, {'orca-ade': [before]}, {'orca-ade': [after]}))
        self.assertEqual(pairs(old, new), [(old, new)])
        self.assertEqual(pairs(old, old), [])
        self.assertEqual(pairs(new, dict(new, version='1.4.327-1')), [])
        with self.assertRaises(ValueError):
            pairs(dict(old, repository='other/source'), new)

    def test_installed_name_check_distinguishes_provides_from_real_packages(self):
        script = (ARCH/'test-install.sh').read_text()
        check = script[script.index('check_short_name()'):script.index('smoke_package()')]
        smoke = (ARCH/'install-checks/bitwarden.sh').read_text()
        stub = """
            pacman() {
              case $1 in
                -Qq) printf '%s\\n' bitwarden "$more" ;;
                -Sl) echo 'fansionia bitwarden 1.0-2' ;;
                -Q) echo 'bitwarden 1.0-2' ;; # also satisfies bitwarden-electron
                -Qi) echo 'Packager : Fansionia Packages <packages@fansionia.world>' ;;
                *) exit 2 ;;
              esac
            }
        """
        for extra, code in [('other', 0), ('bitwarden-electron', 1), ('bitwarden-electron-bin', 1)]:
            result = subprocess.run(['bash', '-euc', stub+check+smoke], env={'more': extra}, capture_output=True)
            self.assertEqual(result.returncode, code, result.stderr)

    def test_rename_acceptance_only_crosses_matching_projects_once(self):
        settings = {'projects': [{'id': 'app', 'repository': 'owner/pkgs',
                                  'packages': ['short'], 'previous_package': 'long'}]}
        old = {'name': 'long', 'project': 'app', 'repository': 'owner/pkgs'}
        new = dict(old, name='short')
        self.assertEqual(list(verify_install.rename_pairs(settings, {'long': [old]}, {'short': [new]})),
                         [(old, new)])
        for before, after in [({}, {'short': [new]}), ({'long': [old]}, {'long': [old]}),
                              ({'short': [new]}, {'short': [new]})]:
            self.assertEqual(list(verify_install.rename_pairs(settings, before, after)), [])
        with self.assertRaises(ValueError):
            list(verify_install.rename_pairs(settings, {'long': [dict(old, project='other')]}, {'short': [new]}))
        with self.assertRaises(ValueError):
            list(verify_install.rename_pairs(settings, {'long': [dict(old, upstream='other')]}, {'short': [new]}))

    def setUp(self):
        self.packages = {name: ['old'] for name in ['fansionia-keyring', 'fixture', 'peer']}
        self.packages.update({name: ['old'] for name in verify_install.DROIDLOOM})
        self.previous = {'snapshot': 'old', 'policy': 'one', 'packages': self.packages}

    def test_unchanged_keeps_only_the_keyring_probe(self):
        self.assertEqual(verify_install.selected_packages(self.previous, self.previous), ['fansionia-keyring'])

    def test_change_selects_package_and_keyring(self):
        candidate = dict(self.previous, packages=dict(self.packages, fixture=['new']))
        self.assertEqual(verify_install.selected_packages(candidate, self.previous), ['fansionia-keyring', 'fixture'])

    def test_pura_is_selected_only_once_present_in_a_snapshot(self):
        self.assertNotIn('pura', verify_install.selected_packages(self.previous, None, full=True))
        candidate = dict(self.previous, packages=dict(self.packages, pura=['signed package and mirror routes']))
        self.assertEqual(verify_install.selected_packages(candidate, self.previous), ['fansionia-keyring', 'pura'])

    def test_shotori_is_selected_on_first_publish_and_if_either_origin_changes(self):
        self.assertNotIn('shotori', verify_install.selected_packages(self.previous, None, full=True))
        record = ['archive', 'primary package', 'primary signature', 'mirror package', 'mirror signature']
        candidate = dict(self.previous, packages=dict(self.packages, shotori=record))
        self.assertEqual(verify_install.selected_packages(candidate, self.previous), ['fansionia-keyring', 'shotori'])
        self.assertEqual(verify_install.selected_packages(candidate, candidate), ['fansionia-keyring'])
        for index in (1, 2, 3, 4):
            with self.subTest(index=index):
                altered = record.copy()
                altered[index] += ' updated'
                updated = dict(candidate, packages=dict(candidate['packages'], shotori=altered))
                self.assertEqual(verify_install.selected_packages(updated, candidate), ['fansionia-keyring', 'shotori'])

    def test_a_changed_droidloom_route_selects_the_entire_group(self):
        candidate = dict(self.previous, packages={**self.packages, 'droidloom-base': ['old', 'new route']})
        self.assertEqual(verify_install.selected_packages(candidate, self.previous),
                         sorted(verify_install.DROIDLOOM | {'fansionia-keyring'}))

    def test_legacy_droidloom_selection_uses_only_present_packages(self):
        legacy = dict(self.previous, packages={name: record for name, record in self.packages.items()
                                               if name != 'droidloom-gui'})
        candidate = dict(legacy, packages=dict(legacy['packages'], **{'droidloom-runtime': ['updated']}))
        self.assertEqual(verify_install.selected_packages(candidate, legacy),
                         ['droidloom-base', 'droidloom-image', 'droidloom-runtime', 'fansionia-keyring'])
        self.assertEqual(verify_install.selected_packages(self.previous, legacy),
                         ['droidloom-base', 'droidloom-gui', 'droidloom-image', 'droidloom-runtime', 'fansionia-keyring'])

    def test_full_acceptance_when_policy_keyring_or_baseline_changes(self):
        candidate = dict(self.previous, policy='two')
        self.assertEqual(verify_install.selected_packages(candidate, self.previous), sorted(self.packages))
        candidate = dict(self.previous, packages={**self.packages, 'fansionia-keyring': ['new']})
        self.assertEqual(verify_install.selected_packages(candidate, self.previous), sorted(self.packages))
        self.assertEqual(verify_install.selected_packages(self.previous, None), sorted(self.packages))
        self.assertEqual(verify_install.selected_packages(self.previous, self.previous, True), sorted(self.packages))


class InstallFingerprintTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)/'arch'
        for path in ['test-install.sh', 'verify-install.py', 'worker.mjs', 'serve.mjs',
                     'keys/fingerprint.txt', 'keys/fansionia.asc', '../.github/workflows/publish-pacman.yml',
                     'install-checks/fixture.sh', 'install-checks/droidloom-gui.sh']:
            destination = self.root/path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(path)
        self.settings = {'repository': 'fansionia', 'architecture': 'x86_64', 'public_url': 'public',
                         'pages_url': 'pages', 'mirror': {'repository': 'test/mirror'}, 'projects': [
                             {'id': 'fixture', 'repository': 'test/fixture', 'packages': ['fixture', 'peer']},
                         ]}
        self.packages = {name: ['record'] for name in ['fansionia-keyring', 'fixture', 'peer',
                                                     *verify_install.DROIDLOOM]}

    def receipt(self, packages=None):
        packages = packages or self.packages
        policy, package_policy = verify_install.install_fingerprints(self.settings, packages, root=self.root)
        return {'snapshot': 'active', 'policy': policy, 'package_policy': package_policy, 'packages': packages}

    def test_single_smoke_changes_only_its_package_and_keyring(self):
        before = self.receipt()
        (self.root/'install-checks/fixture.sh').write_text('improved check')
        after = self.receipt()
        self.assertEqual(after['policy'], before['policy'])
        self.assertEqual(verify_install.selected_packages(after, before), ['fansionia-keyring', 'fixture'])

    def test_added_project_and_sibling_leave_installed_packages_accepted(self):
        before = self.receipt()
        self.settings['projects'].append({'id': 'new-project', 'repository': 'test/another', 'packages': ['new']})
        self.settings['projects'][0]['packages'].append('sibling')
        after = self.receipt({**self.packages, 'new': ['record'], 'sibling': ['record']})
        self.assertEqual(after['policy'], before['policy'])
        self.assertEqual(verify_install.selected_packages(after, before), ['fansionia-keyring', 'new', 'sibling'])
        self.assertEqual(self.receipt(), before)

    def test_droidloom_smoke_change_still_selects_group_then_global_change_selects_all(self):
        before = self.receipt()
        (self.root/'install-checks/droidloom-gui.sh').unlink()
        after = self.receipt()
        self.assertEqual(verify_install.selected_packages(after, before),
                         sorted(verify_install.DROIDLOOM | {'fansionia-keyring'}))
        (self.root/'test-install.sh').write_text('new common check')
        self.assertEqual(verify_install.selected_packages(self.receipt(), after), sorted(self.packages))

    def test_only_an_unaccepted_policy_needs_another_publication(self):
        fingerprints = verify_install.install_fingerprints
        state = {'successful': ['active'], 'accepted_install': self.receipt()}
        with patch.object(verify_install, 'install_fingerprints',
                          side_effect=lambda settings, packages, root=self.root: fingerprints(settings, packages, root)):
            self.assertFalse(verify_install.policy_changed(self.settings, state, 'active'))
            (self.root/'install-checks/fixture.sh').write_text('new smoke')
            self.assertTrue(verify_install.policy_changed(self.settings, state, 'active'))
            self.assertEqual(verify_install.selected_packages(self.receipt(), state['accepted_install']),
                             ['fansionia-keyring', 'fixture'])
            state['accepted_install'] = self.receipt()
            self.assertFalse(verify_install.policy_changed(self.settings, state, 'active'))
            self.assertTrue(verify_install.policy_changed(self.settings, state, 'other'))


class RouteVerificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.site = Path(temp.name)
        self.active, self.old = 'a'*32, 'b'*32
        self.db = '/x86_64/fansionia.db'
        self.pages = 'https://pages.example'
        self.server = 'https://worker.example'
        self.settings = {'architecture': 'x86_64', 'pages_url': self.pages}
        self.secret_url = 'https://wrong.example/object?credential=fixture-secret'
        self.assets = {}
        self.old_urls = {'primary': self.pages+'/snapshots/'+self.old+self.db,
                         'mirror': 'https://cnb.cool/test/mirror/-/releases/download/old/fansionia.db'}
        for prefix in ['', '/mirror']:
            self.assets[prefix+self.db] = 'https://asset.example'+prefix+self.db
            self.assets[prefix+'/keys/fansionia.asc'] = 'https://asset.example'+prefix+'/keys/fansionia.asc'
        self.config = {'active': self.active, 'candidate': self.active, 'phase': 'active',
                       'snapshots': [self.old, self.active], 'assets': self.assets,
                       'mirror': {'active': self.active, 'repository': 'test/mirror',
                                  'snapshots': [self.old, self.active]}}
        (self.site/'verification').mkdir()
        (self.site/'verification/worker.json').write_text(json.dumps(self.config))
        for snapshot in [self.old, self.active]:
            path = self.site/'snapshots'/snapshot
            path.mkdir(parents=True)
            (path/'manifest.json').write_text(json.dumps({'files': {self.db[1:]: 'digest'}, 'packages': []}))
        (self.site/'mirror-state.json').write_text(json.dumps({
            'repository': 'test/mirror', 'snapshots': {self.old: {
                'verified': True, 'routes': {self.db: {'tag': 'old', 'filename': 'fansionia.db'}},
            }},
        }))

    def mock_routes(self, first, origin='primary'):
        attempts = Counter()

        def respond(request, timeout):
            path = urllib.parse.urlsplit(request.full_url).path
            attempts[path] += 1
            response = first.get(path) if attempts[path] == 1 else None
            if callable(response):
                response = response()
            if isinstance(response, Exception):
                raise response
            if path.endswith('/status.json'):
                self.assertEqual(request.get_method(), 'GET')
                return io.BytesIO(json.dumps(self.config if response is None else response).encode())
            self.assertEqual(request.get_method(), 'HEAD')
            raise urllib.error.HTTPError(self.secret_url, 302, 'fixture',
                                         {'Location': self.assets[path] if response is None else response}, None)

        with patch.object(verify_install.urllib.request, 'build_opener') as opener, \
                patch.object(verify_install.time, 'sleep') as sleep:
            opener.return_value.open.side_effect = respond
            verify_install.verify_routes(self.site, self.settings, self.server, origin)
        return attempts, sleep.call_count

    def test_retries_known_stale_status_and_database_routes_for_both_origins(self):
        old_status = dict(self.config, active=self.old, candidate=self.old,
                          mirror=dict(self.config['mirror'], active=self.old))
        for origin, prefix in [('primary', ''), ('mirror', '/mirror')]:
            with self.subTest(origin=origin):
                path = prefix+self.db
                status_path = prefix+'/status.json'
                attempts, waits = self.mock_routes({status_path: old_status, path: self.old_urls[origin]}, origin)
                self.assertEqual(attempts, {status_path: 2, path: 2, prefix+'/keys/fansionia.asc': 1})
                self.assertEqual(waits, 2)

    def test_retries_transient_http_and_transport_but_rejects_unknown_targets(self):
        attempts, waits = self.mock_routes({
            '/status.json': urllib.error.URLError(ConnectionRefusedError(self.secret_url)),
            self.db: urllib.error.HTTPError(self.secret_url, 503, self.secret_url, {}, None),
        })
        self.assertEqual(attempts[self.db], 2)
        self.assertEqual(waits, 2)
        # A first-attempt-only mismatch could otherwise be hidden by the next good response.
        for unexpected in [self.secret_url, self.old_urls['mirror']]:
            with self.subTest(unexpected=unexpected), \
                    self.assertRaisesRegex(ValueError, 'unexpected redirect target') as failure:
                self.mock_routes({self.db: unexpected})
            self.assertNotIn('https://', str(failure.exception))

    def test_retries_only_the_accepted_previous_target_for_a_recovered_package(self):
        filename = 'fixture-1-1-any.pkg.tar.zst'
        package = {'filename': filename}
        path = '/x86_64/'+filename
        prior_url = 'https://upstream.example/'+filename
        frozen_url = 'https://archive.example/'+filename
        self.assets.update({path: frozen_url, path+'.sig': frozen_url+'.sig'})
        (self.site/'verification/worker.json').write_text(json.dumps(self.config))
        (self.site/'snapshots'/self.active/'manifest.json').write_text(json.dumps({
            'files': {self.db[1:]: 'digest'}, 'packages': [package],
        }))
        ledger = self.site/'mirror-state.json'
        state = json.loads(ledger.read_text())
        state.update(successful=[self.old], accepted_install={'snapshot': self.old, 'packages': {
            'fixture': [package, prior_url, prior_url+'.sig', frozen_url, frozen_url+'.sig'],
        }})
        ledger.write_text(json.dumps(state))
        attempts, waits = self.mock_routes({path: prior_url})
        self.assertEqual(attempts[path], 2)
        self.assertEqual(waits, 1)
        with self.assertRaisesRegex(ValueError, 'unexpected redirect target'):
            self.mock_routes({path: prior_url+'.sig'})

    def test_unknown_status_permanent_http_and_tls_fail_immediately(self):
        responses = [
            {'active': 'unknown', 'candidate': 'unknown', 'phase': 'active'},
            urllib.error.HTTPError(self.secret_url, 404, self.secret_url, {}, None),
            urllib.error.URLError(ssl.SSLCertVerificationError(self.secret_url)),
        ]
        for response in responses:
            with self.subTest(response=response), self.assertRaises((ValueError, RuntimeError)) as failure:
                self.mock_routes({'/status.json': response})
            self.assertIn('/status.json', str(failure.exception))
            self.assertNotIn('https://', str(failure.exception))

    def test_retry_budget_is_bounded_and_exhaustion_is_sanitized(self):
        with patch.object(verify_install.time, 'sleep') as sleep, \
                patch.object(verify_install.urllib.request, 'build_opener') as mock:
            request = mock.return_value.open
            def unavailable(*args, **kwargs):
                raise urllib.error.HTTPError(self.secret_url, 503, self.secret_url, {}, None)
            request.side_effect = unavailable
            with self.assertRaisesRegex(RuntimeError, 'transient HTTP 503 after 5 attempts') as failure:
                verify_install.verify_routes(self.site, self.settings, self.server, 'primary')
        self.assertEqual(request.call_count, 5)
        self.assertEqual(sleep.call_count, 4)
        self.assertNotIn('https://', str(failure.exception))
