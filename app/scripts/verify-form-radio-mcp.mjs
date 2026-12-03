/** Public, headless MCP acceptance for one-page native radio groups. */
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
assert(existsSync(SERVER), 'run npm run build:mcp first')
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-form-radio-'))
const outsideRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-form-radio-denied-'))
const source = path.join(root, 'radio.pdf')
const outside = path.join(outsideRoot, 'radio.pdf')
const single = path.join(root, 'radio-single.pdf')
const batch = path.join(root, 'radio-batch.pdf')
const collision = path.join(root, 'existing.pdf')
const stale = path.join(root, 'stale.pdf')
const sha = file => createHash('sha256').update(readFileSync(file)).digest('hex')
const access = isolatedAgentAccess(root, [root])
let client

function python(code, ...args) {
  const run = spawnSync(PY, ['-c', code, ...args], {
    cwd: ENGINE, encoding: 'utf8', maxBuffer: 4 * 1024 * 1024
  })
  assert.equal(run.status, 0, run.stderr || run.stdout)
  return run.stdout.trim()
}

async function call(name, args) {
  const reply = await client.callTool({ name, arguments: args })
  const body = (reply.content ?? []).map(part => part.text ?? '').join('\n')
  assert(!/page_png|before_png|after_png|PNG_BASE64|Traceback/i.test(body),
    'image data or traceback crossed public MCP text')
  return { error: !!reply.isError, body }
}
async function success(name, args) {
  const reply = await call(name, args)
  assert(!reply.error, `${name}: ${reply.body}`)
  const parsed = JSON.parse(reply.body)
  assert.equal(parsed.ok, true)
  return parsed.result
}
async function denied(name, args, label) {
  const reply = await call(name, args)
  assert(reply.error, `${name} accepted ${label}: ${reply.body}`)
  assert(!reply.body.includes(source) && !reply.body.includes(outside),
    `${name} exposed a source path`)
  return reply.body
}

try {
  python(`
from reportlab.pdfgen.canvas import Canvas
import sys
c=Canvas(sys.argv[1],pagesize=(612,792),invariant=1)
f=c.acroForm
c.drawString(72,740,'Synthetic decision form')
c.drawString(102,656,'Approve')
f.radio(name='Decision',tooltip='Decision',value='A',selected=True,x=72,y=650,
        buttonStyle='circle',forceBorder=True)
c.drawString(102,626,'Reject')
f.radio(name='Decision',tooltip='Decision',value='B',selected=False,x=72,y=620,
        buttonStyle='circle',forceBorder=True)
f.textfield(name='Control',tooltip='Control',x=72,y=560,width=180,height=24,
            value='Keep',forceBorder=True)
c.showPage()
c.drawString(72,740,'Second group')
c.drawString(102,656,'North')
f.radio(name='Region',tooltip='Region',value='N',selected=True,x=72,y=650,
        buttonStyle='circle',forceBorder=True)
c.drawString(102,626,'South')
f.radio(name='Region',tooltip='Region',value='S',selected=False,x=72,y=620,
        buttonStyle='circle',forceBorder=True)
c.save()
`, source)
  copyFileSync(source, outside)
  copyFileSync(source, stale)
  const original = readFileSync(source)
  client = new Client({ name: 'form-radio-acceptance', version: '1' })
  await client.connect(new StdioClientTransport({ command: process.execPath,
    args: [SERVER], env: { ...process.env, ...access.env, WPT_NO_LIVE: '1',
      WPT_LIVE_ENDPOINT: path.join(root, 'no-live-endpoint.json') } }))
  const names = new Set((await client.listTools()).tools.map(tool => tool.name))
  for (const name of ['form_fields', 'form_fill_preview', 'form_fill_apply',
    'form_batch_preview', 'form_batch_apply']) assert(names.has(name))
  const status = (await call('binder_status', {})).body

  await denied('form_fields', { path: outside, pageNumber: 1 }, 'unapproved PDF')
  const first = await success('form_fields', { path: source, pageNumber: 1 })
  const second = await success('form_fields', { path: source, pageNumber: 2 })
  assert.equal(first.source_sha256, sha(source))
  const decision = first.fields.find(field => field.label === 'Decision')
  const region = second.fields.find(field => field.label === 'Region')
  const control = first.fields.find(field => field.label === 'Control')
  assert(decision && region && control)
  assert.equal(decision.kind, 'radio')
  assert.equal(region.kind, 'radio')
  assert.equal(decision.value, 'A')
  assert.equal(region.value, 'N')
  assert.deepEqual(decision.options.map(option => option.value), ['A', 'B'])
  assert.deepEqual(region.options.map(option => option.value), ['N', 'S'])
  assert(decision.options.every(option => typeof option.label === 'string' &&
    option.rect?.length === 4 && option.rect.every(Number.isFinite)))
  assert.equal(control.kind, 'text')
  assert(!('options' in control))
  const base = { path: source, pageNumber: 1, sourceSha256: first.source_sha256,
    fieldId: decision.id }
  await denied('form_fill_preview', { ...base, value: 'S' }, 'wrong group value')
  await denied('form_fill_preview', { ...base, value: 'missing' }, 'invented value')
  await denied('form_fill_preview', { ...base, value: false }, 'wrong value type')
  await denied('form_fill_preview', { ...base, sourceSha256: '0'.repeat(64),
    value: 'B' }, 'stale source')
  const preview = await success('form_fill_preview', { ...base, value: 'B' })
  assert.equal(preview.before, 'A')
  assert.equal(preview.after, 'B')
  assert(!('before_png' in preview) && !('options' in preview))
  const apply = { ...base, value: 'B', previewId: preview.preview_id, output: single }
  await denied('form_fill_apply', { ...apply, previewId: 'wrong' }, 'wrong preview')
  await denied('form_fill_apply', { ...apply, value: 'A' }, 'changed value')
  await denied('form_fill_apply', { ...apply, output: source }, 'source overwrite')
  writeFileSync(collision, 'existing bytes')
  await denied('form_fill_apply', { ...apply, output: collision }, 'existing destination')
  assert.equal(readFileSync(collision, 'utf8'), 'existing bytes')
  await denied('form_fill_apply', { ...apply, output: path.join(outsideRoot, 'new.pdf') },
    'unapproved destination')
  const saved = await success('form_fill_apply', apply)
  assert.equal(saved.output_sha256, sha(single))
  assert.equal(saved.after, 'B')
  assert.equal((await success('form_fields', { path: single, pageNumber: 1 })).fields
    .find(field => field.label === 'Decision')?.value, 'B')
  assert.equal((await success('form_fields', { path: single, pageNumber: 2 })).fields
    .find(field => field.label === 'Region')?.value, 'N')
  await denied('form_fill_apply', apply, 'reused destination')

  const changes = [
    { pageNumber: 1, fieldId: decision.id, value: 'B' },
    { pageNumber: 2, fieldId: region.id, value: 'S' },
    { pageNumber: 1, fieldId: control.id, value: 'Retained' }
  ]
  const packet = { path: source, sourceSha256: first.source_sha256, changes }
  await denied('form_batch_preview', { ...packet, changes: [
    changes[0], { ...changes[1], value: 'B' }, changes[2]] }, 'cross-group value')
  const batchPreview = await success('form_batch_preview', packet)
  assert.deepEqual(batchPreview.changes.map(change => change.kind), ['radio', 'radio', 'text'])
  assert.deepEqual(batchPreview.changes.map(change => [change.before, change.after]),
    [['A', 'B'], ['N', 'S'], ['Keep', 'Retained']])
  assert(batchPreview.changes.every(change => !('options' in change)))
  await denied('form_batch_apply', { ...packet, previewId: batchPreview.preview_id,
    changes: [changes[1], changes[0], changes[2]], output: batch }, 'reordered plan')
  const batchSaved = await success('form_batch_apply', { ...packet,
    previewId: batchPreview.preview_id, output: batch })
  assert.equal(batchSaved.output_sha256, sha(batch))
  assert.equal((await success('form_fields', { path: batch, pageNumber: 1 })).fields
    .find(field => field.label === 'Decision')?.value, 'B')
  assert.equal((await success('form_fields', { path: batch, pageNumber: 2 })).fields
    .find(field => field.label === 'Region')?.value, 'S')
  assert(readFileSync(source).equals(original), 'the original PDF changed')
  assert.equal((await call('binder_status', {})).body, status,
    'file-scoped form tools changed the current binder')
  writeFileSync(stale, Buffer.concat([readFileSync(stale), Buffer.from('\n% revision\n')]))
  await denied('form_fill_preview', { ...base, path: stale, value: 'B' }, 'stale PDF')

  python(`
from pathlib import Path
import subprocess,sys,pikepdf,pypdfium2
from PIL import Image,ImageChops
from pikepdf import Name
source,single,batch=map(Path,sys.argv[1:])
def inspect(path):
    with pikepdf.open(path) as pdf:
        groups={str(field.T):field for field in pdf.Root.AcroForm.Fields}
        out={}
        for name in ('Decision','Region'):
            field=groups[name]
            assert field.FT==Name.Btn and len(field.Kids)==2
            states=[str(kid.AS) for kid in field.Kids]
            assert all(len(kid.AP.N)==2 for kid in field.Kids)
            assert states.count(str(field.V))==1 and states.count('/Off')==1
            out[name]=(str(field.V),states)
        out['Control']=str(groups['Control'].V)
        return out
old,one,many=map(inspect,(source,single,batch))
assert old['Decision']==('/A',['/A','/Off']) and old['Region']==('/N',['/N','/Off'])
assert one['Decision']==('/B',['/Off','/B']) and one['Region']==old['Region']
assert many['Decision']==one['Decision'] and many['Region']==('/S',['/Off','/S'])
assert old['Control']==one['Control']=='Keep' and many['Control']=='Retained'
def pdfium_image(path,page):
    with pypdfium2.PdfDocument(str(path)) as pdf:
        pdf.init_forms()
        return pdf[page].render(scale=2,draw_annots=True).to_pil().convert('RGB')
for page in (0,1):
    before=pdfium_image(source,page)
    after=pdfium_image(single,page)
    box=ImageChops.difference(before,after).getbbox()
    assert (box is not None)==(page==0),box
    if box: assert 130<=box[0]<box[2]<=230 and 220<=box[1]<box[3]<=360,box
    prefix=source.parent/('radio-poppler-'+str(page))
    def poppler(path,tag):
        out=str(prefix)+'-'+tag
        subprocess.run(['pdftoppm','-f',str(page+1),'-l',str(page+1),'-r','144',
            '-singlefile','-png',str(path),out],check=True,capture_output=True)
        return Image.open(out+'.png').convert('RGB')
    popbox=ImageChops.difference(poppler(source,'before'),poppler(single,'after')).getbbox()
    assert (popbox is not None)==(page==0),popbox
    if popbox: assert 130<=popbox[0]<popbox[2]<=230 and 220<=popbox[1]<popbox[3]<=360,popbox
`, source, single, batch)
  console.log('radio form public MCP, saved /V /AS /AP, and PDFium/Poppler: PASS')
} finally {
  if (client) await client.close().catch(() => {})
  rmSync(root, { recursive: true, force: true })
  rmSync(outsideRoot, { recursive: true, force: true })
}
