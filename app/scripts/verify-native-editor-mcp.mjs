/** Public MCP verification for native PDF editor tools (multi-process, security, and round-trips). */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { copyFileSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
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

const rootRaw = mkdtempSync(path.join(os.tmpdir(), 'wpt-native-mcp-'))
const deniedRaw = mkdtempSync(path.join(os.tmpdir(), 'wpt-native-mcp-denied-'))
const root = realpathSync(rootRaw)
const deniedRoot = realpathSync(deniedRaw)
const profile = isolatedAgentAccess(root, [root])

const srcPdf = path.join(root, 'workpaper.pdf')
const taggedPdf = path.join(root, 'tagged.pdf')
const outsidePdf = path.join(deniedRoot, 'outside.pdf')
const imgPng = path.join(root, 'seal.png')
const outsidePng = path.join(deniedRoot, 'outside.png')

const outPara = path.join(root, 'workpaper-para.pdf')
const outTb = path.join(root, 'workpaper-tb.pdf')
const outObj = path.join(root, 'workpaper-obj.pdf')
const outOutside = path.join(deniedRoot, 'forbidden.pdf')

const sha256File = (p) => createHash('sha256').update(readFileSync(p)).digest('hex')
const bindApproval = (sha, previewId, dest) =>
  createHash('sha256').update(`${sha}:${previewId}:${dest}`, 'utf8').digest('hex')

let client1
let client2

async function makeClient(name) {
  const client = new Client({ name, version: '1.0.0' })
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
  return client
}

async function callTool(client, name, args) {
  let reply
  try {
    reply = await client.callTool({ name, arguments: args })
  } catch (err) {
    return { error: true, body: String(err?.message ?? err) }
  }
  const body = (reply.content ?? []).map((c) => c.text ?? '').join('\n')
  assert(
    !/beforePngDataUrl|afterPngDataUrl|diffPngDataUrl|imageDataUrl|iVBORw0KGgo|traceback/i.test(body),
    `Unexpected image data URL or traceback in ${name}: ${body.slice(0, 200)}`
  )
  return { error: !!reply.isError, body }
}

async function expectOk(client, name, args) {
  const res = await callTool(client, name, args)
  assert(!res.error, `${name} failed: ${res.body}`)
  const parsed = JSON.parse(res.body)
  assert.equal(parsed.ok, true)
  return parsed.result
}

async function expectDenied(client, name, args, reason) {
  const res = await callTool(client, name, args)
  assert(res.error, `${name} unexpectedly succeeded (${reason}): ${res.body}`)
  return res.body
}

try {
  // Generate synthetic PDFs and PNG seal image
  const made = spawnSync(
    PY,
    [
      '-c',
      `
import sys, pathlib
from reportlab.pdfgen.canvas import Canvas
from PIL import Image

src_pdf, img_png = sys.argv[1], sys.argv[2]
c = Canvas(src_pdf, pagesize=(612, 792), invariant=1)
c.setFont("Helvetica", 11)
c.drawString(72, 700, "Audit revenue recognition memo requires review.")
c.drawString(72, 684, "Prepare quarterly summary schedule before year end.")
c.drawString(72, 620, "Cash and equivalents total: $12,450.00")
c.save()

im = Image.new("RGBA", (64, 64), (20, 90, 160, 180))
im.save(img_png, "PNG")
`,
      srcPdf,
      imgPng
    ],
    { cwd: ENGINE, encoding: 'utf8' }
  )
  assert.equal(made.status, 0, made.stderr)

  // Copy a tagged PDF created via engine fixture helper
  const madeTagged = spawnSync(
    PY,
    [
      '-c',
      `
import sys
from tests.test_native_editor_tagged import _make_tagged_pdf
pathlib_p = sys.argv[1]
open(pathlib_p, 'wb').write(_make_tagged_pdf())
`,
      taggedPdf
    ],
    { cwd: ENGINE, encoding: 'utf8' }
  )
  assert.equal(madeTagged.status, 0, madeTagged.stderr)

  copyFileSync(srcPdf, outsidePdf)
  copyFileSync(imgPng, outsidePng)
  const originalBytes = readFileSync(srcPdf)

  client1 = await makeClient('native-editor-mcp-1')
  client2 = await makeClient('native-editor-mcp-2')

  const tools = (await client1.listTools()).tools
  const names = tools.map((t) => t.name)
  assert.match(tools.find((t) => t.name === 'pdf_inspect_editable_content')?.description ?? '',
    /searchable copy of an eligible original.*before editing.*use that saved copy here/)
  for (const expectedName of [
    'pdf_inspect_editable_content',
    'pdf_inspect_fonts',
    'pdf_inspect_accessibility_structure',
    'pdf_preview_paragraph_edit',
    'pdf_apply_paragraph_edit',
    'pdf_preview_insert_text_box',
    'pdf_apply_insert_text_box',
    'pdf_preview_insert_object',
    'pdf_apply_insert_object',
    'pdf_compare_edited_copy'
  ]) {
    assert(names.includes(expectedName), `Missing MCP tool ${expectedName}`)
  }

  // Outside-root refusals
  await expectDenied(client1, 'pdf_inspect_editable_content', { path: outsidePdf, pageNumber: 1 }, 'outside source root')

  // Inspect content, fonts, accessibility
  const inspected = await expectOk(client1, 'pdf_inspect_editable_content', { path: srcPdf, pageNumber: 1 })
  assert(inspected.sha256 === sha256File(srcPdf))
  assert(Array.isArray(inspected.page.paragraphs) && inspected.page.paragraphs.length >= 1)
  const para = inspected.page.paragraphs.find((p) => p.text.includes('Audit revenue'))
  assert(para, 'Expected memo paragraph')

  const fonts = await expectOk(client1, 'pdf_inspect_fonts', {
    path: srcPdf,
    pageNumber: 1,
    expectedSha256: inspected.sha256
  })
  assert(Array.isArray(fonts.fonts))

  const taggedA11y = await expectOk(client1, 'pdf_inspect_accessibility_structure', { path: taggedPdf })
  assert.equal(taggedA11y.tagged, true)
  assert.equal(taggedA11y.validation.pdfUaClaimed, false)

  // Paragraph preview -> confirm security refusals -> apply
  const paraOp = {
    kind: 'replace_paragraph',
    paragraphId: para.id,
    text: 'Audit revenue recognition memo updated and confirmed cleanly.'
  }
  const paraPrev = await expectOk(client1, 'pdf_preview_paragraph_edit', {
    path: srcPdf,
    pageNumber: 1,
    expectedSha256: inspected.sha256,
    operation: paraOp
  })
  assert(paraPrev.previewId)

  await expectDenied(
    client1,
    'pdf_apply_paragraph_edit',
    {
      path: srcPdf,
      pageNumber: 1,
      expectedSha256: inspected.sha256,
      previewId: paraPrev.previewId,
      operation: paraOp,
      output: outPara,
      userApproved: false,
      approvalBinding: bindApproval(inspected.sha256, paraPrev.previewId, outPara)
    },
    'userApproved=false'
  )

  await expectDenied(
    client1,
    'pdf_apply_paragraph_edit',
    {
      path: srcPdf,
      pageNumber: 1,
      expectedSha256: inspected.sha256,
      previewId: paraPrev.previewId,
      operation: paraOp,
      output: outPara,
      userApproved: true,
      approvalBinding: '0'.repeat(64)
    },
    'wrong approvalBinding'
  )

  await expectDenied(
    client1,
    'pdf_apply_paragraph_edit',
    {
      path: srcPdf,
      pageNumber: 1,
      expectedSha256: inspected.sha256,
      previewId: paraPrev.previewId,
      operation: paraOp,
      output: srcPdf,
      userApproved: true,
      approvalBinding: bindApproval(inspected.sha256, paraPrev.previewId, srcPdf)
    },
    'overwrite source'
  )

  await expectDenied(
    client1,
    'pdf_apply_paragraph_edit',
    {
      path: srcPdf,
      pageNumber: 1,
      expectedSha256: inspected.sha256,
      previewId: paraPrev.previewId,
      operation: paraOp,
      output: outOutside,
      userApproved: true,
      approvalBinding: bindApproval(inspected.sha256, paraPrev.previewId, outOutside)
    },
    'outside output root'
  )

  const paraApplied = await expectOk(client1, 'pdf_apply_paragraph_edit', {
    path: srcPdf,
    pageNumber: 1,
    expectedSha256: inspected.sha256,
    previewId: paraPrev.previewId,
    operation: paraOp,
    output: outPara,
    userApproved: true,
    approvalBinding: bindApproval(inspected.sha256, paraPrev.previewId, outPara)
  })
  assert.equal(paraApplied.output, outPara)

  // Overwrite existing output refused
  await expectDenied(
    client1,
    'pdf_apply_paragraph_edit',
    {
      path: srcPdf,
      pageNumber: 1,
      expectedSha256: inspected.sha256,
      previewId: paraPrev.previewId,
      operation: paraOp,
      output: outPara,
      userApproved: true,
      approvalBinding: bindApproval(inspected.sha256, paraPrev.previewId, outPara)
    },
    'overwrite already-written destination'
  )

  // Cross-process test: preview on client1 -> apply on client2
  const tbOp = {
    kind: 'insert_textbox',
    spec: {
      bbox: [72, 320, 320, 400],
      text: 'MCP Inserted Review Note\nPrepared independently.',
      fontFamily: 'Liberation Sans',
      fontSizePt: 11,
      bold: true,
      colorRgb: [0.1, 0.25, 0.55]
    }
  }
  const tbPrev = await expectOk(client1, 'pdf_preview_insert_text_box', {
    path: srcPdf,
    pageNumber: 1,
    expectedSha256: inspected.sha256,
    operation: tbOp
  })
  const tbApplied = await expectOk(client2, 'pdf_apply_insert_text_box', {
    path: srcPdf,
    pageNumber: 1,
    expectedSha256: inspected.sha256,
    previewId: tbPrev.previewId,
    operation: tbOp,
    output: outTb,
    userApproved: true,
    approvalBinding: bindApproval(inspected.sha256, tbPrev.previewId, outTb)
  })
  assert.equal(tbApplied.output, outTb)

  // Image asset approval + object insert
  await expectDenied(
    client1,
    'pdf_preview_insert_object',
    {
      path: srcPdf,
      pageNumber: 1,
      expectedSha256: inspected.sha256,
      operation: {
        kind: 'insert_image',
        imagePath: outsidePng,
        bbox: [400, 320, 464, 384]
      }
    },
    'outside asset root imagePath'
  )

  const objOp = {
    kind: 'insert_image',
    imagePath: imgPng,
    bbox: [400, 320, 464, 384],
    altText: 'Audit stamp seal'
  }
  const objPrev = await expectOk(client1, 'pdf_preview_insert_object', {
    path: srcPdf,
    pageNumber: 1,
    expectedSha256: inspected.sha256,
    operation: objOp
  })
  await expectOk(client2, 'pdf_apply_insert_object', {
    path: srcPdf,
    pageNumber: 1,
    expectedSha256: inspected.sha256,
    previewId: objPrev.previewId,
    operation: objOp,
    output: outObj,
    userApproved: true,
    approvalBinding: bindApproval(inspected.sha256, objPrev.previewId, outObj)
  })

  // P0-2: Overwrite imgPng on disk after preview -> apply MUST be denied (PREVIEW_MISMATCH) with zero output
  const swapOut = path.join(root, 'swap-denied.pdf')
  const swapOp = { kind: 'insert_image', imagePath: imgPng, bbox: [300, 320, 364, 384], altText: 'Swap seal' }
  const swapPrev = await expectOk(client1, 'pdf_preview_insert_object', {
    path: srcPdf,
    pageNumber: 1,
    expectedSha256: inspected.sha256,
    operation: swapOp
  })
  spawnSync(
    PY,
    ['-c', `from PIL import Image; Image.new('RGB',(24,24),(0,0,255)).save(${JSON.stringify(imgPng)},'PNG')`],
    { encoding: 'utf-8' }
  )
  await expectDenied(
    client2,
    'pdf_apply_insert_object',
    {
      path: srcPdf,
      pageNumber: 1,
      expectedSha256: inspected.sha256,
      previewId: swapPrev.previewId,
      operation: swapOp,
      output: swapOut,
      userApproved: true,
      approvalBinding: bindApproval(inspected.sha256, swapPrev.previewId, swapOut)
    },
    'image file swapped on disk after preview (P0-2)'
  )

  // Compare edited copy with source
  const compared = await expectOk(client2, 'pdf_compare_edited_copy', {
    sourcePath: srcPdf,
    editedPath: outPara,
    pageNumber: 1
  })
  assert(compared.changedPixels > 0, 'Expected visual delta between source and edited copy')
  assert(compared.retainedHistoryNotice)

  // Stale-document rejection: touch/modify source bytes and try applying with old SHA in client2
  const mutatedPdf = path.join(root, 'mutated.pdf')
  copyFileSync(outTb, mutatedPdf)
  const staleTbOp = {
    kind: 'insert_textbox',
    spec: {
      bbox: [72, 460, 320, 520],
      text: 'Note that becomes stale'
    }
  }
  const mutatedInsp = await expectOk(client1, 'pdf_inspect_editable_content', { path: mutatedPdf, pageNumber: 1 })
  const stalePrev = await expectOk(client1, 'pdf_preview_insert_text_box', {
    path: mutatedPdf,
    pageNumber: 1,
    expectedSha256: mutatedInsp.sha256,
    operation: staleTbOp
  })
  copyFileSync(outObj, mutatedPdf)
  await expectDenied(
    client2,
    'pdf_apply_insert_text_box',
    {
      path: mutatedPdf,
      pageNumber: 1,
      expectedSha256: mutatedInsp.sha256,
      previewId: stalePrev.previewId,
      operation: staleTbOp,
      output: path.join(root, 'stale-should-fail.pdf'),
      userApproved: true,
      approvalBinding: bindApproval(mutatedInsp.sha256, stalePrev.previewId, path.join(root, 'stale-should-fail.pdf'))
    },
    'stale SHA after disk mutation'
  )

  // Ensure original untouched
  assert.deepEqual(readFileSync(srcPdf), originalBytes)
  console.log('verify-native-editor-mcp: PASS (10 tools, multi-process, TOCTOU/P0-2/stale/caller-asserted binding gates verified)')
} finally {
  if (client1) await client1.close().catch(() => {})
  if (client2) await client2.close().catch(() => {})
  rmSync(rootRaw, { recursive: true, force: true })
  rmSync(deniedRaw, { recursive: true, force: true })
}
