'use strict'

const assert = require('node:assert/strict')
const { execFileSync, spawn } = require('node:child_process')
const { mkdtempSync, readdirSync, rmSync, writeFileSync } = require('node:fs')
const { tmpdir } = require('node:os')
const { join } = require('node:path')
const { createInterface } = require('node:readline')

const [resources, source] = process.argv.slice(2)
const appModules = join(resources, 'node_modules')

function checkElf(path) {
  const header = execFileSync('readelf', ['-h', path], { encoding: 'utf8' })
  assert.match(header, /Machine:\s+Advanced Micro Devices X86-64/)
  const dependencies = execFileSync('ldd', [path], { encoding: 'utf8' })
  assert.doesNotMatch(dependencies, /not found/)
}

function terminal() {
  const pty = require(join(appModules, 'node-pty'))
  return new Promise((resolve, reject) => {
    const session = pty.spawn('/bin/sh', ['-c', 'printf "ORCA_PTY_%s" "$((6*7))"'], {
      cwd: tmpdir(), env: { PATH: '/usr/bin:/bin' }, cols: 80, rows: 24
    })
    const timer = setTimeout(() => {
      session.kill()
      reject(new Error('node-pty round trip timed out'))
    }, 10_000)
    let output = ''
    session.onData((chunk) => { output += chunk })
    session.onExit(({ exitCode }) => {
      clearTimeout(timer)
      if (exitCode === 0 && output.includes('ORCA_PTY_42')) resolve()
      else reject(new Error(`node-pty returned ${exitCode}: ${output}`))
    })
  })
}

async function parcelWatcher(directory) {
  const watcher = require(join(appModules, '@parcel/watcher'))
  const path = join(directory, 'parcel.txt')
  let signal
  let failed
  const event = new Promise((resolve, reject) => { signal = resolve; failed = reject })
  const subscription = await watcher.subscribe(directory, (error, events) => {
    if (error) failed(error)
    else if (events.some((item) => item.path === path)) signal()
  })
  try {
    writeFileSync(path, 'watched')
    await event
  } finally {
    await subscription.unsubscribe()
  }
}

async function rustWatcher(directory) {
  const child = spawn(join(resources, 'bin/orca-sidecar'), ['watch'], {
    stdio: ['pipe', 'pipe', 'inherit']
  })
  const lines = createInterface({ input: child.stdout, crlfDelay: Infinity })
  const path = join(directory, 'rust.txt')
  try {
    child.stdin.write(JSON.stringify({ op: 'subscribe', id: 1, dir: directory, opts: {} }) + '\n')
    for await (const line of lines) {
      const message = JSON.parse(line)
      if (message.op === 'subscribe-failed' || message.op === 'watch-error') throw new Error(line)
      if (message.id !== 1) continue
      if (message.op === 'subscribed') writeFileSync(path, 'watched')
      if (message.op === 'events' && message.events.some((event) => event.path === path)) return
    }
    throw new Error('Orca watcher exited before delivering the inotify event')
  } finally {
    lines.close()
    child.stdin.end()
    child.kill()
  }
}

async function main() {
  const directory = mkdtempSync(join(tmpdir(), 'orca-native-'))
  try {
    await terminal()
    await parcelWatcher(directory)
    require(join(appModules, 'koffi')).load('libc.so.6')
    if (!source) {
      console.log('System Electron loaded the packaged PTY, watcher and FFI modules')
      return
    }
    for (const native of [
      'bin/orca-provider-exec', 'bin/orca-sidecar', 'bin/orca-terminal-host',
      'bin/orca-wayland-clipboard', 'bin/journal-file-lock', 'bin/orca-worktree-cow-clone',
      'agent-browser-linux-x64', 'runtime/bun-aot/orca-runtime',
      'node_modules/node-pty/build/Release/pty.node'
    ]) checkElf(join(resources, native))
    const parcelDir = join(appModules, '@parcel/watcher-linux-x64-glibc')
    const addons = readdirSync(parcelDir).filter((file) => file.endsWith('.node'))
    assert.equal(addons.length, 1)
    checkElf(join(parcelDir, addons[0]))
    await rustWatcher(directory)
    const provider = execFileSync(join(resources, 'bin/orca-provider-exec'), [
      '--exec-without-inherited-fds', '--', '/usr/bin/printf', '%s', 'provider-exec-ok'
    ], { encoding: 'utf8', timeout: 5000 })
    assert.equal(provider, 'provider-exec-ok')

    const verification = join(source, 'config/scripts/desktop-distribution/runtime-verification')
    const {
      runTerminalHostRoundTrip, verifyPackagedDaemonEntryBoots
    } = require(join(verification, 'verify-packaged-daemon-entry.cjs'))
    const { verifyPackagedRustTerminalHostBoots } = require(join(
      verification, 'verify-packaged-rust-terminal-host.cjs'
    ))
    verifyPackagedDaemonEntryBoots(resources)
    verifyPackagedRustTerminalHostBoots(resources, { required: true })
    const stderr = []
    process.env.ORCA_TERMINAL_HOST_BIN = join(resources, 'bin/orca-terminal-host')
    try {
      await runTerminalHostRoundTrip({
        command: ['/usr/bin/node'],
        entry: join(resources, 'app.asar.unpacked/out/main/daemon-entry.js'),
        deadline: Date.now() + 25_000,
        stderr
      })
    } catch (error) {
      throw new Error(`Packaged daemon PTY I/O failed: ${stderr.join('')}`, { cause: error })
    }
    console.log('System Node loaded the packaged native modules and exercised the daemon PTY and Rust watcher')
  } finally {
    rmSync(directory, { recursive: true, force: true })
  }
}

main().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
