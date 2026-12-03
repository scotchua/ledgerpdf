/** Public, headless MCP acceptance for copying explicitly selected PDF pages. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { chmodSync, copyFileSync, existsSync, mkdtempSync, readFileSync,
  readdirSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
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
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-extract-pages-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-extract-denied-'))
const access = isolatedAgentAccess(root, [root])
const source = path.join(root, 'four-pages.pdf')
const outside = path.join(deniedRoot, 'four-pages.pdf')
const overPages = path.join(root, 'over-500-pages.pdf')
const output = path.join(root, 'selected.pdf')
const gateEngine = path.join(root, 'delayed-engine.py')
const sha = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')
let client
try {
  const made = spawnSync(PY, ['-c', `
from reportlab.pdfgen.canvas import Canvas
import pikepdf, sys
from workpaper_engine.page_labels import write_page_labels
path = sys.argv[1]
c = Canvas(path, pagesize=(612,792), invariant=1)
for n, title in enumerate(['First page 1','Second page 2','Third page 3','Fourth page 4'], 1):
    c.setFont('Helvetica', 16)
    c.drawString(72,700,title)
    c.bookmarkPage(f'p{n}')
    c.addOutlineEntry(title, f'p{n}', level=0)
    if n == 1:
        c.linkRect('Link to omitted page', 'p3', (400,700,500,725), relative=0)
    c.showPage()
c.save()
with pikepdf.open(path) as pdf:
    write_page_labels(pdf, ['i', '重複', '重複', 'WP-0007'])
    pdf.pages[3].Rotate = 90
    pdf.save(path + '.labeled')
import os
os.replace(path + '.labeled', path)
with pikepdf.new() as too_big:
    for _ in range(501): too_big.add_blank_page()
    too_big.save(sys.argv[2])
`, source, overPages], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(made.status, 0, made.stderr)
  copyFileSync(source, outside)
  const original = readFileSync(source)
  if (process.platform !== 'win32') {
    writeFileSync(gateEngine, `#!${PY}\n` + `
import json, pathlib, subprocess, sys, time
command = json.loads(sys.stdin.read())
if command.get('cmd') == 'extract_apply' and command.get('page_indices') == [1,0]:
    root = pathlib.Path(${JSON.stringify(root)})
    (root/'gate-ready').write_text('ready')
    deadline = time.monotonic() + 15
    while not (root/'gate-go').exists():
        if time.monotonic() > deadline: raise TimeoutError('extract gate not released')
        time.sleep(.02)
reply = subprocess.run([${JSON.stringify(PY)}, *sys.argv[1:]], input=json.dumps(command),
    text=True, capture_output=True)
sys.stdout.write(reply.stdout); sys.stderr.write(reply.stderr); sys.exit(reply.returncode)
`)
    chmodSync(gateEngine, 0o700)
  }
  client = new Client({ name: 'verify-extract-pages', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1',
      WPT_LIVE_ENDPOINT: path.join(root, 'no-live-endpoint.json'),
      ...(process.platform === 'win32' ? {} : { WPT_ENGINE_PYTHON: gateEngine }) } }))
  const names = (await client.listTools()).tools.map((tool) => tool.name)
  for (const name of ['extract_info', 'extract_preview', 'extract_apply']) {
    assert(names.includes(name), `missing ${name}`)
  }
  async function call(name, args) {
    const reply = await client.callTool({ name, arguments: args })
    const body = (reply.content ?? []).map((part) => part.text ?? '').join('\n')
    assert(!/page_png|before_png|after_png|PNG_BASE64|Traceback|\.ledgerpdf-edit-copy-/i.test(body),
      `private render or stage leaked through MCP: ${body}`)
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
    return reply.body
  }
  const binderBefore = (await call('binder_status', {})).body
  await denied('extract_info', { path: outside }, 'source outside approved root')
  await denied('extract_info', { path: overPages }, 'source over 500 pages')
  const info = await success('extract_info', { path: source })
  assert.equal(info.source_sha256, sha(source))
  assert.equal(info.page_count, 4)
  assert.deepEqual(info.labels, ['i', '重複', '重複', 'WP-0007'])
  const plan = { path: source, sourceSha256: info.source_sha256, pageNumbers: [4, 2, 1] }
  await denied('extract_preview', { ...plan, path: outside }, 'outside preview source')
  await denied('extract_preview', { ...plan, sourceSha256: '0'.repeat(64) }, 'stale source SHA')
  await denied('extract_preview', { ...plan, pageNumbers: [2, 2] }, 'duplicate physical page')
  await denied('extract_preview', { ...plan, pageNumbers: [0] }, 'zero physical page')
  await denied('extract_preview', { ...plan, pageNumbers: [5] }, 'page beyond source')
  await denied('extract_preview', { ...plan, pageNumbers: Array.from({ length: 101 }, (_, i) => i + 1) },
    'over 100 selected pages')
  const preview = await success('extract_preview', plan)
  assert.deepEqual(preview.page_indices, [3, 1, 0])
  assert.deepEqual(preview.pageNumbers, [4, 2, 1])
  assert.deepEqual(preview.labels, ['WP-0007', '重複', 'i'])
  assert(preview.omitted_bookmarks >= 1 && preview.omitted_links >= 1,
    'omitted bookmark and link counts must reflect page 3')
  assert.equal(typeof preview.preview_id, 'string')
  assert(readFileSync(source).equals(original) && !existsSync(output))
  const apply = { ...plan, previewId: preview.preview_id, output }
  await denied('extract_apply', { ...apply, previewId: 'wrong' }, 'stale preview')
  await denied('extract_apply', { ...apply, pageNumbers: [2, 4, 1] }, 'reordered plan')
  await denied('extract_apply', { ...apply, pageNumbers: [4, 2] }, 'altered plan')
  await denied('extract_apply', { ...apply, path: outside }, 'outside apply source')
  await denied('extract_apply', { ...apply, output: path.join(deniedRoot, 'denied.pdf') }, 'outside output')
  writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
  await denied('extract_apply', apply, 'revoked grant')
  writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
  writeFileSync(source, Buffer.concat([original, Buffer.from('\n% changed source\n')]))
  await denied('extract_apply', apply, 'source changed after preview')
  writeFileSync(source, original)
  assert(!existsSync(output), 'failed plans left an output')
  const collision = path.join(root, 'collision.pdf')
  writeFileSync(collision, 'existing')
  await denied('extract_apply', { ...apply, output: collision }, 'existing destination')
  assert.equal(readFileSync(collision, 'utf8'), 'existing')
  const applied = await success('extract_apply', apply)
  assert.equal(applied.output_path, realpathSync(output))
  assert.equal(applied.output_sha256, sha(output))
  assert.deepEqual(applied.pageNumbers, [4, 2, 1])
  assert.deepEqual(applied.labels, preview.labels)
  assert(readFileSync(source).equals(original), 'source changed during extraction')
  const inspected = spawnSync(PY, ['-c', `
import pikepdf, pypdfium2 as pdfium, sys
from workpaper_engine.page_labels import explicit_page_labels
with pikepdf.open(sys.argv[1]) as pdf:
    assert len(pdf.pages) == 3
    assert [explicit_page_labels(pdf).get(i) for i in range(3)] == ['WP-0007','重複','i']
    assert int(pdf.pages[0].Rotate) == 90
with pdfium.PdfDocument(sys.argv[1]) as pdf:
    assert [pdf.get_page_label(i) for i in range(3)] == ['WP-0007','重複','i']
    text = [pdf[i].get_textpage().get_text_range() for i in range(3)]
    assert 'Fourth page 4' in text[0] and 'Second page 2' in text[1] and 'First page 1' in text[2]
`, output], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(inspected.status, 0, inspected.stderr)
  await denied('extract_apply', apply, 'reused output path')
  if (process.platform !== 'win32') {
    const race = { ...plan, pageNumbers: [2, 1] }
    const racePreview = await success('extract_preview', race)
    const raceOutput = path.join(root, 'revoked-during-run.pdf')
    const pending = call('extract_apply', { ...race, previewId: racePreview.preview_id,
      output: raceOutput })
    for (let n = 0; n < 500 && !existsSync(path.join(root, 'gate-ready')); n++) {
      await new Promise((resolve) => setTimeout(resolve, 20))
    }
    assert(existsSync(path.join(root, 'gate-ready')), 'engine did not reach the controlled grant race')
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
    writeFileSync(path.join(root, 'gate-go'), 'go')
    const revoked = await pending
    assert(revoked.error, `revoked grant published extracted pages: ${revoked.body}`)
    assert(!existsSync(raceOutput))
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
  }
  assert.equal((await call('binder_status', {})).body, binderBefore)
  assert.deepEqual(readdirSync(root).filter((name) => name.startsWith('.ledgerpdf-edit-copy-')), [],
    'a private extraction stage remained')
  console.log('Public extract-pages MCP: ordered labels/pages, omission counts, scopes, atomic publish and revoke race OK')
} finally {
  if (client) await client.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
