import assert from 'node:assert/strict'
import { crc32, deflateSync } from 'node:zlib'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  RECIPIENT_PREVIEW_MAX_PNG_BYTES,
  RECIPIENT_PREVIEW_MESSAGES,
  parseRecipientPagePreview,
  parseRecipientPagePreviewRequest
} from '../src/shared/recipient-page-preview-desktop'
import { previewRecipientPage, registerRecipientPagePreviewIpc } from '../src/main/recipient-page-preview'
import { readFileSync } from 'node:fs'
import { createRecipientPreviewController, firstIndexPageAvailable } from '../src/renderer/src/recipient-preview'
import { dialogKeyHandler, focusReturnTarget, tabStopsWithin } from '../src/renderer/src/dialog-focus'
import { SaveMenu } from '../src/renderer/src/components/SaveMenu'
import { addMark, addTape, newSession, toExportSpec, toRecipientPreviewBinder } from '../src/renderer/src/session'
import { followUpFootingException, recordFootingException } from '../src/renderer/src/footing-exceptions'
import { reviewSnapshot } from '../src/renderer/src/review'
import { SendOutPreflight } from '../src/renderer/src/components/SendOutPreflight'

// ------------------------------------------------------------------ fixtures

const SIGNATURE = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10])
function chunk(type, data) {
  const body = Buffer.concat([Buffer.from(type, 'latin1'), data])
  const length = Buffer.alloc(4); length.writeUInt32BE(data.length)
  const crc = Buffer.alloc(4); crc.writeUInt32BE(crc32(body))
  return Buffer.concat([length, body, crc])
}
function png(width, height, extra = Buffer.alloc(0)) {
  const header = Buffer.alloc(13)
  header.writeUInt32BE(width, 0); header.writeUInt32BE(height, 4); header[8] = 8; header[9] = 0
  return Buffer.concat([SIGNATURE, chunk('IHDR', header),
    chunk('IDAT', deflateSync(Buffer.alloc((width + 1) * height))), extra, chunk('IEND', Buffer.alloc(0))])
}
const PNG_60x80 = png(60, 80).toString('base64')
const result = (over = {}) => ({
  page: 1, page_count: 3, binder_page_count: 2, index_page_count: 1, page_kind: 'binder',
  width_px: 60, height_px: 80, png_base64: PNG_60x80, ...over
})
const expectation = (over = {}) => ({ page: 1, binderPages: 2, hasIndex: true, indexPages: 1, ...over })
const invalidResult = (raw, expected = expectation(), label = '') =>
  assert.throws(() => parseRecipientPagePreview(raw, expected), (error) => error.code === 'invalid-result', label)

// ------------------------------------------------------- engine reply parser

assert.deepEqual(parseRecipientPagePreview(result(), expectation()), result())
assert.equal(parseRecipientPagePreview(result({ page: 3, page_kind: 'index' }), expectation({ page: 3 })).page_kind, 'index')
const noIndex = result({ page_count: 2, index_page_count: 0 })
assert.ok(parseRecipientPagePreview(noIndex, expectation({ hasIndex: false, indexPages: undefined })))
invalidResult(result({ page: 2 }), expectation(), 'the reply must be the page that was asked for')
invalidResult(result({ page_count: 4 }), expectation(), 'page_count must equal binder + index pages')
invalidResult(result({ binder_page_count: 3, page_count: 4 }), expectation(), 'binder count must match the request')
invalidResult(result({ index_page_count: 2, page_count: 4 }), expectation(), 'index count must match the reviewed index')
invalidResult(noIndex, expectation({ hasIndex: true, indexPages: undefined }), 'a token needs an index')
invalidResult(result(), expectation({ hasIndex: false, indexPages: undefined }), 'no token means no index pages')
invalidResult(result({ page: 3 }), expectation({ page: 3 }), 'an index page cannot be labelled a binder page')
invalidResult(result({ page_kind: 'index' }), expectation(), 'a binder page cannot be labelled an index page')
invalidResult(result({ page: 4, page_kind: 'index' }), expectation({ page: 4 }), 'page beyond the copy')
invalidResult(result({ width_px: 61 }), expectation(), 'claimed width must be the PNG width')
invalidResult(result({ height_px: 79 }), expectation(), 'claimed height must be the PNG height')
invalidResult({ ...result(), extra: 'x' }, expectation(), 'unknown fields are refused')
invalidResult({ ...result(), width_px: '60' }, expectation(), 'numbers must be numbers')
invalidResult(null, expectation())
invalidResult('png', expectation())
invalidResult(result({ png_base64: `data:image/png;base64,${PNG_60x80}` }), expectation(), 'no data: prefix')
invalidResult(result({ png_base64: `${PNG_60x80}\n` }), expectation(), 'no whitespace')
invalidResult(result({ png_base64: Buffer.from('<svg xmlns="http://www.w3.org/2000/svg"></svg>').toString('base64') }),
  expectation(), 'not a PNG')
const notPng = Buffer.from(png(60, 80)); notPng[1] = 0x51
invalidResult(result({ png_base64: notPng.toString('base64') }), expectation(), 'bad signature')
invalidResult(result({ png_base64: png(60, 80).subarray(0, 60).toString('base64') }), expectation(), 'truncated PNG')
const noTrailer = png(60, 80); noTrailer[noTrailer.length - 1] ^= 1
invalidResult(result({ png_base64: noTrailer.toString('base64') }), expectation(), 'missing IEND trailer')
invalidResult(result({ width_px: 1201, height_px: 10, png_base64: png(1201, 10).toString('base64') }), expectation(),
  'long edge above the default 1200')
assert.ok(parseRecipientPagePreview(result({ width_px: 1201, height_px: 10, png_base64: png(1201, 10).toString('base64') }),
  expectation({ maxEdge: 1600 })), 'a larger request raises the ceiling')
const oversize = png(60, 80, chunk('tEXt', Buffer.alloc(RECIPIENT_PREVIEW_MAX_PNG_BYTES)))
invalidResult(result({ png_base64: oversize.toString('base64') }), expectation(), 'decoded PNG above 2 MiB')

// -------------------------------------------------------------- request shape

const binder = (over = {}) => ({
  sources: { src_1: '/granted/a.pdf', src_unused: '/granted/b.pdf' },
  pages: [{ id: 'p1', source: 'src_1', index: 0, rotate: 0 }, { id: 'p2', source: 'src_1', index: 1, rotate: 90 }],
  bookmarks: [], annotations: [], flatten: true, ...over
})
const invalidRequest = (raw, label) =>
  assert.throws(() => parseRecipientPagePreviewRequest(raw), (error) => error.code === 'invalid-request', label)
assert.equal(parseRecipientPagePreviewRequest({ binder: binder(), page: 2 }).page, 2)
assert.equal(parseRecipientPagePreviewRequest({ binder: binder(), page: 1, max_edge: 256 }).max_edge, 256)
invalidRequest({ binder: binder({ output: '/anywhere/out.pdf' }), page: 1 }, 'a destination is refused')
invalidRequest({ binder: binder({ session: { pages: [] } }), page: 1 }, 'the working session is refused')
invalidRequest({ binder: binder({ output_guard: { must_not_exist: true } }), page: 1 }, 'output guards are refused')
invalidRequest({ binder: binder({ unexpected: 1 }), page: 1 }, 'unknown binder keys are refused')
invalidRequest({ binder: binder(), page: 1, output: '/anywhere/out.pdf' }, 'unknown request keys are refused')
invalidRequest({ binder: binder({ flatten: false }), page: 1 }, 'only the flattened copy is previewed')
invalidRequest({ binder: (({ flatten, ...rest }) => rest)(binder()), page: 1 }, 'flatten is required')
invalidRequest({ binder: binder(), page: 0 }, 'pages are one-based')
invalidRequest({ binder: binder(), page: 1.5 }, 'whole pages only')
invalidRequest({ binder: binder(), page: 3 }, 'no index token, no page beyond the binder')
assert.equal(parseRecipientPagePreviewRequest({ binder: binder({ bookmark_index_preview_id: 'a'.repeat(64) }), page: 3 }).page, 3)
invalidRequest({ binder: binder({ bookmark_index_preview_id: 'not-a-token' }), page: 1 }, 'token shape')
invalidRequest({ binder: binder(), page: 1, max_edge: 255 }, 'edge floor')
invalidRequest({ binder: binder(), page: 1, max_edge: 1601 }, 'edge ceiling')
invalidRequest({ binder: binder(), page: 1, max_edge: 512.5 }, 'edge integer')
invalidRequest({ binder: binder({ sources: { src_1: 5 } }), page: 1 }, 'source paths are strings')
invalidRequest({ binder: binder({ pages: [{ id: 'p1', source: 'missing', index: 0, rotate: 0 }] }), page: 1 }, 'page names an unknown source')
invalidRequest({ binder: binder({ pages: [] }), page: 1 }, 'empty binder')
invalidRequest(null, 'null')

// The same 10,000-page binder that the ordinary writer can export remains
// previewable without an index. The printable index has its own 5,000-page cap.
{
  const pages = Array.from({ length: 10_000 }, (_, i) => ({
    id: `p${i + 1}`, source: 'src_1', index: i, rotate: 0
  }))
  const request = { binder: binder({ pages }), page: 10_000 }
  assert.equal(parseRecipientPagePreviewRequest(request).page, 10_000)
  const expected = { page: 10_000, binderPages: 10_000, hasIndex: false }
  const last = result({ page: 10_000, binder_page_count: 10_000, index_page_count: 0, page_count: 10_000 })
  assert.equal(parseRecipientPagePreview(last, expected).page, 10_000)
  invalidRequest({ ...request, binder: { ...request.binder, bookmark_index_preview_id: 'a'.repeat(64) } },
    'the index writer cannot append to this many pages')
  invalidResult({ ...last, index_page_count: 1, page_count: 10_001 }, { ...expected, hasIndex: true },
    'an indexed reply cannot exceed the index writer limit')
  const indexed = { pages: pages.slice(0, 5_000), bookmark_index_preview_id: 'a'.repeat(64) }
  const appendix = result({ page: 5_001, binder_page_count: 5_000, index_page_count: 1,
    page_count: 5_001, page_kind: 'index' })
  assert.equal(parseRecipientPagePreviewRequest({ binder: binder(indexed), page: 5_001 }).page, 5_001)
  assert.equal(parseRecipientPagePreview(appendix, {
    page: 5_001, binderPages: 5_000, hasIndex: true, indexPages: 1
  }).page_kind, 'index')

  const overIndexLimit = pages.slice(0, 5_001)
  invalidRequest({ binder: binder({ ...indexed, pages: overIndexLimit }), page: 5_001 },
    'one extra binder page exceeds the index limit')
  invalidResult({ ...appendix, page: 5_002, binder_page_count: 5_001, page_count: 5_002 },
    { page: 5_002, binderPages: 5_001, hasIndex: true, indexPages: 1 }, 'the same index limit applies to replies')
  assert.equal(parseRecipientPagePreviewRequest({ binder: binder({ pages: overIndexLimit }), page: 5_001 }).page, 5_001)
  const unindexed = result({ page: 5_001, binder_page_count: 5_001, index_page_count: 0, page_count: 5_001 })
  assert.equal(parseRecipientPagePreview(unindexed, { page: 5_001, binderPages: 5_001, hasIndex: false }).page_kind, 'binder')
}

// --------------------------------------------------------- main authorization

const granted = new Set(['/granted/a.pdf', '/granted/b.pdf'])
function resultForCommand(command) {
  const binderPages = command.binder.pages.length
  const indexPages = command.binder.bookmark_index_preview_id ? 1 : 0
  return result({ page: command.page, binder_page_count: binderPages, index_page_count: indexPages,
    page_count: binderPages + indexPages, page_kind: command.page > binderPages ? 'index' : 'binder' })
}
function harness(over = {}) {
  const calls = []
  const deps = {
    authorizeSource(candidate) {
      if (typeof candidate !== 'string' || !granted.has(candidate)) throw new Error(`refused: ${candidate} /private/engagement`)
      return `/real${candidate}`
    },
    async runEngine(command) { calls.push(command); return { ok: true, result: resultForCommand(command) } },
    ...over
  }
  return { calls, deps }
}
{
  const { calls, deps } = harness()
  const reply = await previewRecipientPage({ binder: binder(), page: 1 }, deps)
  assert.equal(reply.ok, true)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].cmd, 'recipient_page_preview')
  assert.deepEqual(calls[0].binder.sources, { src_1: '/real/granted/a.pdf', src_unused: '/real/granted/b.pdf' },
    'the engine reads the authorized paths, including sources no page uses')
  assert.ok(!('output' in calls[0].binder) && !('session' in calls[0].binder))
  assert.ok(!('max_edge' in calls[0]), 'the engine default edge applies when none was asked for')
  const edge = harness()
  await previewRecipientPage({ binder: binder(), page: 1, max_edge: 800 }, edge.deps)
  assert.equal(edge.calls[0].max_edge, 800)
}
{
  const { calls, deps } = harness()
  const reply = await previewRecipientPage({ binder: binder({ sources: { ...binder().sources, src_2: '/elsewhere/c.pdf' } }), page: 1 }, deps)
  assert.deepEqual(reply, { ok: false, code: 'unauthorized' })
  assert.equal(calls.length, 0, 'an unauthorized source never reaches the engine, used or not')
  assert.ok(!JSON.stringify(reply).includes('private'))
}
{
  const { calls, deps } = harness()
  assert.deepEqual(await previewRecipientPage({ binder: binder({ output: '/anywhere/out.pdf' }), page: 1 }, deps),
    { ok: false, code: 'invalid-request' })
  assert.deepEqual(await previewRecipientPage('nope', deps), { ok: false, code: 'invalid-request' })
  assert.equal(calls.length, 0)
}
{
  const reply = await previewRecipientPage({ binder: binder(), page: 1 }, harness({
    async runEngine() { return { ok: false, error: 'Traceback /Users/someone/Client Smith/return.pdf SSN 123-45-6789' } }
  }).deps)
  assert.deepEqual(reply, { ok: false, code: 'unavailable' })
  assert.ok(!JSON.stringify(reply).includes('Smith'))
  assert.deepEqual(await previewRecipientPage({ binder: binder(), page: 1 }, harness({
    async runEngine() { throw new Error('/private/path exploded') }
  }).deps), { ok: false, code: 'unavailable' })
}
{
  const reply = await previewRecipientPage({ binder: binder(), page: 1 }, harness({
    async runEngine() { return { ok: true, result: result({ page: 2 }) } }
  }).deps)
  assert.deepEqual(reply, { ok: false, code: 'invalid-result' }, 'a reply for another page is never returned')
  assert.deepEqual(await previewRecipientPage({ binder: binder({ bookmark_index_preview_id: 'b'.repeat(64) }), page: 1 }, harness({
    async runEngine() { return { ok: true, result: result({ index_page_count: 0, page_count: 2 }) } }
  }).deps), { ok: false, code: 'invalid-result' }, 'an indexed request needs index pages')
  assert.deepEqual(await previewRecipientPage({ binder: binder(), page: 1 }, harness({
    async runEngine() { return { ok: true, result: result() } }
  }).deps), { ok: false, code: 'invalid-result' }, 'a reply cannot add an index to an ordinary copy')
}
{
  let withdrawn = false
  const { deps } = harness({
    authorizeSource(candidate) {
      if (withdrawn) throw new Error('refused')
      return `/real${candidate}`
    },
    async runEngine() { withdrawn = true; return { ok: true, result: result() } }
  })
  assert.deepEqual(await previewRecipientPage({ binder: binder(), page: 1 }, deps), { ok: false, code: 'unauthorized' },
    'a grant withdrawn while rendering releases nothing')
  await assert.rejects(previewRecipientPage({ binder: binder(), page: 1 }, harness({
    afterEngine() { throw new Error('refused IPC from an untrusted renderer') }
  }).deps), /untrusted/)
}

// ----------------------------------------------------------------- IPC handler

{
  const handlers = new Map()
  let trusted = true
  let release
  const gate = new Promise((resolve) => { release = resolve })
  let engineCalls = 0
  registerRecipientPagePreviewIpc({
    ipcMain: { handle: (channel, handler) => handlers.set(channel, handler) },
    assertTrusted() { if (!trusted) throw new Error('refused IPC from an untrusted renderer') },
    authorizeSource: (candidate) => `/real${candidate}`,
    async runEngine(command) { engineCalls++; await gate; return { ok: true, result: resultForCommand(command) } }
  })
  const handler = handlers.get('engine:recipientPagePreview')
  assert.ok(handler)
  const request = { binder: binder(), page: 1 }
  const first = handler({ sender: { id: 1 } }, request)
  assert.deepEqual(await handler({ sender: { id: 1 } }, request), { ok: false, code: 'busy' },
    'a window gets one rebuild at a time')
  const other = handler({ sender: { id: 2 } }, request)
  release()
  assert.equal((await first).ok, true)
  assert.equal((await other).ok, true)
  assert.equal(engineCalls, 2, 'the refused request never reached the engine')
  assert.equal((await handler({ sender: { id: 1 } }, request)).ok, true, 'the window is released afterwards')
  trusted = false
  await assert.rejects(handler({ sender: { id: 3 } }, request), /untrusted/)
  assert.equal(engineCalls, 3, 'an untrusted sender never reaches the engine')
}

// --------------------------------------------------------------- the exporter

let session = {
  ...newSession(), reviewer: 'RV',
  sources: [{ id: 'src_1', path: '/granted/a.pdf', name: 'a.pdf', nPages: 2, kind: 'pdf', outline: [] }],
  pages: [{ id: 'pg_1', source: 'src_1', index: 0, rotate: 0 }, { id: 'pg_2', source: 'src_1', index: 1, rotate: 0 }]
}
const tape = addTape(session, { page: 'pg_1', nx: 0.3, ny: 0.3, entries: [{ value: 100, op: '+' }] })
session = tape.session
const mark = addMark(session, { page: 'pg_1', kind: 'note', nx: 0.4, ny: 0.4, size: 20, note: 'Printed note' })
session = mark.session
const exception = recordFootingException(session, { page: 'pg_1', detail: 'Difference', tapeId: tape.id, markId: mark.id })
session = exception.session
session = followUpFootingException(session, exception.id, 'PRIVATE-FOLLOW-UP-TEXT', 'AB').session
assert.ok(JSON.stringify(toExportSpec(session, '/x.pdf', { embedSession: true })).includes('PRIVATE-FOLLOW-UP-TEXT'),
  'the fixture really does hold a private follow-up in the editable session')
{
  const token = 'c'.repeat(64)
  const built = toRecipientPreviewBinder(session, { pageCounts: false, includeVariance: false, bookmarkIndexPreviewId: token })
  const { output, ...written } = toExportSpec(session, '/x.pdf',
    { flatten: true, embedSession: false, pageCounts: false, includeVariance: false, bookmarkIndexPreviewId: token })
  assert.equal(output, '/x.pdf')
  assert.deepEqual(built, written, 'the preview is the real flattened export minus its destination')
  for (const key of ['output', 'session', 'output_guard']) assert.ok(!(key in built), key)
  assert.equal(built.flatten, true)
  assert.equal(built.bookmark_index_preview_id, token)
  assert.ok(!JSON.stringify(built).includes('PRIVATE-FOLLOW-UP-TEXT'), 'private follow-ups never reach the preview request')
  assert.ok(JSON.stringify(built).includes('Printed note'), 'printed marks do')
  assert.ok(parseRecipientPagePreviewRequest({ binder: built, page: 3 }), 'the desktop request accepts the real spec')
  assert.ok(!('bookmark_index_preview_id' in toRecipientPreviewBinder(session)), 'no token unless the index was reviewed and chosen')
  const { output: _destination, ...defaults } = toExportSpec(session, '/x.pdf', { flatten: true, embedSession: false })
  assert.deepEqual(toRecipientPreviewBinder(session), defaults, 'page counts and variance default exactly as the real export does')
  assert.throws(() => toRecipientPreviewBinder(session, { bookmarkIndexPreviewId: 'bad' }))
}

// ---------------------------------------------------------------- controller

function deferred() {
  let resolve, reject
  const promise = new Promise((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}
const settle = () => new Promise((resolve) => setTimeout(resolve, 0))
const TOKEN = 'd'.repeat(64)
const sourceFor = (over = {}) => ({
  binderPages: 2, indexPages: 1, currentPage: () => 2,
  buildBinder: () => binder({ bookmark_index_preview_id: TOKEN }), ...over
})
const replyFor = (page, over = {}) => ({
  ok: true, preview: result({ page, page_kind: page <= 2 ? 'binder' : 'index', ...over })
})
{
  let loads = 0
  const controller = createRecipientPreviewController(sourceFor(), async () => { loads++; return replyFor(1) })
  await settle()
  assert.equal(loads, 0, 'nothing is fetched until a person asks')
  assert.equal(controller.getState().status, 'idle')
}
{
  const pending = []
  const requests = []
  const controller = createRecipientPreviewController(sourceFor(), (request) => {
    requests.push(request); const call = deferred(); pending.push(call); return call.promise
  })
  controller.showCurrent()
  assert.deepEqual(controller.getState(), { status: 'loading', page: 2 }, 'the current physical page')
  assert.equal(requests[0].page, 2)
  assert.equal(requests[0].binder.flatten, true)
  controller.show(3)
  controller.show(1)
  assert.equal(requests.length, 1, 'one rebuild at a time, however fast the clicks')
  pending[0].resolve(replyFor(2))
  await settle()
  assert.equal(controller.getState().status, 'ready')
  assert.equal(controller.getState().preview.page, 2)
  controller.show(3)
  assert.deepEqual(controller.getState(), { status: 'loading', page: 3 }, 'no earlier picture while the next page loads')
  pending[1].resolve(replyFor(3))
  await settle()
  const ready = controller.getState()
  assert.equal(ready.status, 'ready')
  assert.equal(ready.preview.page_kind, 'index', 'an appended index page can be reached')
  controller.show(0); controller.show(4); controller.show(1.5); controller.show(Number.NaN)
  assert.equal(requests.length, 2, 'out-of-range pages never start a rebuild')
  assert.equal(controller.getState(), ready)
}
{
  // Late resolves and rejections after the dialog closes or the choices change.
  const pending = []
  const controller = createRecipientPreviewController(sourceFor(), () => { const call = deferred(); pending.push(call); return call.promise })
  const seen = []
  controller.subscribe(() => seen.push(controller.getState().status))
  controller.show(1)
  controller.invalidate()
  assert.equal(controller.getState().status, 'idle')
  pending[0].resolve(replyFor(1))
  await settle()
  assert.equal(controller.getState().status, 'idle', 'a late result after close is dropped')
  controller.show(1)
  controller.invalidate()
  pending[1].reject(new Error('/private/path'))
  await settle()
  assert.equal(controller.getState().status, 'idle', 'a late rejection after close is dropped')
  controller.show(1)
  controller.invalidate()
  controller.show(2)
  pending[2].resolve(replyFor(1))
  await settle()
  assert.deepEqual(controller.getState(), { status: 'loading', page: 2 }, 'a superseded reply cannot answer the newer request')
  pending[3].resolve(replyFor(2))
  await settle()
  assert.equal(controller.getState().preview.page, 2)
  assert.ok(!seen.includes('failed'))
}
{
  // Failures are fixed messages; nothing from the engine or an error is displayed.
  const run = async (load, source = sourceFor()) => {
    const controller = createRecipientPreviewController(source, load)
    controller.show(1)
    await settle()
    return controller.getState()
  }
  const leak = 'Traceback /Users/someone/Client Smith/return.pdf'
  let state = await run(async () => { throw new Error(leak) })
  assert.deepEqual(state, { status: 'failed', page: 1, message: RECIPIENT_PREVIEW_MESSAGES.unavailable })
  state = await run(async () => ({ ok: false, code: 'unauthorized', error: leak }))
  assert.equal(state.message, RECIPIENT_PREVIEW_MESSAGES.unauthorized)
  state = await run(async () => ({ ok: false, code: leak }))
  assert.equal(state.message, RECIPIENT_PREVIEW_MESSAGES.unavailable, 'an unknown code is not displayed')
  state = await run(async () => ({ ok: false, code: 'busy' }))
  assert.equal(state.message, RECIPIENT_PREVIEW_MESSAGES.busy)
  state = await run(async () => undefined)
  assert.equal(state.message, RECIPIENT_PREVIEW_MESSAGES['invalid-result'])
  state = await run(async () => replyFor(2))
  assert.equal(state.message, RECIPIENT_PREVIEW_MESSAGES['invalid-result'], 'another page is not displayed as this one')
  state = await run(async () => replyFor(1, { index_page_count: 2, page_count: 4 }))
  assert.equal(state.message, RECIPIENT_PREVIEW_MESSAGES['invalid-result'], 'counts must agree with the reviewed index')
  state = await run(async () => ({ ok: true, preview: { ...result(), png_base64: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=' } }))
  assert.equal(state.message, RECIPIENT_PREVIEW_MESSAGES['invalid-result'], 'no arbitrary MIME type')
  for (const message of Object.values(RECIPIENT_PREVIEW_MESSAGES)) assert.ok(!message.includes('—'))
  let loads = 0
  state = await run(async () => { loads++; return replyFor(1) }, sourceFor({ buildBinder() { throw new Error('/private/graphic') } }))
  assert.deepEqual(state, { status: 'failed', page: 1, message: RECIPIENT_PREVIEW_MESSAGES['invalid-request'] })
  assert.equal(loads, 0, 'a spec that cannot be built is never sent')
  // Without an index in the choice, a reply that carries index pages is refused.
  state = await run(async () => replyFor(1), sourceFor({ indexPages: 0, buildBinder: () => binder() }))
  assert.equal(state.message, RECIPIENT_PREVIEW_MESSAGES['invalid-result'])
  state = await run(async () => ({ ok: true, preview: result({ index_page_count: 0, page_count: 2 }) }),
    sourceFor({ indexPages: 0, buildBinder: () => binder() }))
  assert.equal(state.status, 'ready')
}
{
  const requests = []
  const controller = createRecipientPreviewController(sourceFor({ currentPage: () => 99 }),
    async (request) => { requests.push(request.page); return replyFor(request.page) })
  controller.showCurrent()
  await settle()
  assert.deepEqual(requests, [3], 'the current page is kept inside the outgoing copy')
}

// ------------------------------------------------------------ dialog markup

const snapshot = reviewSnapshot(session)
let built = 0
const dialog = (extra = {}) => renderToStaticMarkup(createElement(SendOutPreflight, {
  snapshot, confirmAnyway: false, onArmAnyway() {}, onReview() {}, onContinue() {}, onClose() {}, ...extra
}))
const without = dialog()
assert.ok(!without.includes('Recipient page preview'), 'the section needs a source')
const withPreview = dialog({
  recipientPreview: { ...sourceFor(), buildBinder() { built++; return binder() } }
})
assert.ok(withPreview.includes('aria-label="Recipient page preview"'))
assert.ok(withPreview.includes('Preview current page'))
assert.ok(withPreview.includes('Continue to save') || withPreview.includes('Send anyway'),
  'sending without viewing a page stays available')
assert.ok(!withPreview.includes('<img') && !withPreview.includes('Go to page'), 'no picture or page controls before a request')
assert.equal(built, 0, 'rendering the dialog never builds the outgoing spec')
assert.ok(without.includes(`${exception.id}: Difference`), 'the existing preflight is unchanged')
assert.ok(without.includes('role="dialog"') && without.includes('aria-modal="true"'), 'still a modal dialog')
assert.match(without, /<section[^>]*class="preflight"[^>]*tabindex="-1"/, 'the dialog itself can hold focus')
assert.match(without, /<h2 tabindex="-1">/, 'the heading can take focus on entry')
assert.ok(renderToStaticMarkup(createElement(SaveMenu, { onSave() {}, onSendOut() {}, disabled: false, saveHint: '', sendHint: '' }))
  .includes('data-send-out-trigger'), 'the menu caret names itself as the send-out affordance')
assert.match(readFileSync(new URL('../src/renderer/src/App.tsx', import.meta.url), 'utf8'),
  /<button type="button" data-send-out-trigger="" aria-expanded=\{touchToolsOpen\}/,
  'the compact layout names its visible send-out affordance')

// ------------------------------------------------------- first index page
{
  const FIRST = 3
  assert.equal(firstIndexPageAvailable({ status: 'idle' }, FIRST), true)
  assert.equal(firstIndexPageAvailable({ status: 'loading', page: 1 }, FIRST), false, 'not while a request runs')
  assert.equal(firstIndexPageAvailable({ status: 'ready', page: 1, preview: result() }, FIRST), true)
  assert.equal(firstIndexPageAvailable({ status: 'ready', page: FIRST, preview: result({ page: FIRST }) }, FIRST), false,
    'not when its picture is already shown')
  assert.equal(firstIndexPageAvailable({ status: 'failed', page: FIRST, message: 'x' }, FIRST), true,
    'a failed request for that page can be retried')
  assert.equal(firstIndexPageAvailable({ status: 'ready', page: 1, preview: result() }, null), false, 'no index, no control')
  // The guarded click: the engine is only asked when the control is available.
  const requests = []
  const controller = createRecipientPreviewController(sourceFor(), async (request) => {
    requests.push(request.page); return replyFor(request.page)
  })
  const click = () => { if (firstIndexPageAvailable(controller.getState(), FIRST)) controller.show(FIRST) }
  click(); await settle(); click(); click(); await settle()
  assert.deepEqual(requests, [FIRST], 'clicking while already on the first index page does not rebuild the copy')
  controller.show(1); await settle(); click(); await settle()
  assert.deepEqual(requests, [FIRST, 1, FIRST], 'it works again from another page')
  let fail = true
  const flaky = createRecipientPreviewController(sourceFor(), async (request) => {
    requests.push(`flaky ${request.page}`)
    return fail ? { ok: false, code: 'busy' } : replyFor(request.page)
  })
  const flakyClick = () => { if (firstIndexPageAvailable(flaky.getState(), FIRST)) flaky.show(FIRST) }
  flakyClick(); await settle()
  assert.equal(flaky.getState().status, 'failed')
  fail = false; flakyClick(); await settle()
  assert.equal(flaky.getState().status, 'ready', 'a failed first index page request can be retried')
}

// ------------------------------------------------------- dialog keyboard
{
  let focused = null
  const element = (name, over = {}) => ({
    name, tabIndex: 0, disabled: false, hidden: false, inert: false,
    matches(selector) { return selector === ':disabled' && this.disabled },
    closest() { return this.inert || this.hidden ? {} : null },
    getClientRects() { return this.hidden ? [] : [{}] },
    focus() { focused = this },
    ...over
  })
  const heading = element('heading', { tabIndex: -1 })
  const preview = element('preview')
  const viewer = element('viewer')
  const nextPage = element('next', { hidden: true })
  const cancel = element('cancel')
  const review = element('review')
  const parts = [heading, preview, nextPage, viewer, cancel, review]
  const root = { querySelectorAll: () => parts, focus() { focused = root } }
  const stops = () => tabStopsWithin(root).map((item) => item.name)
  assert.deepEqual(stops(), ['preview', 'viewer', 'cancel', 'review'],
    'only enabled, rendered, tabbable controls, including the scrollable preview')
  nextPage.hidden = false
  assert.deepEqual(stops(), ['preview', 'next', 'viewer', 'cancel', 'review'], 'a control that appears joins the cycle')
  review.disabled = true
  assert.deepEqual(stops(), ['preview', 'next', 'viewer', 'cancel'], 'a control that is disabled leaves it')
  review.disabled = false

  let closed = 0
  const press = (key, active, over = {}) => {
    const event = { key, shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, isComposing: false, ...over,
      prevented: false, stopped: false,
      preventDefault() { this.prevented = true }, stopPropagation() { this.stopped = true } }
    focused = null
    dialogKeyHandler({ root, active: () => active, onEscape: () => { closed++ } })(event)
    return { event, focused }
  }
  let outcome = press('Tab', review)
  assert.ok(outcome.event.prevented && outcome.focused === preview, 'Tab on the last button wraps to the first control')
  outcome = press('Tab', preview, { shiftKey: true })
  assert.ok(outcome.event.prevented && outcome.focused === review, 'Shift+Tab on the first control wraps to the last')
  outcome = press('Tab', viewer)
  assert.ok(!outcome.event.prevented && outcome.focused === null, 'Tab inside the cycle is left to the browser')
  assert.ok(outcome.event.stopped, 'and never reaches the page behind')
  outcome = press('Tab', heading)
  assert.ok(outcome.event.prevented && outcome.focused === preview, 'Tab from the heading enters at the first control')
  outcome = press('Tab', heading, { shiftKey: true })
  assert.ok(outcome.event.prevented && outcome.focused === review, 'Shift+Tab from the heading enters at the last control')
  outcome = press('Tab', { name: 'body' })
  assert.ok(outcome.focused === preview, 'focus lost to the page comes back into the dialog')
  outcome = press('Tab', { name: 'toolbar button' }, { shiftKey: true })
  assert.ok(outcome.focused === review, 'focus outside the dialog comes back in from the end')
  review.disabled = true
  outcome = press('Tab', cancel)
  assert.ok(outcome.focused === preview, 'the last enabled control is the end of the cycle')
  review.disabled = false
  outcome = press('Tab', review, { ctrlKey: true })
  assert.ok(!outcome.event.prevented && outcome.event.stopped, 'a modified Tab is not ours to move')

  assert.equal(closed, 0)
  outcome = press('Escape', viewer)
  assert.equal(closed, 1, 'Escape dismisses from the preview')
  assert.ok(outcome.event.prevented && outcome.event.stopped)
  press('Escape', cancel); press('Escape', { name: 'body' })
  assert.equal(closed, 3, 'and from a button or with focus on the page')
  press('Escape', viewer, { isComposing: true })
  assert.equal(closed, 3, 'Escape that ends text composition does not dismiss')

  for (const [key, over] of [['t', {}], ['x', {}], ['Delete', {}], ['Backspace', {}], ['ArrowRight', {}], ['[', {}],
    ['z', { metaKey: true }], ['s', { metaKey: true }], ['e', { ctrlKey: true }], ['f', { metaKey: true }]]) {
    outcome = press(key, preview, over)
    assert.ok(outcome.event.stopped, `${over.metaKey || over.ctrlKey ? 'modified ' : ''}${key} cannot reach the binder shortcuts`)
    assert.ok(!outcome.event.prevented, `${key} keeps its native action in fields and buttons`)
  }
  assert.equal(closed, 3)
  const emptyRoot = { querySelectorAll: () => [], focus() { focused = emptyRoot } }
  focused = null
  dialogKeyHandler({ root: emptyRoot, active: () => null, onEscape() {} })(
    { key: 'Tab', shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, isComposing: false,
      preventDefault() {}, stopPropagation() {} })
  assert.equal(focused, emptyRoot, 'with nothing to tab to, focus stays on the dialog')
}

// ------------------------------------------------------- returning focus
{
  const control = (name, over = {}) => ({
    name, tabIndex: 0, isConnected: true, disabled: false, visible: true,
    matches(selector) { return selector === ':disabled' && this.disabled },
    closest() { return null },
    getClientRects() { return this.visible ? [{}] : [] },
    ...over
  })
  const caret = control('caret')
  const tools = control('tools')
  const gone = control('menu item', { isConnected: false })
  const body = control('body')
  const isBody = (item) => item === body
  assert.equal(focusReturnTarget(caret, [tools]), caret, 'the opener, when it can take focus')
  assert.equal(focusReturnTarget(gone, [caret, tools]), caret, 'an unmounted menu item gives way to the visible affordance')
  assert.equal(focusReturnTarget(null, [caret, tools]), caret, 'no opener at all')
  assert.equal(focusReturnTarget(body, [caret, tools], isBody), caret, 'the page body is not an opener')
  caret.visible = false
  assert.equal(focusReturnTarget(gone, [caret, tools]), tools, 'compact layout: the hidden toolbar caret is skipped')
  assert.equal(focusReturnTarget(caret, [caret, tools]), tools, 'an opener that is no longer visible is skipped')
  tools.disabled = true
  assert.equal(focusReturnTarget(gone, [caret, tools]), null, 'nothing visible and enabled means nothing is focused')
}

console.log('recipient page preview checks passed')
