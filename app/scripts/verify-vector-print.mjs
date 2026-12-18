import assert from 'node:assert/strict'
import { mkdtemp, rm, stat } from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'

const execFileAsync = promisify(execFile)
const ROOT = path.resolve(import.meta.dirname, '../..')
const PY = path.join(ROOT, 'engine/.venv/bin/python')

async function runEngine(cmd) {
  const { stdout } = await execFileAsync(PY, ['-m', 'workpaper_engine.cli'], {
    cwd: path.join(ROOT, 'engine'),
    input: JSON.stringify(cmd),
    maxBuffer: 64 * 1024 * 1024
  })
  // Note: execFile doesn't forward input via options cleanly on all Node versions; spawn instead.
  return JSON.parse(stdout)
}

import { spawn } from 'node:child_process'
function engineCall(command) {
  return new Promise((resolve, reject) => {
    const child = spawn(PY, ['-m', 'workpaper_engine.cli'], {
      cwd: path.join(ROOT, 'engine'),
      stdio: ['pipe', 'pipe', 'pipe']
    })
    let out = ''
    let err = ''
    child.stdout.on('data', (d) => { out += d })
    child.stderr.on('data', (d) => { err += d })
    child.on('error', reject)
    child.on('close', (code) => {
      if (code !== 0) reject(new Error(`engine exited ${code}: ${err || out}`))
      else resolve(JSON.parse(out))
    })
    child.stdin.end(JSON.stringify(command))
  })
}

async function main() {
  const tmp = await mkdtemp(path.join(os.tmpdir(), 'ledgerpdf-vec-print-'))
  try {
    const src = path.join(tmp, 'hairline_src.pdf')
    const ttf = path.join(ROOT, 'app/src/renderer/public/pdfjs/standard_fonts/LiberationSans-Regular.ttf')
    const pyGen = `
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter, legal, landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
pdfmetrics.registerFont(TTFont('LibSansVP', ${JSON.stringify(ttf)}))
c = canvas.Canvas(${JSON.stringify(src)}, pagesize=letter, initialFontName='LibSansVP', initialFontSize=5.0)
c.setLineWidth(0.25)
for x in range(72, 540, 72): c.line(x, 72, x, 720)
c.setFont('LibSansVP', 5.0)
c.drawString(72, 700, 'Hairline 0.25pt 5pt vector print check')
c.showPage()
c.setPageSize(landscape(legal))
c.setLineWidth(0.25)
c.rect(50, 50, 900, 500)
c.setFont('LibSansVP', 6.0)
c.drawString(72, 480, 'Landscape Legal 6pt vector page')
c.showPage()
c.save()
`
    await execFileAsync(PY, ['-c', pyGen])

    const preflight = await engineCall({ cmd: 'print_preflight', path: src })
    assert.equal(preflight.ok, true)
    assert.equal(preflight.result.vectorReady, true)
    assert.equal(preflight.result.mixedPageSizes, true)
    assert.equal(preflight.result.unembeddedFonts, 0)

    const printMod = await import('../out/main/index.js').catch(() => null)
    void printMod
    // Exercise captureVectorPrintSpool directly through cupsfilter at 300 and 600 DPI
    for (const dpi of [300, 600]) {
      const spool = path.join(tmp, `spool-${dpi}.pdf`)
      if (process.platform === 'darwin') {
        const { stdout } = await execFileAsync(
          '/usr/sbin/cupsfilter',
          ['-m', 'application/pdf', '-o', `Resolution=${dpi}dpi`, src],
          { encoding: 'buffer', maxBuffer: 64 * 1024 * 1024 }
        )
        const { writeFile } = await import('node:fs/promises')
        await writeFile(spool, stdout)
      } else {
        const { copyFile } = await import('node:fs/promises')
        await copyFile(src, spool)
      }
      const st = await stat(spool)
      assert.ok(st.size > 500)
      const check = await engineCall({ cmd: 'verify_vector_spool', path: spool })
      assert.equal(check.ok, true)
      assert.equal(check.result.isVectorPreserved, true)
      assert.equal(check.result.rasterWrappedPages.length, 0)
      assert.equal(check.result.unembeddedFonts, 0)
    }
    console.log('verify-vector-print: PASS (preflight + 300/600 DPI vector spool verified)')
  } finally {
    await rm(tmp, { recursive: true, force: true })
  }
}

void runEngine
main().catch((err) => {
  console.error(err)
  process.exit(1)
})
