// Open the compiled app hidden at two desktop sizes and measure what a person
// would see: menus inside the window, dialogs above the panels, pages that fit,
// buttons on one line, and a preview that stops at the last page.
//
//   npm run verify:window-layout
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const assert = require('node:assert/strict')
const { setTimeout: delay } = require('node:timers/promises')
const { pathToFileURL } = require('node:url')
const electron = require('electron')

if (!process.versions.electron) {
  for (const size of ['1280x800', '1024x700']) {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ledgerpdf-layout-'))
    try {
      // Three pages; the second is a sideways scan, so page widths differ.
      const pdf = path.join(dir, 'mixed.pdf')
      fs.copyFileSync('../spike/fixtures/fixture_b.pdf', pdf)
      const result = require('node:child_process').spawnSync(electron, [__filename], {
        stdio: 'inherit', timeout: 90000, killSignal: 'SIGKILL',
        env: { ...process.env, LAYOUT_SIZE: size, WPT_DEV_SHOW_WINDOW: '0', WPT_DEV_OPEN: pdf,
          WPT_DEV_USERDATA: path.join(dir, 'profile'),
          ELECTRON_RENDERER_URL: pathToFileURL(path.resolve('out/renderer/index.html')).href }
      })
      if (result.error) throw result.error
      assert.equal(result.status, 0, size)
    } finally {
      fs.rmSync(dir, { recursive: true, force: true, maxRetries: 5 })
    }
  }
} else {
  assert(process.env.WPT_DEV_USERDATA && process.env.WPT_DEV_SHOW_WINDOW === '0')
  electron.app.once('browser-window-created', (_, win) => {
    win.webContents.once('did-finish-load', () => run(win).then(() => electron.app.exit(0),
      (error) => { console.error(error); electron.app.exit(1) }))
  })
  require('../out/main/index.js')
}

async function run(win) {
  const [w, h] = process.env.LAYOUT_SIZE.split('x').map(Number)
  const js = (code) => win.webContents.executeJavaScript(code)
  const failures = []
  const check = (name, ok, detail) => {
    console.log(`${ok ? 'PASS' : 'FAIL'} ${w} ${name}${ok || detail === undefined ? '' : ' ' + JSON.stringify(detail)}`)
    if (!ok) failures.push(name)
  }
  const until = async (condition) => {
    for (let i = 0; i < 300; i++) {
      if (await js(condition)) return
      await delay(50)
    }
    throw new Error('Timed out waiting for ' + condition)
  }
  const click = (selector) => js(`document.querySelector(${JSON.stringify(selector)}).click()`)
  const menu = (action) => win.webContents.send('menu:action', action)
  /** Points across `selector` where something outside `owner` is on top. */
  const covered = (selector, owner) => js(`(() => {
    const e = document.querySelector(${JSON.stringify(selector)}), o = document.querySelector(${JSON.stringify(owner)})
    const r = e.getBoundingClientRect(), bad = []
    // An inert panel is still drawn, but elementFromPoint looks straight through it.
    const inert = [...document.querySelectorAll('[inert]')]
    inert.forEach((x) => x.removeAttribute('inert'))
    for (const fx of [0.02, 0.25, 0.5, 0.75, 0.98]) for (const fy of [0.02, 0.25, 0.5, 0.75, 0.98]) {
      const x = r.left + r.width * fx, y = r.top + r.height * fy
      if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue
      const top = document.elementFromPoint(x, y)
      if (!o.contains(top)) bad.push([Math.round(x), Math.round(y), top && String(top.className)])
    }
    inert.forEach((x) => x.setAttribute('inert', ''))
    return bad
  })()`)

  win.setContentSize(w, h)
  // A small display can clamp even a hidden window: keep the layout width asked for.
  await until('document.querySelectorAll(".page-slot").length === 3')
  await delay(300)
  const width = await js('innerWidth')
  if (width !== w) win.webContents.setZoomFactor(width / w)
  await delay(600)

  // ---- the Save menu opens inside the window, wherever the toolbar put it
  const narrow = await js('getComputedStyle(document.querySelector(".toolbar")).display === "none"')
  if (narrow) { await click('.touch-review-nav [data-send-out-trigger]'); await delay(300) }
  if (await js('document.querySelector(".sm-caret").getBoundingClientRect().width > 0')) {
    await click('.sm-caret')
    await until('!!document.querySelector(".sm-menu")')
    const box = await js('(() => { const r = document.querySelector(".sm-menu").getBoundingClientRect(); return [r.left, r.right, innerWidth] })()')
    check('the Save menu is inside the window', box[0] >= 0 && box[1] <= box[2], box)
    await js('document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }))')
  } else assert(narrow, 'the Save menu button is missing')
  if (narrow) { await click('.touch-review-nav [data-send-out-trigger]'); await delay(300) }

  // ---- buttons whose label is a word or two stay on one line
  const wrapped = await js(`[...document.querySelectorAll('.statusbar button, .comments-panel .panel-head button')]
    .filter((b) => b.getBoundingClientRect().width > 0 && [...b.childNodes].length)
    .filter((b) => { const g = document.createRange(); g.selectNodeContents(b)
      return new Set([...g.getClientRects()].filter((r) => r.width > 1).map((r) => Math.round(r.top / 8))).size > 1 })
    .map((b) => b.innerText)`)
  check('status bar and Comments buttons keep to one line', wrapped.length === 0, wrapped)

  // ---- a full sentence in the status bar takes a row or two, not the page's room
  const bar = await js(`(() => { const t = document.querySelector('.statusbar .status-text').firstChild, was = t.data
    t.data = 'Opened reviewed-receipts-and-schedules.pdf — 40 pages. Page 12 was changed in another program since it was saved.'
    const r = [t.parentElement.getBoundingClientRect().width, document.querySelector('.statusbar').getBoundingClientRect().height]
    t.data = was
    return r.map(Math.round) })()`)
  check('a status message stays readable', bar[0] >= Math.min(250, w - 40) && bar[1] <= 130, bar)

  // ---- Fit W really fits, and opening Find never cuts the page's left edge
  const fit = () => js(`(() => { const e = document.querySelector('.sheet-scroll'), v = e.getBoundingClientRect()
    const s = document.querySelector('.page-slot.is-current').getBoundingClientRect()
    return { left: Math.round(s.left - v.left), right: Math.round(v.left + e.clientWidth - s.right) } })()`)
  // The page refits on the next drawn frame, which a slow machine can hold back.
  const settled = async (ok) => {
    let now = await fit()
    for (let i = 0; i < 200 && !ok(now); i++) { await delay(50); now = await fit() }
    return now
  }
  const inside = (f) => f.left >= 0 && f.right >= 0 && Math.abs(f.left - f.right) <= 2
  await js(`[...document.querySelectorAll('.zoom button')].find((b) => b.innerText.trim() === 'Fit W').click()`)
  let f = await settled((now) => inside(now) && now.left >= 15)
  check('Fit W keeps the whole page and its margins in view', inside(f) && f.left >= 15, f)
  for (let i = 0; i < 2; i++) { await click('[title^="Next page"]'); await delay(300) }
  menu('find')
  await until('!!document.querySelector(".binder-find-panel")')
  f = await settled(inside)
  check('the page is centered after Find opens', inside(f), f)

  // ---- Find stays open underneath: nothing it draws may sit on a dialog
  await click('[data-agent-access-trigger]')
  await until('!!document.querySelector(".agent-panel")')
  let bad = await covered('.initials-backdrop', '.initials-backdrop')
  check('Agent access is above the Find panel', bad.length === 0, bad)
  await js('document.querySelector(".ap-done").click()')
  await until('!document.querySelector(".agent-panel")')
  await click('.native-editor-trigger')
  await until('!!document.querySelector(".ne-overlay")')
  await delay(300)
  bad = await covered('.ne-overlay', '.ne-overlay')
  check('Edit PDF is above the Find panel', bad.length === 0, bad)
  await js(`[...document.querySelectorAll('.ne-overlay button')].find((b) => b.innerText.trim() === 'Close').click()`)
  await until('!document.querySelector(".ne-overlay")')
  await click('.binder-find-close')

  // ---- the redaction window fills its frame: no blank strip beside the scroll bar
  await click('.pdf-tools-trigger')
  await until('!!document.querySelector(".redaction-copy-trigger")')
  await click('.redaction-copy-trigger')
  await until('!!document.querySelector(".redaction-workspace")')
  const gap = await js(`(() => { const r = (s) => document.querySelector(s).getBoundingClientRect().width
    return Math.round(r('.redaction-dialog') - r('.redaction-workspace')) })()`)
  check('Redact a PDF copy fills its window', gap === 0, gap)
  await js(`[...document.querySelectorAll('.redaction-workspace button')].find((b) => b.innerText.trim() === 'Close').click()`)
  await until('!document.querySelector(".redaction-workspace")')

  // ---- the Document Intelligence preview knows how many pages there are
  menu('document-intelligence')
  const button = (name) => `[...document.querySelectorAll('aside button')].find((b) => b.innerText.trim() === '${name}')`
  await until(`document.body.innerText.includes('Loaded mixed.pdf') && !!${button('Next')}`)
  check('a loaded PDF is never reported as not chosen', !(await js(`document.body.innerText.includes('Select a PDF to render')`)))
  await until('/Source Page \\d+ of 3/.test(document.body.innerText)')
  for (let i = 0; i < 6; i++) { await js(`${button('Next')}.click()`); await delay(60) }
  await until('!!document.querySelector(\'img[alt="PDF page 3"]\')')
  check('Next stops at the last page', await js(`${button('Next')}.disabled && document.body.innerText.includes('Source Page 3 of 3')`))
  for (let i = 0; i < 6; i++) { await js(`${button('Prev')}.click()`); await delay(60) }
  check('Prev stops at the first page', await js(`${button('Prev')}.disabled && document.body.innerText.includes('Source Page 1 of 3')`))

  assert.deepEqual(failures, [])
}
