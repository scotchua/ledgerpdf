/** Public stdio MCP and independent PDF checks for the opt-in printable index. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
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
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-bookmark-index-'))
const source = path.join(root, 'source.pdf')
const access = isolatedAgentAccess(root, [root])
let client

function python(script, args) {
  const run = spawnSync(PY, ['-c', script, ...args], {
    cwd: ENGINE, encoding: 'utf8', env: { ...process.env, PYTHONPATH: ENGINE },
    maxBuffer: 10 * 1024 * 1024
  })
  assert.equal(run.status, 0, run.stderr || run.stdout)
  return run.stdout.trim()
}

function fixture() {
  python(`
import os,sys,pikepdf
from pikepdf import Array,Dictionary,Name,NumberTree,OutlineItem,String
from reportlab.pdfgen.canvas import Canvas
p=sys.argv[1]
c=Canvas(p,pagesize=(612,792),invariant=1)
for i in range(4):
    c.setFont('Helvetica',15)
    c.drawString(72,700,f'Original schedule {i+1}: control figure 250.00')
    c.showPage()
c.save()
with pikepdf.open(p) as pdf:
    labels=NumberTree.new(pdf)
    pdf.Root.PageLabels=labels.obj
    for i,label in enumerate(['A','A','C','CTRL']): labels[i]=Dictionary(P=String(label))
    with pdf.open_outline() as outline:
        long='Opening workpaper schedule with a deliberately long printable heading ' + ('verified balance and supporting detail ' * 5)
        parent=OutlineItem(long,0)
        parent.children.append(OutlineItem('Nested supporting schedule detail',1))
        outline.root.append(parent)
        for i in range(2,94):
            outline.root.append(OutlineItem(f'Workpaper {i:03d} supporting schedule',i%4))
    pdf.save(p+'.prepared')
os.replace(p+'.prepared',p)
`, [source])
}

async function call(name, args = {}) {
  const reply = await client.callTool({ name, arguments: args })
  return { error: !!reply.isError,
    body: (reply.content ?? []).map(part => part.text ?? '').join('\n') }
}

async function ok(name, args = {}) {
  const result = await call(name, args)
  assert(!result.error, `${name}: ${result.body}`)
  return result.body
}

async function refused(name, args, explanation) {
  const result = await call(name, args)
  assert(result.error, `${name} accepted ${explanation}: ${result.body}`)
  return result.body
}

function pageIds(status) {
  return [...status.matchAll(/\bpg_\d+\b/g)].map(match => match[0])
}

function previewResult(body) {
  const value = JSON.parse(body)
  assert.equal(value.ok, true, body)
  const result = value.result
  assert.match(result.preview_id, /^[0-9a-f]{64}$/)
  assert(result.binder_page_count >= 1 && result.index_page_count >= 1)
  assert.equal(result.index_labels.length, result.index_page_count)
  assert(result.rows.length > 0 && result.rows.length <= 500)
  return result
}

function independentCheck(plain, indexed, expectedPath, original) {
  const verifier = `
import json,sys,re,subprocess
from pathlib import Path
import pikepdf,pypdfium2
from workpaper_engine.page_labels import explicit_page_labels
from workpaper_engine.session_store import read_session
plain,indexed,expected_path,original=sys.argv[1:]
expected=json.loads(Path(expected_path).read_text(encoding='utf-8'))
rows=expected['rows']; count=expected['binder_page_count']; appendix=expected['index_page_count']
with pikepdf.open(plain) as a,pikepdf.open(indexed) as b:
    assert len(a.pages)==count and len(b.pages)==count+appendix
    assert explicit_page_labels(b)==dict(enumerate(expected['all_labels']))
    assert {str(k) for k in b.Root.keys() if str(k).startswith('/WPT_')} == {'/WPT_Flattened'}
    assert read_session(b)['found'] is False
    outlines=[]
    with b.open_outline() as tree:
        def walk(items):
            for item in items:
                outlines.append((item.title,item.destination))
                walk(item.children)
        walk(tree.root)
    assert any(title=='Workpaper index' for title,_ in outlines)
    destinations=[]
    for relative in range(appendix):
        page=b.pages[count+relative]
        annotations=list(page.obj.get('/Annots',[]))
        links=[]
        for annotation in annotations:
            assert annotation.Subtype==pikepdf.Name.Link
            dest=annotation.get('/Dest')
            if dest is None: dest=annotation.A.D
            target=next(i for i,p in enumerate(b.pages) if p.obj==dest[0])
            assert 0<=target<count and dest[1] in (pikepdf.Name.Fit,pikepdf.Name.FitH,pikepdf.Name.XYZ)
            links.append((float(annotation.Rect[3]),float(annotation.Rect[0]),target))
        assert links
        links.sort(key=lambda item:(-item[0],item[1]))
        targets=[target for _,_,target in links]
        collapsed=[target for i,target in enumerate(targets) if i==0 or target!=targets[i-1]]
        expected_pages=[row['page_number']-1 for row in rows if row['index_page']==relative+1]
        expected_collapsed=[target for i,target in enumerate(expected_pages) if i==0 or target!=expected_pages[i-1]]
        assert len(links)>=len(expected_pages),(relative,len(links),len(expected_pages))
        assert collapsed==expected_collapsed,(relative,collapsed,expected_collapsed)
        destinations.extend(targets)
    assert {0,1,2,3}.issubset(set(destinations))
with pypdfium2.PdfDocument(plain) as a,pypdfium2.PdfDocument(indexed) as b:
    assert len(a)==count and len(b)==count+appendix
    for i in range(count):
        left=a[i].render(scale=1).to_pil().convert('RGB')
        right=b[i].render(scale=1).to_pil().convert('RGB')
        assert left.size==right.size and left.tobytes()==right.tobytes(),i
    for i in range(count,len(b)):
        image=b[i].render(scale=1).to_pil().convert('RGB')
        assert image.getextrema()[0][0]<255
text=subprocess.run(['pdftotext','-layout',indexed,'-'],check=True,capture_output=True,text=True).stdout
appendix_text='\\f'.join(text.split('\\f')[count:])
assert 'Workpaper index' in appendix_text
assert 'Nested supporting schedule detail' in appendix_text
assert 'Workpaper 093 supporting schedule' in appendix_text
assert 'CTRL' in appendix_text and ' A' in appendix_text
assert 'PRIVATE REVIEW NOTE 4477' not in text
assert b'PRIVATE REVIEW NOTE 4477' not in Path(indexed).read_bytes()
with pikepdf.open(indexed) as b:
    assert '/WPT_Review' not in b.Root and '/WPT_Data' not in b.Root
print('independent PDF links, labels, ink, and privacy: PASS')
`
  python(verifier, [plain, indexed, expectedPath, original])
}

try {
  fixture()
  assert(existsSync(SERVER), 'Build MCP before running this check')
  client = new Client({ name: 'bookmark-index-acceptance', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath,
    args: [SERVER], env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' } }))
  const tools = (await client.listTools()).tools.map(item => item.name)
  assert(tools.includes('binder_bookmark_index_preview'))
  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [source] })
  const original = pageIds(await ok('binder_status'))
  assert.equal(original.length, 4)
  await ok('binder_place_mark', { pageId: original[0], kind: 'note', nx: .3, ny: .3,
    note: 'PRIVATE REVIEW NOTE 4477' })
  const snapshot = Object.fromEntries(await Promise.all([
    'binder_status', 'binder_history', 'binder_bookmarks', 'binder_current_page',
    'binder_review_queue'
  ].map(async name => [name, await ok(name)])))
  const initial = previewResult(await ok('binder_bookmark_index_preview'))
  assert.equal(initial.binder_page_count, 4)
  assert(initial.index_page_count >= 2, 'fixture did not exercise a multipage appendix')
  assert.equal(initial.rows[0].depth, 0)
  assert(initial.rows.some(row => row.depth > 0))
  assert(initial.rows.some(row => row.title.includes('Opening workpaper schedule')))
  assert(initial.rows.some(row => row.title === 'Nested supporting schedule detail'))
  assert(initial.rows.some(row => row.page_label === 'A'))
  assert(initial.rows.some(row => row.page_label === 'CTRL'))
  for (const [name, before] of Object.entries(snapshot)) {
    assert.equal(await ok(name), before, `preview changed ${name}`)
  }
  const counts = previewResult(await ok('binder_bookmark_index_preview', { pageCounts: true }))
  assert.notEqual(counts.preview_id, initial.preview_id, 'pageCounts did not bind the plan')
  const staleOutput = path.join(root, 'stale.pdf')
  await ok('binder_move_pages', { pageIds: [original[3]], beforeIndex: 0 })
  await refused('binder_export', { output: staleOutput, flatten: true,
    bookmarkIndexPreviewId: initial.preview_id }, 'a reordered bookmark-index plan')
  assert(!existsSync(staleOutput))
  const reordered = pageIds(await ok('binder_status'))
  assert.deepEqual(reordered, [original[3], ...original.slice(0, 3)])
  const fresh = previewResult(await ok('binder_bookmark_index_preview'))
  assert.notEqual(fresh.preview_id, initial.preview_id)
  assert(fresh.rows.some(row => row.page_label === 'CTRL' && row.page_number === 1))
  const plain = path.join(root, 'plain.pdf')
  await ok('binder_export', { output: plain, flatten: true })
  const indexed = path.join(root, 'recipient-with-index.pdf')
  await ok('binder_export', { output: indexed, flatten: true,
    bookmarkIndexPreviewId: fresh.preview_id })
  assert(existsSync(indexed), 'designated recipient filename was not written')
  const expected = path.join(root, 'preview.json')
  writeFileSync(expected, JSON.stringify({ ...fresh,
    all_labels: ['CTRL', 'A', 'A', 'C', ...fresh.index_labels] }))
  independentCheck(plain, indexed, expected, source)
  await ok('binder_add_bookmark', { pageId: original[0], title: 'Unsupported glyph 💸' })
  const unsupported = await refused('binder_bookmark_index_preview', {},
    'an unprintable bookmark title')
  assert.match(unsupported, /print|font|glyph|unsupported/i)
  console.log('PASS public printable bookmark index: preview read-only, stale reorder refusal, duplicate/control labels, multipage rows and links, unchanged original pages, private notes absent')
} finally {
  if (client) await client.close()
  if (!process.env.WPT_KEEP_TEST_OUTPUT) rmSync(root, { recursive: true, force: true })
  else console.log(`Evidence retained at ${root}`)
}
