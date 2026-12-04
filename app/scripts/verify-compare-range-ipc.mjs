/** Exercise renderer capability and range coverage checks without a GUI. */
import assert from 'node:assert/strict'
import { mkdtemp, realpath, rename, rm, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const require = createRequire(import.meta.url)
const folder = await realpath(await mkdtemp(path.join(tmpdir(), 'ledgerpdf-compare-range-ipc-')))
const files = ['before', 'after'].map(side => path.join(folder, side + '.pdf'))
const hashes = ['a'.repeat(64), 'b'.repeat(64)]
const handlers = new Map()
const event = { sender: {} }
let trusted = true
let afterRead = async result => result
let calls = 0
const pair = { page: 0, kind: 'pair', textChanged: true, geometryChanged: false,
  transparencyChanged: false, appearanceChanged: true, textTruncated: false }
const rows = [pair, { page: 1, kind: 'afterOnly' }]
const result = { beforeSha256: hashes[0], afterSha256: hashes[1], beforeCount: 1, afterCount: 2, startPage: 0, rows }

try {
  const bundle = path.join(folder, 'compare.cjs')
  await build({ entryPoints: [fileURLToPath(new URL('../src/main/compare-pages.ts', import.meta.url))],
    outfile: bundle, bundle: true, platform: 'node', format: 'cjs', external: ['electron'], logLevel: 'silent' })
  const Module = require('node:module')
  const originalLoad = Module._load
  let register
  try {
    Module._load = function (name, ...rest) {
      if (name === 'electron') return { ipcMain: { handle: (name, fn) => handlers.set(name, fn) } }
      return originalLoad.call(this, name, ...rest)
    }
    register = require(bundle).registerComparePagesIpc
  } finally { Module._load = originalLoad }
  await Promise.all(files.map(file => writeFile(file, '%PDF-1.7')))
  process.env.WPT_DEV_COMPARE_BEFORE = files[0]
  process.env.WPT_DEV_COMPARE_AFTER = files[1]
  register({ hiddenDevTest: true, dialog: {},
    assertTrusted: () => { if (!trusted) throw Error('untrusted sender') },
    runEngine: async command => {
      if (command.cmd === 'compare_pdf_info') {
        const index = files.indexOf(command.path)
        assert.ok(index >= 0)
        return { ok: true, result: { sha256: hashes[index], pageCount: index + 1 } }
      }
      calls++
      assert.equal(command.cmd, 'compare_pdf_range')
      assert.equal(command.beforePath, files[0])
      assert.equal(command.afterPath, files[1])
      assert.deepEqual([command.beforeSha256, command.afterSha256], hashes)
      return { ok: true, result: await afterRead(result) }
    } })
  const choose = side => handlers.get('comparePages:choose')(event, side)
  const before = await choose('before'), after = await choose('after')
  const request = { beforeId: before.sourceId, afterId: after.sourceId, startPage: 0, limit: 8 }
  const read = (overrides = {}, sender = event) => handlers.get('comparePages:range')(sender, {...request, ...overrides})
  afterRead = async original => ({ ...original, sourceText: 'internal', rows: [{ ...pair, pageImage: 'internal' }, rows[1]] })
  assert.deepEqual(await read(), result)
  for (const override of [{ startPage: -1 }, { startPage: 2 }, { startPage: 0.5 }, { limit: 0 }, { limit: 9 },
    { beforeId: files[0] }]) await assert.rejects(read(override))
  await assert.rejects(read({}, { sender: {} }))
  assert.equal(calls, 1)

  for (const invalid of [{ beforeSha256: hashes[1] }, { beforeCount: 2 },
    { startPage: 1 }, { rows: [pair] }, { rows: [pair, pair] }, { rows: [pair, { page: 1, kind: 'beforeOnly' }] }]) {
    afterRead = async r => ({ ...r, ...invalid })
    await assert.rejects(read())
  }
  afterRead = async r => { trusted = false; return r }
  await assert.rejects(read(), /untrusted/)
  trusted = true
  afterRead = async r => { await choose('before'); return r }
  await assert.rejects(read(), /selection changed/)
  request.beforeId = (await choose('before')).sourceId
  afterRead = async r => {
    await rename(files[1], path.join(folder, 'old.pdf'))
    await writeFile(files[1], '%PDF-1.7 replacement')
    return r
  }
  await assert.rejects(read(), /selection changed/)
  console.log('PDF range IPC: pinned files, trusted sender, bounded exact coverage and response whitelist passed.')
} finally { await rm(folder, { recursive: true, force: true }) }
