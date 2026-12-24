/** Public MCP verification for native PDF editor tools (multi-process, security, and round-trips). */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { copyFileSync, existsSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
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
const handoffFile = path.join(root, 'native-editor-handoffs.json')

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
        WPT_LIVE_ENDPOINT: path.join(root, 'no-live-endpoint.json'),
        WPT_NATIVE_EDITOR_HANDOFF_FILE: handoffFile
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
    'pdf_handoff_propose',
    'pdf_handoff_list',
    'pdf_compare_edited_copy'
  ]) {
    assert(names.includes(expectedName), `Missing MCP tool ${expectedName}`)
  }

  // Outside-root & escaping-symlink refusals
  await expectDenied(client1, 'pdf_inspect_editable_content', { path: outsidePdf, pageNumber: 1 }, 'outside source root')
  if (process.platform !== 'win32') {
    const linkPdf = path.join(root, 'escape-link.pdf')
    const linkPng = path.join(root, 'escape-link.png')
    const linkOut = path.join(root, 'escape-out.pdf')
    symlinkSync(outsidePdf, linkPdf)
    symlinkSync(outsidePng, linkPng)
    symlinkSync(path.join(deniedRoot, 'nonexistent.pdf'), linkOut)
    await expectDenied(client1, 'pdf_inspect_editable_content', { path: linkPdf, pageNumber: 1 }, 'symlink escaping root')
    await expectDenied(client1, 'pdf_preview_insert_object', {
      path: srcPdf, pageNumber: 1, expectedSha256: sha256File(srcPdf),
      operation: { kind: 'insert_image', imagePath: linkPng, bbox: [400, 320, 464, 384] }
    }, 'image symlink escaping root')
    await expectDenied(client1, 'pdf_handoff_propose', {
      path: srcPdf, pageNumber: 1, output: linkOut, reason: 'should fail',
      operation: { kind: 'insert_textbox', spec: { bbox: [72, 320, 260, 380], text: 'Nope' } }
    }, 'dangling output symlink')
  }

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

  // Paragraph preview -> Document Production single-use server-held previewId -> apply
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
  assert.match(paraPrev.previewId, /^mcpprev_[0-9a-f-]{36}$/i)

  await expectDenied(
    client1,
    'pdf_apply_paragraph_edit',
    { previewId: paraPrev.previewId, expectedSha256: inspected.sha256, output: outPara, userConfirmed: false },
    'userConfirmed=false'
  )

  await expectDenied(
    client1,
    'pdf_apply_paragraph_edit',
    { previewId: 'mcpprev_00000000-0000-4000-8000-000000000000', expectedSha256: inspected.sha256, output: outPara, userConfirmed: true },
    'forged previewId'
  )

  await expectDenied(
    client2,
    'pdf_apply_paragraph_edit',
    { previewId: paraPrev.previewId, expectedSha256: inspected.sha256, output: outPara, userConfirmed: true },
    'foreign process cannot redeem server-held previewId'
  )

  await expectDenied(
    client1,
    'pdf_apply_paragraph_edit',
    { previewId: paraPrev.previewId, expectedSha256: inspected.sha256, output: srcPdf, userConfirmed: true },
    'overwrite source'
  )

  await expectDenied(
    client1,
    'pdf_apply_paragraph_edit',
    { previewId: paraPrev.previewId, expectedSha256: inspected.sha256, output: outOutside, userConfirmed: true },
    'outside output root'
  )

  // Note: failed apply calls above that passed Zod consumed the single-use previewId before validation?
  // Re-check: overwrite/outside failures consumed previewId by design (one-time use!). Fresh preview for happy path:
  const paraPrev2 = await expectOk(client1, 'pdf_preview_paragraph_edit', {
    path: srcPdf,
    pageNumber: 1,
    expectedSha256: inspected.sha256,
    operation: paraOp
  })
  const paraApplied = await expectOk(client1, 'pdf_apply_paragraph_edit', {
    previewId: paraPrev2.previewId,
    expectedSha256: inspected.sha256,
    output: outPara,
    userConfirmed: true
  })
  assert.equal(paraApplied.output, outPara)

  // Reuse of consumed previewId & overwrite existing output refused
  await expectDenied(
    client1,
    'pdf_apply_paragraph_edit',
    { previewId: paraPrev2.previewId, expectedSha256: inspected.sha256, output: path.join(root, 'reuse.pdf'), userConfirmed: true },
    'reused previewId'
  )

  // Text box preview -> apply (matching server process)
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
  const tbApplied = await expectOk(client1, 'pdf_apply_insert_text_box', {
    previewId: tbPrev.previewId,
    expectedSha256: inspected.sha256,
    output: outTb,
    userConfirmed: true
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
  await expectOk(client1, 'pdf_apply_insert_object', {
    previewId: objPrev.previewId,
    expectedSha256: inspected.sha256,
    output: outObj,
    userConfirmed: true
  })

  // Image swapped on disk after preview -> apply MUST be denied (IMAGE_CHANGED) with zero output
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
    client1,
    'pdf_apply_insert_object',
    { previewId: swapPrev.previewId, expectedSha256: inspected.sha256, output: swapOut, userConfirmed: true },
    'image file swapped on disk after preview'
  )
  assert.equal(existsSync(swapOut), false)

  // Evidence-impacting edit MUST be refused on direct MCP apply even with userConfirmed=true (ED-9)
  const linkedPdf = path.join(root, 'linked-binder.pdf')
  const madeLinked = spawnSync(
    PY,
    [
      '-c',
      `import sys, pikepdf
from pikepdf import Dictionary, Name
from workpaper_engine import session_store
pdf = pikepdf.Pdf.new()
pg = pdf.add_blank_page(page_size=(612, 792))
f1 = pdf.make_indirect(Dictionary(Type=Name('/Font'), Subtype=Name('/Type1'), BaseFont=Name('/Helvetica')))
pg.Resources = Dictionary(Font=Dictionary(F1=f1))
pg.Contents = pdf.make_stream(b'BT /F1 11 Tf 1 0 0 1 72 700 Tm (Evidence linked figure 42.00 line.) Tj ET')
session_store.embed_session(pdf, {
    'formatVersion': 14,
    'pages': [{'id': 'ev-page', 'status': 'prepared'}],
    'tapes': [{'id': 'ev-tape', 'page': 'ev-page', 'totalCents': 4200,
               'entries': [{'op': '+', 'amount': '42.00', 'cents': 4200,
                            'source': {'page': 'ev-page', 'text': '42.00', 'rect': [0.10, 0.09, 0.45, 0.15]}}]}],
})
pdf.save(sys.argv[1])`,
      linkedPdf
    ],
    { cwd: ENGINE, encoding: 'utf8' }
  )
  assert.equal(madeLinked.status, 0, madeLinked.stderr)
  const linkedInsp = await expectOk(client1, 'pdf_inspect_editable_content', { path: linkedPdf, pageNumber: 1 })
  const linkedPara = linkedInsp.page.paragraphs[0]
  const linkedPrev = await expectOk(client1, 'pdf_preview_paragraph_edit', {
    path: linkedPdf,
    pageNumber: 1,
    expectedSha256: linkedInsp.sha256,
    operation: { kind: 'replace_paragraph', paragraphId: linkedPara.id, text: 'Changed linked 43.00 line.' }
  })
  assert.equal(linkedPrev.requiresDesktopApproval, true)
  const linkedDeniedOut = path.join(root, 'linked-direct-denied.pdf')
  const linkedErr = await expectDenied(
    client1,
    'pdf_apply_paragraph_edit',
    { previewId: linkedPrev.previewId, expectedSha256: linkedInsp.sha256, output: linkedDeniedOut, userConfirmed: true },
    'evidence-impacting edit cannot be self-approved by agent'
  )
  assert.match(linkedErr, /EVIDENCE_APPROVAL_REQUIRED/)
  assert.equal(existsSync(linkedDeniedOut), false)

  // EDR-12: Verify every object/textbox mutation kind over linked evidence reports impact & refuses direct MCP apply
  const linkedObjPdf = path.join(root, 'linked-objects-binder.pdf')
  const madeLinkedObj = spawnSync(
    PY,
    [
      '-c',
      `import sys, json, io, pikepdf
from PIL import Image
from workpaper_engine import session_store
from workpaper_engine.native_editor.object_editor import insert_image_bytes, insert_vector_bytes
from workpaper_engine.native_editor.textbox_editor import insert_text_box_bytes

pdf = pikepdf.Pdf.new()
pdf.add_blank_page(page_size=(612, 792))
buf = io.BytesIO(); pdf.save(buf); base = buf.getvalue()

img_buf = io.BytesIO(); Image.new('RGB', (40, 40), (30, 80, 150)).save(img_buf, 'PNG')
b1, im_meta = insert_image_bytes(base, 0, img_buf.getvalue(), {'bbox': [80, 80, 160, 160]})
b2, tb_meta = insert_text_box_bytes(b1, 0, {'text': 'Evidence TB', 'bbox': [80, 180, 220, 220], 'fontFamily': 'Liberation Sans', 'fontSizePt': 11}, refuse_overlap=False)
b3, v_meta = insert_vector_bytes(b2, 0, {'shape': 'rectangle', 'bbox': [100, 100, 200, 200], 'fillRgb': [0.8, 0.2, 0.2]}, refuse_overlap=False)

with pikepdf.open(io.BytesIO(b3)) as out_pdf:
    session_store.embed_session(out_pdf, {
        'formatVersion': 14,
        'pages': [{'id': 'ev-obj-page', 'status': 'prepared'}],
        'tapes': [{'id': 'ev-obj-tape', 'page': 'ev-obj-page', 'totalCents': 817500,
                   'entries': [{'op': '+', 'amount': '8,175.00', 'cents': 817500,
                                'source': {'page': 'ev-obj-page', 'text': '8,175.00', 'rect': [0.12, 0.10, 0.30, 0.26]}}]}],
    })
    out_pdf.save(sys.argv[1])
print(json.dumps({'im': im_meta['objectId'], 'tb': tb_meta['objectId'], 'vec': v_meta['objectId']}))`,
      linkedObjPdf
    ],
    { cwd: ENGINE, encoding: 'utf8' }
  )
  assert.equal(madeLinkedObj.status, 0, madeLinkedObj.stderr)
  const linkedObjIds = JSON.parse(madeLinkedObj.stdout.trim())
  const linkedObjInsp = await expectOk(client1, 'pdf_inspect_editable_content', { path: linkedObjPdf, pageNumber: 1 })
  const edr12Cases = [
    ['pdf_preview_insert_object', 'pdf_apply_insert_object', { kind: 'transform_image', objectId: linkedObjIds.im, patch: { bbox: [90, 90, 170, 170] }, refuseOverlap: false }],
    ['pdf_preview_insert_object', 'pdf_apply_insert_object', { kind: 'delete_object', objectId: linkedObjIds.im }],
    ['pdf_preview_insert_text_box', 'pdf_apply_insert_text_box', { kind: 'update_textbox', objectId: linkedObjIds.tb, patch: { bbox: [80, 400, 220, 440] }, refuseOverlap: false }],
    ['pdf_preview_insert_text_box', 'pdf_apply_insert_text_box', { kind: 'delete_textbox', objectId: linkedObjIds.tb }],
    ['pdf_preview_insert_object', 'pdf_apply_insert_object', { kind: 'align_objects', objectIds: [linkedObjIds.im, linkedObjIds.tb], alignment: 'right' }],
    ['pdf_preview_insert_object', 'pdf_apply_insert_object', { kind: 'insert_vector', spec: { shape: 'rectangle', bbox: [95, 95, 165, 165], fillRgb: [0.1, 0.5, 0.2] }, refuseOverlap: false }],
    ['pdf_preview_insert_object', 'pdf_apply_insert_object', { kind: 'reorder_object', objectId: linkedObjIds.vec, action: 'send_to_back' }]
  ]
  for (const [prevTool, applyTool, op] of edr12Cases) {
    const pv = await expectOk(client1, prevTool, {
      path: linkedObjPdf,
      pageNumber: 1,
      expectedSha256: linkedObjInsp.sha256,
      operation: op
    })
    assert(pv.evidenceImpact.invalidatedLinkCount > 0, `EDR-12: ${op.kind} failed to flag overlapping evidence`)
    assert.equal(pv.requiresDesktopApproval, true, `EDR-12: ${op.kind} must require desktop approval`)
    const dOut = path.join(root, `edr12-denied-${op.kind}.pdf`)
    const dErr = await expectDenied(
      client1,
      applyTool,
      { previewId: pv.previewId, expectedSha256: linkedObjInsp.sha256, output: dOut, userConfirmed: true },
      `EDR-12: direct MCP apply of ${op.kind} over evidence`
    )
    assert.match(dErr, /EVIDENCE_APPROVAL_REQUIRED/)
    assert.equal(existsSync(dOut), false)
  }

  // Agent-to-desktop handoff queue (client1 proposes -> client2 sees it -> output NOT written!)
  const handoffOut = path.join(root, 'handoff-out.pdf')
  const proposed = await expectOk(client1, 'pdf_handoff_propose', {
    path: srcPdf,
    pageNumber: 1,
    output: handoffOut,
    reason: 'Request human review of memo update',
    operation: paraOp
  })
  assert.equal(proposed.queued, true)
  assert.equal(existsSync(handoffOut), false, 'handoff propose must NOT write output PDF')
  const listed = await expectOk(client2, 'pdf_handoff_list', {})
  assert(listed.proposals.some((h) => h.id === proposed.handoff.id && h.status === 'pending'))

  // Compare edited copy with source
  const compared = await expectOk(client2, 'pdf_compare_edited_copy', {
    sourcePath: srcPdf,
    editedPath: outPara,
    pageNumber: 1
  })
  assert(compared.changedPixels > 0, 'Expected visual delta between source and edited copy')
  assert(compared.retainedHistoryNotice)

  // Stale-document rejection: mutate source bytes and try applying with old SHA
  const mutatedPdf = path.join(root, 'mutated.pdf')
  copyFileSync(outTb, mutatedPdf)
  const staleTbOp = {
    kind: 'insert_textbox',
    spec: { bbox: [72, 460, 320, 520], text: 'Note that becomes stale' }
  }
  const mutatedInsp = await expectOk(client1, 'pdf_inspect_editable_content', { path: mutatedPdf, pageNumber: 1 })
  const stalePrev = await expectOk(client1, 'pdf_preview_insert_text_box', {
    path: mutatedPdf,
    pageNumber: 1,
    expectedSha256: mutatedInsp.sha256,
    operation: staleTbOp
  })
  copyFileSync(outObj, mutatedPdf)
  const staleOut = path.join(root, 'stale-should-fail.pdf')
  await expectDenied(
    client1,
    'pdf_apply_insert_text_box',
    { previewId: stalePrev.previewId, expectedSha256: mutatedInsp.sha256, output: staleOut, userConfirmed: true },
    'stale SHA after disk mutation'
  )
  assert.equal(existsSync(staleOut), false)

  // Ensure original untouched
  assert.deepEqual(readFileSync(srcPdf), originalBytes)
  console.log('verify-native-editor-mcp: PASS (12 tools, server-held single-use previewId, symlink/root/TOCTOU/handoff gates verified)')
} finally {
  if (client1) await client1.close().catch(() => {})
  if (client2) await client2.close().catch(() => {})
  rmSync(rootRaw, { recursive: true, force: true })
  rmSync(deniedRaw, { recursive: true, force: true })
}
