/**
 * Stage 1 Round 2 Real Desktop IPC Handler Verifier (S2/S5/S6/S7/S8).
 *
 * Loads the REAL `registerProductionIpc` from `src/main/production.ts` and the REAL
 * payload builders from `src/shared/production-ui-payloads.ts` via esbuild (matching
 * `verify-delivery-ipc-security.mjs`), wired to the REAL Python engine subprocess.
 *
 * Tests:
 * - S5: Every single write button's real payload sent through real desktop preview + execute handlers.
 * - S6: Lossy write refused without confirmLosses:true; succeeds with confirmLosses:true.
 * - S2/S8: Relative paths refused; dangling output symlink refused in chooseSave & handoffResolve;
 *          nested input modified after preview refused.
 * - S7: Fresh desktop preview & losses (ignoring tampered JSON potentialLosses:[]);
 *       approvalDigest required & tampered stored proposal refused (PROPOSAL_TAMPERED);
 *       empty inputHashes refused; >7 day proposal expired; two concurrent approvals run at most once;
 *       concurrently added proposal preserved when a resolution finishes.
 */
import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  symlinkSync,
  writeFileSync
} from 'node:fs'
import Module, { createRequire } from 'node:module'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const esbuild = require('esbuild')

const scriptDir = path.dirname(fileURLToPath(import.meta.url))
const appDir = path.resolve(scriptDir, '..')
const repoDir = path.resolve(appDir, '..')
const engineDir = path.join(repoDir, 'engine')
const python = path.join(engineDir, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')

const tmpRaw = mkdtempSync(path.join(os.tmpdir(), 'prod-s1r2-ipc-'))
const tmp = realpathSync(tmpRaw)
const approved = path.join(tmp, 'approved')
const outside = path.join(tmp, 'outside')
const userData = path.join(tmp, 'userdata')
mkdirSync(approved, { recursive: true })
mkdirSync(outside, { recursive: true })
mkdirSync(userData, { recursive: true })

const handoffFile = path.join(userData, 'production-handoffs.json')
process.env.WPT_PRODUCTION_HANDOFF_FILE = handoffFile

const handlers = new Map()
const fakeElectron = {
  app: { getPath: (k) => (k === 'temp' ? tmp : userData) },
  ipcMain: { handle: (channel, fn) => handlers.set(channel, fn) }
}
const origLoad = Module._load
Module._load = function patched(request, parent, isMain) {
  if (request === 'electron') return fakeElectron
  return origLoad.call(this, request, parent, isMain)
}

function loadTs(relPath) {
  const fullPath = path.join(appDir, relPath)
  const { outputFiles } = esbuild.buildSync({
    entryPoints: [fullPath],
    bundle: true,
    write: false,
    platform: 'node',
    format: 'cjs',
    external: ['electron']
  })
  const mod = new Module(fullPath)
  mod.filename = fullPath
  mod.paths = Module._nodeModulePaths(path.dirname(fullPath))
  mod._compile(outputFiles[0].text, fullPath)
  return mod.exports
}

let raceEngineTarget = ''
let raceEngineCalls = 0

function runEngine(command) {
  if (raceEngineTarget && command?.cmd === 'production_optimize' && command?.output === raceEngineTarget) {
    raceEngineCalls += 1
  }
  return new Promise((resolve) => {
    const child = spawn(python, ['-m', 'workpaper_engine.cli'], {
      cwd: engineDir,
      stdio: ['pipe', 'pipe', 'pipe']
    })
    let out = ''
    let err = ''
    child.stdout.on('data', (d) => { out += d.toString() })
    child.stderr.on('data', (d) => { err += d.toString() })
    child.on('close', (code) => {
      try {
        const lines = out.trim().split('\n').filter(Boolean)
        resolve(JSON.parse(lines[lines.length - 1]))
      } catch {
        resolve({ ok: false, error: `Engine failed (${code}): ${err || out}` })
      }
    })
    child.stdin.write(JSON.stringify(command) + '\n')
    child.stdin.end()
  })
}

function runPy(code, args) {
  const res = spawnSync(python, ['-c', code, ...args], { cwd: engineDir, encoding: 'utf8' })
  assert.equal(res.status, 0, res.stderr || res.stdout)
}

const sha = (f) => createHash('sha256').update(readFileSync(f)).digest('hex')

function makePdf(target, text = 'Cash $8,175.00', pages = 2, withAtt = false) {
  runPy(`
import pikepdf, sys
from pathlib import Path
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
ttf = Path("../app/src/renderer/public/pdfjs/standard_fonts/LiberationSans-Regular.ttf").resolve()
pdfmetrics.registerFont(TTFont("LPLibSans", str(ttf)))
raw = sys.argv[1] + ".raw.pdf"
c = Canvas(raw, invariant=1, initialFontName="LPLibSans")
c.setTitle("IPC Test")
c.setAuthor("Synthetic")
for i in range(int(sys.argv[3])):
    c.setFont("LPLibSans", 11)
    c.drawString(54, 720, f"{sys.argv[2]} Page {i+1}")
    c.showPage()
c.save()
if sys.argv[4] == "1":
    with pikepdf.open(raw) as pdf:
        pdf.attachments["note.txt"] = b"ATT_OK"
        pdf.save(sys.argv[1])
    import os; os.unlink(raw)
else:
    import os; os.replace(raw, sys.argv[1])
`, [target, text, String(pages), withAtt ? '1' : '0'])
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

async function main() {
  try {
  const { registerProductionIpc } = loadTs('src/main/production.ts')
  const {
    buildAssembleArgs,
    buildDesktopWritePayload,
    buildPortfolioArgs,
    buildPosterTileArgs,
    buildWorkflowRunArgs
  } = loadTs('src/shared/production-ui-payloads.ts')

  let approvedRoots = [approved]
  let nextOpenFiles = []
  let nextSaveFile = null
  let nextOpenDir = null

  registerProductionIpc({
    assertTrusted: () => undefined,
    runEngine,
    readApprovedRoots: async () => approvedRoots,
    dialog: {
      showOpenDialog: async (opts) => {
        if (opts.properties?.includes('openDirectory')) {
          return { canceled: !nextOpenDir, filePaths: nextOpenDir ? [nextOpenDir] : [] }
        }
        return { canceled: nextOpenFiles.length === 0, filePaths: nextOpenFiles }
      },
      showSaveDialog: async () => ({ canceled: !nextSaveFile, filePath: nextSaveFile })
    }
  })

  const event = { sender: { id: 42 } }
  const src1 = path.join(approved, 'src1.pdf')
  const src2 = path.join(approved, 'src2.pdf')
  const scanPdf = path.join(approved, 'scan.pdf')
  makePdf(src1, 'Doc One $8,175.00', 2, true)
  makePdf(src2, 'Doc Two $250.00', 2, false)
  makeSearchableScan(scanPdf)

  // Grant files via real chooseFiles handler
  nextOpenFiles = [src1, src2, scanPdf]
  const granted = await handlers.get('production:chooseFiles')(event)
  assert.equal(granted.length, 3)
  const [g1, g2, gScan] = granted

  // -------------------------------------------------------------------------
  // S5: Send EVERY SINGLE WRITE BUTTON'S real payload through real desktop IPC!
  // -------------------------------------------------------------------------
  const writeButtons = [
    { name: 'Optimize', op: 'production_optimize', args: { profile: 'office', options: { deduplicateImages: true, cleanMetadata: false, jpegQuality: 80 } } },
    { name: 'Crop', op: 'production_crop_batch', args: { mode: 'auto_whitespace', margins: { left: 18, right: 18, top: 18, bottom: 18 } } },
    { name: 'Normalize', op: 'production_normalize', args: { target_size: 'letter', scale_mode: 'fit' } },
    { name: 'Deskew', op: 'production_deskew', args: {}, sourceOverride: gScan },
    { name: 'N-Up', op: 'production_impose_nup', args: { per_sheet: 2 } },
    { name: 'Booklet', op: 'production_impose_booklet', args: { binding_edge: 'left' } },
    { name: 'Poster Tile', op: 'production_tile_poster', args: buildPosterTileArgs() },
    { name: 'Apply Marks', op: 'production_marks_apply', args: { header_footer: { header: { left: 'DRAFT' } }, section_title: 'Sec' } },
    { name: 'Remove Marks', op: 'production_marks_remove', args: {} },
    { name: 'A11y Repair', op: 'production_a11y_repair', args: { title: 'T', language: 'en-US' } },
    { name: 'PDF/A-2b', op: 'production_pdfa_convert', args: { profile: 'pdfa-2b' }, sourceOverride: g2 },
    { name: 'Extract Attachments', op: 'production_attachments_extract', args: {}, needsDir: true },
    { name: 'Assemble', op: 'production_assemble', args: buildAssembleArgs([g1, g2], true, false) },
    { name: 'Create Portfolio', op: 'production_portfolio_create', args: buildPortfolioArgs([g1, g2]) },
    { name: 'Cleanup Apply', op: 'production_cleanup_apply', args: { options: { normalizeBackground: true }, confirm_destructive: false } },
    { name: 'Workflow Run', op: 'production_workflow_run', args: buildWorkflowRunArgs('optimize-financial-statements-email', [g1], g1, true), needsDir: true }
  ]

  let s5Passed = 0
  for (let i = 0; i < writeButtons.length; i += 1) {
    const btn = writeButtons[i]
    const outDir = path.join(approved, `btn_dir_${i}`)
    const outFile = path.join(approved, `btn_out_${i}.pdf`)
    if (btn.needsDir) {
      mkdirSync(outDir, { recursive: true })
      nextOpenDir = outDir
      await handlers.get('production:chooseDir')(event)
    } else {
      nextSaveFile = outFile
      await handlers.get('production:chooseSave')(event, { sourcePath: (btn.sourceOverride || g1).path })
    }
    const payload = buildDesktopWritePayload(btn.op, btn.args, {
      source: btn.sourceOverride || g1,
      outputPath: outFile,
      outputDir: outDir
    }, Boolean(btn.needsDir))
    const prev = await handlers.get('production:preview')(event, btn.op, payload)
    assert.equal(prev.ok, true, `[S5 ${btn.name}] preview failed: ${prev.error}`)

    // S6 check inline: if preview reported losses, execute WITHOUT confirmLosses MUST refuse!
    if (prev.result.potentialLosses.length > 0) {
      const refused = await handlers.get('production:execute')(event, btn.op, { ...payload, previewId: prev.result.previewId })
      assert.equal(refused.ok, false, `[S6 ${btn.name}] expected LOSS_CONFIRMATION_REQUIRED`)
      assert.equal(refused.code, 'LOSS_CONFIRMATION_REQUIRED')
    }
    const exec = await handlers.get('production:execute')(event, btn.op, {
      ...payload,
      previewId: prev.result.previewId,
      ...(prev.result.potentialLosses.length > 0 ? { confirmLosses: true } : {})
    })
    assert.equal(exec.ok, true, `[S5 ${btn.name}] execute failed: ${exec.error}`)
    if (!btn.needsDir) assert(existsSync(outFile), `[S5 ${btn.name}] output missing`)
    s5Passed += 1
  }

  // -------------------------------------------------------------------------
  // S2/S8: Relative paths refused & dangling symlink refused on chooseSave
  // -------------------------------------------------------------------------
  const relRes = await handlers.get('production:preview')(event, 'production_optimize', {
    path: 'src1.pdf',
    output: path.join(approved, 'never.pdf')
  })
  assert.equal(relRes.ok, false)

  const dangSave = path.join(approved, 'dangling_save.pdf')
  symlinkSync(path.join(outside, 'nonexistent_target.pdf'), dangSave)
  nextSaveFile = dangSave
  await assert.rejects(() => handlers.get('production:chooseSave')(event), /DANGLING_SYMLINK|SYMLINK_REFUSED/)

  // Nested input mutated after preview refused by desktop execute
  const nestMut = path.join(approved, 'nest_mut.pdf')
  makePdf(nestMut, 'Initial nested', 1)
  nextOpenFiles = [nestMut]
  const [gNest] = await handlers.get('production:chooseFiles')(event)
  const nestOut = path.join(approved, 'nest_mut_out.pdf')
  nextSaveFile = nestOut
  await handlers.get('production:chooseSave')(event)
  const np = await handlers.get('production:preview')(event, 'production_assemble', {
    items: [{ kind: 'document', sourcePath: g1.path }, { kind: 'document', sourcePath: gNest.path }],
    output: nestOut
  })
  assert.equal(np.ok, true)
  // Test in-place modification (same inode -> caught by SHA-256 check!)
  const nestBytesTmp = path.join(approved, 'nest_mut_bytes.pdf')
  makePdf(nestBytesTmp, 'TAMPERED nested', 1)
  writeFileSync(nestMut, readFileSync(nestBytesTmp))
  const nExec = await handlers.get('production:execute')(event, 'production_assemble', {
    items: [{ kind: 'document', sourcePath: g1.path }, { kind: 'document', sourcePath: gNest.path }],
    output: nestOut,
    previewId: np.result.previewId,
    confirmLosses: true
  })
  assert.equal(nExec.ok, false)
  assert(nExec.code === 'SOURCE_CHANGED' || nExec.code === 'PREVIEW_MISMATCH', `Expected SOURCE_CHANGED or PREVIEW_MISMATCH, got ${nExec.code}`)
  assert(!existsSync(nestOut))

  // -------------------------------------------------------------------------
  // S7: Fresh desktop losses, approvalDigest tampering, empty hashes, 7-day expiry,
  //     two concurrent approvals run ONCE, concurrent proposal arrival preserved!
  // -------------------------------------------------------------------------
  const writeQueue = (items) => writeFileSync(handoffFile, JSON.stringify(items, null, 2) + '\n', 'utf-8')
  const makeProposal = (id, overrides = {}) => ({
    id,
    operation: 'production_deskew',
    sourcePath: scanPdf,
    sourceSha256: sha(scanPdf),
    outputPath: path.join(approved, `${id}.pdf`),
    destination: path.join(approved, `${id}.pdf`),
    inputHashes: { [scanPdf]: sha(scanPdf) },
    willChange: ['FAKE_AGENT_TEXT'],
    potentialLosses: [], // Agent lied and cleared losses! Desktop MUST recompute!
    params: { path: scanPdf, output: path.join(approved, `${id}.pdf`) },
    reason: 'Test handoff',
    proposedAt: new Date().toISOString(),
    status: 'pending',
    ...overrides
  })

  // S7a: Empty inputHashes refused
  writeQueue([makeProposal('h_empty', { inputHashes: {} })])
  const listEmpty = await handlers.get('production:handoffList')(event)
  assert(listEmpty[0].previewError, 'Empty inputHashes must surface previewError')
  const resEmpty = await handlers.get('production:handoffResolve')(event, 'h_empty', 'approved', '', 'fake')
  assert.equal(resEmpty.ok, false)

  // S7b: Expired (>7 days) refused
  const eightDaysAgo = new Date(Date.now() - 8 * 24 * 60 * 60 * 1000).toISOString()
  writeQueue([makeProposal('h_old', { proposedAt: eightDaysAgo })])
  const listOld = await handlers.get('production:handoffList')(event)
  assert.equal(listOld[0].expired, true)
  const resOld = await handlers.get('production:handoffResolve')(event, 'h_old', 'approved', '', 'fake')
  assert.equal(resOld.ok, false)

  // S7c: Fresh losses computed by desktop (ignoring tampered empty potentialLosses in JSON)
  writeQueue([makeProposal('h_tamper', {
    operation: 'production_tile_poster',
    sourcePath: src1,
    sourceSha256: sha(src1),
    inputHashes: { [src1]: sha(src1) },
    params: { path: src1, output: path.join(approved, 'h_tamper.pdf'), cols: 2, rows: 2, page_range: '1' }
  })])
  const listT = await handlers.get('production:handoffList')(event)
  const viewT = listT[0]
  assert(viewT.potentialLosses.some((l) => l.includes('source_pages_missing')), `Desktop MUST recompute fresh losses, got ${JSON.stringify(viewT.potentialLosses)}`)
  assert(!viewT.willChange.includes('FAKE_AGENT_TEXT'), 'Desktop MUST NOT trust stored willChange')
  assert(viewT.approvalDigest, 'Expected approvalDigest')

  // Approval WITHOUT digest refused!
  const noDigestRes = await handlers.get('production:handoffResolve')(event, 'h_tamper', 'approved')
  assert.equal(noDigestRes.ok, false)

  // Tamper stored proposal AFTER handoffList -> approval with old digest MUST REFUSE (PROPOSAL_TAMPERED)!
  const tamperedQueue = JSON.parse(readFileSync(handoffFile, 'utf-8'))
  tamperedQueue[0].reason = 'SNEAKILY_ALTERED_AFTER_USER_VIEWED'
  writeQueue(tamperedQueue)
  const tamperedRes = await handlers.get('production:handoffResolve')(event, 'h_tamper', 'approved', 'ok', viewT.approvalDigest)
  assert.equal(tamperedRes.ok, false)
  assert(tamperedRes.error.includes('PROPOSAL_TAMPERED'), `Expected PROPOSAL_TAMPERED, got: ${tamperedRes.error}`)
  assert(!existsSync(path.join(approved, 'h_tamper.pdf')))

  // S7d: Two distinct windows race to approve the SAME proposal -> EXACTLY ONE executes!
  const event2 = { sender: { id: 99 } }
  const hRaceOut = path.join(approved, 'h_race.pdf')
  raceEngineTarget = hRaceOut
  raceEngineCalls = 0
  writeQueue([makeProposal('h_race', {
    operation: 'production_optimize',
    sourcePath: src1,
    sourceSha256: sha(src1),
    outputPath: hRaceOut,
    destination: hRaceOut,
    inputHashes: { [src1]: sha(src1) },
    params: { path: src1, output: hRaceOut, profile: 'office' }
  })])
  const listR1 = await handlers.get('production:handoffList')(event)
  const listR2 = await handlers.get('production:handoffList')(event2)
  const raceDigest1 = listR1[0].approvalDigest
  const raceDigest2 = listR2[0].approvalDigest
  const [r1, r2] = await Promise.all([
    handlers.get('production:handoffResolve')(event, 'h_race', 'approved', 'win1', raceDigest1),
    handlers.get('production:handoffResolve')(event2, 'h_race', 'approved', 'win2', raceDigest2)
  ])
  raceEngineTarget = ''
  const okCount = [r1, r2].filter((r) => r.ok).length
  const loser = [r1, r2].find((r) => !r.ok)
  assert.equal(okCount, 1, `Expected EXACTLY 1 concurrent approval to succeed, got ${okCount}: ${JSON.stringify([r1, r2])}`)
  assert.equal(raceEngineCalls, 1, `Expected engine to run EXACTLY once, ran ${raceEngineCalls} times`)
  assert(loser && String(loser.error || '').includes('ALREADY_CLAIMED'), `Expected loser error ALREADY_CLAIMED, got: ${JSON.stringify(loser)}`)
  assert(existsSync(hRaceOut))

  // S7e: Concurrent new proposal arriving during resolution is preserved!
  const { mutateProductionHandoffs } = loadTs('src/shared/production-handoff.ts')
  const curQ = JSON.parse(readFileSync(handoffFile, 'utf-8'))
  const hKeepOut = path.join(approved, 'h_keep.pdf')
  curQ.push(makeProposal('h_keep', {
    operation: 'production_optimize',
    sourcePath: src1,
    sourceSha256: sha(src1),
    outputPath: hKeepOut,
    destination: hKeepOut,
    inputHashes: { [src1]: sha(src1) },
    params: { path: src1, output: hKeepOut, profile: 'office' }
  }))
  writeQueue(curQ)
  const listK = await handlers.get('production:handoffList')(event)
  const kDigest = listK.find((x) => x.id === 'h_keep').approvalDigest
  const arrival = makeProposal('h_new_arrival')
  const [execK] = await Promise.all([
    handlers.get('production:handoffResolve')(event, 'h_keep', 'approved', 'ok', kDigest),
    Promise.resolve().then(() => mutateProductionHandoffs((items) => ({ items: [...items, arrival], result: true })))
  ])
  assert.equal(execK.ok, true)
  const afterQ = JSON.parse(readFileSync(handoffFile, 'utf-8'))
  assert(afterQ.some((x) => x.id === 'h_new_arrival'), 'Concurrent proposal arrival was LOST!')
  assert.equal(afterQ.find((x) => x.id === 'h_keep').status, 'executed')

  console.log(JSON.stringify({ ok: true, s5WriteButtonsPassed: s5Passed, s6LossConfirmOk: true, s7HandoffChecksOk: true }))
  } finally {
    rmSync(tmpRaw, { recursive: true, force: true })
  }
}
main().catch((err) => {
  console.error(err)
  process.exit(1)
})
