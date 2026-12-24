/**
 * Tapes and text notes stay whole on the page: the screen's layout against the
 * engine's own, the two layers as rendered, and the agent tools that place them.
 * Synthetic data only.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'
import { centerOnPage, helveticaWidths, noteLayout } from '../src/renderer/src/mark-layout'
import { ShapeLayer } from '../src/renderer/src/components/ShapeLayer'
import { TapeLayer } from '../src/renderer/src/components/TapeLayer'
import { tapeLines, tapeSize } from '../src/renderer/src/session'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = process.env.WPT_BUILD_PYTHON ??
  path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')

function python(code, args = [], input) {
  const run = spawnSync(PY, ['-c', code, ...args], { cwd: ENGINE, input, encoding: 'utf8', timeout: 60_000,
    env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' } })
  assert.equal(run.status, 0, String(run.error ?? run.stderr))
  return run.stdout
}

// 1. The same layout as the engine.
const LETTER = [612, 792]
const NOTE = 'Agreed to the prior year file, no exceptions. Recomputed the balance. Total 1,234,567.89'
const notes = [
  ['fits as drawn', NOTE, [.2, .3, .8, .5]],
  ['grows down', NOTE, [.2, .3, .45, .33]],
  ['drawn right to left', NOTE, [.45, .33, .2, .3]],
  ['moves up from the bottom edge', NOTE, [.7, .96, .99, .99]],
  ['too narrow for one letter', NOTE, [.5, .5, .505, .52]],
  ['too narrow at the right edge', NOTE, [.995, .5, 1, .52]],
  ['a long unbroken word', 'Reference' + 'ABCDEFGHIJ'.repeat(12), [.2, .3, .4, .35]],
  ['blank lines and tabs', '\n First\tline\r\n\r\n  Second   line \rThird\n\n', [.2, .3, .3, .31]],
  ['characters the font lacks', 'Tied \u2713 \u{1f600} caf\u00e9 \u20ac5 \u201cquoted\u201d \u2014 \u0081 end', [.2, .3, .3, .31]],
  ['taller than the page', 'Line\n'.repeat(80) + 'Last', [.2, .2, .4, .3]],
  ['empty', ' \n ', [.2, .3, .4, .35]]
].map(([name, text, box]) => ({ name, text, box, page: LETTER }))
let seed = 20261224
const random = () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648
const words = ['a', 'Total', '1,234.56', 'reconciled', 'to', 'the', 'W\u2013W', '\u2713', '', 'statement\nper']
for (let i = 0; i < 300; i++) {
  notes.push({
    name: `generated ${i}`,
    text: Array.from({ length: Math.floor(random() * 90) }, () => words[Math.floor(random() * words.length)]).join(' '),
    box: [random(), random(), random(), random()],
    page: [200 + random() * 1000, 200 + random() * 1000]
  })
}
const centers = Array.from({ length: 200 }, () => ({
  at: [random(), random()], size: [random() * 700, random() * 700], page: [200 + random() * 800, 200 + random() * 800]
}))
const engine = JSON.parse(python(`
import json, sys
from types import SimpleNamespace
from workpaper_engine.geometry import center_on_page
from workpaper_engine.shapes import helvetica_widths, note_exceeds_page, note_layout
data = json.load(sys.stdin)
def page(size): return SimpleNamespace(display_size=tuple(size))
print(json.dumps({
    "widths": helvetica_widths(),
    "notes": [[*note_layout(n["text"], *n["box"], *n["page"]),
               note_exceeds_page(page(n["page"]), {"text": n["text"], **dict(zip(("nx", "ny", "nx2", "ny2"), n["box"]))})]
              for n in data["notes"]],
    "centers": [center_on_page(page(c["page"]), *c["at"], *c["size"]) for c in data["centers"]],
}))
`, [], JSON.stringify({ notes, centers })))
assert.deepEqual(helveticaWidths(), engine.widths, 'the width table is the engine\'s')
const near = (a, b, why) => assert.ok(Math.abs(a - b) < 1e-9, `${why}: ${a} against ${b}`)
notes.forEach((note, i) => {
  const mine = noteLayout(note.text, ...note.box, ...note.page)
  const [box, lines, exceeds] = engine.notes[i]
  assert.deepEqual(mine.lines, lines, `${note.name}: lines`)
  ;[mine.x0, mine.y0, mine.x1, mine.y1].forEach((value, k) => near(value, box[k], `${note.name}: corner ${k}`))
  assert.equal(mine.fitsPage, !exceeds, `${note.name}: fits the page`)
})
assert.equal(engine.notes[4][2], false, 'a narrow note widens instead of being refused')
assert.equal(engine.notes[9][2], true, 'a note taller than the page does not fit')
centers.forEach((c, i) => {
  const mine = centerOnPage(...c.at, ...c.size, ...c.page)
  near(mine.nx, engine.centers[i][0], 'center across')
  near(mine.ny, engine.centers[i][1], 'center down')
})

// 2. The tape card, as drawn on a Letter page at 150%.
const scale = 1.5
const nothing = () => {}
const tape = { id: 'tp_1', page: 'pg_1', nx: .99, ny: .5, created: '', author: '',
  entries: [{ value: 98765.43, op: '+' }, { value: 1234.57, op: '+' }] }
const drawTape = (item, extra = {}) => renderToStaticMarkup(createElement(TapeLayer, {
  tapes: [item], width: 612 * scale, height: 792 * scale, scale, activeId: null, armed: null, buffer: '',
  pendingOp: '+', onActivate: nothing, onKey: nothing, onBeginMove: () => Symbol('drag'), onMove: nothing,
  onEndMove: nothing, onBeginTitle: nothing, onTitle: nothing, onEndTitle: nothing, onDelete: nothing,
  onJumpSource: nothing, ...extra
}))
const number = (style, key) => Number(new RegExp(`(?:^|;)${key}:([\\d.]+)`).exec(style)?.[1])
function card(html) {
  const style = /role="group"[^>]*style="([^"]*)"/.exec(html)?.[1] ?? ''
  const [left, top, w, h] = [number(style, 'left') / 100, number(style, 'top') / 100,
    number(style, 'width') / scale, number(style, 'height') / scale]
  for (const value of [left, top, w, h]) assert.ok(Number.isFinite(value), style)
  return { nx: left, ny: top, w, h, x0: left * 612 - w / 2, x1: left * 612 + w / 2, y0: top * 792 - h / 2, y1: top * 792 + h / 2 }
}
const inside = (c) => c.x0 >= -1e-6 && c.y0 >= -1e-6 && c.x1 <= 612 + 1e-6 && c.y1 <= 792 + 1e-6
for (const [nx, ny] of [[.99, .5], [.01, .5], [.5, 0], [.5, 1], [1, 1]]) {
  const item = { ...tape, nx, ny }
  const resting = card(drawTape(item))
  const size = tapeSize(item)
  near(resting.w, size.w, 'card width is the exported width')
  near(resting.h, size.h, 'card height is the exported height')
  assert.ok(inside(resting), `resting card at ${nx}, ${ny}`)
  const keying = card(drawTape(item, { activeId: 'tp_1', buffer: '500000000.25' }))
  assert.ok(keying.w > resting.w && keying.h > resting.h && inside(keying), `card being keyed at ${nx}, ${ny}`)
}
const settled = card(drawTape({ ...tape, nx: .4, ny: .6 }))
assert.deepEqual([settled.nx, settled.ny], [.4, .6], 'a tape that fits is not moved')
const source = { page: 'pg_1', text: '100,500.00' }
const footed = { ...tape, footing: { expectedCents: 10050000, toleranceCents: 0, statedSource: source } }
const footedHtml = drawTape(footed)
for (const row of tapeLines(footed)) assert.ok(footedHtml.includes(row), `the card shows "${row}"`)
assert.ok(footedHtml.includes('Stated total') && footedHtml.includes('Variance'))

// 3. A text note as drawn.
const note = { id: 'sh_1', page: 'pg_1', kind: 'textbox', nx: .2, ny: .3, nx2: .45, ny2: .33, color: 'red', width: 1.5, text: NOTE }
const drawNote = (item, selectedId = null) => renderToStaticMarkup(createElement(ShapeLayer, {
  shapes: [item], width: 612 * scale, height: 792 * scale, scale, armed: null, color: 'red', selectedId,
  onDraw: nothing, onSelect: nothing, onMove: nothing, onResize: nothing, onText: nothing
}))
const shown = (html) => /class="shape-lines"[^>]*>([^<]*)</.exec(html)?.[1]
const rested = drawNote(note)
const layout = noteLayout(NOTE, .2, .3, .45, .33, ...LETTER)
assert.equal(shown(rested), layout.lines.join('\n'), 'a note at rest shows the exported lines')
const cardRect = /fill="#ffffff"/.exec(rested) && [...rested.matchAll(/<rect ([^>]*)>/g)].map((m) => m[1]).find((a) => a.includes('#ffffff'))
near(Number(/ height="([\d.]+)"/.exec(cardRect)[1]) / scale / 792, layout.y1 - layout.y0, 'the card grew with the words')
assert.ok(shown(drawNote({ ...note, text: 'Tied \u2713' })).includes('[U+2713]'), 'a character the font lacks shows as it prints')
const editing = drawNote(note, 'sh_1')
assert.equal(shown(editing), undefined, 'the note being edited shows only its field')
assert.match(editing, /<textarea[^>]*is-editing[^>]*opacity:1/)
assert.equal((editing.match(/class="shape-handle"/g) ?? []).length, 4)
assert.ok(editing.includes(`y="${layout.y1 * 792 * scale - 5}"`), 'the handles sit on the drawn box')
const moved = drawNote({ ...note, text: 'Short', ny2: .4 })
assert.equal(shown(moved), 'Short')

// 4. The agent tools.
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-marks-'))
let client
try {
  const pdf = path.join(root, 'source.pdf')
  python(`
import sys
from reportlab.pdfgen.canvas import Canvas
c = Canvas(sys.argv[1], pagesize=(612, 792), invariant=1)
c.drawString(72, 700, 'Synthetic source')
c.save()
`, [pdf])
  client = new Client({ name: 'verify-marks-on-page', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [path.join(APP, 'out/mcp-server.cjs')],
    env: { ...process.env, ...isolatedAgentAccess(root, [root]).env, WPT_NO_LIVE: '1' } }))
  const call = async (name, args = {}) => {
    const reply = await client.callTool({ name, arguments: args })
    return { error: !!reply.isError, body: (reply.content ?? []).map((part) => part.text ?? '').join('\n') }
  }
  const ok = async (name, args) => {
    const reply = await call(name, args)
    assert.ok(!reply.error, `${name}: ${reply.body}`)
    return reply.body
  }
  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [pdf] })
  const pageId = (await ok('binder_status')).match(/\bpg_\d+\b/)[0]
  const before = await ok('binder_annotations')
  const longTape = await call('binder_add_tape', { pageId, nx: .5, ny: .5, entries: new Array(90).fill(10) })
  assert.ok(longTape.error && /larger than the page/.test(longTape.body), longTape.body)
  const longFoot = await call('binder_foot', { pageId, label: 'Long column', amounts: new Array(90).fill('10.00'),
    expectedTotal: '900.00', nx: .5, ny: .5 })
  assert.ok(longFoot.error && /larger than the page/.test(longFoot.body), longFoot.body)
  const longNote = await call('binder_draw', { pageId, kind: 'textbox', nx: .2, ny: .2, nx2: .5, ny2: .4, text: 'x\n'.repeat(90) + 'x' })
  assert.ok(longNote.error && /more words than the page can hold/.test(longNote.body), longNote.body)
  assert.equal(await ok('binder_annotations'), before, 'a refusal changes nothing')
  await ok('binder_draw', { pageId, kind: 'textbox', nx: .2, ny: .2, nx2: .3, ny2: .21, text: NOTE })
  await ok('binder_foot', { pageId, label: 'Edge column', amounts: ['600.00', '400.00'], expectedTotal: '1000.00', nx: .99, ny: .99 })
  const size = tapeSize({ ...tape, title: 'Edge column', entries: [{ value: 600, op: '+' }, { value: 400, op: '+' }],
    footing: { expectedCents: 100000, toleranceCents: 0 } })
  const at = centerOnPage(.99, .99, size.w, size.h, ...LETTER)
  const stamp = (await ok('binder_annotations')).split('\n').find((line) => line.includes('"F"'))
  const [, sx, sy] = /\(([\d.]+), ([\d.]+)\)/.exec(stamp)
  assert.equal(sx, at.nx.toFixed(3), 'the footing stamp sits over the tape as drawn')
  assert.equal(sy, (at.ny - (size.h / 2 + 14) / 792).toFixed(3), 'and just above it')
} finally {
  await client?.close()
  rmSync(root, { recursive: true, force: true })
}
console.log(`marks on page: passed (${notes.length} notes and ${centers.length} centers match the engine)`)
