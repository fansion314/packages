import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest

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
        check = script[script.index('installed_names='):script.index('if has_package orca-ade;')]
        stub = """
            has_package() { [[ $1 == bitwarden ]]; }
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
            result = subprocess.run(['bash', '-euc', stub+check], env={'more': extra}, capture_output=True)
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
