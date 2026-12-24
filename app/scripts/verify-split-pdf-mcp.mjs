/** Public stdio MCP acceptance for Split PDF (NAV-05 / SP-6). */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out/mcp-server.cjs')

const root = mkdtempSync(path.join(APP, '.split-mcp-verify-'))
const deniedRoot = mkdtempSync(path.join(APP, '.split-mcp-denied-'))
const outDir = path.join(root, 'parts')
const outDir2 = path.join(root, 'parts2')
const handoffFile = path.join(root, 'split-handoffs.json')
mkdirSync(outDir)
mkdirSync(outDir2)
const access = isolatedAgentAccess(root, [root])
const sha = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')

let client
try {
  const src = path.join(root, 'report.pdf')
  const outside = path.join(deniedRoot, 'outside.pdf')
  const binder = path.join(root, 'binder.pdf')
  const signed = path.join(root, 'signed.pdf')
  const escLink = path.join(root, 'esc.pdf')
  const dangLink = path.join(root, 'dangling.pdf')

  const made = spawnSync(PY, ['-c', `
import sys
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
import pikepdf
from pikepdf import Array, Dictionary, Name, OutlineItem, String
from workpaper_engine.binder import export_binder

src, binder, signed = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
raw = src.with_suffix('.raw.pdf')
c = Canvas(str(raw), pagesize=(612, 792), invariant=1)
for i in range(4):
    c.setFont('Helvetica', 13)
    c.drawString(72, 700, f'MCP Split Page {i + 1}')
    c.showPage()
c.save()
with pikepdf.open(raw) as pdf:
    with pdf.open_outline() as ol:
        ol.root.append(OutlineItem('Alpha', Array([pdf.pages[0].obj, Name('/Fit')])))
        ol.root.append(OutlineItem('Beta', Array([pdf.pages[2].obj, Name('/Fit')])))
    pdf.save(src)
with pikepdf.open(src) as pdf:
    sig = pdf.make_indirect(Dictionary(Type=Name('/Sig'), ByteRange=Array([0, 10, 20, 30]), Contents=String(b'\\x00' * 16)))
    pdf.Root[Name('/Perms')] = Dictionary(DocMDP=sig)
    pdf.save(signed)
raw.unlink()

session = {
    'formatVersion': 2,
    'title': 'MCP Binder',
    'sources': [{'id': 's1', 'name': src.name, 'pages': 4}],
    'pages': [{'id': f'pg_{i+1}', 'source': 's1', 'index': i, 'rotate': 0} for i in range(4)],
    'marks': [{'id': 'mk_1', 'page': 'pg_1', 'kind': 'tick', 'nx': 0.7, 'ny': 0.2, 'color': 'green', 'label': 'T'}],
    'tapes': [{'id': 'tp_1', 'page': 'pg_1', 'nx': 0.5, 'ny': 0.5, 'title': 'Total', 'entries': [{'op': '+', 'value': 50.0}]}],
    'bookmarks': [],
}
export_binder({
    'sources': {'s1': str(src)},
    'pages': session['pages'],
    'annotations': [{'kind': 'tick', 'page': 'pg_1', 'nx': 0.7, 'ny': 0.2, 'color': 'green', 'label': 'T'}],
    'bookmarks': [],
    'output': str(binder),
    'session': session,
})
`, src, binder, signed], { cwd: ENGINE, encoding: 'utf-8' })
  assert.equal(made.status, 0, made.stderr)
  copyFileSync(src, outside)
  if (process.platform !== 'win32') {
    symlinkSync(outside, escLink)
    symlinkSync(path.join(deniedRoot, 'nonexistent.pdf'), dangLink)
  }
  const srcBefore = readFileSync(src)
  const srcSha = sha(src)

  client = new Client({ name: 'verify-split-pdf', version: '1.0.0' })
  await client.connect(new StdioClientTransport({
    command: process.execPath,
    args: [SERVER],
    env: {
      ...process.env,
      ...access.env,
      WPT_NO_LIVE: '1',
      WPT_LIVE_ENDPOINT: path.join(root, 'no-live.json'),
      WPT_SPLIT_PDF_HANDOFF_FILE: handoffFile
    }
  }))

  const names = (await client.listTools()).tools.map((t) => t.name)
  for (const name of ['split_pdf_info', 'split_pdf_preview', 'split_pdf_apply', 'split_pdf_handoff_propose', 'split_pdf_handoff_list']) {
    assert(names.includes(name), `missing tool ${name}`)
  }

  async function call(name, args) {
    const reply = await client.callTool({ name, arguments: args })
    const body = (reply.content ?? []).map((p) => p.text ?? '').join('\n')
    return { error: Boolean(reply.isError), body }
  }
  async function denied(name, args, why) {
    const r = await call(name, args)
    assert(r.error, `${name} accepted ${why}: ${r.body}`)
    return r.body
  }
  async function ok(name, args) {
    const r = await call(name, args)
    assert(!r.error, `${name} failed: ${r.body}`)
    return JSON.parse(r.body)
  }

  // Approved-root & symlink refusals
  await denied('split_pdf_info', { path: outside }, 'outside approved root')
  if (process.platform !== 'win32') {
    await denied('split_pdf_info', { path: escLink }, 'escaping symlink')
    await denied('split_pdf_info', { path: dangLink }, 'dangling symlink')
  }
  await denied('split_pdf_info', { path: 'relative/report.pdf' }, 'relative path')
  await denied('split_pdf_info', { path: signed }, 'signed PDF')
  await denied('split_pdf_preview', { path: src, output_dir: deniedRoot, mode: 'bookmarks' }, 'outside output dir')

  if (process.platform !== 'win32') {
    const symDir = path.join(root, 'sym-dir')
    symlinkSync(outDir, symDir)
    await denied('split_pdf_preview', { path: src, output_dir: symDir, mode: 'bookmarks' }, 'symlink output dir')
  }

  // Happy path preview + apply
  const info = await ok('split_pdf_info', { path: src })
  assert.equal(info.result.page_count, 4)
  assert.equal(info.result.has_binder_session, false)

  const prev = await ok('split_pdf_preview', { path: src, output_dir: outDir, mode: 'bookmarks' })
  assert.equal(prev.result.parts.length, 2)
  assert.equal(readdirSync(outDir).length, 0)

  // Forged previewId & missing user_confirmed
  await denied('split_pdf_apply', { previewId: 'mcpprev_forged', expected_sha256: srcSha, user_confirmed: true }, 'forged previewId')
  await denied('split_pdf_apply', { previewId: prev.previewId, expected_sha256: srcSha, user_confirmed: false }, 'user_confirmed false')

  // Apply succeeds once, replay refused
  const applied = await ok('split_pdf_apply', { previewId: prev.previewId, expected_sha256: srcSha, user_confirmed: true })
  assert.equal(applied.result.outputs.length, 2)
  assert.equal(readdirSync(outDir).length, 2)
  assert(readFileSync(src).equals(srcBefore), 'source PDF was modified')
  await denied('split_pdf_apply', { previewId: prev.previewId, expected_sha256: srcSha, user_confirmed: true }, 'reused previewId')

  // Source changed after preview refused
  const changeable = path.join(root, 'mutable.pdf')
  copyFileSync(src, changeable)
  const chSha = sha(changeable)
  const chPrev = await ok('split_pdf_preview', { path: changeable, output_dir: outDir2, mode: 'every_n', pages_per_part: 2 })
  writeFileSync(changeable, Buffer.concat([readFileSync(changeable), Buffer.from('\n% changed\n')]))
  await denied('split_pdf_apply', { previewId: chPrev.previewId, expected_sha256: chSha, user_confirmed: true }, 'changed source')
  assert.equal(readdirSync(outDir2).length, 0)

  // Binder self-approval refused on direct MCP apply -> must use handoff
  const bPrev = await ok('split_pdf_preview', { path: binder, output_dir: outDir2, mode: 'every_n', pages_per_part: 2 })
  assert.equal(bPrev.result.will_strip_binder_session, true)
  const bRefusal = await denied('split_pdf_apply', { previewId: bPrev.previewId, expected_sha256: sha(binder), user_confirmed: true }, 'direct MCP binder strip')
  assert.match(bRefusal, /desktop app/i)
  assert.equal(readdirSync(outDir2).length, 0)

  // Handoff propose + list succeeds
  const prop = await ok('split_pdf_handoff_propose', {
    path: binder,
    output_dir: outDir2,
    mode: 'every_n',
    pages_per_part: 2,
    reason: 'Needs human approval to split binder'
  })
  assert.equal(prop.will_strip_binder_session, true)
  assert.equal(prop.status, 'pending')
  const listed = await ok('split_pdf_handoff_list', {})
  assert(listed.items.some((it) => it.id === prop.handoffId && it.status === 'pending'))
  assert.equal(existsSync(handoffFile), true)

  console.log('PASS verify-split-pdf-mcp: all checks passed')
} finally {
  if (client) await client.close().catch(() => {})
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
