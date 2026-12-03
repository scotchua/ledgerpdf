/** Public agent acceptance for bounded noneditable dropdown choice copies. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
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
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-form-choice-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-form-choice-denied-'))
const source = path.join(root, 'choice.pdf')
const outside = path.join(deniedRoot, 'choice.pdf')
const single = path.join(root, 'choice-single.pdf')
const batch = path.join(root, 'choice-batch.pdf')
const stale = path.join(root, 'choice-stale.pdf')
const access = isolatedAgentAccess(root, [root])
const digest = file => createHash('sha256').update(readFileSync(file)).digest('hex')
let client

function python(code, ...args) {
  const run = spawnSync(PY, ['-c', code, ...args], { cwd: ENGINE,
    encoding: 'utf8', maxBuffer: 4 * 1024 * 1024 })
  assert.equal(run.status, 0, run.stderr || run.stdout)
  return run.stdout.trim()
}
async function call(name, args) {
  const result = await client.callTool({ name, arguments: args })
  const body = (result.content ?? []).map(part => part.text ?? '').join('\n')
  assert(!/page_png|before_png|after_png|PNG_BASE64|Traceback|\/private\/tmp\/.*\.png/i.test(body),
    'image, traceback or private path crossed MCP text')
  return { error: !!result.isError, body }
}
async function success(name, args) {
  const result = await call(name, args)
  assert(!result.error, `${name}: ${result.body}`)
  const parsed = JSON.parse(result.body)
  assert.equal(parsed.ok, true)
  return parsed.result
}
async function denied(name, args, reason) {
  const result = await call(name, args)
  assert(result.error, `${name} accepted ${reason}: ${result.body}`)
  assert(!result.body.includes(source) && !result.body.includes(outside),
    `${name} disclosed a source path: ${result.body}`)
  return result.body
}

try {
  python(`
from reportlab.pdfgen.canvas import Canvas
import sys
c=Canvas(sys.argv[1],pagesize=(612,792),invariant=1)
c.drawString(72,740,'Synthetic choice page')
c.acroForm.choice(name='Disposition',tooltip='Disposition',x=72,y=650,width=250,height=28,
    options=[('Pending review','P'),('Approved','A'),('Hold','H')],value='P',
    fieldFlags='combo',forceBorder=True)
c.acroForm.textfield(name='Control',tooltip='Control',x=72,y=580,width=220,height=28,
    value='Keep',forceBorder=True)
c.showPage()
c.drawString(72,740,'Second page')
c.acroForm.textfield(name='Reviewer',tooltip='Reviewer',x=72,y=650,width=220,height=28,
    value='Initial',forceBorder=True)
c.acroForm.checkbox(name='Ready',tooltip='Ready',x=72,y=580,buttonStyle='check',
    checked=False,forceBorder=True)
c.save()
`, source)
  copyFileSync(source, outside)
  copyFileSync(source, stale)
  const original = readFileSync(source)
  client = new Client({ name: 'form-choice-acceptance', version: '1' })
  await client.connect(new StdioClientTransport({ command: process.execPath,
    args: [SERVER], env: { ...process.env, ...access.env, WPT_NO_LIVE: '1',
      WPT_LIVE_ENDPOINT: path.join(root, 'no-live-endpoint.json') } }))
  const names = new Set((await client.listTools()).tools.map(tool => tool.name))
  for (const name of ['form_fields', 'form_fill_preview', 'form_fill_apply',
    'form_batch_preview', 'form_batch_apply']) assert(names.has(name))
  const status = (await call('binder_status', {})).body
  await denied('form_fields', { path: outside, pageNumber: 1 }, 'unapproved source')
  const first = await success('form_fields', { path: source, pageNumber: 1 })
  const second = await success('form_fields', { path: source, pageNumber: 2 })
  assert.equal(first.source_sha256, digest(source))
  assert.equal(first.field_count, 2)
  const choice = first.fields.find(field => field.label === 'Disposition')
  const control = first.fields.find(field => field.label === 'Control')
  const reviewer = second.fields.find(field => field.label === 'Reviewer')
  const ready = second.fields.find(field => field.label === 'Ready')
  assert(choice && control && reviewer && ready)
  assert.equal(choice.kind, 'choice')
  assert.equal(choice.value, 'P')
  assert.deepEqual(choice.options, [
    { value: 'P', label: 'Pending review' },
    { value: 'A', label: 'Approved' },
    { value: 'H', label: 'Hold' }
  ])
  assert.equal(control.kind, 'text')
  assert.equal(ready.kind, 'checkbox')
  assert(!('options' in control) && !('options' in ready))
  const base = { path: source, pageNumber: 1, sourceSha256: first.source_sha256,
    fieldId: choice.id }
  await denied('form_fill_preview', { ...base, value: 'Approved' }, 'display-only label')
  await denied('form_fill_preview', { ...base, value: 'INVENTED' }, 'invented export value')
  await denied('form_fill_preview', { ...base, value: true }, 'wrong type')
  const preview = await success('form_fill_preview', { ...base, value: 'A' })
  assert.equal(preview.before, 'P')
  assert.equal(preview.after, 'A')
  assert.equal(preview.field_id, choice.id)
  assert(!('options' in preview) && !('before_png' in preview))
  const apply = { ...base, value: 'A', previewId: preview.preview_id, output: single }
  await denied('form_fill_apply', { ...apply, previewId: 'old' }, 'stale token')
  await denied('form_fill_apply', { ...apply, value: 'H' }, 'changed value after preview')
  await denied('form_fill_apply', { ...apply, output: outside }, 'unapproved destination')
  const saved = await success('form_fill_apply', apply)
  assert.equal(saved.after, 'A')
  assert.equal(saved.output_sha256, digest(single))
  const reread = await success('form_fields', { path: single, pageNumber: 1 })
  assert.equal(reread.fields.find(field => field.label === 'Disposition').value, 'A')
  assert.deepEqual(reread.fields.find(field => field.label === 'Disposition').options,
    choice.options)
  assert.equal(reread.fields.find(field => field.label === 'Control').value, 'Keep')
  await denied('form_fill_apply', apply, 'existing output')

  const changes = [
    { pageNumber: 1, fieldId: choice.id, value: 'H' },
    { pageNumber: 2, fieldId: reviewer.id, value: 'A. Reviewer' },
    { pageNumber: 2, fieldId: ready.id, value: true }
  ]
  const packet = { path: source, sourceSha256: first.source_sha256, changes }
  await denied('form_batch_preview', { ...packet,
    changes: [{ ...changes[0], value: 'Hold' }, ...changes.slice(1)] }, 'display-only batch label')
  const batchPreview = await success('form_batch_preview', packet)
  assert.deepEqual(batchPreview.changes.map(change => [change.kind, change.before, change.after]),
    [['choice', 'P', 'H'], ['text', 'Initial', 'A. Reviewer'], ['checkbox', false, true]])
  assert(batchPreview.changes.every(change => !('options' in change)))
  await denied('form_batch_apply', { ...packet, previewId: batchPreview.preview_id,
    changes: [changes[1], changes[0], changes[2]], output: batch }, 'reordered plan')
  await denied('form_batch_apply', { ...packet, previewId: 'old', output: batch }, 'stale token')
  const batchSaved = await success('form_batch_apply', { ...packet,
    previewId: batchPreview.preview_id, output: batch })
  assert.equal(batchSaved.output_sha256, digest(batch))
  assert.equal((await success('form_fields', { path: batch, pageNumber: 1 })).fields
    .find(field => field.label === 'Disposition').value, 'H')
  assert.equal((await success('form_fields', { path: batch, pageNumber: 2 })).fields
    .find(field => field.label === 'Reviewer').value, 'A. Reviewer')
  assert(readFileSync(source).equals(original))
  assert.equal((await call('binder_status', {})).body, status)
  await denied('form_fill_preview', { ...base, path: stale,
    sourceSha256: '0'.repeat(64), value: 'A' }, 'wrong source hash')
  writeFileSync(stale, Buffer.concat([readFileSync(stale), Buffer.from('\n')]))
  await denied('form_fill_preview', { ...base, path: stale, value: 'A' },
    'source changed after choice was listed')

  python(`
from pathlib import Path
import sys,subprocess,pikepdf,pypdfium2
from PIL import Image,ImageChops
from pikepdf import Name
source,single,batch=map(Path,sys.argv[1:])
assert source.read_bytes()!=single.read_bytes()!=batch.read_bytes()
def fields(path):
    with pikepdf.open(path) as p:
        rows={str(f.T):f for f in p.Root.AcroForm.Fields}
        f=rows['Disposition']
        assert f.FT==Name.Ch and int(f.Ff)&(1<<17)
        opts=[(str(pair[0]),str(pair[1])) for pair in f.Opt]
        assert opts==[('P','Pending review'),('A','Approved'),('H','Hold')]
        ap=f.AP.N.read_bytes()
        return (str(f.V),[int(v) for v in f.I],ap,str(f.DV),
                str(rows['Control'].V),str(rows['Reviewer'].V),str(rows['Ready'].V))
old=fields(source); one=fields(single); many=fields(batch)
assert old[:2]==('P',[0]) and one[:2]==('A',[1]) and many[:2]==('H',[2])
assert b'Pending review' in old[2] and b'Approved' in one[2] and b'Hold' in many[2]
assert old[3:]==('P','Keep','Initial','/Off'),old[3:]
assert one[3:]==('P','Keep','Initial','/Off'),one[3:]
assert many[3:]==('P','Keep','A. Reviewer','/Yes'),many[3:]
with pypdfium2.PdfDocument(str(source)) as before, pypdfium2.PdfDocument(str(single)) as after:
    before.init_forms(); after.init_forms()
    old_image=before[0].render(scale=2,draw_annots=True).to_pil().convert('RGB')
    new_image=after[0].render(scale=2,draw_annots=True).to_pil().convert('RGB')
    assert old_image.tobytes()!=new_image.tobytes()
    box=ImageChops.difference(old_image,new_image).getbbox()
    assert box and 72*2-10 <= box[0] < box[2] <= 322*2+10
    assert (792-678)*2-10 <= box[1] < box[3] <= (792-650)*2+10,box
    assert before[1].render(scale=2,draw_annots=True).to_pil().tobytes()==after[1].render(scale=2,draw_annots=True).to_pil().tobytes()
def poppler(path,tag):
    prefix=path.parent/('poppler-choice-'+tag)
    subprocess.run(['pdftoppm','-f','1','-l','1','-r','144','-singlefile','-png',str(path),str(prefix)],
                   check=True,capture_output=True)
    return Image.open(str(prefix)+'.png').convert('RGB')
pop_before,pop_after=poppler(source,'before'),poppler(single,'after')
assert pop_before.size==pop_after.size
pop_box=ImageChops.difference(pop_before,pop_after).getbbox()
assert pop_box and 72*2-10 <= pop_box[0] < pop_box[2] <= 322*2+10
assert (792-678)*2-10 <= pop_box[1] < pop_box[3] <= (792-650)*2+10,pop_box
`, source, single, batch)
  console.log('form choice public MCP, saved /V /I /Opt /AP and render: PASS')
} finally {
  if (client) await client.close().catch(() => {})
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
