/** Public MCP acceptance for source-bound bookmark section extraction. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { copyFileSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out/mcp-server.cjs')
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-extract-section-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-section-denied-'))
const access = isolatedAgentAccess(root, [root])
const source = path.join(root, 'sections.pdf')
const other = path.join(root, 'other-sections.pdf')
const ambiguous = path.join(root, 'ambiguous.pdf')
const none = path.join(root, 'no-bookmarks.pdf')
const large = path.join(root, 'over-100-section.pdf')
const output = path.join(root, 'section-a.pdf')
const outside = path.join(deniedRoot, 'sections.pdf')
const sha = file => createHash('sha256').update(readFileSync(file)).digest('hex')
let client
try {
  const made = spawnSync(PY, ['-c', `
from reportlab.pdfgen.canvas import Canvas
from workpaper_engine.page_labels import write_page_labels
import pikepdf, sys, os
source, ambiguous, none, large = sys.argv[1:]
c = Canvas(source, pagesize=(612, 792), invariant=1)
for n, title in enumerate(['Cover', 'A first', 'A second', 'B first', 'B second'], 1):
    c.setFont('Helvetica', 16)
    c.drawString(72, 700, title)
    c.bookmarkPage('p'+str(n))
    if n == 2:
        c.addOutlineEntry('Schedule', 'p2', level=0)
        c.linkRect('Retained link', 'p3', (340, 690, 470, 725), relative=0)
        c.linkRect('Omitted link', 'p5', (340, 645, 470, 675), relative=0)
    if n == 3:
        c.addOutlineEntry('Detail', 'p3', level=1)
    if n == 4:
        c.addOutlineEntry('Schedule', 'p4', level=0)
    c.showPage()
c.save()
with pikepdf.open(source) as pdf:
    write_page_labels(pdf, ['cover', 'A-1', 'A-2', 'B-1', 'B-2'])
    pdf.pages[2].Rotate = 90
    pdf.save(source+'.labeled')
os.replace(source+'.labeled', source)

c = Canvas(ambiguous, pagesize=(612, 792), invariant=1)
for n in (1,2,3):
    c.drawString(72,700,'Ambiguous page '+str(n))
    c.bookmarkPage('a'+str(n))
    c.showPage()
c.addOutlineEntry('Late', 'a3', level=0)
c.addOutlineEntry('Early', 'a2', level=0)
c.save()
c = Canvas(none, pagesize=(612, 792), invariant=1)
c.drawString(72,700,'No bookmark')
c.save()
c = Canvas(large, pagesize=(612, 792), invariant=1)
for n in range(1, 102):
    c.drawString(72,700,'Large section '+str(n))
    if n == 1:
        c.bookmarkPage('large')
        c.addOutlineEntry('Large', 'large', level=0)
    c.showPage()
c.save()
`, source, ambiguous, none, large], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(made.status, 0, made.stderr || made.stdout)
  copyFileSync(source, outside)
  writeFileSync(other, Buffer.concat([readFileSync(source), Buffer.from('\n% distinct saved source\n')]))
  const original = readFileSync(source)
  client = new Client({ name: 'verify-extract-sections', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath,
    args: [SERVER], env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' } }))
  async function call(name, args) {
    const reply = await client.callTool({ name, arguments: args })
    const body = (reply.content ?? []).map(part => part.text ?? '').join('\n')
    assert(!/page_png|before_png|after_png|PNG_BASE64|Traceback|\.ledgerpdf-edit-copy-/i.test(body),
      `private render or stage leaked: ${body}`)
    return { error: !!reply.isError, body }
  }
  async function success(name, args) {
    const reply = await call(name, args)
    assert(!reply.error, `${name}: ${reply.body}`)
    const parsed = JSON.parse(reply.body)
    assert.equal(parsed.ok, true)
    return parsed.result
  }
  async function denied(name, args, why) {
    const reply = await call(name, args)
    assert(reply.error, `${name} accepted ${why}: ${reply.body}`)
  }

  const binderBefore = (await call('binder_status', {})).body
  await denied('extract_info', { path: outside }, 'unapproved source')
  const info = await success('extract_info', { path: source })
  assert.equal(info.source_sha256, sha(source))
  assert.equal(info.bookmark_sections_status, 'available')
  assert.equal(info.bookmark_sections.length, 2)
  assert.deepEqual(info.bookmark_sections.map(({ title, ordinal, first_page, last_page }) =>
    [title, ordinal, first_page, last_page]),
  [['Schedule', 1, 2, 3], ['Schedule', 2, 4, 5]])
  assert(info.bookmark_sections.every(item => /^[a-f0-9]{64}$/.test(item.section_id)))
  assert.notEqual(info.bookmark_sections[0].section_id, info.bookmark_sections[1].section_id)
  assert.deepEqual((await success('extract_info', { path: source })).bookmark_sections,
    info.bookmark_sections, 'same saved source keeps stable section IDs')
  const otherInfo = await success('extract_info', { path: other })
  assert.equal(otherInfo.bookmark_sections_status, 'available')
  assert.notEqual(otherInfo.bookmark_sections[0].section_id,
    info.bookmark_sections[0].section_id, 'section IDs must bind to source bytes')
  const unclear = await success('extract_info', { path: ambiguous })
  assert.equal(unclear.bookmark_sections_status, 'ambiguous')
  assert.deepEqual(unclear.bookmark_sections ?? [], [])
  const blank = await success('extract_info', { path: none })
  assert.equal(blank.bookmark_sections_status, 'none')
  assert.deepEqual(blank.bookmark_sections ?? [], [])
  const tooLong = await success('extract_info', { path: large })
  assert.equal(tooLong.bookmark_sections_status, 'available')
  assert.equal(tooLong.bookmark_sections[0].last_page, 101)

  const plan = { path: source, sourceSha256: info.source_sha256,
    sectionId: info.bookmark_sections[0].section_id }
  await denied('extract_preview', { ...plan, path: outside }, 'unapproved preview source')
  await denied('extract_preview', { ...plan, sourceSha256: '0'.repeat(64) }, 'stale SHA')
  await denied('extract_preview', { ...plan, sectionId: otherInfo.bookmark_sections[0].section_id },
    'section ID from a different saved source')
  await denied('extract_preview', { ...plan, sectionId: '0'.repeat(64) }, 'invented section')
  await denied('extract_preview', { ...plan, pageNumbers: [2, 3] }, 'both selection modes')
  await denied('extract_preview', { path: source, sourceSha256: info.source_sha256 }, 'no selection')
  await denied('extract_preview', { path: ambiguous, sourceSha256: unclear.source_sha256,
    sectionId: info.bookmark_sections[0].section_id }, 'ambiguous outline')
  await denied('extract_preview', { path: large, sourceSha256: tooLong.source_sha256,
    sectionId: tooLong.bookmark_sections[0].section_id }, 'section over 100 pages')
  const preview = await success('extract_preview', plan)
  assert.deepEqual([preview.page_indices, preview.pageNumbers, preview.labels],
    [[1, 2], [2, 3], ['A-1', 'A-2']])
  assert.deepEqual(preview.selected_section, info.bookmark_sections[0])
  assert(preview.omitted_bookmarks >= 1 && preview.omitted_links >= 1)
  assert(!existsSync(output) && readFileSync(source).equals(original))
  const second = await success('extract_preview', { path: source,
    sourceSha256: info.source_sha256, sectionId: info.bookmark_sections[1].section_id })
  assert.deepEqual(second.pageNumbers, [4, 5])
  assert.deepEqual(second.selected_section, info.bookmark_sections[1])
  const manualPlan = { path: source, sourceSha256: info.source_sha256, pageNumbers: [2, 3] }
  const manualPreview = await success('extract_preview', manualPlan)
  assert.deepEqual(manualPreview.page_indices, preview.page_indices)
  assert.equal(manualPreview.selected_section, undefined)
  assert.notEqual(manualPreview.preview_id, preview.preview_id,
    'same physical pages in manual and section modes need distinct preview tokens')
  const manualReplayOutput = path.join(root, 'manual-replay.pdf')
  const sectionReplayOutput = path.join(root, 'section-replay.pdf')
  await denied('extract_apply', { ...manualPlan, previewId: preview.preview_id,
    output: manualReplayOutput }, 'section preview replayed as manual physical pages')
  await denied('extract_apply', { ...plan, previewId: manualPreview.preview_id,
    output: sectionReplayOutput }, 'manual preview replayed as a section')
  assert(!existsSync(manualReplayOutput) && !existsSync(sectionReplayOutput))

  const apply = { ...plan, previewId: preview.preview_id, output }
  await denied('extract_apply', { ...apply, previewId: '0'.repeat(64) }, 'old preview token')
  await denied('extract_apply', { ...apply, sectionId: info.bookmark_sections[1].section_id },
    'different section with old token')
  await denied('extract_apply', { ...apply, pageNumbers: [2, 3] }, 'both selection modes')
  await denied('extract_apply', { ...apply, output: path.join(deniedRoot, 'denied.pdf') },
    'unapproved output')
  writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
  await denied('extract_apply', apply, 'revoked grant')
  writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
  writeFileSync(source, Buffer.concat([original, Buffer.from('\n% revised source\n')]))
  await denied('extract_apply', apply, 'source changed after preview')
  writeFileSync(source, original)
  const collision = path.join(root, 'collision.pdf')
  writeFileSync(collision, 'existing')
  await denied('extract_apply', { ...apply, output: collision }, 'existing destination')
  assert.equal(readFileSync(collision, 'utf8'), 'existing')
  assert(!existsSync(output))
  const saved = await success('extract_apply', apply)
  assert.deepEqual(saved.pageNumbers, [2, 3])
  assert.deepEqual(saved.selected_section, info.bookmark_sections[0])
  assert.equal(saved.output_sha256, sha(output))
  assert(readFileSync(source).equals(original))
  const inspected = spawnSync(PY, ['-c', `
import pikepdf, pypdfium2 as pdfium, sys
from pikepdf import Name
from workpaper_engine.page_labels import explicit_page_labels
with pikepdf.open(sys.argv[1]) as pdf:
    assert len(pdf.pages) == 2 and pdf.check_pdf_syntax() == []
    assert [explicit_page_labels(pdf).get(i) for i in range(2)] == ['A-1','A-2']
    assert int(pdf.pages[1].Rotate) == 90
    with pdf.open_outline() as outline:
        assert len(outline.root) == 1 and outline.root[0].title == 'Schedule'
    links = [a for a in pdf.pages[0].obj.get('/Annots', [])
             if a.get('/Subtype') == Name.Link and a.get('/Dest')]
    assert len(links) == 1 and links[0].Dest[0] == pdf.pages[1].obj
with pdfium.PdfDocument(sys.argv[1]) as pdf:
    assert [pdf.get_page_label(i) for i in range(2)] == ['A-1','A-2']
    text = [pdf[i].get_textpage().get_text_range() for i in range(2)]
    assert 'A first' in text[0] and 'A second' in text[1]
`, output], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(inspected.status, 0, inspected.stderr || inspected.stdout)
  await denied('extract_apply', apply, 'existing output')
  assert.equal((await call('binder_status', {})).body, binderBefore)
  console.log('Public bookmarked-section extraction: discovery, identity, preview, publication and PDF navigation PASS')
} finally {
  if (client) await client.close().catch(() => {})
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
