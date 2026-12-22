/**
 * Stage 1 Round 2 Real Stdio MCP Acceptance Test (S1/S2/S3/S4/S6/S7/S8/S10/S11).
 *
 * Verifies:
 * - S1: File symlink repointed after preview across portfolio, assemble, pdfa_convert,
 *       attachments_add, and marks_apply (watermark.imagePath).
 * - S2: All 4 link tests changed between preview and write:
 *       (1) file link, (2) parent folder link, (3) output folder link, (4) dangling link.
 *       Also tests initial escaping/dangling links, relative paths, and root revocation.
 * - S3: Workflow preview returns checkpointPath; existing non-checkpoint refused under suffix.
 * - S4: Assembly uses unified `items` key and preserves nested grouped docs over MCP.
 * - S6: Unknown workflow refused on preview; deskew/workflow returns real losses.
 * - S7/C3: One-time previewId use; modified input between preview and apply refused.
 * - S10: Extract attachments from signed PDF succeeds over MCP.
 * - S11: Bates batch with existing second output fails cleanly on preview with zero writes.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import {
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  symlinkSync,
  unlinkSync,
  writeFileSync
} from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const app = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const engine = path.resolve(app, '../engine')
const python = path.join(engine, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')

const approvedRaw = mkdtempSync(path.join(os.tmpdir(), 'prod-s1r2-ok-'))
const outsideRaw = mkdtempSync(path.join(os.tmpdir(), 'prod-s1r2-out-'))
const approved = realpathSync(approvedRaw)
const outside = realpathSync(outsideRaw)
const access = isolatedAgentAccess(approved, [approved])
const sha = (f) => createHash('sha256').update(readFileSync(f)).digest('hex')

function runPy(code, args) {
  const res = spawnSync(python, ['-c', code, ...args], { cwd: engine, encoding: 'utf8' })
  assert.equal(res.status, 0, res.stderr || res.stdout)
}

function makePdf(target, label) {
  runPy(`
from pathlib import Path
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
import sys
ttf = Path("../app/src/renderer/public/pdfjs/standard_fonts/LiberationSans-Regular.ttf").resolve()
pdfmetrics.registerFont(TTFont("LPLibSans", str(ttf)))
c = Canvas(sys.argv[1], invariant=1, initialFontName="LPLibSans")
c.setTitle("Test Doc")
c.setAuthor("Synthetic Author")
c.setFont("LPLibSans", 11)
c.drawString(54, 720, sys.argv[2])
c.showPage()
c.save()
`, [target, label])
}

function makeSearchableScan(target) {
  runPy(`
from io import BytesIO
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
import sys
img = Image.new("RGB", (612, 792), (248, 246, 242))
d = ImageDraw.Draw(img)
for y in range(120, 420, 40):
    d.line([(80, y), (520, y)], fill=(40, 40, 40), width=3)
img = img.rotate(2.2, expand=False, fillcolor=(248, 246, 242))
b = BytesIO()
img.save(b, format="PNG")
c = Canvas(sys.argv[1], pagesize=letter, invariant=1)
c.drawImage(ImageReader(BytesIO(b.getvalue())), 0, 0, width=612, height=792)
t = c.beginText(72, 700)
t.setFont("Helvetica", 12)
t.setTextRenderMode(3)
t.textLine("Searchable Invoice $8,175.00")
c.drawText(t)
c.showPage()
c.save()
`, [target])
}

function makeSignedWithAttachment(target) {
  runPy(`
import pikepdf, sys
from pikepdf import Array, Dictionary, Name
from reportlab.pdfgen.canvas import Canvas
raw = sys.argv[1] + ".raw.pdf"
c = Canvas(raw, invariant=1)
c.drawString(54, 720, "Signed PDF")
c.showPage()
c.save()
with pikepdf.open(raw) as pdf:
    sf = pdf.make_indirect(Dictionary(FT=Name("/Sig"), T=pikepdf.String("S1"), V=Dictionary(Filter=Name("/Adobe.PPKLite"))))
    pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([sf]), SigFlags=3)
    pdf.attachments["memo.txt"] = b"SIGNED_ATT_OK"
    pdf.save(sys.argv[1])
import os; os.unlink(raw)
`, [target])
}

function makePng(target, color = [200, 100, 50]) {
  runPy(`
from PIL import Image
import sys
Image.new("RGB", (60, 40), tuple(int(x) for x in sys.argv[2:5])).save(sys.argv[1])
`, [target, ...color.map(String)])
}

function replaceSymlink(linkPath, newTarget) {
  try { unlinkSync(linkPath) } catch { /* ignore */ }
  symlinkSync(newTarget, linkPath)
}

function writeRoots(roots) {
  const rootsFile = path.join(access.env.HOME, 'Library/Application Support/workpaper-binder/agent-roots.json')
  const altFile = path.join(access.env.XDG_CONFIG_HOME || '', 'workpaper-binder/agent-roots.json')
  for (const f of [rootsFile, altFile]) {
    if (f && existsSync(path.dirname(f))) {
      writeFileSync(f, JSON.stringify({ roots }, null, 2) + '\n', 'utf-8')
    }
  }
}

const client = new Client({ name: 'production-s1r2-mcp-verifier', version: '1.0.0' })
const checks = []

async function callExpectError(label, tool, args) {
  const reply = await client.callTool({ name: tool, arguments: args })
  const text = reply.content.map((c) => c.text || '').join('')
  assert.equal(Boolean(reply.isError), true, `[${label}] expected error but succeeded: ${text}`)
  checks.push({ label, status: 'refused' })
  return text
}

async function callOk(label, tool, args) {
  const reply = await client.callTool({ name: tool, arguments: args })
  const text = reply.content.map((c) => c.text || '').join('')
  assert.equal(Boolean(reply.isError), false, `[${label}] unexpected error: ${text}`)
  checks.push({ label, status: 'ok' })
  return JSON.parse(text)
}

try {
  const inPdf = path.join(approved, 'in.pdf')
  const nestedPdf = path.join(approved, 'nested.pdf')
  const scanPdf = path.join(approved, 'scan.pdf')
  const signedPdf = path.join(approved, 'signed.pdf')
  const okTxt = path.join(approved, 'ok.txt')
  const okImg = path.join(approved, 'ok.png')

  const secretPdf = path.join(outside, 'secret.pdf')
  const secretTxt = path.join(outside, 'secret.txt')
  const secretImg = path.join(outside, 'secret.png')
  const secretOutDir = path.join(outside, 'secret_dir')
  mkdirSync(secretOutDir, { recursive: true })

  makePdf(inPdf, 'Approved Doc $8,175.00')
  makePdf(nestedPdf, 'Approved Nested $250.00')
  makeSearchableScan(scanPdf)
  makeSignedWithAttachment(signedPdf)
  writeFileSync(okTxt, 'APPROVED_ATTACHMENT')
  makePng(okImg, [30, 120, 200])

  makePdf(secretPdf, 'OUTSIDE_SECRET_DO_NOT_READ')
  writeFileSync(secretTxt, 'OUTSIDE_SECRET_TEXT')
  makePng(secretImg, [255, 0, 0])

  await client.connect(new StdioClientTransport({
    command: process.execPath,
    args: [path.join(app, 'out/mcp-server.cjs')],
    env: {
      ...process.env,
      ...access.env,
      WPT_NO_LIVE: '1',
      WPT_PRODUCTION_HANDOFF_FILE: path.join(approved, 'handoffs.json')
    }
  }))

  // -------------------------------------------------------------------------
  // S1: File symlink inside approved repointed to outside between preview & apply
  // -------------------------------------------------------------------------
  const symPdf = path.join(approved, 'sym_nested.pdf')
  const symTxt = path.join(approved, 'sym_nested.txt')
  const symImg = path.join(approved, 'sym_img.png')
  replaceSymlink(symPdf, nestedPdf)
  replaceSymlink(symTxt, okTxt)
  replaceSymlink(symImg, okImg)

  // S1a: portfolio
  {
    const out = path.join(approved, 's1_portfolio.pdf')
    const p = await callOk('S1 portfolio preview', 'production_operation_preview', {
      operation: 'production_portfolio_create',
      output: out,
      params: { files: [{ sourcePath: symPdf }] }
    })
    replaceSymlink(symPdf, secretPdf)
    await callExpectError('S1 portfolio symlink repointed', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert(!existsSync(out))
    replaceSymlink(symPdf, nestedPdf)
  }

  // S1b: assemble
  {
    const out = path.join(approved, 's1_assemble.pdf')
    const p = await callOk('S1 assemble preview', 'production_operation_preview', {
      operation: 'production_assemble',
      output: out,
      params: { items: [{ kind: 'document', sourcePath: symPdf }] }
    })
    replaceSymlink(symPdf, secretPdf)
    await callExpectError('S1 assemble symlink repointed', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert(!existsSync(out))
    replaceSymlink(symPdf, nestedPdf)
  }

  // S1c: pdfa embedded_files (P6: pdfa-3b is refused; test symlink guard on pdfa-2b)
  {
    const out = path.join(approved, 's1_pdfa2.pdf')
    await callExpectError('P6 pdfa-3b refused', 'production_operation_preview', {
      operation: 'production_pdfa_convert',
      path: inPdf,
      output: out,
      params: { profile: 'pdfa-3b', embedded_files: [{ path: symTxt }] }
    })
    const p = await callOk('S1 pdfa embedded preview', 'production_operation_preview', {
      operation: 'production_pdfa_convert',
      path: inPdf,
      output: out,
      params: { profile: 'pdfa-2b', embedded_files: [{ path: symTxt }] }
    })
    replaceSymlink(symTxt, secretTxt)
    await callExpectError('S1 pdfa embedded symlink repointed', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert(!existsSync(out))
    replaceSymlink(symTxt, okTxt)
  }

  // S1d: attachments_add
  {
    const out = path.join(approved, 's1_att.pdf')
    const p = await callOk('S1 attachments_add preview', 'production_operation_preview', {
      operation: 'production_attachments_add',
      path: inPdf,
      output: out,
      params: { attachment_path: symTxt }
    })
    replaceSymlink(symTxt, secretTxt)
    await callExpectError('S1 attachments_add symlink repointed', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert(!existsSync(out))
    replaceSymlink(symTxt, okTxt)
  }

  // S1e: watermark.imagePath
  {
    const out = path.join(approved, 's1_wm.pdf')
    const p = await callOk('S1 watermark preview', 'production_operation_preview', {
      operation: 'production_marks_apply',
      path: inPdf,
      output: out,
      params: { watermark: { kind: 'image', imagePath: symImg } }
    })
    replaceSymlink(symImg, secretImg)
    await callExpectError('S1 watermark symlink repointed', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert(!existsSync(out))
  }

  // -------------------------------------------------------------------------
  // S2: All 4 required link tests changed between preview & write + relative paths
  // -------------------------------------------------------------------------
  // S2-1: File link (top-level input) changed between preview and apply
  {
    const out = path.join(approved, 's2_filelink.pdf')
    const fl = path.join(approved, 'file_link.pdf')
    replaceSymlink(fl, inPdf)
    const p = await callOk('S2-1 file link preview', 'production_operation_preview', {
      operation: 'production_optimize',
      path: fl,
      output: out,
      params: { profile: 'office' }
    })
    replaceSymlink(fl, secretPdf)
    await callExpectError('S2-1 file link repointed', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert(!existsSync(out))
  }

  // S2-2: Parent folder link changed between preview and apply
  {
    const subOk = path.join(approved, 'sub_ok')
    mkdirSync(subOk, { recursive: true })
    const parentLink = path.join(approved, 'parent_link')
    replaceSymlink(parentLink, subOk)
    const outViaParent = path.join(parentLink, 'written.pdf')
    const p = await callOk('S2-2 parent folder link preview', 'production_operation_preview', {
      operation: 'production_optimize',
      path: inPdf,
      output: outViaParent,
      params: { profile: 'office' }
    })
    replaceSymlink(parentLink, secretOutDir)
    await callExpectError('S2-2 parent folder link repointed', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert(!existsSync(path.join(secretOutDir, 'written.pdf')))
  }

  // S2-3: Output folder link (initially escaping AND changed between preview & apply)
  {
    const outDirEscape = path.join(approved, 'out_dir_escape')
    replaceSymlink(outDirEscape, secretOutDir)
    await callExpectError('S2-3a initial escaping output_dir link', 'production_operation_preview', {
      operation: 'production_bates_batch',
      output_dir: outDirEscape,
      params: { documents: [{ sourcePath: inPdf }] }
    })
    assert.equal(existsSync(path.join(secretOutDir, 'bates_001_in.pdf')), false)

    const outDirSafe = path.join(approved, 'out_dir_safe')
    mkdirSync(outDirSafe, { recursive: true })
    const outDirFlip = path.join(approved, 'out_dir_flip')
    const p = await callOk('S2-3b output_dir preview', 'production_operation_preview', {
      operation: 'production_bates_batch',
      output_dir: outDirFlip,
      params: { documents: [{ sourcePath: inPdf }] }
    })
    replaceSymlink(outDirFlip, secretOutDir)
    await callExpectError('S2-3b output_dir turned into link after preview', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert.equal(existsSync(path.join(secretOutDir, 'bates_001_in.pdf')), false)
  }

  // S2-4: Dangling link (initially AND planted between preview & apply)
  {
    const danglingDir = path.join(approved, 'dangling_dir')
    replaceSymlink(danglingDir, path.join(outside, 'created_outside_via_dangling'))
    await callExpectError('S2-4a initial dangling output_dir', 'production_operation_preview', {
      operation: 'production_bates_batch',
      output_dir: danglingDir,
      params: { documents: [{ sourcePath: inPdf }] }
    })
    assert(!existsSync(path.join(outside, 'created_outside_via_dangling')))

    const outFile = path.join(approved, 'dangling_target.pdf')
    const p = await callOk('S2-4b output preview before dangling', 'production_operation_preview', {
      operation: 'production_optimize',
      path: inPdf,
      output: outFile,
      params: { profile: 'office' }
    })
    const outsideNonExist = path.join(outside, 'dangling_written.pdf')
    replaceSymlink(outFile, outsideNonExist)
    await callExpectError('S2-4b dangling output link planted after preview', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert(!existsSync(outsideNonExist))
    assert(lstatSync(outFile).isSymbolicLink())
  }

  // Relative paths refused at MCP
  await callExpectError('S2 relative path', 'production_operation_preview', {
    operation: 'production_optimize',
    path: 'in.pdf',
    output: path.join(approved, 'rel_out.pdf')
  })

  // Root revocation between preview and apply (tests path recheck mutation proof #1!)
  {
    const out = path.join(approved, 'revoked_out.pdf')
    const p = await callOk('Path recheck preview', 'production_operation_preview', {
      operation: 'production_optimize',
      path: inPdf,
      output: out,
      params: { profile: 'office' }
    })
    writeRoots([])
    await callExpectError('Path recheck after root revocation', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert(!existsSync(out), 'Root revocation between preview and apply MUST prevent write')
    writeRoots([approved])
  }

  // Input content modified between preview and apply (tests hash check mutation proof #2!)
  {
    const mutPdf = path.join(approved, 'mutable.pdf')
    makePdf(mutPdf, 'Before mutation $100.00')
    const out = path.join(approved, 'mut_out.pdf')
    const p = await callOk('Hash check preview', 'production_operation_preview', {
      operation: 'production_optimize',
      path: mutPdf,
      output: out,
      params: { profile: 'office' }
    })
    makePdf(mutPdf, 'AFTER MUTATION $999.00')
    await callExpectError('Hash check after mutation', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert(!existsSync(out), 'Modified source after preview MUST prevent write')
  }

  // One-time previewId use (tests one-time use mutation proof #3!)
  {
    const out = path.join(approved, 'onetime_out.pdf')
    const p = await callOk('One-time preview', 'production_operation_preview', {
      operation: 'production_optimize',
      path: inPdf,
      output: out,
      params: { profile: 'office' }
    })
    await callOk('One-time apply #1', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert(existsSync(out))
    // Remove the first output so a replayed previewId would actually succeed if one-time delete were broken!
    unlinkSync(out)
    const errText = await callExpectError('One-time apply #2 refused', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert(errText.includes('INVALID_PREVIEW'), `Expected INVALID_PREVIEW on reused previewId, got: ${errText}`)
    assert(!existsSync(out), 'Reused previewId MUST NOT recreate deleted output')
  }

  // -------------------------------------------------------------------------
  // S3: Workflow checkpoint named in preview, existing non-checkpoint refused under suffix
  // -------------------------------------------------------------------------
  {
    const wfOut = path.join(approved, 'wf_out')
    mkdirSync(wfOut, { recursive: true })
    const ckpt = path.join(approved, 'wf_new.ckpt.json')
    const p = await callOk('S3 workflow preview checkpointPath', 'production_operation_preview', {
      operation: 'production_workflow_run',
      output_dir: wfOut,
      params: { workflow_id: 'optimize-financial-statements-email', input_paths: [inPdf], checkpoint_path: ckpt, collision_policy: 'suffix' }
    })
    assert.equal(p.checkpointPath, ckpt)

    const existingFile = path.join(approved, 'existing_sheet.xlsx')
    writeFileSync(existingFile, 'DO_NOT_OVERWRITE')
    await callExpectError('S3 existing checkpoint refused under suffix', 'production_operation_preview', {
      operation: 'production_workflow_run',
      output_dir: wfOut,
      params: { workflow_id: 'optimize-financial-statements-email', input_paths: [inPdf], checkpoint_path: existingFile, collision_policy: 'suffix' }
    })
    assert.equal(readFileSync(existingFile, 'utf8'), 'DO_NOT_OVERWRITE')
  }

  // -------------------------------------------------------------------------
  // S4: Assembly uses unified `items` key over MCP
  // -------------------------------------------------------------------------
  {
    const out = path.join(approved, 's4_grouped.pdf')
    const p = await callOk('S4 assemble items preview', 'production_operation_preview', {
      operation: 'production_assemble',
      output: out,
      params: { items: [{ kind: 'group', title: 'Group A', items: [{ kind: 'document', sourcePath: inPdf }, { kind: 'document', sourcePath: nestedPdf }] }] }
    })
    const res = await callOk('S4 assemble items apply', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert.equal(res.documentsAssembled, 2)
  }

  // -------------------------------------------------------------------------
  // S6: Unknown workflow refused & real deskew loss reported over MCP
  // -------------------------------------------------------------------------
  await callExpectError('S6 unknown workflow refused', 'production_operation_preview', {
    operation: 'production_workflow_run',
    output_dir: path.join(approved, 'wf_out'),
    params: { workflow_id: 'nonexistent-wf', input_paths: [inPdf] }
  })
  {
    const p = await callOk('S6 deskew preserves searchable text', 'production_operation_preview', {
      operation: 'production_deskew',
      path: scanPdf,
      output: path.join(approved, 's6_deskew.pdf')
    })
    assert(!p.potentialLosses.some((l) => l.includes('searchable_text')), `A6: Deskew should preserve searchable text, got ${JSON.stringify(p.potentialLosses)}`)
  }

  // -------------------------------------------------------------------------
  // S10: Extract attachments from signed PDF succeeds over MCP
  // -------------------------------------------------------------------------
  {
    const extDir = path.join(approved, 's10_extracted')
    mkdirSync(extDir, { recursive: true })
    const p = await callOk('S10 signed extract preview', 'production_operation_preview', {
      operation: 'production_attachments_extract',
      path: signedPdf,
      output_dir: extDir
    })
    const res = await callOk('S10 signed extract apply', 'production_operation_apply', {
      previewId: p.previewId, expected_sha256: p.sourceSha256, userConfirmed: true
    })
    assert.equal(res.extractedCount, 1)
    assert.equal(readFileSync(path.join(extDir, 'memo.txt'), 'utf8'), 'SIGNED_ATT_OK')
  }

  // -------------------------------------------------------------------------
  // S11: Bates batch with existing second output fails cleanly on preview
  // -------------------------------------------------------------------------
  {
    const bOut = path.join(approved, 's11_bates')
    mkdirSync(bOut, { recursive: true })
    writeFileSync(path.join(bOut, 'second.pdf'), 'KEEP_ME')
    await callExpectError('S11 bates second output exists', 'production_operation_preview', {
      operation: 'production_bates_batch',
      output_dir: bOut,
      params: { documents: [{ sourcePath: inPdf, outputName: 'first.pdf' }, { sourcePath: nestedPdf, outputName: 'second.pdf' }] }
    })
    assert(!existsSync(path.join(bOut, 'first.pdf')))
  }

  console.log(JSON.stringify({ ok: true, checksPassed: checks.length, checks: checks.map((c) => `${c.label}:${c.status}`) }))
} finally {
  await client.close().catch(() => {})
  rmSync(approvedRaw, { recursive: true, force: true })
  rmSync(outsideRaw, { recursive: true, force: true })
  access.cleanup?.()
}
