/** Public MCP acceptance and independent XLSX readback for the internal register. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { createServer } from 'node:net'
import { createRequire } from 'node:module'
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync,
  statSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { build } from 'esbuild'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out/mcp-server.cjs')
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-exception-register-'))
const source = path.join(root, 'source.pdf')
const endpointFile = path.join(root, 'live-endpoint.json')
const access = isolatedAgentAccess(root, [root])
const hash = bytes => createHash('sha256').update(bytes).digest('hex')
const require = createRequire(import.meta.url)
let client

function python(code, args = []) {
  const run = spawnSync(PY, ['-c', code, ...args], { cwd: ENGINE, encoding: 'utf8',
    env: { ...process.env, PYTHONPATH: ENGINE }, maxBuffer: 4 * 1024 * 1024 })
  assert.equal(run.status, 0, run.stderr || run.stdout)
  return run.stdout.trim()
}

async function call(name, args = {}) {
  const reply = await client.callTool({ name, arguments: args })
  return { error: !!reply.isError,
    body: (reply.content ?? []).map(part => part.text ?? '').join('\n') }
}
async function ok(name, args = {}) {
  const response = await call(name, args)
  assert(!response.error, `${name}: ${response.body}`)
  return response.body
}
async function refused(name, args, why) {
  const response = await call(name, args)
  assert(response.error, `${name} accepted ${why}: ${response.body}`)
  return response.body
}

function preview(body) {
  const parsed = JSON.parse(body)
  assert.equal(parsed.ok, true)
  const result = parsed.result
  assert.match(result.previewId, /^[0-9a-f]{64}$/)
  assert.equal(result.exceptionCount, result.rows.length)
  assert.equal(result.followUpCount, result.rows.reduce((sum, row) => sum + row.followUps.length, 0))
  assert.match(result.warning, /private|internal/i)
  return result
}

function verifyWorkbook(output, expected) {
  const planFile = path.join(root, 'expected-register.json')
  writeFileSync(planFile, JSON.stringify(expected))
  python(`
import json,sys,zipfile,openpyxl
from pathlib import Path
p=Path(sys.argv[1]); expected=json.loads(Path(sys.argv[2]).read_text(encoding='utf-8'))
w=openpyxl.load_workbook(p,read_only=False,data_only=False,keep_links=False)
assert w.sheetnames==['Open exceptions','Follow-ups']
rows=expected['rows']
open_sheet,follow_sheet=w.worksheets
assert open_sheet.max_row==len(rows)+1
assert follow_sheet.max_row==expected['followUpCount']+1
for number,item in enumerate(rows,2):
    cells=[open_sheet.cell(number,column) for column in range(1,12)]
    label=item['pageLabel']
    state='Unavailable' if label is None else 'Blank' if label=='' else 'Saved'
    values=[item['id'],'Open',item['location'].capitalize(),item['pageNumber'],state,
            label,item['detail'],item['created'],item['author'],item['actor'].capitalize(),
            len(item['followUps'])]
    assert [cell.value for cell in cells]==[None if value=='' else value for value in values]
    assert all(cell.data_type!='f' and cell.hyperlink is None for cell in cells)
followups=[(item['id'],i,follow['at'],follow['by'],follow['actor'].capitalize(),follow['reason'])
           for item in rows for i,follow in enumerate(item['followUps'],1)]
for number,values in enumerate(followups,2):
    cells=[follow_sheet.cell(number,column) for column in range(1,7)]
    assert tuple(cell.value for cell in cells)==values
    assert all(cell.data_type=='s' and cell.hyperlink is None for cell in cells if cell.value is not None and isinstance(cell.value,str))
assert any(row[-1].startswith('=') for row in followups)
with zipfile.ZipFile(p) as archive:
    names=archive.namelist()
    assert not any('vbaProject' in name or 'externalLink' in name for name in names)
    assert not any(b'<f' in archive.read(name) or b'<hyperlink' in archive.read(name)
                   for name in names if name.startswith('xl/worksheets/') and name.endswith('.xml'))
    assert not any(b'TargetMode="External"' in archive.read(name)
                   for name in names if name.endswith('.rels'))
    sheet_xml=archive.read('xl/worksheets/sheet1.xml')
    blank_row=next(i for i,row in enumerate(rows,2) if row['pageLabel']=='')
    assert ('<c r="F%d"' % blank_row).encode() in sheet_xml and b't="inlineStr"' in sheet_xml
w.close()
print('independent XLSX rows, blank-label state, literal formula text and no external relationships: PASS')
`, [output, planFile])
}

try {
  python(`
import os,sys,pikepdf
from pikepdf import NumberTree,Dictionary,String
from reportlab.pdfgen.canvas import Canvas
p=sys.argv[1]
c=Canvas(p,pagesize=(612,792),invariant=1)
for i in range(2):
    c.drawString(72,700,f'Synthetic footing source page {i+1}: 250.00')
    c.showPage()
c.save()
with pikepdf.open(p) as pdf:
    labels=NumberTree.new(pdf)
    pdf.Root.PageLabels=labels.obj
    labels[0]=Dictionary(P=String('A'))
    labels[1]=Dictionary(P=String(''))
    pdf.save(p+'.labeled')
os.replace(p+'.labeled',p)
`, [source])
  client = new Client({ name: 'exception-register-acceptance', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1', WPT_LIVE_ENDPOINT: endpointFile } }))
  const toolNames = new Set((await client.listTools()).tools.map(tool => tool.name))
  assert(toolNames.has('binder_exception_register_preview'))
  assert(toolNames.has('binder_export_exception_register'))
  await ok('binder_new')
  await refused('binder_exception_register_preview', {}, 'an empty register')
  await ok('binder_add_pdfs', { paths: [source] })
  const pages = [...(await ok('binder_status')).matchAll(/\bpg_\d+\b/g)].map(match => match[0])
  assert.equal(pages.length, 2)
  const first = await ok('binder_foot', { pageId: pages[0], label: 'January control',
    amounts: ['600.00', '400.00'], expectedTotal: '750.00', nx: .3, ny: .4 })
  assert.match(first, /DOES NOT FOOT/)
  const firstId = (await ok('binder_review_queue')).match(/\bfx_\d+\b/)?.[0]
  assert(firstId)
  await ok('binder_follow_up_footing_exception', { exceptionId: firstId,
    reason: '=SUM(1,2) is a literal private follow-up', by: 'https://example.test/reviewer' })
  await ok('binder_follow_up_footing_exception', { exceptionId: firstId,
    reason: 'Ask preparer for receipt support', by: '@QA' })
  await ok('binder_set_status', { pageId: pages[0], status: 'reviewed' })
  assert.match(await ok('binder_review_queue'), /fx_\d+/)
  const second = await ok('binder_foot', { pageId: pages[1], label: 'Blank-label control',
    amounts: ['100.00', '50.00'], expectedTotal: '125.00', nx: .7, ny: .4 })
  assert.match(second, /DOES NOT FOOT/)
  await ok('binder_delete_pages', { pageIds: [pages[0]] })
  const before = Object.fromEntries(await Promise.all([
    'binder_status', 'binder_history', 'binder_review_queue', 'binder_annotations'
  ].map(async name => [name, await ok(name)])))
  const firstPreview = preview(await ok('binder_exception_register_preview'))
  assert.equal(firstPreview.exceptionCount, 2)
  assert.equal(firstPreview.followUpCount, 2)
  const removed = firstPreview.rows.find(row => row.id === firstId)
  const currentRow = firstPreview.rows.find(row => row.id !== firstId)
  assert.deepEqual([removed?.location, removed?.pageLabel, removed?.pageNumber], ['removed', 'A', 1])
  assert.deepEqual([currentRow?.location, currentRow?.pageLabel, currentRow?.pageNumber], ['current', '', 1])
  assert(firstPreview.rows.every(row => row.actor === 'agent'))
  assert(firstPreview.rows.every(row => row.detail.includes('DOES NOT FOOT')))
  for (const [name, state] of Object.entries(before))
    assert.equal(await ok(name), state, `preview changed ${name}`)

  const stalePath = path.join(root, 'stale.xlsx')
  const secondId = currentRow.id
  await ok('binder_follow_up_footing_exception', { exceptionId: secondId,
    reason: 'Second exception response', by: 'BB' })
  await refused('binder_export_exception_register', { previewId: firstPreview.previewId,
    output: stalePath }, 'a stale preview')
  assert(!existsSync(stalePath))
  const current = preview(await ok('binder_exception_register_preview'))
  assert.notEqual(current.previewId, firstPreview.previewId)
  assert.equal(current.followUpCount, 3)

  const outside = path.join(os.tmpdir(), `wpt-register-outside-${process.pid}.xlsx`)
  await refused('binder_export_exception_register', { previewId: current.previewId,
    output: outside }, 'an unapproved destination')
  assert(!existsSync(outside))
  const collision = path.join(root, 'existing.xlsx')
  writeFileSync(collision, 'sentinel')
  await refused('binder_export_exception_register', { previewId: current.previewId,
    output: collision }, 'an existing destination')
  assert.equal(readFileSync(collision, 'utf8'), 'sentinel')

  if (process.platform !== 'win32') {
    const socketPath = path.join('/tmp', `wpt-register-${process.pid}.sock`)
    const socket = createServer(connection => {
      connection.on('data', () => connection.end('{"ok":true}\n'))
    })
    await new Promise(resolve => socket.listen(socketPath, resolve))
    writeFileSync(endpointFile, JSON.stringify({ socketPath, token: 'synthetic-token' }))
    const livePath = path.join(root, 'live-refused.xlsx')
    try {
      await refused('binder_export_exception_register', { previewId: current.previewId,
        output: livePath }, 'an active live endpoint')
      assert(!existsSync(livePath))
    } finally {
      rmSync(endpointFile, { force: true })
      await new Promise(resolve => socket.close(resolve))
      rmSync(socketPath, { force: true })
    }
  }

  const output = path.join(root, 'internal-exception-register.xlsx')
  const beforeExport = Object.fromEntries(await Promise.all([
    'binder_status', 'binder_history', 'binder_review_queue', 'binder_annotations'
  ].map(async name => [name, await ok(name)])))
  const exported = JSON.parse(await ok('binder_export_exception_register', {
    previewId: current.previewId, output })).result
  assert.equal(exported.output, path.resolve(output).replace(/^\/var\//, '/private/var/'))
  assert.equal(exported.workbookSha256, hash(readFileSync(output)))
  assert.equal(exported.exceptionCount, 2)
  assert.equal(exported.followUpCount, 3)
  assert(!exported.warning)
  assert(!readdirSync(root).some(name => name.startsWith('.ledgerpdf-exception-register-')))
  if (process.platform !== 'win32') assert.equal(statSync(output).mode & 0o777, 0o600)
  verifyWorkbook(output, current)
  const helperBundle = path.join(root, 'exception-workbook-file.cjs')
  await build({ entryPoints: [path.join(APP, 'src/shared/exception-workbook-file.ts')],
    bundle: true, platform: 'node', format: 'cjs', outfile: helperBundle,
    logLevel: 'silent' })
  const { checkedWorkbook, publishWorkbook } = require(helperBundle)
  const workbookBytes = readFileSync(output)
  const nativeShape = { previewId: current.previewId, exceptionCount: 2,
    followUpCount: 3, workbookBase64: workbookBytes.toString('base64'),
    workbookSha256: hash(workbookBytes) }
  const checked = checkedWorkbook(nativeShape, { exceptions: current.rows }, current.previewId)
  assert(checked.bytes.equals(workbookBytes))
  assert.throws(() => checkedWorkbook({ ...nativeShape, workbookSha256: '0'.repeat(64) },
    { exceptions: current.rows }, current.previewId), /hash/)
  assert.throws(() => checkedWorkbook({ ...nativeShape, followUpCount: 2 },
    { exceptions: current.rows }, current.previewId), /match/)
  assert.throws(() => checkedWorkbook({ ...nativeShape, workbookBase64: nativeShape.workbookBase64 + '\n' },
    { exceptions: current.rows }, current.previewId), /encoding|bytes/)
  const revoked = path.join(root, 'helper-revoked.xlsx')
  assert.throws(() => publishWorkbook(revoked, checked, () => { throw new Error('grant revoked') }),
    /grant revoked/)
  assert(!existsSync(revoked))
  const raced = path.join(root, 'helper-race.xlsx')
  assert.throws(() => publishWorkbook(raced, checked, () => writeFileSync(raced, 'sentinel')),
    /overwrite/)
  assert.equal(readFileSync(raced, 'utf8'), 'sentinel')
  assert(!readdirSync(root).some(name => name.startsWith('.ledgerpdf-exception-register-')))
  for (const [name, state] of Object.entries(beforeExport))
    assert.equal(await ok(name), state, `export changed ${name}`)
  await refused('binder_export_exception_register', { previewId: current.previewId,
    output }, 'a repeated publication')
  assert.equal(exported.workbookSha256, hash(readFileSync(output)))
  console.log('PASS public exception register: open $250 finding retained, exact preview, stale/live/grant/collision refusals, private exclusive XLSX, independent literal readback')
} finally {
  if (client) await client.close()
  if (!process.env.WPT_KEEP_TEST_OUTPUT) rmSync(root, { recursive: true, force: true })
  else console.log(`Evidence retained at ${root}`)
}
