#!/usr/bin/env node
/**
 * Verifier for repairs-four-items-brief.md Node/IPC items:
 * - Z1 desktop handler: file with header, footer & Bates gets a watermark through
 *   production:preview + production:execute with blank header/footer boxes and
 *   replace_existing_mark_id='*' — all three remain plus watermark.
 * - V2: cancelling an unknown id does not poison a later run; cancelling an active
 *   run does not block a new run that reuses the same taskId.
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

function runPython(code, inputJson = null) {
  const res = spawnSync(python, ['-c', code], {
    cwd: engineDir,
    input: inputJson ? JSON.stringify(inputJson) : undefined,
    encoding: 'utf-8',
    timeout: 30000
  })
  if (res.status !== 0) throw new Error(`python failed (${res.status}): ${res.stderr || res.stdout}`)
  return res.stdout.trim()
}

async function main() {
  const td = realpathSync(mkdtempSync(path.join(os.tmpdir(), 'lpdf-four-items-')))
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

    // Build a real PDF that already has header, footer & Bates
    const srcPdf = path.join(td, 'marked_source.pdf')
    const outWm = path.join(td, 'watermarked.pdf')
    const outV2a = path.join(td, 'v2_unknown.pdf')
    const outV2b = path.join(td, 'v2_reused.pdf')
    runPython(`
from pathlib import Path
import reportlab
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from workpaper_engine.production.marks_bates import apply_production_marks

fp = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
pdfmetrics.registerFont(TTFont("Z1Vera", str(fp)))
raw = Path(${JSON.stringify(path.join(td, 'raw.pdf'))})
c = canvas.Canvas(str(raw), pagesize=letter, invariant=1, initialFontName="Z1Vera")
c.setFont("Z1Vera", 11)
c.drawString(54, 700, "Z1 Desktop Handler Test")
c.showPage()
c.save()
apply_production_marks(
    raw,
    Path(${JSON.stringify(srcPdf)}),
    header_footer={"header": {"left": "DESK HEADER"}, "footer": {"right": "DESK FOOTER"}},
    bates={"prefix": "DK-", "start": 7, "digits": 4, "position": "bottom_left"},
)
`)

    const runEngine = async (command, opts) => {
      return await runJsonCommand({
        executable: python,
        args: ['-m', 'workpaper_engine.cli'],
        cwd: engineDir,
        env: process.env,
        command,
        signal: opts?.signal,
        checkpointPath: opts?.checkpointPath,
        outputPaths: opts?.outputPaths
      })
    }

    let savePath = outWm
    registerProductionIpc({
      assertTrusted: () => {},
      runEngine,
      dialog: {
        showOpenDialog: async () => ({ canceled: false, filePaths: [srcPdf] }),
        showSaveDialog: async () => ({ canceled: false, filePath: savePath })
      },
      readApprovedRoots: async () => [td],
      hiddenDevTest: true
    })

    const event = { sender: { id: 1 } }
    await handlers.get('production:chooseFile')(event)
    savePath = outWm; await handlers.get('production:chooseSave')(event, { suggestedName: 'watermarked.pdf' })
    savePath = outV2a; await handlers.get('production:chooseSave')(event, { suggestedName: 'v2_unknown.pdf' })
    savePath = outV2b; await handlers.get('production:chooseSave')(event, { suggestedName: 'v2_reused.pdf' })

    // ── Z1: Desktop handler payload with blank header/footer boxes + watermark + replace='*' ──
    const z1Args = {
      path: srcPdf,
      output: outWm,
      header_footer: {
        firstPageDifferent: false,
        header: { left: '', center: '', right: '' },
        footer: { left: '', center: '', right: '' }
      },
      watermark: { kind: 'text', text: 'DRAFT COPY', opacity: 0.25, rotation: 45 },
      replace_existing_mark_id: '*',
      section_title: 'Engagement'
    }
    const z1Prev = await handlers.get('production:preview')(event, 'production_marks_apply', z1Args, 'task_z1')
    assert.equal(z1Prev.ok, true, `Z1 preview failed: ${JSON.stringify(z1Prev)}`)
    const z1Exec = await handlers.get('production:execute')(
      event,
      'production_marks_apply',
      { ...z1Args, previewId: z1Prev.result.previewId, confirmLosses: true },
      'task_z1'
    )
    assert.equal(z1Exec.ok, true, `Z1 execute failed: ${JSON.stringify(z1Exec)}`)
    const z1Text = runPython(`
from pathlib import Path
from workpaper_engine.production.common import extract_all_text
print("\\n".join(extract_all_text(Path(${JSON.stringify(outWm)}).read_bytes())))
`)
    for (const expected of ['DESK HEADER', 'DESK FOOTER', 'DK-0007', 'DRAFT COPY']) {
      assert.ok(z1Text.includes(expected), `Z1 desktop handler lost ${JSON.stringify(expected)}; got: ${z1Text}`)
    }

    // ── V2a: Cancel an unknown taskId MUST NOT block a future run with that taskId ──
    const unkCancel = await handlers.get('production:cancel')(event, 'task_v2_unknown')
    assert.equal(unkCancel.cancelled, false)
    const v2aArgs = { path: srcPdf, output: outV2a, profile: 'office' }
    const v2aPrev = await handlers.get('production:preview')(event, 'production_optimize', v2aArgs, 'task_v2_unknown')
    assert.equal(v2aPrev.ok, true, `V2a: unknown cancel poisoned later preview: ${JSON.stringify(v2aPrev)}`)
    const v2aExec = await handlers.get('production:execute')(
      event,
      'production_optimize',
      { ...v2aArgs, previewId: v2aPrev.result.previewId, confirmLosses: true },
      'task_v2_unknown'
    )
    assert.equal(v2aExec.ok, true, `V2a: unknown cancel poisoned later execute: ${JSON.stringify(v2aExec)}`)

    // ── V2b: Cancel an active preview, then start a NEW run reusing the exact same taskId ──
    // Swap in a slow engine for the first preview only
    const handlers2 = new Map()
    const origHandle = fakeElectron.ipcMain.handle
    fakeElectron.ipcMain.handle = (ch, fn) => handlers2.set(ch, fn)
    let slowFirst = true
    try {
      registerProductionIpc({
        assertTrusted: () => {},
        runEngine: async (cmd, opts) => {
          if (slowFirst && cmd.cmd === 'production_preview') {
            slowFirst = false
            return await new Promise((resolve) => {
              const tm = setTimeout(() => resolve({ ok: true, result: { inputHashes: {}, destination: td, willChange: [], potentialLosses: [] } }), 600)
              opts?.signal?.addEventListener('abort', () => {
                clearTimeout(tm)
                resolve({ ok: false, error: 'Operation cancelled by user; stopped cleanly.' })
              }, { once: true })
            })
          }
          return await runEngine(cmd, opts)
        },
        dialog: {
          showOpenDialog: async () => ({ canceled: false, filePaths: [srcPdf] }),
          showSaveDialog: async () => ({ canceled: false, filePath: outV2b })
        },
        readApprovedRoots: async () => [td],
        hiddenDevTest: true
      })
    } finally {
      fakeElectron.ipcMain.handle = origHandle
    }
    await handlers2.get('production:chooseFile')(event)
    await handlers2.get('production:chooseSave')(event, { suggestedName: 'v2_reused.pdf' })
    const reusedId = 'task_reuse_same_id'
    const v2bArgs = { path: srcPdf, output: outV2b, profile: 'office' }
    const p1 = handlers2.get('production:preview')(event, 'production_optimize', v2bArgs, reusedId)
    await new Promise((r) => setTimeout(r, 80))
    const c1 = await handlers2.get('production:cancel')(event, reusedId)
    const r1 = await p1
    assert.equal(c1.cancelled, true)
    assert.equal(r1.ok, false)

    // Now reuse the exact same taskId for a brand-new run — must succeed!
    const p2 = await handlers2.get('production:preview')(event, 'production_optimize', v2bArgs, reusedId)
    assert.equal(p2.ok, true, `V2b: stale cancel blocked reused taskId preview: ${JSON.stringify(p2)}`)
    const e2 = await handlers2.get('production:execute')(
      event,
      'production_optimize',
      { ...v2bArgs, previewId: p2.result.previewId, confirmLosses: true },
      reusedId
    )
    assert.equal(e2.ok, true, `V2b: stale cancel blocked reused taskId execute: ${JSON.stringify(e2)}`)

    console.log('ALL FOUR-ITEMS NODE CHECKS PASSED (Z1 desktop handler, V2a, V2b)')
  } finally {
    Module._load = origLoad
    rmSync(td, { recursive: true, force: true })
  }
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
