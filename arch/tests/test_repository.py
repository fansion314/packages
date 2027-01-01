import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('repository', ROOT/'repository.py')
repository = importlib.util.module_from_spec(spec)
spec.loader.exec_module(repository)


class RepositoryTests(unittest.TestCase):
    def test_updated_keys_require_the_keyring_release_before_snapshot_discovery(self):
        recipe = (ROOT/'support/fansionia-keyring/PKGBUILD').read_text()
        import re
        version = re.search(r'^pkgver=([0-9]+)$', recipe, re.M)[1]
        revision = re.search(r'^pkgrel=([0-9]+)$', recipe, re.M)[1]
        for packages in [[], [{'name': 'fansionia-keyring', 'version': '20261001-1'}]]:
            with self.assertRaisesRegex(ValueError, 'Publish fansionia-keyring'):
                repository.require_published_keyring(packages)
        repository.require_published_keyring([{'name': 'fansionia-keyring', 'version': version+'-'+revision}])

    def release(self, version='1.0.0', signature=True):
        name = f'foo-{version}-1-x86_64.pkg.tar.zst'
        assets = [{'name': name, 'digest': 'sha256:'+'a'*64,
                   'browser_download_url': f'https://github.com/test/foo/releases/download/v{version}/{name}'}]
        if signature:
            assets.append({'name': name+'.sig', 'digest': 'sha256:'+'b'*64,
                           'browser_download_url': assets[0]['browser_download_url']+'.sig'})
        return {'tag_name': 'v'+version, 'draft': False, 'assets': assets}

    project = {'id': 'foo', 'repository': 'test/foo', 'tag_pattern': r'^v\d+\.\d+\.\d+$', 'packages': ['foo']}

    def test_shared_momo_repository_selects_each_tag_family(self):
        settings = json.loads((ROOT/'sources.json').read_text())
        projects = [p for p in settings['projects'] if p['id'] in ('clash-momo', 'mihomomo')]
        self.assertEqual({p['id'] for p in projects}, {'clash-momo', 'mihomomo'})
        releases = []
        for name, version in [('mihomomo', '0.1.0'), ('clash-momo', '0.1.0'),
                              ('clash-momo', '0.2.0')]:
            tag = f'{name}-v{version}-1'
            filename = f'{name}-{version}-1-x86_64.pkg.tar.zst'
            url = f'https://github.com/fansion314/momo/releases/download/{tag}/{filename}'
            assets = [{'name': filename, 'digest': 'sha256:'+'a'*64, 'browser_download_url': url},
                      {'name': filename+'.sig', 'digest': 'sha256:'+'b'*64, 'browser_download_url': url+'.sig'}]
            releases.append({'tag_name': tag, 'draft': False, 'assets': assets})
        releases.append({'tag_name': 'mihomomo-v9.0.0-1', 'draft': True, 'assets': []})
        with patch.object(repository, 'github', return_value=[releases]) as github:
            selected = repository.discover({'projects': projects})
        self.assertEqual(github.call_count, 1)
        self.assertEqual([(p['name'], p['tag']) for p in selected],
                         [('clash-momo', 'clash-momo-v0.2.0-1'), ('mihomomo', 'mihomomo-v0.1.0-1')])

    def bw_agent_release(self, tag='v0.1.0', version='0.1.0-1', architecture='x86_64'):
        settings = json.loads((ROOT/'sources.json').read_text())
        project = next(p for p in settings['projects'] if p['id'] == 'bw-agent')
        filename = f'bw-agent-{version}-{architecture}.pkg.tar.zst'
        url = f'https://github.com/fansion314/bw-agent/releases/download/{tag}/{filename}'
        assets = [{'name': filename+suffix, 'browser_download_url': url+suffix, 'digest': 'sha256:'+digit*64}
                  for suffix, digit in [('', 'a'), ('.sig', 'b'), ('.sha256', 'c')]]
        return project, {'tag_name': tag, 'draft': False, 'assets': assets}

    def test_bw_agent_joins_discovery_on_first_non_draft_stable_tag(self):
        project, release = self.bw_agent_release()
        releases = [dict(release, draft=True), dict(release, prerelease=True),
                    dict(release, tag_name='v9.0.0-rc.1'),
                    dict(release, tag_name='bw-agent-v9.0.0-1')]
        settings = {'projects': [project]}
        with patch.object(repository, 'github', return_value=[releases]):
            self.assertEqual(repository.discover(settings), [])
            releases.append(release)
            package, = repository.discover(settings)
        self.assertEqual(package['filename'], 'bw-agent-0.1.0-1-x86_64.pkg.tar.zst')
        self.assertEqual(package['version'], '0.1.0-1')
        self.assertEqual(package['checksum_url'], package['url']+'.sha256')
        self.assertEqual(package['checksum_sha256'], 'c'*64)

    def test_bw_agent_checks_latest_release_version_architecture_and_companions(self):
        project, first = self.bw_agent_release()
        for version, architecture in [('0.1.1-2', 'x86_64'), ('0.1.0-1', 'x86_64'), ('0.1.1-1', 'any')]:
            _, latest = self.bw_agent_release('v0.1.1', version, architecture)
            with self.subTest(version=version, architecture=architecture), \
                    self.assertRaisesRegex(ValueError, 'version or architecture'):
                repository.select_release(project, [first, latest])
        _, latest = self.bw_agent_release('v0.1.1', '0.1.1-1')
        for index, message in [(1, 'completely signed'), (2, 'missing a checksum companion')]:
            assets = latest['assets'][:index] + latest['assets'][index+1:]
            with self.subTest(index=index), self.assertRaisesRegex(repository.ReleaseIncomplete, message):
                repository.select_release(project, [first, dict(latest, assets=assets)])
        assets = latest['assets'][:2] + [dict(latest['assets'][2], digest='sha256:invalid')]
        with self.assertRaisesRegex(ValueError, 'Missing GitHub asset digest'):
            repository.select_release(project, [first, dict(latest, assets=assets)])

    def test_bw_agent_checks_checksum_contents_and_same_version_identity(self):
        project, release = self.bw_agent_release()
        package, = repository.select_release(project, [release])
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            destination = root/'output'
            destination.mkdir()
            companion = root/'checksum'
            def download(url, path, expected):
                if url == package['checksum_url']:
                    self.assertEqual(expected, package['checksum_sha256'])
                    return companion
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'fixture')
                return path
            with patch.object(repository, 'ROOT', root/'arch'), \
                    patch.object(repository, 'download', side_effect=download) as fetch:
                companion.write_text(f"{package['sha256']}  {package['filename']}\n")
                archive = repository.prepare_archive(package, destination)
                self.assertEqual(archive.read_bytes(), b'fixture')
                self.assertEqual(fetch.call_count, 3)
                fetch.reset_mock()
                companion.write_text(f"{'0'*64}  {package['filename']}\n")
                with self.assertRaisesRegex(ValueError, 'Release checksum companion does not match'):
                    repository.prepare_archive(package, destination)
                fetch.assert_called_once()
        changed = dict(package, checksum_sha256='d'*64)
        with self.assertRaisesRegex(ValueError, 'same-version package replacement'):
            repository.ensure_monotonic([changed], {'packages': [package]}, compare=lambda *_: 0,
                                        settings={'projects': [project]})

    def test_incomplete_new_release_does_not_silently_fall_back(self):
        with self.assertRaisesRegex(ValueError, 'completely signed'):
            repository.select_release(self.project, [self.release(), self.release('2.0.0', False)])

    def test_first_stable_release_joins_signed_discovery(self):
        sources = json.loads((ROOT/'sources.json').read_text())

        def signed(name, version, *, draft=False, tag=None):
            tag = tag or f'{name}-v{version}'
            filename = f'{name}-{version}-x86_64.pkg.tar.zst'
            url = f'https://github.com/fansion314/packages/releases/download/{tag}/{filename}'
            return {'tag_name': tag, 'draft': draft, 'assets': [
                {'name': filename, 'digest': 'sha256:'+'a'*64, 'browser_download_url': url},
                {'name': filename+'.sig', 'digest': 'sha256:'+'b'*64, 'browser_download_url': url+'.sig'},
            ]}

        for name, first, latest in [('pura', '2.2.1-1', '2.2.2-1'), ('shotori', '0.23.0-2', '0.23.0-10')]:
            with self.subTest(project=name):
                projects = [p for p in sources['projects'] if p['id'] in ('longbridge', name)]
                project = next(p for p in projects if p['id'] == name)
                self.assertEqual(project['packages'], [name])
                self.assertIsNone(repository.previous_package_name(project))

                releases = [signed('longbridge', '1.4.1-1'), signed(name, first, draft=True),
                            signed(name, '9.0.0-beta.1-1'), signed(name, '9.0.0-0'), signed(name, '9.0-1')]
                with patch.object(repository, 'github', return_value=[releases]):
                    self.assertEqual([p['name'] for p in repository.discover({'projects': projects})], ['longbridge'])

                    first_release = signed(name, first)
                    if name == 'shotori':
                        extra = signed('shotori-kwin-bin', first, tag=first_release['tag_name'])
                        first_release['assets'].extend(extra['assets'])
                    releases.append(first_release)
                    selected = repository.discover({'projects': projects})
                    self.assertEqual([(p['name'], p['tag']) for p in selected],
                                     [('longbridge', 'longbridge-v1.4.1-1'), (name, f'{name}-v{first}')])
                    self.assertEqual(selected[-1]['signature_sha256'], 'b'*64)

                    releases.insert(0, signed(name, latest))
                    selected = repository.discover({'projects': projects})
                    self.assertEqual(selected[-1]['filename'], f'{name}-{latest}-x86_64.pkg.tar.zst')

    def test_droidloom_release_selects_the_base_required_by_the_image(self):
        settings = json.loads((ROOT/'sources.json').read_text())
        project = next(p for p in settings['projects'] if p['id'] == 'droidloom')

        def signed(tag, version, names, body=''):
            assets = []
            for name in names:
                filename = f'{name}-{version}-x86_64.pkg.tar.zst'
                for asset in (filename, filename+'.sig'):
                    url = f'https://github.com/{project["repository"]}/releases/download/{tag}/{asset}'
                    assets.append({'name': asset, 'digest': 'sha256:'+'a'*64, 'browser_download_url': url})
            return dict(tag_name=tag, draft=False, assets=assets, body=body)

        main = signed('droidloom-v0.1.0-51', '0.1.0-51', ['droidloom-runtime', 'droidloom-image'],
                      'Droidloom base version: 0.1.0-49')
        base = signed('droidloom-base-v0.1.0-49', '0.1.0-49', ['droidloom-base'])
        next_base = signed('droidloom-base-v0.1.0-50', '0.1.0-50', ['droidloom-base'])
        selected = repository.select_release(project, [main, base, next_base])
        self.assertEqual([p['version'] for p in selected], ['0.1.0-51', '0.1.0-51', '0.1.0-49'])
        with self.assertRaisesRegex(repository.ReleaseIncomplete, 'Missing signed Droidloom base'):
            repository.select_release(project, [main, dict(base, draft=True), next_base])

        main_names = ['droidloom-runtime', 'droidloom-image', 'droidloom-gui']
        updated = signed('droidloom-v0.1.0-74', '0.1.0-74', main_names,
                         'Droidloom base version: 0.1.0-49')
        selected = repository.select_release(project, [main, updated, base, next_base])
        self.assertEqual([(p['name'], p['version']) for p in selected],
                         [(name, '0.1.0-74') for name in main_names]+[('droidloom-base', '0.1.0-49')])

        old = repository.select_release(project, [main, base])
        for assets in [updated['assets'][:-2], updated['assets'][:-1]]:
            with self.subTest(assets=len(assets)):
                incomplete = dict(updated, assets=assets)
                with self.assertRaisesRegex(repository.ReleaseIncomplete, 'droidloom-gui'):
                    repository.select_release(project, [main, incomplete, base])
                with patch.object(repository, 'github', return_value=[[main, incomplete, base]]), \
                        patch.object(repository, 'defer_packages', return_value=old) as defer:
                    selected = repository.discover({'projects': [project]}, {'packages': old})
                self.assertEqual(selected, sorted(old, key=lambda p: p['name']))
                self.assertEqual(defer.call_args.args[2], old)

    def test_numeric_versions_and_prerelease_promotion(self):
        tags = ['motrix-v2.0.0-beta.52-2', 'motrix-v2.0.0-1', 'motrix-v2.0.0-2', 'motrix-v2.0.10-1']
        self.assertEqual(sorted(reversed(tags), key=repository.version_key), tags)
        self.assertLess(repository.version_key('v0.5.5'), repository.version_key('v0.5.6'))
        self.assertLess(repository.version_key('microsoft-edge-v159.0.4402.69-1'),
                        repository.version_key('microsoft-edge-v159.0.4402.70-1'))

    def test_maintenance_project_reuses_frozen_records_without_querying_upstream(self):
        settings = {'projects': [{'id': 'dnr', 'repository': 'fansion314/dnr',
                                  'maintenance': True, 'packages': ['dnr']}]}
        previous = {'packages': [{'project': 'dnr', 'repository': 'fansion314/dnr',
                                  'name': 'dnr', 'filename': 'dnr-0.5.6-1-x86_64.pkg.tar.zst',
                                  'version': '0.5.6-1', 'architecture': 'x86_64',
                                  'tag': 'v0.5.6', 'url': 'https://example.test/dnr',
                                  'sha256': 'a'*64, 'signature_url': 'https://example.test/dnr.sig',
                                  'signature_sha256': 'b'*64}]}
        with patch.object(repository, 'github') as github:
            self.assertEqual(repository.discover(settings, previous), previous['packages'])
        github.assert_not_called()

    def test_package_prefix_does_not_match_backend_variants(self):
        release = self.release()
        for variant in ['foo-cef', 'foo-webview']:
            for asset in list(release['assets'][:2]):
                copy = dict(asset)
                copy['name'] = copy['name'].replace('foo-1', variant+'-1')
                copy['browser_download_url'] = copy['browser_download_url'].replace('/foo-1', '/'+variant+'-1')
                release['assets'].append(copy)
        packages = repository.select_release(self.project, [release])
        self.assertEqual([p['filename'] for p in packages], ['foo-1.0.0-1-x86_64.pkg.tar.zst'])

    def test_foreign_download_url_and_missing_digest_are_rejected(self):
        for bad in ['url', 'digest']:
            release = self.release()
            if bad == 'url':
                release['assets'][0]['browser_download_url'] = 'https://evil.example/foo.pkg.tar.zst'
            else:
                release['assets'][0]['digest'] = None
            with self.assertRaises((ValueError, TypeError)):
                repository.select_release(self.project, [release])

    def test_downgrade_and_same_version_replacement_fail(self):
        package = repository.select_release(self.project, [self.release()])[0]
        previous = {'packages': [package]}
        with self.assertRaisesRegex(ValueError, 'downgrade'):
            repository.ensure_monotonic([package], previous, lambda a, b: -1)
        changed = dict(package, sha256='c'*64)
        with self.assertRaisesRegex(ValueError, 'same-version'):
            repository.ensure_monotonic([changed], previous, lambda a, b: 0)

    def test_upstream_rebuild_retains_verified_bytes_and_allows_other_upgrades(self):
        import mirror
        package = dict(repository.select_release(self.project, [self.release()])[0],
                       upstream='fixture', repository='upstream/fixture')
        settings = {'architecture': 'x86_64', 'mirror': {'repository': 'test/mirror'}}
        routes, objects = {}, {}
        for suffix, prefix in [('', ''), ('.sig', 'signature_')]:
            item = {'tag': 'upstream-fixture-original', 'filename': package['filename']+suffix,
                    'sha256': package[prefix+'sha256']}
            routes['/x86_64/'+package['filename']+suffix] = item
            objects[mirror.location('test/mirror', item['tag'], item['filename'])] = dict(item, size=100)
        state = {'repository': 'test/mirror', 'snapshots': {'old': {'verified': True, 'routes': routes}},
                 'objects': objects}
        changed = dict(package, sha256='c'*64, signature_sha256='d'*64)
        upgrade = repository.select_release(self.project, [self.release('2.0.0')])[0]
        previous = {'packages': [package]}
        selected = repository.retain_upstream_rebuilds([changed, upgrade], previous, settings, state)
        self.assertEqual(selected[0]['sha256'], package['sha256'])
        self.assertEqual(selected[0]['signature_sha256'], package['signature_sha256'])
        self.assertEqual(selected[1], upgrade)
        repository.ensure_monotonic(selected[:1], previous, lambda a, b: 0)
        self.assertNotIn('archive_url', package)
        self.assertTrue(selected[0]['archive_url'].startswith('https://cnb.cool/test/mirror/'))
        # Repeated rebuilds and signature-only changes cannot cause new snapshots.
        for next_input in [dict(changed, sha256='e'*64), dict(package, signature_sha256='f'*64), package]:
            again = repository.retain_upstream_rebuilds([next_input], {'packages': selected[:1]}, settings, state)
            self.assertEqual(again, selected[:1])
            self.assertEqual(repository.snapshot_inputs(again), repository.snapshot_inputs(selected[:1]))
        new_version = dict(changed, version='2.0.0-1')
        self.assertEqual(repository.retain_upstream_rebuilds([new_version], previous, settings, state), [new_version])
        for missing in [{}, dict(state, objects={}), dict(state, snapshots={'old': {'verified': False, 'routes': routes}})]:
            with self.assertRaisesRegex(ValueError, 'No verified immutable'):
                repository.retain_upstream_rebuilds([changed], previous, settings, missing)
        # Internal releases, another upstream, and downgrades retain strict failure.
        for invalid in [dict(changed, upstream='other'), dict(changed, repository='upstream/other'),
                        dict(changed, upstream=None), dict(changed, version='0.9.0-1')]:
            selected = repository.retain_upstream_rebuilds([invalid], previous, settings, state)
            with self.assertRaises(ValueError):
                repository.ensure_monotonic(selected, previous, lambda a, b: -1 if a=='0.9.0-1' else 0)

    def test_both_worker_phases_keep_old_and_new_package_maps(self):
        settings = {'architecture':'x86_64', 'repository':'fansionia', 'pages_url':'https://pages.example',
                    'public_url':'https://packages.example'}
        with tempfile.TemporaryDirectory() as temporary:
            site = Path(temporary)
            (site/'keys').mkdir()
            (site/'keys/fansionia.asc').write_text('public')
            repository.write_json(site/'snapshots.json', ['old','new'])
            for snapshot, version in [('old','1.0.0'),('new','2.0.0')]:
                package = repository.select_release(self.project, [self.release(version)])[0]
                repository.write_json(site/'snapshots'/snapshot/'manifest.json', {
                    'packages':[package], 'files':{'x86_64/fansionia.db':'a'*64}})
            for phase, active in [('prepare','old'),('active','new')]:
                output = site/(phase+'.mjs')
                repository.worker(site, settings, 'old', 'new', phase, output)
                config = json.loads(output.with_suffix('.json').read_text())
                self.assertEqual(config['active'], active)
                self.assertEqual(len([path for path in config['assets'] if path.endswith('.pkg.tar.zst')]), 2)

    def test_pending_snapshot_resume_does_not_discover_or_resign_new_releases(self):
        snapshot = 'a'*32
        package = repository.select_release(self.project, [self.release()])[0]
        settings = {'architecture': 'x86_64', 'keep_snapshots': 32}
        with tempfile.TemporaryDirectory() as temporary:
            site = Path(temporary)/'site'
            manifest = {'schema': 1, 'packages': [package], 'generator': 'original-generator',
                        'keyring': 'original-keyring', 'files': {'x86_64/fansionia.db': 'c'*64}}
            repository.write_json(site/'snapshots'/snapshot/'manifest.json', manifest)
            repository.write_json(site/'snapshots.json', [snapshot])
            with patch.object(repository, 'discover', side_effect=AssertionError('must resume first')), \
                    patch.object(repository, 'Signer', side_effect=AssertionError('do not resign')), \
                    patch.object(repository, 'ensure_monotonic'):
                repository.build(site, settings, snapshot, resume=snapshot)
            self.assertEqual(json.loads((site/'snapshots'/snapshot/'manifest.json').read_text()), manifest)


if __name__ == '__main__':
    unittest.main()
