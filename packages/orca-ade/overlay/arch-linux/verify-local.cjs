'use strict'

const assert = require('node:assert/strict')
const { readFileSync, statSync } = require('node:fs')
const { join } = require('node:path')
const {
  verifyPackagedOrcadTemplate
} = require('../config/scripts/orcad-distribution/template/verify-packaged-orcad-template.cjs')

const resources = process.argv[2]
const out = join(resources, 'app.asar.unpacked/out')
const target = 'linux-x64-glibc'
const root = join(out, 'orcad-template')
const manifest = JSON.parse(readFileSync(join(root, 'orcad-template.json'), 'utf8'))
assert.equal(manifest.runtime, 'standalone-bun')
assert.equal(manifest.schemaVersion, 6)
assert.equal(manifest.targetAliases, undefined)
verifyPackagedOrcadTemplate(out, [target])

const slot = join(root, 'targets', target)
assert.equal(readFileSync(join(slot, '.aot'), 'utf8').trim(), '1')
assert.equal(manifest.targets[target].browserName, 'agent-browser-linux-x64')
for (const name of [...Object.keys(manifest.targets[target].files), manifest.targets[target].browserName]) {
  if (name !== 'orcad' && name !== 'agent-browser-linux-x64' && !name.startsWith('bin/')) continue
  const desktop = statSync(join(resources, name === 'orcad' ? 'runtime/bun-aot/orca-runtime' : name))
  const server = statSync(join(slot, name))
  assert.ok(server.mode & 0o111, name)
  assert.equal(server.dev, desktop.dev, name)
  assert.equal(server.ino, desktop.ino, name)
}
