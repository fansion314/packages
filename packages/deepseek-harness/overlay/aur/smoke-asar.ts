/** Verify the archived runtime through Electron's filesystem before publishing the Arch payload. */
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { existsSync, lstatSync, readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { DatabaseSync } from 'node:sqlite'
import { inventoryDesktopRuntime, readDesktopRuntime } from '../apps/desktop/src/runtime-tree.ts'
import { smokeDesktopRuntime } from '../apps/desktop/scripts/smoke-runtime.ts'

const app = resolve(process.argv[2]!)
const resources = resolve(process.argv[3]!)
const version = process.argv[4]!
assert.equal(process.versions.electron?.split('.')[0], '44')
const runtime = join(app, 'app.asar', 'dsh')
const launcher = join(app, 'app.asar.unpacked/dsh/node_modules/@deepseek-ai/node-addon-system-linux-x64/bin/landlock-run')
assert.ok((lstatSync(launcher).mode & 0o111) !== 0, 'Landlock launcher must be executable outside ASAR')
const descriptor = readDesktopRuntime(runtime)
assert.equal(descriptor.release.version, version)
assert.equal(descriptor.platform, process.platform)
assert.equal(descriptor.arch, process.arch)
// Electron's virtual stat omits executable bits for unpacked files; inspect their physical copies.
const files = inventoryDesktopRuntime(runtime).map((file) => {
  const physical = join(app, 'app.asar.unpacked', 'dsh', file.path)
  return existsSync(physical) ? { ...file, executable: (lstatSync(physical).mode & 0o111) !== 0 } : file
})
assert.deepEqual(files, descriptor.files)
const search = new DatabaseSync(':memory:')
try {
  const schema = join(runtime, 'node_modules/@deepseek-ai/dsh-session-search-sqlite/resources/sql/schema.sql')
  search.exec(readFileSync(schema, 'utf8'))
  search.exec("INSERT INTO docs_fts(rowid, text) VALUES (1, 'arch desktop search')")
  const query = search.prepare('SELECT rowid FROM docs_fts WHERE docs_fts MATCH ?')
  assert.equal(query.get('des AND esk AND skt AND kto AND top')?.rowid, 1)
} finally {
  search.close()
}
const node = join(app, 'runtime/bin/node')
execFileSync(node, ['apps/desktop/tests/fixtures/runtime-payload-smoke.mjs', runtime, resources], {
  env: process.env, stdio: 'inherit',
})
await smokeDesktopRuntime(runtime, node, descriptor, process.env, resources)
