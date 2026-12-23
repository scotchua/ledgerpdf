/**
 * Launch the hidden development app and drive its one page over CDP.
 *
 * Node's own WebSocket is enough, so this adds no dependency. Never shows a
 * window: WPT_DEV_SHOW_WINDOW is forced to 0, and a busy Vite port is refused
 * rather than shared, because that would drive someone else's app.
 */
import { spawn } from 'node:child_process'
import { connect, createServer } from 'node:net'
import { stopApp } from './stop-app.mjs'

export const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

/** Poll until `probe` returns something truthy; null when it never does. */
export async function until(probe, ms = 15_000, every = 50) {
  const deadline = Date.now() + ms
  while (Date.now() < deadline) {
    const value = await probe()
    if (value) return value
    await sleep(every)
  }
  return null
}

const freePort = () => new Promise((resolve, reject) => {
  const probe = createServer()
  probe.once('error', reject)
  probe.listen(0, '127.0.0.1', () => {
    const { port } = probe.address()
    probe.close(() => resolve(port))
  })
})

const listening = (port) => new Promise((resolve) => {
  const socket = connect(port, '127.0.0.1')
  socket.once('connect', () => { socket.destroy(); resolve(true) })
  socket.once('error', () => resolve(false))
})

export async function launchHidden(cwd, env) {
  // A previous check may still be letting go of the port.
  if (!(await until(async () => !(await listening(5173)), 20_000, 500))) {
    throw new Error('Vite port 5173 is occupied; run this check when it is free')
  }
  const port = await freePort()
  const child = spawn('npm', ['run', 'dev', '--', '--remoteDebuggingPort', String(port)], {
    cwd,
    shell: process.platform === 'win32',
    stdio: ['ignore', 'pipe', 'pipe'],
    detached: process.platform !== 'win32',
    env: {
      ...process.env,
      WPT_DEV_CLOSE_DIALOG_HOLD_MS: '0',
      WPT_DEV_CLOSE_DIALOG_RESPONSE: 'discard',
      ELECTRON_ENABLE_LOGGING: '1',
      ...env,
      WPT_DEV_SHOW_WINDOW: '0'
    }
  })
  const app = { child, log: '', stop: () => stopApp(child) }
  child.stdout.on('data', (d) => (app.log += d))
  child.stderr.on('data', (d) => (app.log += d))

  try {
    const target = await until(async () => {
      if (child.exitCode !== null) throw new Error('the hidden app exited early')
      try {
        const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()
        return targets.find((t) => t.type === 'page' && !t.url.startsWith('devtools:'))
      } catch {
        return null
      }
    }, 90_000, 300)
    if (!target) throw new Error('the hidden app never offered its page')
    const socket = new WebSocket(target.webSocketDebuggerUrl)
    await new Promise((resolve, reject) => {
      socket.addEventListener('open', resolve, { once: true })
      socket.addEventListener('error', () => reject(new Error('could not attach to the hidden page')), { once: true })
    })
    let seq = 0
    const waiting = new Map()
    socket.addEventListener('message', (event) => {
      const message = JSON.parse(event.data)
      const done = waiting.get(message.id)
      if (!done) return
      waiting.delete(message.id)
      if (message.error) done.reject(new Error(message.error.message))
      else done.resolve(message.result)
    })
    socket.addEventListener('close', () => {
      for (const done of waiting.values()) done.reject(new Error('the hidden page closed'))
      waiting.clear()
    })
    const send = (method, params = {}) => new Promise((resolve, reject) => {
      const id = ++seq
      waiting.set(id, { resolve, reject })
      socket.send(JSON.stringify({ id, method, params }))
    })
    // A hidden window is never the system's focused one; the page must still
    // behave as it does when a person is typing in it.
    await send('Emulation.setFocusEmulationEnabled', { enabled: true })

    app.evaluate = async (expression) => {
      const result = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true })
      if (result.exceptionDetails) {
        throw new Error(result.exceptionDetails.exception?.description ?? result.exceptionDetails.text)
      }
      return result.result.value
    }
    /** A real key press through the browser, not a synthetic DOM event. */
    app.press = async (key, { mod = false, shift = false, code, keyCode, text, repeat = false } = {}) => {
      const modifiers = (mod ? (process.platform === 'darwin' ? 4 : 2) : 0) | (shift ? 8 : 0)
      const common = { key, code: code ?? key, windowsVirtualKeyCode: keyCode ?? key.toUpperCase().charCodeAt(0), modifiers }
      await send('Input.dispatchKeyEvent', { type: text ? 'keyDown' : 'rawKeyDown', ...common, ...(text ? { text } : {}), autoRepeat: repeat })
      await send('Input.dispatchKeyEvent', { type: 'keyUp', ...common })
    }
    app.type = async (text) => {
      for (const letter of text) await app.press(letter, { text: letter, code: `Key${letter.toUpperCase()}` })
    }
    app.click = async (selector) => {
      const at = await app.evaluate(`(() => { const e = document.querySelector(${JSON.stringify(selector)}); if (!e) return null;
        e.scrollIntoView({ block: 'nearest' }); const r = e.getBoundingClientRect(); const x = r.x + r.width / 2, y = r.y + r.height / 2
        const hit = document.elementFromPoint(x, y); return [x, y, e.contains(hit) ? '' : (hit?.outerHTML ?? 'nothing').slice(0, 200)] })()`)
      if (!at) throw new Error(`nothing to click at ${selector}`)
      // A person could not click it either, so neither does the check.
      if (at[2]) throw new Error(`${selector} is covered by ${at[2]}`)
      const mouse = { x: at[0], y: at[1], button: 'left', clickCount: 1 }
      await send('Input.dispatchMouseEvent', { type: 'mousePressed', ...mouse })
      await send('Input.dispatchMouseEvent', { type: 'mouseReleased', ...mouse })
    }
    app.screenshot = async () => Buffer.from((await send('Page.captureScreenshot', { format: 'png' })).data, 'base64')
    app.detach = () => socket.close()
    return app
  } catch (error) {
    await app.stop()
    throw new Error(`${error.message}\n${app.log.slice(-1500)}`)
  }
}
