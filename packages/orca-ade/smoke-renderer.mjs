import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { setTimeout as wait } from 'node:timers/promises'

const profile = process.argv[2]
const deadline = Date.now() + 40_000
let lastError
while (Date.now() < deadline) {
  try {
    const endpoint = await readFile(join(profile, 'DevToolsActivePort'), 'utf8')
    const [port] = endpoint.split('\n')
    if (!/^\d+$/.test(port)) throw new Error('Chromium DevTools port is not ready')
    const origin = `127.0.0.1:${port}`
    const response = await fetch(`http://${origin}/json/list`, {
      signal: AbortSignal.timeout(1500)
    })
    const pages = await response.json()
    const page = pages.find(({ type, url }) => type === 'page' && url.includes('app.asar'))
    if (!page) throw new Error('No packaged Orca renderer registered in Chromium')

    const ready = await new Promise((resolve, reject) => {
      const path = new URL(page.webSocketDebuggerUrl).pathname
      const socket = new WebSocket(`ws://${origin}${path}`)
      const timer = setTimeout(() => done(new Error('Chromium renderer probe timed out')), 1500)
      function done(error, result) {
        clearTimeout(timer)
        socket.close()
        if (error) reject(error)
        else resolve(result)
      }
      socket.addEventListener('error', () => done(new Error('Cannot reach Chromium renderer')))
      socket.addEventListener('open', () => socket.send(JSON.stringify({
        id: 1,
        method: 'Runtime.evaluate',
        params: {
          expression: "document.readyState === 'complete' && Boolean(document.getElementById('root')?.firstElementChild)",
          returnByValue: true
        }
      })))
      socket.addEventListener('message', (event) => {
        const reply = JSON.parse(event.data)
        if (reply.id === 1) done(null, reply.result?.result?.value === true)
      })
    })
    if (ready) {
      console.log('The packaged Orca renderer mounted its application under Xvfb')
      process.exit(0)
    }
    lastError = new Error('The page loaded but React did not mount')
  } catch (error) {
    lastError = error
  }
  await wait(300)
}
throw new Error('Orca renderer did not become ready', { cause: lastError })
