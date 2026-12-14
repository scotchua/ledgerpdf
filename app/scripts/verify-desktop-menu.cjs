// Exercise the compiled renderer and real Electron menu after the smoke test.
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const { setTimeout: delay } = require('node:timers/promises')
const { pathToFileURL } = require('node:url')
const electron = require('electron')

if (!process.versions.electron) {
  const dir = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'ledgerpdf-menu-'))
  try {
    const binder = path.join(dir, 'working.pdf')
    const input = fs.readFileSync('../spike/out/app_smoke_binder.pdf')
    fs.writeFileSync(binder, input)
    const result = require('node:child_process').spawnSync(electron, [__filename], {
      stdio: 'inherit', timeout: 90000, killSignal: 'SIGKILL',
      env: { ...process.env, WPT_DEV_SHOW_WINDOW: '0', WPT_DEV_REOPEN: binder,
        WPT_DEV_USERDATA: path.join(dir, 'profile'),
        ELECTRON_RENDERER_URL: pathToFileURL(path.resolve('out/renderer/index.html')).href }
    })
    if (result.error) throw result.error
    assert.equal(result.status, 0)
    assert.deepEqual(fs.readFileSync(binder), input)
  } finally {
    fs.rmSync(dir, { recursive: true, force: true, maxRetries: 5 })
  }
} else {
  assert(process.env.WPT_DEV_USERDATA && process.env.WPT_DEV_SHOW_WINDOW === '0')
  electron.app.once('browser-window-created', (_, win) => {
    win.webContents.once('did-finish-load', () => run(win).then(() => electron.app.exit(0),
      error => { console.error(error); electron.app.exit(1) }))
  })
  require('../out/main/index.js')
}

async function run(win) {
  const evaluate = code => win.webContents.executeJavaScript(code)
  async function until(condition) {
    for (let i = 0; i < 250; i++) {
      if (await evaluate(condition)) return
      await delay(50)
    }
    throw new Error('Timed out waiting for ' + condition + ' with focus on ' +
      await evaluate('document.activeElement.outerHTML.slice(0, 120)'))
  }
  async function click(selector) {
    const el = 'document.querySelector(' + JSON.stringify(selector) + ')'
    await until('!!' + el)
    await evaluate('(() => { const el = ' + el + '; el.focus(); el.click() })()')
  }
  await until('document.querySelectorAll(".thumb").length >= 3')
  const menu = electron.Menu.getApplicationMenu()
  function invoke(group, label) {
    const item = menu.items.find(i => i.label === group).submenu.items.find(i => i.label.startsWith(label))
    item.click({}, win, {})
  }
  const rotated = '!!document.querySelector(".thumb-badge")'
  const state = 'Array.from(document.querySelectorAll(".thumb"), t => [t.dataset.pageId, t.getAttribute("aria-setsize"), t.querySelector(".thumb-badge")?.textContent])'
  // Find restores focus on the next frame. The virtual rail also changes its
  // mounted range after a rotation, without changing any binder pages.
  async function settleRail() {
    let prior
    let stable = 0
    for (let i = 0; i < 100; i++) {
      await evaluate('new Promise(resolve => requestAnimationFrame(() => resolve(true)))')
      const current = JSON.stringify(await evaluate(state))
      stable = current === prior ? stable + 1 : 0
      if (stable >= 4) return
      prior = current
    }
    throw new Error('Thumbnail rail did not settle')
  }
  // Desktop menu shortcuts require the visible rail. Small CI displays can
  // clamp even a hidden 1440px window to the compact layout (<= 1100px).
  const width = await evaluate('window.innerWidth')
  if (width <= 1100) win.webContents.setZoomFactor(win.webContents.getZoomFactor() * width / 1440)
  await until('document.querySelector(".thumb")?.getBoundingClientRect().width > 0')
  await settleRail()
  await click('.thumb')
  invoke('Pages', 'Rotate Right')
  await until(rotated)
  // With a binder rotation in history, Edit > Undo in Find must edit only text.
  invoke('Edit', 'Find in Binder')
  const field = '.binder-find-panel input[type=search]'
  await until('document.activeElement.matches(' + JSON.stringify(field) + ')')
  await win.webContents.insertText('test[]')
  await until('document.activeElement.value === "test[]"')
  invoke('Edit', 'Undo')
  await until('document.activeElement.value === ""')
  assert(await evaluate(rotated))
  invoke('Edit', 'Redo')
  await until('document.activeElement.value === "test[]"')
  await click('.binder-find-close')
  await until('!document.querySelector(".binder-find-panel")')
  await settleRail()
  await click('.thumb')
  await until('document.activeElement === document.querySelector(".thumb")')
  invoke('Edit', 'Undo')
  await until('!' + rotated)
  await settleRail()
  console.log('PASS field undo and redo preserved binder history')
  for (const [trigger, panel, item] of [
    ['.shortcuts-trigger', '.shortcuts-dialog'],
    ['.review-binder-button', '.review-drawer'],
    ['[data-agent-access-trigger]', '.agent-panel'],
    ['.pdf-tools-trigger', '.stamp-copy-dialog', '.stamp-copy-trigger'],
    ['.pdf-tools-trigger', '.table-export-dialog', '.table-export-trigger']
  ]) {
    await settleRail()
    const before = await evaluate(state)
    await click(trigger)
    if (item) await click(item)
    await until('!!document.activeElement.closest(' + JSON.stringify(panel) + ')')
    assert.equal(await evaluate(rotated), false, panel)
    invoke('Pages', 'Rotate Right')
    await evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))')
    assert.deepEqual(await evaluate(state), before, panel)
    await evaluate('document.activeElement.dispatchEvent(new KeyboardEvent("keydown", {key:"Escape",bubbles:true,cancelable:true}))')
    await until('document.activeElement.matches(' + JSON.stringify(trigger) + ')')
    console.log('PASS menu isolation and focus return', panel)
  }
  assert.equal(win.isVisible(), false)
}
