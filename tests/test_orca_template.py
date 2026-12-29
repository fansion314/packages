"""Exercise the DEB envelope and resource isolation with a tiny template fixture."""
import hashlib
import io
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest

HELPER = Path(__file__).resolve().parents[1]/'packages/orca-ade/overlay/arch-linux/ssh-template.cjs'


@unittest.skipUnless(all(shutil.which(c) for c in ['ar', 'bsdtar', 'node']), 'requires ar, libarchive and Node')
class TemplateTests(unittest.TestCase):
    def test_launcher_preserves_system_crashpad_location(self):
        # Changing Electron's executable path makes Crashpad look in the Orca launcher directory.
        entry = HELPER.with_name('desktop-entry.cjs')
        subprocess.run(['node', '-e', """
            const assert = require('node:assert/strict')
            const fs = require('node:fs')
            const vm = require('node:vm')
            const root = '/usr/lib/orca-ade'
            const processStub = {env: {}}
            const app = {isPackaged: true, getAppPath: () => root+'/app.asar',
                         setDesktopName: name => assert.equal(name, 'orca-ide.desktop')}
            let launched = false
            vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), {
                process: processStub, require(id) {
                    if (id === 'electron') return {app}
                    if (id === 'node:path') return require(id)
                    assert.equal(id, './main/index.js')
                    assert.equal(processStub.resourcesPath, root)
                    assert.equal(processStub.env.ORCA_APP_EXECUTABLE, root+'/bin/orca-ade')
                    launched = true
                }
            })
            assert.ok(launched)
        """, entry], check=True)

    def test_selective_extraction_and_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root/'arch-linux'/HELPER.name
            script.parent.mkdir()
            shutil.copyfile(HELPER, script)
            (root/'package.json').write_text('{"version":"1.2.3"}')
            # Only substitute the upstream inventory and verifier. The native build uses
            # those from the exact pinned Orca tree against the official template.
            verifier = root/'config/scripts/orcad-distribution/template/verify-packaged-orcad-template.cjs'
            verifier.parent.mkdir(parents=True)
            verifier.write_text("""
              exports.listOrcadTemplateResourcePaths = m => m.files
              exports.verifyPackagedOrcadTemplate = dir => {
                if (require('fs').readFileSync(dir+'/node_modules/shared.js', 'utf8') !== 'shared')
                  throw Error('target digest mismatch')
              }
            """)
            constants = root/'src/shared/remote-runtime/orcad-distribution/orcad-artifacts.ts'
            constants.parent.mkdir(parents=True)
            constants.write_text('exports.ORCAD_CLI_PACKAGE_FILENAME="out/package.json"')
            target = root/'isolated'
            for i, prefix in enumerate(['./opt/Orca/resources/', 'opt/Orca/resources/']):
                archive = root/f'fixture-{i}.deb'
                with tarfile.open(root/'data.tar', 'w') as tar:
                    for name, content in [
                            ('orcad-template/orcad-template.json',
                             b'{"files":["node_modules/shared.js","orcad-template/orcad-template.json","orcad-template/out/package.json"]}'),
                            ('orcad-template/out/package.json', b'{"version":"1.2.3"}'),
                            ('node_modules/shared.js', b'shared'), ('app.asar', b'not shipped')]:
                        entry = tarfile.TarInfo(prefix+name)
                        entry.size = len(content)
                        tar.addfile(entry, io.BytesIO(content))
                # A DEB is an ar data archive. Never run the platform's linker indexer.
                subprocess.run(['ar', 'rcS', archive, 'data.tar'], cwd=root, check=True)
                digest = hashlib.sha256(archive.read_bytes()).hexdigest()
                subprocess.run(['node', script, 'extract', archive, digest, target], check=True)
                self.assertFalse((target/'app.asar').exists())
                shared = target/'node_modules/shared.js'
                self.assertEqual(shared.read_bytes(), b'shared')
                for args, reason in [(['extract', archive, 'a'*64, target], 'checksum mismatch'),
                                     (['verify', target], 'target digest mismatch')]:
                    if args[0] == 'verify':
                        shared.write_text('broken')
                    result = subprocess.run(['node', script, *args], capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(reason, result.stderr)
