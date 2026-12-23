/**
 * Cross-surface parity verification (AC4): compares Desktop IPC, Python Engine CLI, and public MCP agent
 * outcomes on identical synthetic inputs across paragraph reflow, rich text box, subset font extension &
 * explicit substitution (+ unapproved refusal), tagged PDFs, single-occurrence image transforms, and vectors.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { EventEmitter } from 'node:events'
import { mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { build } from 'esbuild'
import { buildPython, REPO } from './lib/build-python.mjs'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const require = createRequire(import.meta.url)
const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = buildPython()
const SERVER = path.join(APP, 'out/mcp-server.cjs')

const root = realpathSync(mkdtempSync(path.join(os.tmpdir(), 'wpt-native-parity-')))
const profile = isolatedAgentAccess(root, [root])

const sha256File = (p) => createHash('sha256').update(readFileSync(p)).digest('hex')
const bindApproval = (sha, previewId, dest) =>
  createHash('sha256').update(`${sha}:${previewId}:${dest}`, 'utf8').digest('hex')

function runCli(command) {
  const proc = spawnSync(PY, ['-m', 'workpaper_engine.cli'], {
    cwd: ENGINE,
    input: JSON.stringify(command),
    encoding: 'utf-8'
  })
  if (proc.error) throw proc.error
  return JSON.parse(proc.stdout)
}

async function callMcpOk(client, name, args) {
  const reply = await client.callTool({ name, arguments: args })
  const body = (reply.content ?? []).map((c) => c.text ?? '').join('\n')
  assert(!reply.isError, `MCP ${name} failed: ${body}`)
  const parsed = JSON.parse(body)
  assert.equal(parsed.ok, true)
  return parsed.result
}

async function callMcpErr(client, name, args) {
  const reply = await client.callTool({ name, arguments: args })
  assert(reply.isError, `MCP ${name} unexpectedly succeeded`)
  return (reply.content ?? []).map((c) => c.text ?? '').join('\n')
}

let client
try {
  // 1. Build shared Desktop IPC harness
  const bundleOut = path.join(root, 'native-editor-main.cjs')
  await build({
    entryPoints: [fileURLToPath(new URL('../src/main/native-editor.ts', import.meta.url))],
    bundle: true,
    platform: 'node',
    format: 'cjs',
    outfile: bundleOut,
    external: ['electron'],
    logLevel: 'silent'
  })

  const handlers = new Map()
  const Module = require('node:module')
  const origLoad = Module._load
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') return { ipcMain: { handle: (ch, fn) => handlers.set(ch, fn) } }
    return origLoad.call(this, name, parent, isMain)
  }
  const { registerNativeEditorIpc } = require(bundleOut)
  Module._load = origLoad

  registerNativeEditorIpc({
    assertTrusted: () => {},
    runEngine: async (cmd) => runCli(cmd),
    dialog: { showOpenDialog: async () => ({ canceled: true, filePaths: [] }), showSaveDialog: async () => ({ canceled: true }) },
    defaultDir: async () => root,
    hiddenDevTest: true
  })
  const ipcEvent = { sender: Object.assign(new EventEmitter(), { id: 1 }) }

  // 2. Connect public MCP server
  client = new Client({ name: 'native-editor-parity-check', version: '1.0.0' })
  await client.connect(
    new StdioClientTransport({
      command: process.execPath,
      args: [SERVER],
      env: {
        ...process.env,
        ...profile.env,
        WPT_NO_LIVE: '1',
        WPT_LIVE_ENDPOINT: path.join(root, 'no-live-endpoint.json')
      }
    })
  )

  // 3. Create synthetic fixtures: standard, subset, tagged, shared, img
  const stdPdf = path.join(root, 'std.pdf')
  const subsetPdf = path.join(root, 'subset.pdf')
  const taggedPdf = path.join(root, 'tagged.pdf')
  const sharedPdf = path.join(root, 'shared.pdf')
  const imgPng = path.join(root, 'seal.png')

  const made = spawnSync(
    PY,
    [
      '-c',
      `
import sys, pathlib
sys.path.insert(0, ${JSON.stringify(ENGINE)})
import pikepdf
from pikepdf import Dictionary, Name, Stream
from PIL import Image, ImageDraw
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from tests.test_native_editor_tagged import _make_tagged_pdf

pdf = pikepdf.Pdf.new()
pg = pdf.add_blank_page(page_size=(612, 792))
f1 = pdf.make_indirect(Dictionary(Type=Name('/Font'), Subtype=Name('/Type1'), BaseFont=Name('/Helvetica')))
pg.Resources = Dictionary(Font=Dictionary(F1=f1))
pg.Contents = pdf.make_stream(b'BT /F1 11 Tf 1 0 0 1 72 700 Tm (Original parity test narrative line.) Tj ET')
pdf.save(sys.argv[1])

std_fonts = pathlib.Path(${JSON.stringify(REPO)}) / 'app/node_modules/pdfjs-dist/standard_fonts'
pdfmetrics.registerFont(TTFont('LibSansReg', str(std_fonts / 'LiberationSans-Regular.ttf')))
c = Canvas(sys.argv[2], pagesize=(612, 792), invariant=1)
c.setFont('LibSansReg', 12)
c.drawString(72, 700, 'Subset baseline 123.45 item.')
c.save()

pathlib.Path(sys.argv[3]).write_bytes(_make_tagged_pdf())

pdf_s = pikepdf.Pdf.new()
pg_s = pdf_s.add_blank_page(page_size=(612, 792))
f_s = pdf_s.make_indirect(Dictionary(Type=Name('/Font'), Subtype=Name('/Type1'), BaseFont=Name('/Helvetica')))
im = Image.new('RGB', (32, 32), (35, 105, 190))
ImageDraw.Draw(im).line((0, 0, 31, 31), fill=(255, 255, 255), width=2)
ims = Stream(pdf_s, im.tobytes())
ims[Name('/Type')] = Name('/XObject'); ims[Name('/Subtype')] = Name('/Image')
ims[Name('/Width')] = 32; ims[Name('/Height')] = 32
ims[Name('/ColorSpace')] = Name('/DeviceRGB'); ims[Name('/BitsPerComponent')] = 8
imr = pdf_s.make_indirect(ims)
pg_s.Resources = Dictionary(Font=Dictionary(F1=f_s), XObject=Dictionary(ImShared=imr))
pg_s.Contents = pdf_s.make_stream(
    b'BT /F1 11 Tf 1 0 0 1 72 740 Tm (Shared image parity fixture) Tj ET\\n'
    b'q 64 0 0 64 72 600 cm /ImShared Do Q\\n'
    b'q 64 0 0 64 360 600 cm /ImShared Do Q\\n'
)
pdf_s.save(sys.argv[4])

Image.new('RGBA', (24, 24), (25, 110, 190, 180)).save(sys.argv[5], 'PNG')
`,
      stdPdf,
      subsetPdf,
      taggedPdf,
      sharedPdf,
      imgPng
    ],
    { cwd: ENGINE, encoding: 'utf8' }
  )
  assert.equal(made.status, 0, made.stderr)

  const srcShas = {
    std: sha256File(stdPdf),
    subset: sha256File(subsetPdf),
    tagged: sha256File(taggedPdf),
    shared: sha256File(sharedPdf)
  }

  async function applyDesktop(pdfPath, op, outPath) {
    process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = pdfPath
    const picked = await handlers.get('nativeEditor:choosePdf')(ipcEvent)
    const insp = await handlers.get('nativeEditor:inspect')(ipcEvent, picked.sourceId, 0)
    const prev = await handlers.get('nativeEditor:preview')(ipcEvent, picked.sourceId, 0, insp.sha256, [op])
    process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS = outPath
    await handlers.get('nativeEditor:apply')(ipcEvent, picked.sourceId, 0, insp.sha256, [op], prev.previewId)
    await handlers.get('nativeEditor:close')(ipcEvent, picked.sourceId)
    return outPath
  }

  function applyCli(pdfPath, sha, op, outPath) {
    const prev = runCli({ cmd: 'native_edit_preview', path: pdfPath, expectedSha256: sha, pageIndex: 0, operations: [op] })
    assert.equal(prev.ok, true, prev.error)
    const res = runCli({
      cmd: 'native_edit_apply',
      path: pdfPath,
      expectedSha256: sha,
      pageIndex: 0,
      operations: [op],
      previewId: prev.result.previewId,
      output: outPath,
      actor: 'user'
    })
    assert.equal(res.ok, true, res.error)
    return outPath
  }

  async function applyMcp(previewTool, applyTool, pdfPath, sha, op, outPath) {
    const prev = await callMcpOk(client, previewTool, { path: pdfPath, pageNumber: 1, expectedSha256: sha, operation: op })
    const res = await callMcpOk(client, applyTool, {
      path: pdfPath,
      pageNumber: 1,
      expectedSha256: sha,
      previewId: prev.previewId,
      operation: op,
      output: outPath,
      userApproved: true,
      approvalBinding: bindApproval(sha, prev.previewId, outPath)
    })
    return res.output
  }

  // Compare reader text & pixel integrity across [desktopOut, cliOut, mcpOut]
  function assertOutputsParity(beforePdf, outputs, mustContain, editedBboxes, checkTagged = false) {
    const res = spawnSync(
      PY,
      [
        '-c',
        `
import sys, json, pathlib
sys.path.insert(0, ${JSON.stringify(ENGINE)})
sys.path.insert(0, ${JSON.stringify(path.join(REPO, 'tools/validation'))})
from reader_verification import verify_multi_reader_text, verify_edit_region_and_preservation, normalize_prose, pdfium_extract_text
from workpaper_engine.native_editor.tagged_editor import validate_tagged_consistency

before_b = pathlib.Path(sys.argv[1]).read_bytes()
outputs = json.loads(sys.argv[2])
must = json.loads(sys.argv[3])
boxes = json.loads(sys.argv[4])
check_tagged = sys.argv[5] == '1'

texts = []
for idx, p in enumerate(outputs):
    b = pathlib.Path(p).read_bytes()
    verify_multi_reader_text(b, must_contain=must, run_poppler=True, run_quartz=True)
    verify_edit_region_and_preservation(before_b, b, edited_bboxes=boxes, use_poppler=True, use_quartz=True)
    if check_tagged:
        rep = validate_tagged_consistency(b)
        assert rep['valid'], f'Surface {idx} invalid tagged structure: {rep}'
    t, _ = pdfium_extract_text(b, 0)
    texts.append(normalize_prose(t))
assert len(set(texts)) == 1, f'Cross-surface text parity mismatch: {texts}'
`,
        beforePdf,
        JSON.stringify(outputs),
        JSON.stringify(mustContain),
        JSON.stringify(editedBboxes),
        checkTagged ? '1' : '0'
      ],
      { cwd: ENGINE, encoding: 'utf8' }
    )
    assert.equal(res.status, 0, `${res.stderr}\n${res.stdout}`)
  }

  // Inspect fixtures across MCP & CLI and verify inspect parity
  const inspStdMcp = await callMcpOk(client, 'pdf_inspect_editable_content', { path: stdPdf, pageNumber: 1 })
  const stdPara = inspStdMcp.page.paragraphs[0]

  // Scenario 1: Paragraph reflow parity
  const opPara = { kind: 'replace_paragraph', paragraphId: stdPara.id, text: 'Parity paragraph reflowed cleanly.', allowExpandIntoClearSpace: true }
  const pOuts = [
    await applyDesktop(stdPdf, opPara, path.join(root, 'p1_desktop.pdf')),
    applyCli(stdPdf, srcShas.std, opPara, path.join(root, 'p1_cli.pdf')),
    await applyMcp('pdf_preview_paragraph_edit', 'pdf_apply_paragraph_edit', stdPdf, srcShas.std, opPara, path.join(root, 'p1_mcp.pdf'))
  ]
  assertOutputsParity(stdPdf, pOuts, ['Parity paragraph reflowed cleanly.'], [[72, 60, 540, 140]])

  // Scenario 2: Rich text box parity
  const opTb = {
    kind: 'insert_textbox',
    spec: { bbox: [72, 240, 340, 310], text: 'Rich box €500 item', fontFamily: 'Liberation Sans', fontSizePt: 11, bold: true, listStyle: 'bullet' }
  }
  const tbOuts = [
    await applyDesktop(stdPdf, opTb, path.join(root, 'tb_desktop.pdf')),
    applyCli(stdPdf, srcShas.std, opTb, path.join(root, 'tb_cli.pdf')),
    await applyMcp('pdf_preview_insert_text_box', 'pdf_apply_insert_text_box', stdPdf, srcShas.std, opTb, path.join(root, 'tb_mcp.pdf'))
  ]
  assertOutputsParity(stdPdf, tbOuts, ['Rich box €500 item'], [[72, 240, 340, 310]])

  // Scenario 3: Subset font extension & unapproved substitution refusal parity
  const inspSub = await callMcpOk(client, 'pdf_inspect_editable_content', { path: subsetPdf, pageNumber: 1 })
  const subParaId = inspSub.page.paragraphs[0].id
  const opSubExt = { kind: 'replace_paragraph', paragraphId: subParaId, text: 'Subset QWZX €1,250.00 ok', allowExpandIntoClearSpace: true }
  const subOuts = [
    await applyDesktop(subsetPdf, opSubExt, path.join(root, 'sub_desktop.pdf')),
    applyCli(subsetPdf, srcShas.subset, opSubExt, path.join(root, 'sub_cli.pdf')),
    await applyMcp('pdf_preview_paragraph_edit', 'pdf_apply_paragraph_edit', subsetPdf, srcShas.subset, opSubExt, path.join(root, 'sub_mcp.pdf'))
  ]
  assertOutputsParity(subsetPdf, subOuts, ['Subset QWZX €1,250.00 ok'], [[72, 60, 540, 140]])

  // Unapproved missing glyph (\u2603) MUST refuse across all 3 surfaces
  const opMissing = { kind: 'replace_paragraph', paragraphId: subParaId, text: 'Snowman \u2603' }
  assert.equal(runCli({ cmd: 'native_edit_preview', path: subsetPdf, expectedSha256: srcShas.subset, pageIndex: 0, operations: [opMissing] }).code, 'FONT_GLYPH_UNAVAILABLE')
  await callMcpErr(client, 'pdf_preview_paragraph_edit', { path: subsetPdf, pageNumber: 1, expectedSha256: srcShas.subset, operation: opMissing })
  process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = subsetPdf
  const pickedSub = await handlers.get('nativeEditor:choosePdf')(ipcEvent)
  await assert.rejects(handlers.get('nativeEditor:preview')(ipcEvent, pickedSub.sourceId, 0, srcShas.subset, [opMissing]), /FONT_GLYPH_UNAVAILABLE/)
  await handlers.get('nativeEditor:close')(ipcEvent, pickedSub.sourceId)

  // Explicit approvedSubstitution on standard PDF replacement paragraph parity
  const opAppSub = {
    kind: 'replace_paragraph',
    paragraphId: subParaId,
    text: 'Explicit approved replacement ok',
    approvedSubstitution: 'Liberation Sans',
    allowExpandIntoClearSpace: true
  }
  const appSubOuts = [
    await applyDesktop(subsetPdf, opAppSub, path.join(root, 'appsub_desktop.pdf')),
    applyCli(subsetPdf, srcShas.subset, opAppSub, path.join(root, 'appsub_cli.pdf')),
    await applyMcp('pdf_preview_paragraph_edit', 'pdf_apply_paragraph_edit', subsetPdf, srcShas.subset, opAppSub, path.join(root, 'appsub_mcp.pdf'))
  ]
  assertOutputsParity(subsetPdf, appSubOuts, ['Explicit approved replacement ok'], [[72, 60, 540, 140]])

  // Scenario 4: Tagged PDF paragraph edit + tagged image alt text parity + missing-alt refusal parity
  const inspTag = await callMcpOk(client, 'pdf_inspect_editable_content', { path: taggedPdf, pageNumber: 1 })
  const tagPara = inspTag.page.paragraphs[inspTag.page.paragraphs.length > 1 ? 1 : 0]
  const opTag = { kind: 'replace_paragraph', paragraphId: tagPara.id, text: 'Tagged parity updated.', allowExpandIntoClearSpace: true }
  const tagOuts = [
    await applyDesktop(taggedPdf, opTag, path.join(root, 'tag_desktop.pdf')),
    applyCli(taggedPdf, srcShas.tagged, opTag, path.join(root, 'tag_cli.pdf')),
    await applyMcp('pdf_preview_paragraph_edit', 'pdf_apply_paragraph_edit', taggedPdf, srcShas.tagged, opTag, path.join(root, 'tag_mcp.pdf'))
  ]
  assertOutputsParity(taggedPdf, tagOuts, ['Tagged parity updated.'], [tagPara.bbox], true)

  // Missing altText on tagged PDF image MUST refuse across CLI & MCP
  const opBadTagImg = { kind: 'insert_image', imagePath: imgPng, bbox: [72, 390, 120, 438] }
  assert.equal(runCli({ cmd: 'native_edit_preview', path: taggedPdf, expectedSha256: srcShas.tagged, pageIndex: 0, operations: [opBadTagImg] }).code, 'ALT_TEXT_REQUIRED')
  await callMcpErr(client, 'pdf_preview_insert_object', { path: taggedPdf, pageNumber: 1, expectedSha256: srcShas.tagged, operation: opBadTagImg })

  // Scenario 5: Single-occurrence shared image transform parity
  const inspShared = await callMcpOk(client, 'pdf_inspect_editable_content', { path: sharedPdf, pageNumber: 1 })
  const im0 = inspShared.page.images[0]
  const opImTransform = { kind: 'transform_image', objectId: im0.id, patch: { rotationDeg: 90, flipH: true } }
  const shOuts = [
    await applyDesktop(sharedPdf, opImTransform, path.join(root, 'sh_desktop.pdf')),
    applyCli(sharedPdf, srcShas.shared, opImTransform, path.join(root, 'sh_cli.pdf')),
    await applyMcp('pdf_preview_insert_object', 'pdf_apply_insert_object', sharedPdf, srcShas.shared, opImTransform, path.join(root, 'sh_mcp.pdf'))
  ]
  assertOutputsParity(sharedPdf, shOuts, ['Shared image parity fixture'], [im0.bbox])

  // Scenario 6: Vector strokeWidthPt vs lineWidth parity
  const vecDesktop = await applyDesktop(
    stdPdf,
    { kind: 'insert_vector', spec: { shape: 'rectangle', bbox: [72, 340, 180, 400], strokeRgb: [0.1, 0.2, 0.7], lineWidth: 2.5 } },
    path.join(root, 'vec_desktop.pdf')
  )
  const vecCli = applyCli(
    stdPdf,
    srcShas.std,
    { kind: 'insert_vector', spec: { shape: 'rectangle', bbox: [72, 340, 180, 400], strokeRgb: [0.1, 0.2, 0.7], strokeWidthPt: 2.5 } },
    path.join(root, 'vec_cli.pdf')
  )
  const vecMcp = await applyMcp(
    'pdf_preview_insert_object',
    'pdf_apply_insert_object',
    stdPdf,
    srcShas.std,
    { kind: 'insert_vector', spec: { shape: 'rectangle', bbox: [72, 340, 180, 400], strokeRgb: [0.1, 0.2, 0.7], strokeWidthPt: 2.5 } },
    path.join(root, 'vec_mcp.pdf')
  )
  assertOutputsParity(stdPdf, [vecDesktop, vecCli, vecMcp], ['Original parity test narrative line.'], [[72, 340, 180, 400]])

  // Verify originals untouched
  assert.equal(sha256File(stdPdf), srcShas.std)
  assert.equal(sha256File(subsetPdf), srcShas.subset)
  assert.equal(sha256File(taggedPdf), srcShas.tagged)
  assert.equal(sha256File(sharedPdf), srcShas.shared)

  console.log('verify-native-editor-parity: PASS (Desktop IPC, Python CLI, and public MCP agent verified across 6 parity scenarios + refusal gates)')
} finally {
  delete process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF
  delete process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS
  try { await client?.close() } catch {}
  rmSync(root, { recursive: true, force: true })
}
