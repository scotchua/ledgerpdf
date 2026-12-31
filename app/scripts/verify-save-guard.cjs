// Drive the compiled app hidden through the ways unsaved or outside work was lost:
// a mark that came back after Undo and a crash, and a Save that replaced a newer
// file another program had written. Also what a closed window leaves on disk.
// Synthetic PDF only.
//
//   npm run verify:save-guard
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const assert = require('node:assert/strict')
const { setTimeout: delay } = require('node:timers/promises')
const { pathToFileURL } = require('node:url')
const electron = require('electron')

if (!process.versions.electron) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ledgerpdf-guard-'))
  try {
    const pdf = path.join(dir, 'source.pdf')
    fs.copyFileSync('../spike/fixtures/fixture_b.pdf', pdf)
    const binder = path.join(dir, 'Binder.pdf')
    const result = require('node:child_process').spawnSync(electron, [__filename], {
      stdio: 'inherit', timeout: 240000, killSignal: 'SIGKILL',
      env: { ...process.env, GUARD_DIR: dir, WPT_DEV_SHOW_WINDOW: '0', WPT_DEV_OPEN: pdf,
        WPT_DEV_BINDER_SAVE_SEQUENCE: JSON.stringify([binder, binder, binder, binder, binder,
          ...['Slow', 'New', 'Yes', 'Yes', 'Yes', 'Copy', 'Copy', 'Copy', 'Copy', 'Copy'].map((name) => path.join(dir, `${name}.pdf`))]),
        WPT_DEV_USERDATA: path.join(dir, 'profile'),
        ELECTRON_RENDERER_URL: pathToFileURL(path.resolve('out/renderer/index.html')).href }
    })
    if (result.error) throw result.error
    assert.equal(result.status, 0)
  } finally {
    fs.rmSync(dir, { recursive: true, force: true, maxRetries: 5 })
  }
} else {
  assert(process.env.WPT_DEV_USERDATA && process.env.WPT_DEV_SHOW_WINDOW === '0')
  holdSaves()
  electron.app.once('browser-window-created', (_, win) => {
    win.webContents.once('did-finish-load', () => run(win).then(() => electron.app.exit(0),
      (error) => { console.error(error); electron.app.exit(1) }))
  })
  require('../out/main/index.js')
}

/** Lets a check pause the engine in the middle of writing a binder. */
const held = { on: false, pid: 0, done: false }
function holdSaves() {
  const childProcess = require('node:child_process')
  const spawn = childProcess.spawn
  childProcess.spawn = (...args) => {
    const child = spawn(...args)
    const end = child.stdin?.end.bind(child.stdin)
    if (end) child.stdin.end = (data, ...rest) => {
      if (held.on && String(data).includes('"cmd":"export"')) {
        held.on = false
        held.pid = child.pid
        child.once('close', () => { held.done = true })
        process.kill(child.pid, 'SIGSTOP')
      }
      return end(data, ...rest)
    }
    return child
  }
}

const wait = async (condition, tries = 200) => {
  for (let i = 0; i < tries && !(await condition()); i++) await delay(50)
}
const nextWindow = async () => {
  electron.app.emit('activate')
  const [win] = electron.BrowserWindow.getAllWindows()
  await wait(() => win.webContents.executeJavaScript('document.querySelectorAll(".page-slot").length === 3').catch(() => false))
  return win
}
/** Call the app's bridge in a window, and keep the answer even if that window goes. */
const ask = (win, call, ...args) =>
  win.webContents.executeJavaScript(`window.wpt.${call}(...${JSON.stringify(args)})`)
/** What a window sends to save the binder it has open, reading the binder's private copy. */
const saveOf = (output, opened) => ({ output, sources: { s: opened.workingPath }, bookmarks: [], annotations: [],
  pages: [{ id: 'only', source: 's', index: 0, rotate: 90 }], session: opened.session })

/** A window closes while its Save As is still taking its lock, and a new window opens that name. */
async function closedBeforeItsLock(dir, binder, check) {
  const file = path.join(dir, 'New.pdf')
  const lock = path.join(dir, '.New.wpt-lock')
  fs.copyFileSync(binder, file)
  const old = fs.readFileSync(file)
  const first = await nextWindow()
  const chmod = fs.promises.chmod
  let locking = false
  let unlock = () => {}
  const gate = new Promise((resolve) => { unlock = resolve })
  fs.promises.chmod = async (name, mode) => {
    if (!locking && String(name).includes('.New.')) { locking = true; await gate }
    return chmod(name, mode)
  }
  first.webContents.send('menu:action', 'save-as')
  await wait(() => locking)
  first.destroy()
  const second = await nextWindow()
  let opened
  let read
  ask(second, 'openBinder', file).then((got) => { read = fs.readFileSync(file); opened = got },
    (error) => { opened = { error: String(error) } })
  await delay(1500)
  const early = opened
  fs.promises.chmod = chmod
  unlock()
  await wait(() => opened && !fs.readFileSync(file).equals(old), 400)
  await delay(500)
  check('a binder whose Save As was still taking its lock opens as the version that was saved',
    locking && !early && opened?.kind === 'binder' && !!read && !read.equals(old) && read.equals(fs.readFileSync(file)),
    [locking, early?.kind, early?.error, opened?.kind, opened?.error])
  check('and keeps its lock', fs.existsSync(lock))
  await ask(second, 'releaseBinderPreservingAutosave', file).catch(() => {})
  second.destroy()
}

/** A window closes just after Save. The save still needs the binder's private copy. */
async function closedJustAfterSave(dir, binder, check) {
  const file = path.join(dir, 'Private.pdf')
  const sibling = (kind) => fs.readdirSync(dir).filter((name) => name.startsWith('.Private.') && name.includes(kind))
  for (const stopped of [false, true]) {
    fs.copyFileSync(binder, file)
    const old = fs.readFileSync(file)
    const win = await nextWindow()
    const opened = await ask(win, 'openBinder', file)
    await ask(win, 'documentReplaced', file)
    fs.writeFileSync(path.join(dir, '.Private.wpt-recovery.json'), JSON.stringify({ session: {} }))
    Object.assign(held, { on: true, pid: 0, done: false })
    check('the person is asked before Save replaces the file', await ask(win, 'askReplace', file, 'a save') === 'replace')
    ask(win, 'exportBinder', saveOf(file, opened), 'a save').catch(() => {})
    await wait(() => held.pid)
    win.destroy()
    await delay(1000)
    if (held.pid) process.kill(held.pid, stopped ? 'SIGKILL' : 'SIGCONT')
    await wait(() => held.done && !sibling('lock').length, 400)
    await delay(300)
    const changed = !fs.readFileSync(file).equals(old)
    if (stopped) {
      check('a save that fails after its window closed keeps the autosave', !changed && sibling('recovery').length === 1, sibling(''))
    } else {
      check('a save finishes when its window closes just after it', changed && !sibling('recovery').length, sibling(''))
    }
    check('and leaves no private copy or lock', !sibling('working').length && !sibling('lock').length, sibling(''))
  }
}

/** A yes to replacing a file belongs to the window and the save it was given for. */
async function lateYes(dir, binder, check) {
  const file = path.join(dir, 'Yes.pdf')
  fs.copyFileSync(binder, file)
  const first = await nextWindow()
  await ask(first, 'openBinder', file)
  const stream = fs.createReadStream
  let reading = false
  let answer = () => {}
  const gate = new Promise((resolve) => { answer = resolve })
  fs.createReadStream = (name, ...rest) => {
    if (reading || String(name) !== file) return stream(name, ...rest)
    reading = true
    const bytes = fs.readFileSync(file)
    return (async function * () { await gate; yield bytes })()
  }
  ask(first, 'chooseBinderOutput', 'Yes.pdf', 'first').catch(() => {})
  await wait(() => reading)
  first.destroy()
  const second = await nextWindow()
  const opened = await ask(second, 'openBinder', file)
  const outside = () => fs.appendFileSync(file, '\n% a newer version from another program\n')
  outside()
  await ask(second, 'chooseBinderOutput', 'Yes.pdf', 'second')
  answer()
  await delay(300)
  const saved = await ask(second, 'exportBinder', saveOf(file, opened), 'second')
  check('a closed window\'s late answer does not replace the yes given since', reading && saved.ok, saved.error)
  outside()
  await ask(second, 'chooseBinderOutput', 'Yes.pdf', 'third')
  const other = await ask(second, 'exportBinder', saveOf(file, opened), 'second')
  check('a yes counts only for the save it was given for', !other.ok && /did not get a yes/.test(other.error), other)
  // A plain Save needs its own yes each time, and that yes never covers what another program wrote.
  const before = fs.readFileSync(file)
  const silent = await ask(second, 'exportBinder', saveOf(file, opened))
  check('a save without a yes replaces nothing', !silent.ok && /did not get a yes/.test(silent.error) && fs.readFileSync(file).equals(before), silent)
  await ask(second, 'askReplace', file, 'fourth')
  const newer = await ask(second, 'exportBinder', saveOf(file, opened), 'fourth')
  check('a yes to a plain Save does not cover a newer file', !newer.ok && /Another program changed/.test(newer.error), newer)
  fs.createReadStream = stream
  await ask(second, 'releaseBinderPreservingAutosave', file)
  second.destroy()
}

/** A copy to send never replaces a binder saved at its name after the name was picked. */
async function copyMeetsBinder(dir, binder, check) {
  const file = path.join(dir, 'Copy.pdf')
  const source = path.join(dir, 'CopySource.pdf')
  fs.copyFileSync(binder, source)
  const first = await nextWindow()
  const mine = saveOf(file, await ask(first, 'openBinder', source))
  await ask(first, 'chooseBinderOutput', 'Copy.pdf', 'a ticket')
  Object.assign(held, { on: true, pid: 0, done: false })
  ask(first, 'exportBinder', mine, 'a ticket').catch(() => {})
  await wait(() => held.pid)
  first.destroy()
  const second = await nextWindow()
  const other = path.join(dir, 'Another.pdf')
  fs.copyFileSync(binder, other)
  const opened = await ask(second, 'openBinder', other)
  const { session: _none, ...flat } = saveOf(file, opened)
  const copy = { ...flat, flatten: true }
  await ask(second, 'chooseBinderOutput', 'Copy.pdf')
  const sending = ask(second, 'exportBinder', copy)
  await delay(500)
  process.kill(held.pid, 'SIGCONT')
  const refused = await sending
  const kept = await ask(second, 'openBinder', file)
  check('a copy to send does not replace the binder saved at that name meanwhile',
    !refused.ok && /after you chose it/.test(refused.error) && kept?.kind === 'binder', [refused.error, kept?.kind])
  await ask(second, 'releaseBinderPreservingAutosave', file).catch(() => {})
  await ask(second, 'chooseBinderOutput', 'Copy.pdf')
  const agreed = await ask(second, 'exportBinder', copy)
  check('a copy still replaces the file the person agreed to replace', agreed.ok, agreed.error)
  const read = fs.createReadStream
  fs.createReadStream = (target, ...rest) => {
    if (path.resolve(String(target)) === file) throw Object.assign(new Error('EBUSY'), { code: 'EBUSY' })
    return read(target, ...rest)
  }
  try { await ask(second, 'chooseBinderOutput', 'Copy.pdf') } finally { fs.createReadStream = read }
  fs.copyFileSync(binder, file)
  const unread = await ask(second, 'exportBinder', copy)
  check('a copy is refused when the file picked for it could not be read',
    !unread.ok && /could not check/.test(unread.error) && fs.readFileSync(file).equals(fs.readFileSync(binder)), unread.error)
  await ask(second, 'chooseBinderOutput', 'Copy.pdf')
  const again = await ask(second, 'exportBinder', copy)
  check('picking the name again once it can be read works', again.ok, again.error)
  await ask(second, 'releaseBinderPreservingAutosave', other)
  second.destroy()
}

/** A window closes while its save is still being written, and a new window opens that binder. */
async function saveOutlivesItsWindow(dir, binder, check) {
  const slow = path.join(dir, 'Slow.pdf')
  const lock = path.join(dir, '.Slow.wpt-lock')
  fs.copyFileSync(binder, slow)
  const first = await nextWindow()
  held.on = true
  first.webContents.send('menu:action', 'save-as')
  await wait(() => held.pid)
  check('a save is under way when its window closes', held.pid > 0 && fs.existsSync(lock))
  first.destroy()
  const second = await nextWindow()
  let opened
  let afterSave = false
  second.webContents.executeJavaScript(`window.wpt.openBinder(${JSON.stringify(slow)})`)
    .then((got) => { afterSave = held.done; opened = got }, (error) => { opened = { error: String(error) } })
  await wait(() => opened, 80)
  if (held.pid) process.kill(held.pid, 'SIGCONT')
  await wait(() => held.done && opened, 400)
  await delay(500)
  check('a binder opened again while its save finishes keeps its lock', opened?.kind === 'binder' && fs.existsSync(lock),
    [opened?.kind, opened?.error, fs.existsSync(lock)])
  await second.webContents.executeJavaScript(
    `window.wpt.releaseBinderPreservingAutosave(${JSON.stringify(slow)})`)
  check('it waited for the version that save wrote', afterSave)
  check('closing it then gives the lock back', !fs.existsSync(lock))
  second.destroy()
}

async function run(win) {
  const dir = process.env.GUARD_DIR
  const binder = path.join(dir, 'Binder.pdf')
  const recovery = path.join(dir, '.Binder.wpt-recovery.json')
  const js = (code) => win.webContents.executeJavaScript(code)
  const failures = []
  const check = (name, ok, detail) => {
    console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${ok || detail === undefined ? '' : ' ' + JSON.stringify(detail)}`)
    if (!ok) failures.push(name)
  }
  const until = async (what, condition, tries = 200) => {
    for (let i = 0; i < tries; i++) {
      if (await condition()) return
      await delay(50)
    }
    throw new Error(`Timed out waiting for ${what}. Status: ${await status()}`)
  }
  const status = () => js('document.querySelector(".statusbar")?.innerText ?? ""')
  const says = (words) => until(words, async () => (await status()).includes(words))
  const act = (action) => win.webContents.send('menu:action', action)

  await until('three pages', () => js('document.querySelectorAll(".page-slot").length === 3'))
  act('save')
  await until('the first save', async () => fs.existsSync(binder) && (await status()).includes('Saved Binder.pdf'))

  // ---- Undo back to the saved version leaves nothing for a crash to bring back
  act('rotate-right')
  await until('the autosave', () => fs.existsSync(recovery))
  act('undo')
  await until('Undo', async () => (await status()).includes('Undo'))
  await until('the stale autosave to go', () => !fs.existsSync(recovery), 60).catch(() => {})
  check('undoing to the saved version removes the autosave', !fs.existsSync(recovery))

  // ---- a newer file from another program is never replaced by Save
  const mine = fs.readFileSync(binder)
  const newer = Buffer.concat([mine, Buffer.from('\n% a newer version from another program\n')])
  fs.writeFileSync(binder, newer)
  act('rotate-right')
  await says('Rotated')
  act('save')
  await until('the save to settle', async () => /Another program changed|Saved Binder/.test(await status()))
  check('Save leaves the newer file alone and says why',
    fs.readFileSync(binder).equals(newer) && /Another program changed this binder/.test(await status()), await status())

  // ---- choosing that name for a copy to send is refused, and is not a yes to replacing it
  await js('window.wpt.chooseBinderOutput("Binder (copy to send).pdf")')
  act('rotate-right')
  await says('Rotated')
  act('save')
  await until('the second save to settle', async () => /Another program changed|Saved Binder/.test(await status()))
  check('Save still leaves the newer file alone after the send-out window',
    fs.readFileSync(binder).equals(newer) && /Another program changed this binder/.test(await status()), await status())

  // ---- agreeing to replace it and then failing to save leaves unsaved work tied to the version it came from
  const digest = (bytes) => require('node:crypto').createHash('sha256').update(bytes).digest('hex')
  const autosaved = () => { try { return JSON.parse(fs.readFileSync(recovery, 'utf8')) } catch { return {} } }
  await until('an autosave', () => autosaved().session)
  await js('window.wpt.chooseBinderOutput("Binder.pdf", "a ticket")')
  const refused = await js(`window.wpt.exportBinder({ output: ${JSON.stringify(binder)}, sources: {}, pages: [], session: {} })`)
  const written = autosaved().savedAt
  act('rotate-right')
  await until('the next autosave', () => autosaved().savedAt !== written)
  check('a failed Save As leaves the autosave tied to the version it was made from',
    refused.ok === false && autosaved().binderSha256 === digest(mine), refused)
  act('save')
  await until('the third save to settle', async () => /Another program changed|Saved Binder/.test(await status()))
  check('a yes to replacing the file covers only that one save',
    fs.readFileSync(binder).equals(newer) && /Another program changed this binder/.test(await status()), await status())

  // ---- a yes whose save never starts, because the work changed meanwhile, is not kept for a later one
  await js('window.wpt.chooseBinderOutput("Binder.pdf", "another ticket")')
  act('rotate-right')
  await says('Rotated')
  act('save')
  await until('the fourth save to settle', async () => /Another program changed|Saved Binder/.test(await status()))
  check('a yes whose save never started does not cover the next one',
    fs.readFileSync(binder).equals(newer) && /Another program changed this binder/.test(await status()), await status())

  // ---- picking the same name in the save window is a yes to replacing it
  act('save-as')
  await until('Save As', async () => !fs.readFileSync(binder).equals(newer), 120).catch(() => {})
  check('Save As to the same name replaces it', !fs.readFileSync(binder).equals(newer), await status())
  await says('Saved Binder.pdf')
  act('rotate-right')
  await says('Rotated')
  const before = fs.readFileSync(binder)
  act('save')
  await until('an ordinary save', async () => !fs.readFileSync(binder).equals(before), 120).catch(() => {})
  await says('Saved Binder.pdf')
  check('ordinary saves carry on afterwards', !fs.readFileSync(binder).equals(before), await status())
  fs.rmSync(binder)
  act('rotate-right')
  await says('Rotated')
  act('save')
  await until('a save after the file was removed', () => fs.existsSync(binder), 120).catch(() => {})
  check('Save writes the binder again if its file was removed', fs.existsSync(binder), await status())

  // ---- macOS stays open with no window, but the closed binder leaves nothing behind
  if (process.platform === 'darwin') {
    const siblings = () => fs.readdirSync(dir).filter((name) => /^\.(Binder|Other|Third|Fourth)\./.test(name))
    await until('the save to finish', async () => (await status()).includes('Saved Binder.pdf'))
    await js(`window.wpt.openBinder(${JSON.stringify(binder)})`)
    check('an open binder has its private working copy', siblings().some((name) => name.includes('wpt-working')), siblings())
    // Another program can write the binder after the autosave: a later date is no proof the work was saved.
    const late = path.join(dir, 'Late.pdf')
    const lateRecovery = path.join(dir, '.Late.wpt-recovery.json')
    fs.copyFileSync(binder, late)
    const open = () => js(`window.wpt.openBinder(${JSON.stringify(late)})`)
    const leave = () => js(`window.wpt.releaseBinderPreservingAutosave(${JSON.stringify(late)})`)
    for (const [name, wrapper, matches] of [
      ['an autosave of another version', { binderSha256: 'a'.repeat(64), session: {} }, false],
      ['an autosave of this version', { binderSha256: digest(fs.readFileSync(late)), session: {} }, true],
      ['an autosave that names no version', { session: {} }, false]
    ]) {
      fs.writeFileSync(lateRecovery, JSON.stringify(wrapper))
      fs.utimesSync(lateRecovery, new Date(1e12), new Date(1e12))
      const got = await open()
      check(`${name} is offered even when the binder is newer`, got.pendingAutosave?.binderMatches === matches, got.pendingAutosave)
      await leave()
    }
    check('leaving keeps that autosave', fs.existsSync(lateRecovery))
    // The binder can vanish between reading it and dating it. Its autosave is then the only copy.
    const readFile = fs.promises.readFile
    fs.promises.readFile = async (file, ...rest) => {
      const text = await readFile(file, ...rest)
      if (String(file) === lateRecovery) fs.rmSync(late, { force: true })
      return text
    }
    const vanished = await open()
    fs.promises.readFile = readFile
    check('an autosave is still offered when the binder vanishes while it opens',
      vanished.pendingAutosave?.binderMatches === false, vanished.pendingAutosave ?? vanished)
    await leave()
    fs.copyFileSync(binder, late)
    fs.writeFileSync(lateRecovery, 'null')
    const empty = await open()
    check('an autosave with nothing readable in it is reported, not ignored', !!empty.pendingAutosave?.error, empty.pendingAutosave)
    await leave()
    fs.rmSync(lateRecovery)
    // Two more binders are on their way in: one waiting in the window, one still being read.
    const unsaved = JSON.stringify({ savedAt: new Date().toISOString(), session: {} })
    for (const name of ['Other', 'Third']) {
      fs.copyFileSync(binder, path.join(dir, `${name}.pdf`))
      fs.writeFileSync(path.join(dir, `.${name}.wpt-recovery.json`), unsaved)
    }
    fs.writeFileSync(recovery, unsaved)
    await js(`window.wpt.openBinder(${JSON.stringify(path.join(dir, 'Other.pdf'))})`)
    js(`void window.wpt.openBinder(${JSON.stringify(path.join(dir, 'Third.pdf'))})`).catch(() => {})
    await until('the third binder to be claimed', () => siblings().some((name) => /^\.Third\..*lock/.test(name)))
    // A fourth is still waiting for its lock when the window goes.
    const fourth = path.join(dir, 'Fourth.pdf')
    fs.copyFileSync(binder, fourth)
    fs.writeFileSync(path.join(dir, '.Fourth.wpt-recovery.json'), unsaved)
    const chmod = fs.promises.chmod
    let locking = false
    let unlock = () => {}
    const gate = new Promise((resolve) => { unlock = resolve })
    fs.promises.chmod = async (file, mode) => {
      if (String(file).includes('.Fourth.')) { locking = true; await gate }
      return chmod(file, mode)
    }
    js(`void window.wpt.openBinder(${JSON.stringify(fourth)})`).catch(() => {})
    await until('the fourth binder to reach its lock', () => locking)
    const kept = ['.Fourth.wpt-recovery.json', '.Other.wpt-recovery.json', '.Third.wpt-recovery.json']
    electron.app.on('window-all-closed', () => {})
    win.close()
    await delay(200)
    unlock()
    for (let i = 0; i < 100 && siblings().length !== kept.length; i++) await delay(50)
    await delay(2000)
    check('closing the window removes working copies and locks, and keeps work nobody has seen',
      JSON.stringify(siblings().sort()) === JSON.stringify(kept), siblings())
    await saveOutlivesItsWindow(dir, binder, check)
    await closedBeforeItsLock(dir, binder, check)
    await closedJustAfterSave(dir, binder, check)
    await lateYes(dir, binder, check)
    await copyMeetsBinder(dir, binder, check)
  }
  assert.deepEqual(failures, [])
}
