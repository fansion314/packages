import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('sync_droidloom', ROOT/'sync-droidloom.py')
sync_droidloom = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync_droidloom)


class DroidloomSyncTests(unittest.TestCase):
    settings = json.loads((ROOT/'sources.json').read_text())
    project = next(p for p in settings['projects'] if p['id'] == 'droidloom')

    def setUp(self):
        self.records = {}
        self.assets = {}
        self.release = {'tag_name': 'packages', 'draft': False, 'assets': []}
        for name in [*self.project['packages'], 'droidloom-gapps']:
            version = '0.1.0-65' if name == sync_droidloom.BASE else '0.1.0-74'
            filename = f'{name}-{version}-x86_64.pkg.tar.zst'
            self.records[name] = {'name': name, 'version': version, 'filename': filename,
                                  'sha256': 'a'*64, 'architecture': 'x86_64'}
            asset = {'name': filename, 'state': 'uploaded', 'digest': 'sha256:'+'a'*64,
                     'browser_download_url': 'https://github.com/denialwm/droidloom/releases/download/packages/'+filename}
            self.assets[name] = asset
            self.release['assets'].append(asset)

    def test_upstream_selection_excludes_gapps(self):
        with patch.object(sync_droidloom, 'fetch', return_value=b'database'), \
                patch.object(sync_droidloom, 'parse_database', return_value=self.records.values()), \
                patch.object(sync_droidloom, 'api', return_value=self.release):
            selected = sync_droidloom.upstream_packages(self.project, 'x86_64')
        self.assertEqual(set(selected), set(self.project['packages']))
        self.assertNotIn('droidloom-gapps', selected)
        self.assertEqual(selected[sync_droidloom.GUI]['url'],
                         self.assets[sync_droidloom.GUI]['browser_download_url'])

    def test_gui_must_be_present_uploaded_and_match_database_digest(self):
        gui = self.assets[sync_droidloom.GUI]
        with patch.object(sync_droidloom, 'fetch', return_value=b'database'), \
                patch.object(sync_droidloom, 'parse_database', return_value=self.records.values()), \
                patch.object(sync_droidloom, 'api', return_value=self.release):
            gui_record = self.records.pop(sync_droidloom.GUI)
            with self.assertRaisesRegex(sync_droidloom.ReleaseIncomplete, 'database is missing: droidloom-gui'):
                sync_droidloom.upstream_packages(self.project, 'x86_64')
            self.records[sync_droidloom.GUI] = gui_record
            gui['state'] = 'starter'
            with self.assertRaisesRegex(sync_droidloom.ReleaseIncomplete, 'missing droidloom-gui'):
                sync_droidloom.upstream_packages(self.project, 'x86_64')
            gui.update(state='uploaded', digest='sha256:'+'b'*64)
            with self.assertRaisesRegex(ValueError, 'database and GitHub Release disagree'):
                sync_droidloom.upstream_packages(self.project, 'x86_64')

    def test_gui_version_must_match_runtime_and_image(self):
        gui = self.records[sync_droidloom.GUI]
        gui['version'] = '0.1.0-73'
        gui['filename'] = gui['filename'].replace('0.1.0-74', '0.1.0-73')
        asset = self.assets[sync_droidloom.GUI]
        asset['name'] = gui['filename']
        asset['browser_download_url'] = asset['browser_download_url'].replace('0.1.0-74', '0.1.0-73')
        with patch.object(sync_droidloom, 'fetch', return_value=b'database'), \
                patch.object(sync_droidloom, 'parse_database', return_value=self.records.values()), \
                patch.object(sync_droidloom, 'api', return_value=self.release):
            with self.assertRaisesRegex(sync_droidloom.ReleaseIncomplete, 'versions do not match'):
                sync_droidloom.upstream_packages(self.project, 'x86_64')

    def test_prepare_requires_both_runtime_dependencies_in_package_metadata(self):
        name = sync_droidloom.RUNTIME
        expected = ['droidloom-image=0.1.0-74', 'droidloom-gui']
        package = dict(self.records[name], url=self.assets[name]['browser_download_url'],
                       required_dependencies=expected)
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with patch.object(sync_droidloom, 'download', return_value=directory/package['filename']), \
                    patch.object(sync_droidloom, 'package_metadata', return_value={'depend': expected}):
                sync_droidloom.prepare(self.project, directory, [package], None)
            with patch.object(sync_droidloom, 'download', return_value=directory/package['filename']), \
                    patch.object(sync_droidloom, 'package_metadata', return_value={'depend': expected[:1]}):
                with self.assertRaisesRegex(ValueError, 'does not require droidloom-gui'):
                    sync_droidloom.prepare(self.project, directory, [package], None)

    def test_sync_prepares_the_full_cohort_before_publishing_base_then_main(self):
        steps = []

        def record_step(step):
            def record(project, directory_or_tag, packages, *args):
                steps.append((step, [p['name'] for p in packages]))
                return step == 'publish'
            return record

        packages = {name: self.records[name] for name in self.project['packages']}
        with patch.object(sync_droidloom, 'upstream_packages', return_value=packages), \
                patch.object(sync_droidloom, 'github', return_value=[[]]), \
                patch.object(sync_droidloom, 'prepare', side_effect=record_step('prepare')), \
                patch.object(sync_droidloom, 'publish', side_effect=record_step('publish')):
            self.assertTrue(sync_droidloom.sync(self.settings, Path('/unused')))
        main = ['droidloom-runtime', 'droidloom-image', 'droidloom-gui']
        self.assertEqual(steps, [('prepare', ['droidloom-base']), ('prepare', main),
                                 ('publish', ['droidloom-base']), ('publish', main)])
