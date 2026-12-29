'use strict'

const { readFileSync, renameSync, rmSync, symlinkSync, writeFileSync } = require('node:fs')
const { join } = require('node:path')

const [dist, version] = process.argv.slice(2)
const directory = 'node_modules/electron'
const manifest = join(directory, 'package.json')
const metadata = JSON.parse(readFileSync(manifest, 'utf8'))
// Replace the file without writing through pnpm's content-addressed store.
writeFileSync(manifest + '.arch', JSON.stringify({ ...metadata, version }) + '\n')
renameSync(manifest + '.arch', manifest)
rmSync(join(directory, 'dist'), { force: true, recursive: true })
symlinkSync(dist, join(directory, 'dist'), 'dir')
writeFileSync(join(directory, 'path.txt'), 'electron')
