/** Exercise real desktop zoom, persistence, window close and terminal termination with isolated user state. */
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { setTimeout as delay } from 'node:timers/promises'
import { existsSync } from 'node:fs'
import { mkdir, mkdtemp, readFile, readlink, realpath, rm, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { waitForWindowVisibility } from './smoke-window.mjs'

const { _electron: electron } = createRequire(new URL('../apps/web/package.json', import.meta.url))('playwright')
const appRoot = resolve(process.argv[2] ?? '.arch-build/root/usr/lib/dsh-electron')
const scratch = await mkdtemp(join(tmpdir(), 'dsh-arch-shell-'))
const env = Object.fromEntries(Object.entries(process.env).filter(([name]) => !/(?:KEY|SECRET|TOKEN|PASSWORD|^DSH_|^ELECTRON_)/iu.test(name)))
const helpers = join(scratch, 'bin')
env.PATH = `${helpers}:${env.PATH ?? '/usr/bin'}`
const evidence = process.env.DSH_ARCH_SCREENSHOTS
let application
let exited
let child

async function provideTrayWatcher() {
  await mkdir(helpers)
  // Xvfb does not provide a desktop tray watcher. Feed the production probe
  // StatusNotifier replies for the actual Electron process in this smoke test.
  await writeFile(join(helpers, 'busctl'), `#!/bin/bash
case "\${*: -1}" in
  IsStatusNotifierHostRegistered) printf '%s\\n' '{"data":true}' ;;
  RegisteredStatusNotifierItems) printf '%s\\n' '{"data":[":1.42/StatusNotifierItem"]}' ;;
  :1.42) printf '{"data":[%s]}\\n' "$PPID" ;;
  *) exit 1 ;;
esac
`, { mode: 0o755 })
}

async function launch() {
  const documents = join(scratch, 'Documents')
  const xdg = join(scratch, 'xdg')
  await mkdir(xdg, { recursive: true })
  await writeFile(join(xdg, 'user-dirs.dirs'), `XDG_DOCUMENTS_DIR="${documents}"\n`)
  assert.equal(execFileSync('xdg-user-dir', ['DOCUMENTS'], { encoding: 'utf8', env: { ...env, XDG_CONFIG_HOME: xdg } }).trim(), documents)
  const profile = join(scratch, 'dsh', 'profiles', 'desktop')
  await mkdir(profile, { recursive: true })
  await writeFile(join(profile, 'cordis.patch.yml'), '- id: webserver\n  config:\n    host: 127.0.0.1\n    port: 0\n')
  application = await electron.launch({ executablePath: resolve(appRoot, '../../bin/dsh-desktop'),
    // Avoid Chromium exhausting the container's small /dev/shm during zoom and resize.
    args: [`--user-data-dir=${join(scratch, 'chromium')}`, '--lang=en-US', '--disable-dev-shm-usage'], timeout: 60_000,
    env: { ...env, DSH_HOME: join(scratch, 'dsh'), DSH_AGENTS_HOME: join(scratch, 'agents'), XDG_CACHE_HOME: join(scratch, 'cache'), XDG_CONFIG_HOME: xdg } })
  child = application.process()
  exited = new Promise(resolveExit => { child.once('exit', (code, signal) => { resolveExit({ code, signal }) }) })
  const welcome = application.windows().find(page => page.url().endsWith('/renderer/welcome.html'))
    ?? await application.waitForEvent('window', {
      predicate: async page => { await page.waitForURL('**/renderer/welcome.html', { timeout: 60_000 }); return true },
      timeout: 60_000,
    })
  // A matching URL precedes loadFile completion and Linux close-handler setup.
  // Exercise hiding only after the welcome page and its initial show have settled.
  await welcome.waitForLoadState('load', { timeout: 60_000 })
  await welcome.locator('#api-key').waitFor({ state: 'visible', timeout: 60_000 })
  const welcomeWindow = await application.browserWindow(welcome)
  await waitForWindowVisibility(welcomeWindow, true)
  await welcome.locator('[data-window-controls]').getByRole('button', { name: 'Close', exact: true }).click()
  await waitForWindowVisibility(welcomeWindow, false)
  await application.evaluate(({ app }) => { app.emit('activate', {}, false) })
  await waitForWindowVisibility(welcomeWindow, true)
  await welcome.locator('#api-key').click()
  await welcome.locator('#skip-key').click()
  const main = application.windows().find(page => page.url().startsWith('dsh-app://app/'))
  assert.ok(main)
  // The persisted 150% zoom can switch the restored window to drawer mode.
  // Both sidebars use "Open sidebar", so target only the workspace controls.
  const account = main.getByRole('button', { name: 'Account menu', exact: true })
  const opener = main.getByRole('button', { name: 'Open sidebar', exact: true })
    .and(main.locator('[data-sidebar-opener], [data-sidebar-toggle]'))
  await account.or(opener).first().waitFor({ state: 'visible' })
  if (!await account.isVisible()) await opener.click()
  await account.waitFor({ state: 'visible' })
  const defaultWorkspace = join(documents, 'deepseek-harness', 'default-workspace')
  for (let attempt = 0; attempt < 300 && !existsSync(defaultWorkspace); attempt++) await delay(100)
  assert.ok(existsSync(defaultWorkspace), 'First-use workspace is created under the isolated Documents directory')
  return main
}

async function screenshot(name) {
  await mkdir(evidence, { recursive: true })
  // A zoom change can replace the compositor surface during capture.
  for (let attempt = 0; ; attempt++) {
    try {
      const png = await application.evaluate(async ({ BrowserWindow }) => {
        const window = BrowserWindow.getAllWindows().find(window => window.webContents.getURL().startsWith('dsh-app://app/'))
        const image = await window.webContents.capturePage()
        if (image.isEmpty()) throw new Error('Empty desktop capture')
        return image.toPNG().toString('base64')
      })
      const bytes = Buffer.from(png, 'base64')
      assert.equal(bytes.subarray(0, 8).toString('hex'), '89504e470d0a1a0a')
      await writeFile(join(evidence, name), bytes)
      return
    } catch (error) {
      if (attempt >= 3 || !/UnknownVizError|Empty desktop capture/u.test(error.message)) throw error
      await delay(250 * (attempt + 1))
    }
  }
}

async function waitForExit() {
  let timer
  try {
    const outcome = await Promise.race([exited, new Promise((_, reject) => {
      timer = setTimeout(() => { reject(new Error('Desktop did not exit within 30 seconds')) }, 30_000)
    })])
    assert.deepEqual(outcome, { code: 0, signal: null })
  } finally { clearTimeout(timer) }
}

async function hostPids() {
  const pids = (await readFile(`/proc/${child.pid}/task/${child.pid}/children`, 'utf8')).trim().split(/\s+/).filter(Boolean)
  const hosts = []
  for (const pid of pids) {
    try {
      const args = await readFile(`/proc/${pid}/cmdline`, 'utf8')
      if (args.includes('/dsh-desktop-host/')) {
        assert.equal(await readlink(`/proc/${pid}/exe`), await realpath('/usr/lib/electron/electron'))
        hosts.push(Number(pid))
      }
    }
    catch (error) { if (error.code !== 'ENOENT') throw error }
  }
  assert.equal(hosts.length, 1)
  return hosts
}

try {
  await provideTrayWatcher()
  const main = await launch()
  assert.equal(await application.evaluate(({ app }) => app.getAppPath()), join(appRoot, 'app.asar'))
  assert.equal(await main.title(), 'DeepSeek Harness')
  await main.getByText('DeepSeek Harness', { exact: true }).waitFor()
  assert.ok(await application.evaluate(({ Menu }) => Menu.getApplicationMenu()?.items.every(item => !item.visible)))
  await main.getByRole('button', { name: 'Account menu', exact: true }).click()
  await main.getByRole('menuitem', { name: 'Settings', exact: true }).click()
  const dialog = main.getByRole('dialog', { name: 'Settings', exact: true })
  await dialog.getByRole('button', { name: 'General', exact: true }).click()
  const scale = dialog.getByRole('button', { name: 'Interface scale', exact: true })
  assert.equal((await scale.innerText()).trim(), '100%')
  for (const palette of ['Light', 'Dark']) {
    await dialog.getByRole('button', { name: palette, exact: true }).click()
    await main.waitForFunction(dark => document.body.hasAttribute('data-ds-dark-theme') === dark, palette === 'Dark')
    await scale.click()
    const menu = main.getByRole('menu')
    const bounds = await menu.boundingBox()
    const viewport = await main.evaluate(() => ({ width: innerWidth, height: innerHeight }))
    assert.ok(bounds && bounds.x >= 0 && bounds.y >= 0 && bounds.x + bounds.width <= viewport.width && bounds.y + bounds.height <= viewport.height)
    if (evidence) await screenshot(`scale-${palette.toLowerCase()}.png`)
    await main.keyboard.press('Escape')
    assert.equal(await menu.count(), 0)
  }
  await scale.click()
  await main.getByRole('menuitem', { name: '150%', exact: true }).click()
  await main.waitForFunction(() => document.querySelector('[aria-label="Interface scale"]')?.textContent?.includes('150%'))
  assert.equal(await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()
    .find(window => window.webContents.getURL().startsWith('dsh-app://app/')).webContents.getZoomFactor()), 1.5)
  assert.deepEqual(JSON.parse(await readFile(join(scratch, 'chromium/interface-scale.json'), 'utf8')), { factor: 1.5 })
  await scale.scrollIntoViewIfNeeded()
  const panel = await dialog.boundingBox()
  const viewport = await main.evaluate(() => ({ width: innerWidth, height: innerHeight }))
  assert.ok(panel && panel.x >= 0 && panel.y >= 0 && panel.x + panel.width <= viewport.width && panel.y + panel.height <= viewport.height)
  if (evidence) await screenshot('scale-150.png')
  const hosts = await hostPids()
  await main.keyboard.press('Escape')
  await dialog.waitFor({ state: 'hidden' })
  const window = await application.browserWindow(main)
  const savedSize = await window.evaluate(async (owner) => {
    const resized = new Promise(resolveResize => { owner.once('resize', resolveResize) })
    owner.setSize(1180, 780)
    await resized
    const { width, height } = owner.getNormalBounds()
    return { width, height }
  })
  assert.ok(savedSize.width < 1280 && savedSize.height < 820, 'Resize changed the default dimensions')
  // Wait for Chromium to reflect the native resize at the current zoom. The
  // fixed caption needs no scrolling, even when the document is zoomed.
  await main.waitForFunction(({ width }) => Math.abs(innerWidth * 1.5 - width) <= 1, savedSize)
  const close = main.locator('[data-window-controls]').getByRole('button', { name: 'Close', exact: true })
  await close.waitFor({ state: 'visible' })
  await close.evaluate(async button => {
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
    const bounds = button.getBoundingClientRect()
    const x = bounds.left + bounds.width / 2
    const y = bounds.top + bounds.height / 2
    const shadow = button.getRootNode()
    if (document.elementFromPoint(x, y) !== shadow.host || shadow.elementFromPoint(x, y) !== button) {
      throw new Error('The Linux close button is obscured after resize')
    }
    button.click()
  })
  await waitForWindowVisibility(window, false)
  for (const pid of hosts) assert.equal(existsSync(`/proc/${pid}`), true, 'Host survives hiding the window')
  await application.evaluate(({ app }) => { app.emit('activate', {}, false) })
  await waitForWindowVisibility(window, true)
  await application.evaluate(({ app }) => { app.quit() })
  await waitForExit()
  assert.deepEqual(JSON.parse(await readFile(join(scratch, 'chromium/window-state.json'), 'utf8')), { ...savedSize, maximized: false })
  for (const pid of hosts) assert.equal(existsSync(`/proc/${pid}`), false, 'Host exited after explicit quit')
  application = undefined

  await launch()
  assert.deepEqual(await application.evaluate(({ BrowserWindow }) => {
    const { width, height } = BrowserWindow.getAllWindows()
      .find(window => window.webContents.getURL().startsWith('dsh-app://app/')).getNormalBounds()
    return { width, height }
  }), savedSize)
  assert.equal(await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()
    .find(window => window.webContents.getURL().startsWith('dsh-app://app/')).webContents.getZoomFactor()), 1.5)
  const restartedHosts = await hostPids()
  const stat = await readFile(`/proc/${child.pid}/stat`, 'utf8')
  const group = Number(stat.slice(stat.lastIndexOf(')') + 2).split(' ')[2])
  assert.equal(group, child.pid, 'Signal test owns the Electron process group')
  process.kill(-group, 'SIGINT')
  await waitForExit()
  for (const pid of restartedHosts) assert.equal(existsSync(`/proc/${pid}`), false, 'Host exited after terminal SIGINT')
  application = undefined
  console.log('Arch desktop: ASAR, default workspace, branding, window-size and scale persistence, hide/reopen, Electron Host and clean quit/SIGINT verified')
} catch (error) {
  if (application) {
    for (const page of application.windows()) {
      console.error('Desktop page:', page.url(), await page.locator('body').innerText().catch(() => 'unavailable'))
    }
  }
  if (evidence && application) await screenshot('failure.png').catch(captureError => { console.error(captureError) })
  throw error
} finally {
  try {
    if (application) {
      await application.evaluate(({ app }) => { app.quit() }).catch(() => {})
      if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL')
      await exited
    }
  } finally { await rm(scratch, { recursive: true, force: true }) }
}
