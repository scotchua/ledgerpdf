/** Public MCP graphic-stamp import, library handoff and placement checks. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { APP, buildPython } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const dir = mkdtempSync(path.join(tmpdir(), 'wpt-graphic-mcp-'))
const source = path.join(dir, 'source.pdf')
const pngA = path.join(dir, 'blue.png')
const pngB = path.join(dir, 'red.png')
const libraryA = path.join(dir, 'A.wptstamps.json')
const libraryB = path.join(dir, 'B.wptstamps.json')
const normalizedLibrary = path.join(dir, 'normalized.wptstamps.json')
const badLibrary = path.join(dir, 'tampered.wptstamps.json')
const output = path.join(dir, 'marked.pdf')
const profile = isolatedAgentAccess(dir, [dir])
const env = { ...process.env, ...profile.env, WPT_NO_LIVE: '1' }
const created = spawnSync(buildPython(), ['-c', `
from reportlab.pdfgen.canvas import Canvas
from PIL import Image, ImageDraw
import sys
c = Canvas(sys.argv[1], pagesize=(612, 792))
c.drawString(64, 700, 'Synthetic graphic-stamp source')
c.showPage()
c.save()
for name, color in [(sys.argv[2], (20, 70, 220, 220)), (sys.argv[3], (220, 30, 30, 220))]:
    image = Image.new('RGBA', (48, 24), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((3, 3, 44, 20), fill=color)
    image.save(name)
`, source, pngA, pngB], { encoding: 'utf8' })
assert.equal(created.status, 0, created.stderr)

const client = new Client({ name: 'graphic-stamp-acceptance', version: '1' })
try {
  await client.connect(new StdioClientTransport({
    command: process.execPath, args: [path.join(APP, 'out/mcp-server.cjs')], env
  }))
  async function call(name, args = {}, expectError = false) {
    const result = await client.callTool({ name, arguments: args })
    const body = result.content.map((part) => part.text ?? '').join('\n')
    assert.equal(!!result.isError, expectError, `${name}: ${body}`)
    return body
  }
  await call('binder_add_pdfs', { paths: [source] })
  const pageId = (await call('binder_status')).match(/\bpg_\d+\b/)?.[0]
  assert.ok(pageId)
  assert.match(await call('binder_graphic_stamps'), /No graphic stamps/)
  assert.match(await call('binder_import_graphic_stamp', {
    path: pngA, label: 'GL', meaning: 'Graphic review check'
  }), /Imported graphic stamp "GL"/)
  assert.match(await call('binder_graphic_stamps'), /GL\s+Graphic review check\s+48×24 px/)
  assert.match(await call('binder_place_graphic_stamp', {
    pageId, label: 'GL', nx: 0.3, ny: 0.3, size: 30
  }), /Placed graphic stamp "GL"/)
  assert.match(await call('binder_annotations', { pageId }), /graphic/)
  assert.match(await call('binder_history'), /AI\s+Placed graphic stamp "GL"/)
  assert.match(await call('binder_export_stamp_library', { output: libraryA }), /1 graphic stamp/)
  const exportedA = JSON.parse(readFileSync(libraryA, 'utf8'))
  assert.equal(exportedA.version, 2)
  assert.equal(exportedA.graphicStamps[0].label, 'GL')
  assert.ok(!readFileSync(libraryA, 'utf8').includes(pngA), 'original PNG path stays out of the library')
  const idA = exportedA.graphicStamps[0].assetId
  const alternate = spawnSync(buildPython(), ['-c', `
from PIL import Image
from io import BytesIO
import base64, sys
image = Image.open(BytesIO(base64.b64decode(sys.argv[1]))).convert('RGBA')
out = BytesIO()
image.save(out, format='PNG', compress_level=0)
print(base64.b64encode(out.getvalue()).decode('ascii'))
`, exportedA.graphicAssets[idA].pngBase64], { encoding: 'utf8' })
  assert.equal(alternate.status, 0, alternate.stderr)
  assert.notEqual(alternate.stdout.trim(), exportedA.graphicAssets[idA].pngBase64)
  writeFileSync(libraryA, JSON.stringify({ ...exportedA,
    graphicAssets: { [idA]: { ...exportedA.graphicAssets[idA], pngBase64: alternate.stdout.trim() } }
  }))

  await call('binder_new')
  await call('binder_add_pdfs', { paths: [source] })
  const pageB = (await call('binder_status')).match(/\bpg_\d+\b/)?.[0]
  assert.ok(pageB)
  const preview = JSON.parse(await call('binder_import_stamp_library', { file: libraryA }))
  assert.deepEqual(preview.preview.graphicAdditions.map((item) => item.key), ['graphic:GL'])
  assert.match(await call('binder_import_stamp_library', { file: libraryA, apply: true }),
    /1 graphic addition/)
  assert.match(await call('binder_graphic_stamps'), /GL\s+Graphic review check/)
  await call('binder_export_stamp_library', { output: normalizedLibrary })
  assert.equal(JSON.parse(readFileSync(normalizedLibrary, 'utf8')).graphicAssets[idA].pngBase64,
    exportedA.graphicAssets[idA].pngBase64, 'portable bytes are normalized before storage')
  await call('binder_place_graphic_stamp', { pageId: pageB, label: 'GL', nx: 0.3, ny: 0.3 })

  const beforePalette = await call('binder_graphic_stamps')
  const beforeHistory = await call('binder_history')
  assert.match(await call('binder_import_graphic_stamp', {
    path: pngB, label: 'GL', meaning: 'Graphic review check'
  }, true), /Choose which graphic definition/)
  assert.equal(await call('binder_graphic_stamps'), beforePalette)
  assert.equal(await call('binder_history'), beforeHistory,
    'failed graphic import must not start an agent run or journal entry')
  assert.match(await call('binder_import_graphic_stamp', {
    path: pngB, label: 'GL', meaning: 'Revised graphic check', decision: 'use-imported'
  }), /Imported graphic stamp "GL"/)
  assert.match(await call('binder_graphic_stamps'), /Revised graphic check[^\n]*×0/,
    'palette use count describes current definition, not historical marks')
  await call('binder_place_graphic_stamp', { pageId: pageB, label: 'GL', nx: 0.6, ny: 0.3 })
  await call('binder_export_stamp_library', { output: libraryB })
  const exportedB = JSON.parse(readFileSync(libraryB, 'utf8'))
  const idB = exportedB.graphicStamps[0].assetId
  assert.notEqual(idA, idB)
  const oldMarks = JSON.parse(await call('binder_mark_inventory', {
    graphicFilter: { assetId: idA, meaning: 'Graphic review check' }
  }))
  const newMarks = JSON.parse(await call('binder_mark_inventory', {
    graphicFilter: { assetId: idB, meaning: 'Revised graphic check' }
  }))
  assert.equal(oldMarks.total, 1)
  assert.equal(newMarks.total, 1)
  assert.equal(oldMarks.marks[0].assetId, idA)
  assert.equal(newMarks.marks[0].assetId, idB)
  assert.equal(JSON.parse(await call('binder_mark_inventory', {
    token: 'Graphic stamp · GL'
  })).total, 2, 'unfiltered graphic token navigation still sees both pinned definitions')
  const previewChanged = JSON.parse(await call('binder_import_stamp_library', { file: libraryA }))
  assert.deepEqual(previewChanged.preview.graphicConflicts.map((item) => item.key), ['graphic:GL'],
    'changed pixels with the same label and meaning are a conflict')
  assert.match(await call('binder_import_stamp_library', { file: libraryA, apply: true }, true),
    /unresolved graphic stamp conflict/)
  assert.match(await call('binder_export', { output }), /Exported/)
  const rendered = spawnSync(buildPython(), ['-c', `
import pikepdf, sys
from pikepdf import Name
with pikepdf.open(sys.argv[1]) as pdf:
    marks = [a for a in pdf.pages[0].Annots if a.Subtype == Name('/Stamp')
             and str(a.Contents).startswith('GL')]
    assert len(marks) == 2, f'expected both pinned graphic marks, got {len(marks)}'
    images = [a.AP.N.Resources.XObject['/Im0'] for a in marks]
    assert images[0].objgen != images[1].objgen, 'palette edit changed an earlier mark'
    assert all(image.Subtype == Name('/Image') for image in images)
    assert all(image.SMask.ColorSpace == Name('/DeviceGray') for image in images)
    assert 'Graphic review check' in str(marks[0].Contents)
    assert 'Revised graphic check' in str(marks[1].Contents)
`, output], { encoding: 'utf8' })
  assert.equal(rendered.status, 0, rendered.stderr)

  const longLabel = 'G'.repeat(60)
  assert.equal(`Graphic stamp · ${longLabel}`.length, 76)
  assert.match(await call('binder_import_graphic_stamp', {
    path: pngA, label: longLabel, meaning: 'Full-length graphic label'
  }), /Imported graphic stamp/)
  await call('binder_place_graphic_stamp', { pageId: pageB, label: longLabel, nx: 0.7, ny: 0.7 })
  assert.equal(JSON.parse(await call('binder_mark_inventory', {
    token: `Graphic stamp · ${longLabel}`
  })).total, 1, 'the public inventory accepts every supported graphic label length')

  const tampered = { ...exportedA, graphicAssets: {
    [idA]: { ...exportedA.graphicAssets[idA], pngBase64: exportedB.graphicAssets[idB].pngBase64 }
  } }
  writeFileSync(badLibrary, JSON.stringify(tampered))
  const beforeBad = await call('binder_history')
  assert.match(await call('binder_import_stamp_library', { file: badLibrary, apply: true }, true),
    /identity|recorded identity/)
  assert.equal(await call('binder_history'), beforeBad)
  assert.match(await call('binder_import_graphic_stamp', {
    path: path.join(dir, 'missing.png'), label: 'Missing', meaning: 'None'
  }, true), /no such file/)
  assert.equal(await call('binder_history'), beforeBad)
  console.log('Public MCP graphic import, v2 handoff, conflict preview, pinned placement and failed-import atomicity passed.')
} finally {
  await client.close().catch(() => {})
  rmSync(dir, { recursive: true, force: true })
}
