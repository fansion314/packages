'use strict'

const { execFileSync } = require('node:child_process')
const { createHash } = require('node:crypto')
const {
  closeSync, createReadStream, lstatSync, mkdirSync, mkdtempSync, openSync,
  readFileSync, readdirSync, renameSync, rmSync, writeFileSync
} = require('node:fs')
const { basename, dirname, join, resolve } = require('node:path')
const {
  listOrcadTemplateResourcePaths,
  verifyPackagedOrcadTemplate
} = require('../config/scripts/orcad-distribution/template/verify-packaged-orcad-template.cjs')

const templateManifest = 'orcad-template/orcad-template.json'

function safePath(path) {
  if (
    path.includes('\\') || /[\x00-\x1f\x7f]/.test(path) ||
    path.split('/').some((part) => !part || part === '.' || part === '..')
  ) {
    throw new Error(`Unsafe SSH template path: ${JSON.stringify(path)}`)
  }
  return path
}

function expectedPaths(resources, manifest) {
  const paths = listOrcadTemplateResourcePaths(manifest).map(safePath)
  const cli = require('../src/shared/remote-runtime/orcad-distribution/orcad-artifacts.ts')
  if (!paths.includes(`orcad-template/${cli.ORCAD_CLI_PACKAGE_FILENAME}`)) {
    throw new Error(`No template CLI version file under ${resources}`)
  }
  return paths
}

function verify(resources, installed = false) {
  // Refuse symlinks, special files, extra files and hardlinks into another payload.
  const files = []
  function walk(directory, prefix = '') {
    for (const name of readdirSync(directory)) {
      const path = safePath(prefix + name)
      const local = join(resources, path)
      const stat = lstatSync(local)
      if (stat.isDirectory()) {
        walk(local, path + '/')
      } else if (installed && path === 'ripgrep/linux-x64/rg' && stat.isFile() && stat.nlink === 2) {
        // Only the installed package can share this exact file with its local slot.
        const peer = lstatSync(join(dirname(resources),
          'app.asar.unpacked/out/orcad-template/targets/linux-x64-glibc', path))
        if (peer.dev !== stat.dev || peer.ino !== stat.ino) throw new Error('Unexpected rg hard link')
        files.push(path)
      } else if (stat.isFile() && stat.nlink === 1) {
        files.push(path)
      } else {
        throw new Error(`Unsafe SSH template resource type: ${path}`)
      }
    }
  }
  walk(resources)
  const manifest = JSON.parse(readFileSync(join(resources, templateManifest), 'utf8'))
  const paths = expectedPaths(resources, manifest)
  if (files.sort().join('\n') !== paths.join('\n')) {
    throw new Error('SSH template file inventory differs from the official manifest')
  }
  const cli = require('../src/shared/remote-runtime/orcad-distribution/orcad-artifacts.ts')
  const cliManifest = join(resources, 'orcad-template', cli.ORCAD_CLI_PACKAGE_FILENAME)
  const { version } = JSON.parse(readFileSync(cliManifest, 'utf8'))
  if (version !== require('../package.json').version) {
    throw new Error(`SSH template CLI version disagrees with the pinned source: ${version}`)
  }
  verifyPackagedOrcadTemplate(resources)
}

function command(program, args, options = {}) {
  return execFileSync(program, args, { encoding: 'utf8', maxBuffer: 32 * 1024 * 1024, ...options })
}

async function extract(deb, digest, destination) {
  const actual = createHash('sha256')
  for await (const chunk of createReadStream(deb)) actual.update(chunk)
  if (actual.digest('hex') !== digest) throw new Error('Official DEB checksum mismatch')

  const members = command('ar', ['t', deb]).trim().split('\n')
  const archives = members.filter((member) => /^data\.tar(?:\.(?:gz|xz|bz2|zst))?$/.test(member))
  if (archives.length !== 1) throw new Error('Expected exactly one DEB data archive')

  mkdirSync(dirname(destination), { recursive: true })
  const scratch = mkdtempSync(join(dirname(destination), '.arch-ssh-template-'))
  try {
    const data = join(scratch, basename(archives[0]))
    const descriptor = openSync(data, 'wx')
    try {
      command('ar', ['p', deb, archives[0]], { stdio: ['ignore', descriptor, 'inherit'] })
    } finally {
      closeSync(descriptor)
    }
    const entries = command('bsdtar', ['-tf', data]).trimEnd().split('\n')
    const manifests = entries.filter((entry) => entry.endsWith('/resources/' + templateManifest))
    if (manifests.length !== 1) throw new Error('Expected one official Orca deployment manifest')
    const manifestEntry = manifests[0]
    const prefix = manifestEntry.slice(0, -templateManifest.length)
    const resourcePath = safePath(prefix.replace(/^\.\//, '').slice(0, -1))
    const manifest = JSON.parse(command('bsdtar', ['-xOf', data, '--', manifestEntry]))
    const paths = expectedPaths(prefix, manifest)
    const requested = new Set(paths.map((path) => prefix + path))
    const matching = entries.filter((entry) => requested.has(entry))
    if (matching.length !== requested.size || new Set(matching).size !== requested.size) {
      throw new Error('Official SSH template has missing or duplicate archive entries')
    }
    const list = join(scratch, 'selected-files')
    writeFileSync(list, matching.join('\n') + '\n')
    const extracted = join(scratch, 'extracted')
    mkdirSync(extracted)
    command('bsdtar', ['-xf', data, '-C', extracted, '-T', list])
    let tree = extracted
    for (const component of resourcePath.split('/')) {
      tree = join(tree, component)
      if (!lstatSync(tree).isDirectory()) throw new Error(`Invalid DEB resources directory: ${tree}`)
    }
    verify(tree)
    rmSync(destination, { recursive: true, force: true })
    renameSync(tree, destination)
  } finally {
    rmSync(scratch, { recursive: true, force: true })
  }
}

async function main([action, input, digest, output]) {
  if (action === 'verify' && input && !digest) return verify(resolve(input))
  if (action === 'verify-installed' && input && !digest) return verify(resolve(input), true)
  if (action === 'extract' && input && /^[0-9a-f]{64}$/.test(digest) && output) {
    return extract(resolve(input), digest, resolve(output))
  }
  throw new Error('Usage: ssh-template.cjs extract DEB SHA256 DESTINATION | verify DIRECTORY | verify-installed DIRECTORY')
}

main(process.argv.slice(2)).catch((error) => {
  console.error(error)
  process.exitCode = 1
})
