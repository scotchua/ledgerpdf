import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { EventEmitter } from 'node:events'
import { mkdtemp, realpath, rename, rm, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const dir = await realpath(await mkdtemp(path.join(tmpdir(), 'ledgerpdf-inspection-ipc-')))
const chosen = path.join(dir, 'source.pdf')
const bytes = '%PDF-1.7 synthetic IPC identity'
const sha = createHash('sha256').update(bytes).digest('hex')
const require = createRequire(import.meta.url)
const handlers = new Map()
const sender = Object.assign(new EventEmitter(), { mainFrame: {} })
const event = { sender, senderFrame: sender.mainFrame }
const invoke = (name, ...args) => handlers.get('accessibility:' + name)(event, ...args)
let trusted = true, privateFile = false, cancelled = false, calls = 0
let transform = async report => report
const previousDevSource = process.env.WPT_DEV_ACCESSIBILITY_SOURCE

try {
  const bundle = path.join(dir, 'ipc.cjs')
  await build({ entryPoints: [fileURLToPath(new URL('../src/main/pdf-accessibility.ts', import.meta.url))],
    outfile: bundle, bundle: true, platform: 'node', format: 'cjs', external: ['electron'], logLevel: 'silent' })
  const Module = require('node:module')
  const originalLoad = Module._load
  let register
  try {
    Module._load = function (name, ...rest) {
      if (name === 'electron') return { ipcMain: { handle: (key, fn) => handlers.set(key, fn) },
        BrowserWindow: { fromWebContents: () => null } }
      return originalLoad.call(this, name, ...rest)
    }
    register = require(bundle).registerPdfAccessibilityIpc
  } finally { Module._load = originalLoad }

  await writeFile(chosen, bytes)
  process.env.WPT_DEV_ACCESSIBILITY_SOURCE = '/ignored/production.pdf'
  register({ hiddenDevTest: false, isActiveWorkingCopy: () => privateFile,
    assertTrusted: () => { if (!trusted) throw Error('untrusted sender') },
    dialog: { showOpenDialog: async () => ({ canceled: cancelled, filePaths: [chosen] }) },
    runEngine: async ({ cmd, path: file, source_sha256: digest, start_page_index: start, limit }) => {
      calls++
      assert.equal(cmd, 'inspect_pdf_accessibility')
      assert.equal(file, chosen)
      assert.equal(digest, sha)
      const end = Math.min(12, start + limit)
      const pages = Array.from({ length: end - start }, (_, i) => ({ page_index: start + i, text_state: 'present' }))
      return { ok: true, result: await transform({ source_sha256: sha, page_count: 12, start_page_index: start, limit,
        next_page_index: end < 12 ? end : null, title_state: 'present', language_state: 'unknown',
        marked_state: 'unmarked', structure_tree_state: 'empty', pages }) }
    } })
  const choose = () => invoke('choose')
  let selection = await choose()
  const read = (start = 10, limit) => invoke('read', selection.sourceId, start, limit)
  assert.deepEqual(Object.keys(selection).sort(), ['name', 'report', 'sourceId'])
  assert.equal(selection.name, 'source.pdf')
  assert.equal(selection.report.next_page_index, 10)
  assert.deepEqual((await read()).pages.map(p => p.page_index), [10, 11])
  const initialCalls = calls
  for (const args of [[-1, 1], [12, 1], [0, 0], [0, 21], [0.5, 2], [0, null]])
    await assert.rejects(read(...args))
  await assert.rejects(invoke('read', chosen, 0, 1))
  await assert.rejects(handlers.get('accessibility:read')({ sender, senderFrame: {} }, selection.sourceId, 0, 1))
  await assert.rejects(handlers.get('accessibility:read')({ sender, senderFrame: null }, selection.sourceId, 0, 1))
  const other = Object.assign(new EventEmitter(), { mainFrame: {} })
  await assert.rejects(handlers.get('accessibility:read')({ sender: other, senderFrame: other.mainFrame }, selection.sourceId, 0, 1))
  assert.equal(calls, initialCalls)

  let release, bothInEngine
  const held = new Promise(resolve => { release = resolve })
  const ready = new Promise(resolve => { bothInEngine = resolve })
  let inEngine = 0
  transform = async r => { if (++inEngine === 2) bothInEngine(); await held; return r }
  const pair = Promise.all([read(), read()])
  await ready
  try { await assert.rejects(read(), /ACCESSIBILITY_OPERATION_REFUSED/) }
  finally { release() }
  assert.equal((await pair).length, 2)

  for (const edit of [r => ({...r, title: 'private'}), r => ({...r, pages: [{...r.pages[0], text: 'private'}, r.pages[1]]}),
    r => ({...r, source_sha256: 'b'.repeat(64)}), r => ({...r, title_state: 'yes'}), r => ({...r, page_count: 11}),
    r => ({...r, next_page_index: 11}), r => ({...r, pages: r.pages.slice(1)}),
    r => ({...r, pages: [r.pages[0], r.pages[0]]}), r => ({...r, pages: r.pages.toReversed()})]) {
    transform = edit
    await assert.rejects(read(), error => !error.message.includes('private'))
  }
  transform = async report => { throw Error('PRIVATE TEXT from parser') }
  await assert.rejects(read(), error => !error.message.includes('PRIVATE TEXT'))
  for (const revoke of [() => invoke('close', selection.sourceId), () => sender.emit('render-process-gone'),
    () => sender.emit('did-start-navigation', { isMainFrame: true, isSameDocument: false }), () => sender.emit('did-navigate')]) {
    transform = async r => { await revoke(); return r }
    await assert.rejects(read())
    transform = async r => r
    await assert.rejects(read())
    selection = await choose()
  }
  const old = selection
  selection = await choose()
  await invoke('close', old.sourceId)
  assert.equal((await read()).source_sha256, sha)
  transform = async r => { trusted = false; return r }
  await assert.rejects(read(), /untrusted/)
  trusted = true
  transform = async r => { await writeFile(chosen, bytes.replace('identity', 'replaced')); return r }
  await assert.rejects(read(), /ACCESSIBILITY_SOURCE_CHANGED/)
  await writeFile(chosen, bytes)
  transform = async r => {
    await rename(chosen, path.join(dir, 'original.pdf'))
    await writeFile(chosen, bytes)
    return r
  }
  await assert.rejects(read(), /ACCESSIBILITY_SOURCE_CHANGED/)
  transform = async r => r
  selection = await choose()
  cancelled = true
  assert.equal(await choose(), null)
  await assert.rejects(read())
  cancelled = false
  privateFile = true
  await assert.rejects(choose())
  privateFile = false
  transform = async r => { sender.emit('destroyed'); return r }
  await assert.rejects(choose(), /ACCESSIBILITY_SOURCE_CHANGED/)

  // The actual child process must suppress both native stderr and arbitrary outer JSON diagnostics.
  const childBundle = path.join(dir, 'child.cjs')
  await build({ entryPoints: [fileURLToPath(new URL('../src/shared/json-process.ts', import.meta.url))],
    outfile: childBundle, bundle: true, platform: 'node', format: 'cjs', logLevel: 'silent' })
  const { runJsonCommand } = require(childBundle)
  const child = (code, options = {}) => runJsonCommand({ executable: process.execPath, cwd: dir, env: {}, args: ['-e', code],
    command: {cmd: 'inspect_pdf_accessibility'}, ...options })
  const emit = payload => 'process.stdin.resume(); process.stderr.write("PRIVATE TEXT"); console.log(' + JSON.stringify(JSON.stringify(payload)) + ')'
  assert.deepEqual(await child(emit({ok: true, result: {}, warnings: 'PRIVATE TITLE', trace: 'PRIVATE TRACE'})), {ok: true, result: {}})
  const refusal = {ok: false, error: 'ACCESSIBILITY_OPERATION_REFUSED'}
  assert.deepEqual(await child(emit({ok: false, error: 'PRIVATE TITLE', trace: 'PRIVATE TRACE'})), refusal)
  assert.deepEqual(await child('process.stdin.resume(); console.log("PRIVATE INVALID JSON")'), refusal)
  assert.deepEqual(await child('setInterval(() => {}, 1000)', {timeoutMs: 100}), refusal)
  assert.deepEqual(await child('process.stdin.resume(); process.stdout.write("X".repeat(70000))'), refusal)
  console.log('PDF inspection IPC passed. Verified private scalar responses, bounded children, paged grants and revocation during reads.')
} finally {
  if (previousDevSource === undefined) delete process.env.WPT_DEV_ACCESSIBILITY_SOURCE
  else process.env.WPT_DEV_ACCESSIBILITY_SOURCE = previousDevSource
  await rm(dir, { recursive: true, force: true })
}
