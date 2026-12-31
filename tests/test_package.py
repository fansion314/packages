import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('package', ROOT/'scripts/package.py')
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)


class PackageTests(unittest.TestCase):
    def test_finalization_appends_project_upgrade_notes(self):
        info = package.manifest('motrix')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            notes = root/'packages/motrix/release-notes.md'
            notes.parent.mkdir(parents=True)
            notes.write_text('Back up before the schema 6 upgrade.\n')
            archive = root/f"motrix-{info['version']}-{info['pkgrel']}-x86_64.pkg.tar.zst"
            archive.write_bytes(b'fixture')
            with patch.object(package, 'ROOT', root), \
                 patch.object(package, 'manifest', return_value=info), \
                 patch.object(package.subprocess, 'check_output', return_value='{"electron":"44","node":"24","modules":"149","napi":"10"}'), \
                 patch.object(package, 'recipes', side_effect=lambda project, destination, *args, **kwargs:
                              Path(destination).mkdir(parents=True)), \
                 patch.object(package, 'runtime_metadata', return_value={}), \
                 patch.object(package, 'run', return_value=''):
                for present in [True, False]:
                    with self.subTest(project_notes=present):
                        if not present:
                            notes.unlink()
                        output = root/str(present)
                        package.finalize('motrix', archive, output)
                        text = (output/'notes.md').read_text()
                        self.assertIn('Uses system Electron', text)
                        self.assertEqual('Back up before the schema 6 upgrade.' in text, present)

    def test_official_binary_recipes_pin_vendor_input_and_keep_runtime_dependencies(self):
        info = package.manifest('longbridge')
        with tempfile.TemporaryDirectory() as directory:
            package.recipes('longbridge', directory, 'a'*64)
            direct = Path(directory)/'longbridge/PKGBUILD'
            binary = Path(directory)/'longbridge-bin/PKGBUILD'
            self.assertIn(info['source']['url'], direct.read_text())
            self.assertIn(info['source']['sha256'], direct.read_text())
            self.assertIn('sha256sums=(\''+'a'*64+'\')', binary.read_text())
            metadata = []
            for recipe in [direct, binary]:
                subprocess.run(['bash', '-n', str(recipe)], check=True)
                metadata.append(subprocess.check_output([
                    'bash', '-c', recipe.read_text() +
                    '\nprintf "%s\\n" "${depends[@]}" -- "${optdepends[@]}" -- "${license[@]}"'
                ], text=True))
            self.assertEqual(*metadata)
            self.assertIn('glibc>=2.39', metadata[0])
            self.assertIn('webkit2gtk-4.1', metadata[0])
            self.assertNotIn('electron', metadata[0])
        with patch.object(package, 'run') as run:
            result = package.runtime_metadata(info)
            run.assert_not_called()
        self.assertEqual(result['official_binary'], info['source'])
        self.assertIsNone(result['system_electron'])

    def test_official_binary_requires_pinned_https_input(self):
        info = package.manifest('longbridge')
        for source in [dict(info['source'], sha256='SKIP'),
                       dict(info['source'], url='http://example.com/app.tar.gz')]:
            with self.subTest(source=source), \
                 patch.object(package.json, 'loads', return_value=dict(info, source=source)):
                with self.assertRaises(ValueError):
                    package.manifest('longbridge')

    def test_tags_resolve_only_the_matching_manifest(self):
        for name in package.IDS:
            value = package.tag(package.manifest(name))
            self.assertEqual(package.parse_tag(value), name)
            for invalid in [value+'x', value.rsplit('-', 1)[0]+'-0', 'arch-v'+value]:
                with self.assertRaises(ValueError):
                    package.parse_tag(invalid)

    def test_source_recipes_pin_upstream_and_packaging_inputs(self):
        commit = 'c'*40
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            for name in ['motrix', 'deepseek-harness', 'mygo-music', 'orca-ade', 'pura', 'shotori']:
                package.recipes(name, work/'public', 'a'*64)
                package.recipes(name, work/'build', packaging_ref='commit='+commit, pacman=True)
                info = package.manifest(name)
                base = info.get('aur_package', info['package'])
                recipe = (work/'public'/base/'PKGBUILD').read_text()
                pinned = (work/'build'/base/'PKGBUILD').read_text()
                binary = (work/'public'/(base+'-bin')/'PKGBUILD').read_text()
                self.assertIn('#commit='+info['upstream']['commit'], recipe)
                self.assertIn('#commit='+info['upstream']['commit'], pinned)
                self.assertIn("_packaging_ref='commit="+commit+"'", pinned)
                self.assertIn("_packaging_ref='tag="+package.tag(info)+"'", recipe)
                self.assertIn(f'package.py" apply {name}', recipe)
                sources = subprocess.check_output(['bash', '-c', binary+'\nprintf \"%s\\n\" \"${source[@]}\" \"${source_x86_64[@]}\"'], text=True)
                self.assertIn('/packages/releases/download/'+package.tag(info), sources)
                self.assertIn("sha256sums=('"+'a'*64+"')", binary)
                subprocess.run(['bash', '-n'], input=recipe, text=True, check=True)

    def test_input_receipt_hashes_shared_and_project_files(self):
        inputs = ['packages/orca-ade/manifest.json', 'scripts/build-cache.sh', 'scripts/prefetch-orca.sh']
        with patch.object(package, 'run', return_value='\0'.join(inputs)+'\0') as run, \
             patch.object(package, 'digest', side_effect=lambda path: path.name):
            self.assertEqual(package.build_inputs('orca-ade'), {
                name: Path(name).name for name in inputs})
        pathspec = run.call_args.args
        self.assertIn('packages/orca-ade', pathspec)
        self.assertIn('scripts/build-cache.sh', pathspec)
        self.assertIn('scripts/prefetch-orca.sh', pathspec)
        self.assertNotIn('scripts/dsh-quality.sh', pathspec)

    def test_package_hooks_leave_the_checkout_clean(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            hook = root/'packages/fixture-app/package.py'
            hook.parent.mkdir(parents=True)
            hook.write_text('BUILD_INPUTS = ("scripts/fixture.sh",)\n')
            with patch.object(package, 'ROOT', root), patch.object(package, 'IDS', ('fixture-app',)):
                self.assertEqual(package.project_build_inputs('fixture-app'), ('scripts/fixture.sh',))
            self.assertEqual(list(hook.parent.iterdir()), [hook])

    def test_pura_version_requires_a_matching_local_crate(self):
        info = package.manifest('pura')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            crate = 'name = "pura"\nversion = "2.2.1"\n'
            (root/'Cargo.toml').write_text('[package]\n'+crate)
            lock = root/'Cargo.lock'
            lock.write_text('[[package]]\n'+crate)
            self.assertEqual(package.application_version(root, info), '2.2.1')
            for invalid in [crate.replace('2.2.1', '2.2.0'), crate+'source = "registry+fixture"\n']:
                lock.write_text('[[package]]\n'+invalid)
                with self.assertRaisesRegex(ValueError, 'Cargo.lock'):
                    package.application_version(root, info)
            (root/'Cargo.toml').write_text('[package]\n'+crate.replace('pura', 'paru'))
            with self.assertRaisesRegex(ValueError, 'Cargo package name'):
                package.application_version(root, info)

    def test_pura_runtime_records_rust_and_pacman(self):
        info = package.manifest('pura')
        tools = {('pacman', '-Q', 'pacman'): 'pacman fixture',
                 ('rustc', '--version'): 'rustc fixture', ('cargo', '--version'): 'cargo fixture'}
        with patch.object(package, 'run', side_effect=lambda *args: tools[args]):
            self.assertEqual(package.runtime_metadata(info), {
                'system_electron': None, 'native_go': None, 'pacman': 'pacman fixture',
                'rust': 'rustc fixture', 'cargo': 'cargo fixture'})
        self.assertIn('libalpm', package.runtime_note(info))

    def test_shotori_workspace_and_locked_local_version(self):
        info = package.manifest('shotori')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            crate = root/info['version_file']
            crate.parent.mkdir(parents=True)
            crate.write_text('[package]\nname = "shotori"\nversion.workspace = true\n')
            (root/'Cargo.toml').write_text('[workspace]\nmembers = ["crates/shotori"]\n'
                                           '[workspace.package]\nversion = "0.23.0"\n')
            lock = root/'Cargo.lock'
            lock.write_text('[[package]]\nname = "shotori"\nversion = "0.23.0"\n')
            self.assertEqual(package.application_version(root, info), '0.23.0')
            lock.write_text(lock.read_text()+'source = "registry+fixture"\n')
            with self.assertRaisesRegex(ValueError, 'Cargo.lock'):
                package.application_version(root, info)
            crate.write_text('[package]\nname = "shotori"\nversion = "0.23.0"\n')
            with self.assertRaisesRegex(ValueError, 'inherit'):
                package.application_version(root, info)
        with patch.object(package, 'run', return_value='fixture'):
            metadata = package.runtime_metadata(info)
        self.assertIn('gtk4-layer-shell-0', metadata)
        self.assertIn('gstreamer-1.0', metadata)
        self.assertNotIn('pacman', metadata)
        self.assertNotIn('libalpm', package.runtime_note(info))

    def test_three_install_channels(self):
        # Only evaluate variable declarations. No build functions or dependencies run here.
        def fields(path):
            subprocess.run(['bash', '-n', str(path)], check=True)
            raw = subprocess.check_output(['bash', '-ec', """
                source "$1"
                for key in pkgname provides conflicts replaces depends optdepends options source source_x86_64; do
                  field="$key[@]"
                  for value in "${!field}"; do printf '%s %s\\n' "$key" "$value"; done
                done""", 'test', str(path)], text=True)
            result = {}
            for line in raw.splitlines():
                name, value = line.split(' ', 1)
                result.setdefault(name, set()).add(value)
            return result

        previous = {'motrix': ('motrix', '2.7.1-1', 16), 'deepseek-harness': ('dsh', '0.4.0rc.1-1', 13),
                    'bitwarden': ('bitwarden', '2026.11.2-1', 8), 'obsidian': ('obsidian', '1.15.1-1', 4),
                    'orca-ade': ('orca-ade', None, 0), 'shotori': ('shotori', None, 0)}
        for project, (short, last, count) in previous.items():
            with self.subTest(project=project), tempfile.TemporaryDirectory() as tmp:
                info = package.manifest(project)
                source = short+('-kwin' if project == 'shotori' else '-electron')
                binary = source+'-bin'
                self.assertEqual((info['package'], info['aur_package']), (short, source))
                aur = package.recipes(project, Path(tmp)/'aur', 'b'*64)
                repo = package.recipes(project, Path(tmp)/'pacman', pacman=True)
                self.assertEqual({p.name for p in aur.iterdir()}, {source, binary})
                meta = {short: fields(repo/source/'PKGBUILD'), source: fields(aur/source/'PKGBUILD'),
                        binary: fields(aur/binary/'PKGBUILD')}
                version = info['version'].replace('-', '')
                legacy = info.get('legacy_versions', [])
                self.assertEqual(len(legacy), count)
                if last:
                    self.assertIn(last, legacy)
                self.assertNotIn(f"{version}-{info['pkgrel']}", legacy)
                self.assertNotIn('1.8.19-2', legacy)
                for name, data in meta.items():
                    self.assertEqual(data['pkgname'], {name})
                    self.assertEqual(data['depends'], meta[short]['depends'])
                    # debugedit would rewrite native addons using variant-specific source paths.
                    self.assertTrue({'!debug', '!strip'} <= data['options'])
                    if project == 'shotori':
                        self.assertFalse(any(n.startswith('electron') for n in data['depends']))
                        self.assertTrue({'gtk4>=4.14', 'gtk4-layer-shell', 'gstreamer',
                                         'gst-plugins-base-libs', 'wayland'} <= data['depends'])
                        self.assertEqual(data['optdepends'], meta[short]['optdepends'])
                        self.assertTrue({'shotori-bin', 'shotori-git'} <= data['conflicts'])
                    else:
                        self.assertEqual({n for n in data['depends'] if n.startswith('electron')}, {'electron'})
                    self.assertTrue(set(meta)-{name} <= data['conflicts'])
                    self.assertNotIn(name, data['conflicts'])
                    self.assertEqual(data.get('replaces', set()),
                                     {source+'='+v for v in legacy} if name == short else set())
                    self.assertIn((source if name == short else short)+'='+version, data['provides'])
                    if project == 'orca-ade':
                        self.assertTrue({'orca-ade-bin', 'orca-ide', 'orca-ide-bin', 'onorca-bin',
                                         'stably-orca', 'stably-orca-bin', 'stably-orca-git'} <= data['conflicts'])
                        self.assertNotIn('orca', data['conflicts'])
                        self.assertIn('orca-ide='+version, data['provides'])
                filename = f"{short}-{version}-{info['pkgrel']}-x86_64.pkg.tar.zst"
                urls = meta[binary].get('source', set()) | meta[binary].get('source_x86_64', set())
                self.assertIn(f'https://github.com/{package.REPOSITORY}/releases/download/{package.tag(info)}/{filename}', urls)

    def test_orca_remote_template_matches_source_release(self):
        info = package.manifest('orca-ade')
        with tempfile.TemporaryDirectory() as tmp:
            root = package.recipes('orca-ade', tmp)
            recipe = (root/info['aur_package']/'PKGBUILD').read_text()
            self.assertIn(info['source']['url'], recipe)
            self.assertIn(info['source']['sha256'], recipe)
        for changes in [{'url': 'https://example.com/wrong.deb'}, {'sha256': 'SKIP'}]:
            with patch.object(package.json, 'loads', return_value=dict(info, source=dict(info['source'], **changes))):
                with self.assertRaises(ValueError):
                    package.manifest('orca-ade')

    def test_tauri_runtime_records_actual_native_toolchain_without_electron(self):
        versions = {
            ('pkg-config', '--modversion', 'webkit2gtk-4.1'): '2.54.1',
            ('rustc', '--version'): 'rustc fixture',
            ('cargo', '--version'): 'cargo fixture',
        }
        with patch.object(package, 'run', side_effect=lambda *args: versions[args]) as run:
            metadata = package.runtime_metadata({'runtime': 'tauri-webkitgtk'})
        self.assertIsNone(metadata['system_electron'])
        self.assertIsNone(metadata['native_go'])
        self.assertEqual(metadata['webkitgtk'], '2.54.1')
        self.assertEqual(metadata['rust'], 'rustc fixture')
        self.assertEqual(metadata['cargo'], 'cargo fixture')
        self.assertEqual(run.call_count, 3)
        note = package.runtime_note({'runtime': 'tauri-webkitgtk'})
        self.assertIn('Community Linux build', note)
        self.assertIn('WebKitGTK 4.1', note)

    def test_existing_runtime_metadata_remains_compatible(self):
        with patch.object(package, 'run', return_value='electron fixture') as run:
            self.assertEqual(package.runtime_metadata({}), {
                'system_electron': 'electron fixture', 'native_go': None})
            run.assert_called_once_with('pacman', '-Q', 'electron')
        with patch.object(package, 'run', return_value='go fixture') as run:
            self.assertEqual(package.runtime_metadata({'runtime': 'native-go'}), {
                'system_electron': None, 'native_go': 'go fixture'})
            run.assert_called_once_with('go', 'version')
        with self.assertRaisesRegex(ValueError, 'Unknown application runtime'):
            package.runtime_metadata({'runtime': 'invalid'})

    def test_desktop_workspace_lookup_has_its_runtime_dependency(self):
        with tempfile.TemporaryDirectory() as directory:
            package.recipes('deepseek-harness', directory)
            for recipe in Path(directory).glob('*/PKGBUILD'):
                dependencies = subprocess.check_output(['bash', '-c', recipe.read_text()+'\nprintf "%s\\n" "${depends[@]}"'], text=True).splitlines()
                self.assertIn('xdg-user-dirs', dependencies)

    def test_bin_templates_require_a_real_checksum_at_finalization(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in package.IDS:
                with self.assertRaises(ValueError):
                    package.recipes(name, directory, 'SKIP')

    def test_native_app_version_comes_from_evaluated_build_config_not_website(self):
        info = package.manifest('mygo-music')
        real_run = subprocess.run

        def skip_patch_commands(args, **kwargs):
            if args[:2] == ['git', 'apply']:
                return subprocess.CompletedProcess(args, 0)
            return real_run(args, **kwargs)

        for version in [info['version'], '0.0.0']:
            with self.subTest(version=version), tempfile.TemporaryDirectory() as directory:
                source = Path(directory)
                (source/'package.json').write_text('{"private":true,"version":"99.0.0"}')
                (source/'mygo.config.ts').write_text(
                    'export default ({ command }: { command: string }) => ({' +
                    f'version: command === "build" ? "{version}" : "0.0.1"' + '});\n')
                with patch.object(package, 'run', side_effect=[info['upstream']['commit'], '']), \
                     patch.object(package.subprocess, 'run', side_effect=skip_patch_commands):
                    if version == info['version']:
                        package.apply('mygo-music', source)
                        self.assertTrue((source/'aur/mygo-music/PKGBUILD').is_file())
                    else:
                        with self.assertRaisesRegex(ValueError, 'application version'):
                            package.apply('mygo-music', source)

    def test_application_version_preserves_json_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            for filename, info in [('package.json', {}), ('mygo.json', {'version_file': 'mygo.json'})]:
                with self.subTest(filename=filename):
                    (source/filename).write_text('{"version":"1.2.3"}')
                    self.assertEqual(package.application_version(source, info), '1.2.3')

    def test_tauri_and_rust_versions_must_match_frontend(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            (source/'src-tauri').mkdir()
            (source/'package.json').write_text('{"version":"1.2.0"}')
            for tauri, cargo in [('1.2.0', '1.2.0'), ('1.1.0', '1.2.0'), ('1.2.0', '1.1.0')]:
                with self.subTest(tauri=tauri, cargo=cargo):
                    (source/'src-tauri/tauri.conf.json').write_text('{"version":"'+tauri+'"}')
                    (source/'src-tauri/Cargo.toml').write_text('[package]\nversion = "'+cargo+'"\n')
                    if tauri == cargo == '1.2.0':
                        self.assertEqual(package.application_version(source, {'runtime': 'tauri-webkitgtk'}), '1.2.0')
                    else:
                        with self.assertRaisesRegex(ValueError, 'application versions'):
                            package.application_version(source, {'runtime': 'tauri-webkitgtk'})

    def test_typescript_config_can_export_an_object(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            (source/'mygo.config.ts').write_text(
                'const version: string = "1.2.3"; export default { version };\n')
            self.assertEqual(package.application_version(source, {'version_file': 'mygo.config.ts'}), '1.2.3')

    def test_typescript_config_requires_a_string_version(self):
        for value in ['{}', '{ version: 123 }', '{ version: null }']:
            with self.subTest(value=value), tempfile.TemporaryDirectory() as directory:
                source = Path(directory)
                (source/'mygo.config.ts').write_text('export default ' + value + ';\n')
                with self.assertRaisesRegex(ValueError, 'application version'):
                    package.application_version(source, {'version_file': 'mygo.config.ts'})

    def test_typescript_evaluation_failure_cannot_pass_version_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            (source/'mygo.config.ts').write_text(
                'export default () => { throw new Error("invalid build configuration"); };\n')
            with self.assertRaises(subprocess.CalledProcessError):
                package.application_version(source, {'version_file': 'mygo.config.ts'})

    def test_wrong_upstream_and_dirty_checkout_fail_before_patching(self):
        for results in [['bad'], [package.manifest('motrix')['upstream']['commit'], ' M file']]:
            with patch.object(package, 'run', side_effect=results):
                with self.assertRaises(ValueError):
                    package.apply('motrix', '/tmp/unused-source')

    def test_overlay_refuses_to_replace_upstream_files(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            target = source/'build/arch/entry.cjs'
            target.parent.mkdir(parents=True)
            target.write_text('upstream content')
            with patch.object(package, 'run', side_effect=[package.manifest('motrix')['upstream']['commit'], '']), \
                 patch.object(package.subprocess, 'run'):
                with self.assertRaisesRegex(ValueError, 'replace upstream'):
                    package.apply('motrix', source)
            self.assertEqual(target.read_text(), 'upstream content')


if __name__ == '__main__':
    unittest.main()
