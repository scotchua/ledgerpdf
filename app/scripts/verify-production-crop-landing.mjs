#!/usr/bin/env node
/**
 * Desktop IPC acceptance verifier for crop-fix-and-landing-brief.md:
 * - N1: Crop a 3-page LedgerPDF binder with ticks on all 3 pages through
 *   production:preview + production:execute using default desktop crop settings,
 *   confirm session loss refusal without confirmLosses, succeed with confirmLosses,
 *   reopen via session_store.read_session (found=false), and verify each tick sits
 *   on its printed figure.
 * - N2: Separate-run footer-right + Bates at bottom_right triggers mark_text_overlap
 *   warning and OVERLAP_CONFIRMATION_REQUIRED until confirmLosses=true.
 */

import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, realpathSync, rmSync } from 'node:fs'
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

function runPython(code) {
  const res = spawnSync(python, ['-c', code], { cwd: engineDir, encoding: 'utf-8', timeout: 30000 })
  if (res.status !== 0) throw new Error(`python failed (${res.status}): ${res.stderr || res.stdout}`)
  return res.stdout.trim()
}

const EXPECTED_MSG =
  'This copy keeps your marks as comments but can no longer be edited as a LedgerPDF binder. Your original is unchanged.'

async function main() {
  const td = realpathSync(mkdtempSync(path.join(os.tmpdir(), 'lpdf-crop-landing-')))
  const handlers = new Map()
  const fakeElectron = {
    app: { getPath: () => td },
    ipcMain: { handle: (ch, fn) => handlers.set(ch, fn), removeHandler: () => {} }
  }
  const origLoad = Module._load
  Module._load = function patched(request, parent, isMain) {
    if (request === 'electron') return fakeElectron
    return origLoad.call(this, request, parent, isMain)
  }

  try {
    const { registerProductionIpc } = loadTs('src/main/production.ts')
    const { runJsonCommand } = loadTs('src/shared/json-process.ts')
    const { buildDesktopWritePayload } = loadTs('src/shared/production-ui-payloads.ts')

    const binderPdf = path.join(td, 'binder_3p.pdf')
    const croppedPdf = path.join(td, 'binder_cropped.pdf')
    const footerPdf = path.join(td, 'with_footer.pdf')
    const batesPdf = path.join(td, 'with_bates_overlap.pdf')

    runPython(`
from pathlib import Path
import pikepdf
from pikepdf import Array, Dictionary, Name
import pypdfium2 as pdfium
import reportlab
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from workpaper_engine import session_store
from workpaper_engine.production.marks_bates import apply_production_marks

fp = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
pdfmetrics.registerFont(TTFont("CropLandVera", str(fp)))

def find_box(pdf_bytes, pi, needle):
    with pdfium.PdfDocument(pdf_bytes) as doc:
        p = doc[pi]
        tp = p.get_textpage()
        full = tp.get_text_range(0, tp.count_chars())
        idx = full.find(needle)
        assert idx >= 0, f"missing {needle} on p{pi}"
        boxes = [tp.get_charbox(ci) for ci in range(idx, idx + len(needle)) if not full[ci].isspace()]
        tp.close(); p.close()
        return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))

bp = Path(${JSON.stringify(binderPdf)})
c = canvas.Canvas(str(bp), pagesize=letter, invariant=1, initialFontName="CropLandVera")
for i in range(3):
    c.setFont("CropLandVera", 12)
    c.drawString(72, 680 - i * 40, f"Schedule Page {i + 1}")
    c.drawString(360, 620 - i * 50, f"$8,175.0{i}")
    c.showPage()
c.save()

raw = bp.read_bytes()
with pikepdf.open(str(bp), allow_overwriting_input=True) as pdf:
    marks = []
    pages_meta = [{"id": f"pg_{i}", "sourcePath": str(bp), "sourcePage": i, "rotation": 0} for i in range(3)]
    for i in range(3):
        fb = find_box(raw, i, f"$8,175.0{i}")
        tx, ty = fb[2] + 18.0, (fb[1] + fb[3]) / 2.0
        ap = pdf.make_stream(b"q 0 0.5 0 RG 2 w 2 10 m 7 4 l 16 16 l S Q")
        ap[Name("/Type")] = Name("/XObject")
        ap[Name("/Subtype")] = Name("/Form")
        ap[Name("/BBox")] = Array([0, 0, 18, 18])
        annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Stamp"), Name=Name("/LedgerPDFTick"),
            Rect=Array([round(tx - 9, 2), round(ty - 9, 2), round(tx + 9, 2), round(ty + 9, 2)]),
            Contents=pikepdf.String(f"Tick p{i+1}"), P=pdf.pages[i].obj, F=4, AP=Dictionary(N=ap)
        ))
        pdf.pages[i].obj[Name("/Annots")] = Array([annot])
        marks.append({"id": f"mk_{i+1}", "kind": "tick", "page": f"pg_{i}", "nx": round(tx / 612.0, 4), "ny": round(1.0 - ty / 792.0, 4), "text": "✓"})
    session_store.embed_session(pdf, {"formatVersion": 1, "pages": pages_meta, "marks": marks, "tapes": []})
    pdf.save(str(bp))

raw_f = Path(${JSON.stringify(path.join(td, 'raw_f.pdf'))})
c2 = canvas.Canvas(str(raw_f), pagesize=letter, invariant=1, initialFontName="CropLandVera")
c2.setFont("CropLandVera", 12)
c2.drawString(54, 700, "Overlap IPC Test")
c2.showPage()
c2.save()
apply_production_marks(raw_f, Path(${JSON.stringify(footerPdf)}), header_footer={"footer": {"right": "EXISTING FOOTER"}})
`)

    const runEngine = async (command, opts) =>
      await runJsonCommand({
        executable: python,
        args: ['-m', 'workpaper_engine.cli'],
        cwd: engineDir,
        env: process.env,
        command,
        signal: opts?.signal,
        checkpointPath: opts?.checkpointPath,
        outputPaths: opts?.outputPaths
      })

    let openPath = binderPdf
    let savePath = croppedPdf
    registerProductionIpc({
      assertTrusted: () => {},
      runEngine,
      dialog: {
        showOpenDialog: async () => ({ canceled: false, filePaths: [openPath] }),
        showSaveDialog: async () => ({ canceled: false, filePath: savePath })
      },
      readApprovedRoots: async () => [td],
      hiddenDevTest: true
    })

    const event = { sender: { id: 1 } }
    const chosen = await handlers.get('production:chooseFile')(event)
    savePath = croppedPdf; await handlers.get('production:chooseSave')(event, { suggestedName: 'binder_cropped.pdf' })

    // N1: Default desktop crop settings (auto_whitespace + 18pt margins)
    const cropPayload = buildDesktopWritePayload(
      'production_crop_batch',
      { mode: 'auto_whitespace', margins: { left: 18, right: 18, top: 18, bottom: 18 } },
      { source: { path: binderPdf, name: 'binder_3p.pdf', sha256: chosen.sha256 }, outputPath: croppedPdf, outputDir: td },
      false
    )
    const cropPrev = await handlers.get('production:preview')(event, 'production_crop_batch', cropPayload, 'task_n1')
    assert.equal(cropPrev.ok, true, `N1 preview failed: ${JSON.stringify(cropPrev)}`)
    assert.ok(
      cropPrev.result.potentialLosses.some((l) => l.includes(EXPECTED_MSG)),
      `N1 preview missing exact session-drop message: ${JSON.stringify(cropPrev.result.potentialLosses)}`
    )

    // Without confirmLosses -> refused
    const cropNoConfirm = await handlers.get('production:execute')(
      event,
      'production_crop_batch',
      { ...cropPayload, previewId: cropPrev.result.previewId },
      'task_n1'
    )
    assert.equal(cropNoConfirm.ok, false)
    assert.equal(cropNoConfirm.code, 'LOSS_CONFIRMATION_REQUIRED')

    // With confirmLosses -> succeeds and keeps every tick aligned on its figure!
    const cropExec = await handlers.get('production:execute')(
      event,
      'production_crop_batch',
      { ...cropPayload, previewId: cropPrev.result.previewId, confirmLosses: true },
      'task_n1'
    )
    assert.equal(cropExec.ok, true, `N1 execute failed: ${JSON.stringify(cropExec)}`)

    runPython(`
from pathlib import Path
import pikepdf
from pikepdf import Name
import pypdfium2 as pdfium
from workpaper_engine import session_store

cp = Path(${JSON.stringify(croppedPdf)})
raw = cp.read_bytes()
with pikepdf.open(str(cp)) as pdf:
    assert session_store.read_session(pdf)["found"] is False, "N1: cropped binder kept stale session"
    for i in range(3):
        annot = [a for a in pdf.pages[i].obj["/Annots"] if a.get("/Subtype") == Name("/Stamp")][0]
        rect = [float(v) for v in annot["/Rect"]]
        tcx, tcy = (rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0
        with pdfium.PdfDocument(raw) as doc:
            p = doc[i]; tp = p.get_textpage()
            full = tp.get_text_range(0, tp.count_chars())
            needle = f"$8,175.0{i}"
            idx = full.find(needle)
            assert idx >= 0, f"missing {needle}"
            boxes = [tp.get_charbox(ci) for ci in range(idx, idx + len(needle)) if not full[ci].isspace()]
            tp.close(); p.close()
            fx1 = max(b[2] for b in boxes); fym = (min(b[1] for b in boxes) + max(b[3] for b in boxes)) / 2.0
        # get_charbox returns page user coords; check tick sits 18pt right of figure within <3pt
        assert abs((tcx - fx1) - 18.0) < 3.0 and abs(tcy - fym) < 3.0, f"p{i+1}: tick ({tcx:.1f},{tcy:.1f}) off from fig ({fx1:.1f},{fym:.1f})"
`)

    // N2: Separate-run Bates overlap warning + confirmation required
    openPath = footerPdf; await handlers.get('production:chooseFile')(event)
    savePath = batesPdf; await handlers.get('production:chooseSave')(event, { suggestedName: 'with_bates_overlap.pdf' })
    const n2Args = {
      path: footerPdf,
      output: batesPdf,
      bates: { prefix: 'EX-', start: 1, digits: 6, position: 'bottom_right' }
    }
    const n2Prev = await handlers.get('production:preview')(event, 'production_marks_apply', n2Args, 'task_n2')
    assert.equal(n2Prev.ok, true, `N2 preview failed: ${JSON.stringify(n2Prev)}`)
    assert.ok(
      (n2Prev.result.warnings || []).some((w) => w.includes('mark_text_overlap:')),
      `N2 missing mark_text_overlap warning: ${JSON.stringify(n2Prev.result.warnings)}`
    )
    assert.ok(
      (n2Prev.result.requiredConfirmations || []).includes('confirm_overlap'),
      `N2 missing confirm_overlap: ${JSON.stringify(n2Prev.result.requiredConfirmations)}`
    )
    const n2NoConfirm = await handlers.get('production:execute')(
      event,
      'production_marks_apply',
      { ...n2Args, previewId: n2Prev.result.previewId },
      'task_n2'
    )
    assert.equal(n2NoConfirm.ok, false)
    assert.equal(n2NoConfirm.code, 'OVERLAP_CONFIRMATION_REQUIRED')

    const n2Exec = await handlers.get('production:execute')(
      event,
      'production_marks_apply',
      { ...n2Args, previewId: n2Prev.result.previewId, confirmLosses: true },
      'task_n2'
    )
    assert.equal(n2Exec.ok, true, `N2 execute with confirm failed: ${JSON.stringify(n2Exec)}`)

    console.log('ALL CROP-AND-LANDING DESKTOP CHECKS PASSED (N1 3-page binder crop + ticks, N2 overlap confirmation)')
  } finally {
    Module._load = origLoad
    rmSync(td, { recursive: true, force: true })
  }
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
