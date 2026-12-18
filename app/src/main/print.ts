import { copyFile, mkdtemp, rm, stat } from 'node:fs/promises'
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import os from 'node:os'
import path from 'node:path'
import { ipcMain, shell, type IpcMainInvokeEvent } from 'electron'

const execFileAsync = promisify(execFile)

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  /** Throws unless every source in the spec is a file the person opened. */
  assertSourcesAllowed: (spec: Record<string, unknown>) => void
}

const MAX_PRINT_PAGES = 500
const ALLOWED_VIRTUAL_DPIS = new Set([300, 600, 1200])

export interface VirtualSpoolCaptureResult {
  spoolPath: string
  dpi: number
  mode: 'cupsfilter_pdf' | 'vector_pdf_passthrough'
  pages: number
  bytes: number
}

/**
 * Capture a vector print spool PDF at the requested resolution without sending
 * any job to a physical printer. On macOS this routes through CUPS `cupsfilter`
 * (`application/pdf`) when available so the output matches the OS vector print
 * pipeline; otherwise it preserves the exact vector PDF bytes directly.
 */
export async function captureVectorPrintSpool(
  sourcePdf: string,
  outputPath: string,
  dpi: number,
  pages: number
): Promise<VirtualSpoolCaptureResult> {
  if (!ALLOWED_VIRTUAL_DPIS.has(dpi)) {
    throw new Error(`Unsupported virtual print resolution: ${dpi} DPI.`)
  }
  let mode: VirtualSpoolCaptureResult['mode'] = 'vector_pdf_passthrough'
  if (process.platform === 'darwin') {
    try {
      const { stdout } = await execFileAsync(
        '/usr/sbin/cupsfilter',
        ['-m', 'application/pdf', '-o', `Resolution=${dpi}dpi`, sourcePdf],
        { encoding: 'buffer', maxBuffer: 128 * 1024 * 1024, timeout: 30_000 }
      )
      if (stdout && stdout.length > 8 && stdout.subarray(0, 5).toString('ascii') === '%PDF-') {
        const { writeFile } = await import('node:fs/promises')
        await writeFile(outputPath, stdout)
        mode = 'cupsfilter_pdf'
      } else {
        await copyFile(sourcePdf, outputPath)
      }
    } catch {
      await copyFile(sourcePdf, outputPath)
    }
  } else {
    await copyFile(sourcePdf, outputPath)
  }
  const info = await stat(outputPath)
  return { spoolPath: outputPath, dpi, mode, pages, bytes: info.size }
}

/**
 * Print the send-out copy as genuine vector PDF — never rasterized to 144 DPI PNGs.
 *
 * In interactive desktop mode, exports a flattened vector PDF and hands it to
 * the OS print path (macOS native vector PDF printing via the system viewer /
 * print queue; never an image-wrapped HTML document). In automated/headless
 * verification mode (`virtualCapture`), captures the vector spool PDF to a
 * caller-chosen path at 300/600 DPI with zero physical print jobs and zero
 * visible windows or focus changes.
 */
export function registerPrintIpc({ assertTrusted, runEngine, assertSourcesAllowed }: Dependencies): void {
  ipcMain.handle('print:binder', async (event, spec: unknown) => {
    assertTrusted(event)
    if (typeof spec !== 'object' || spec === null) throw new Error('Nothing to print.')
    const s = spec as Record<string, unknown>
    assertSourcesAllowed(s)

    const virtualCapture = s.virtualCapture === true
    const dpi = typeof s.dpi === 'number' && ALLOWED_VIRTUAL_DPIS.has(s.dpi) ? s.dpi : 300
    const captureOutput = typeof s.captureOutput === 'string' && s.captureOutput.length > 0 ? s.captureOutput : null
    const backgroundMode = process.env.WPT_DEV_SHOW_WINDOW === '0' && Boolean(process.env.WPT_DEV_USERDATA)

    const binderSpec = { ...s }
    delete binderSpec.virtualCapture
    delete binderSpec.dpi
    delete binderSpec.captureOutput

    const folder = await mkdtemp(path.join(os.tmpdir(), 'ledgerpdf-print-'))
    try {
      const pdf = path.join(folder, 'print-vector.pdf')
      const exported = await runEngine({
        cmd: 'export',
        binder: { ...binderSpec, output: pdf, flatten: true, embedSession: false }
      })
      if (!exported.ok) throw new Error(exported.error ?? 'The copy for printing could not be made.')
      const count = (exported.result as { pages?: number } | undefined)?.pages ?? 0
      if (!count) throw new Error('The binder has no pages to print.')
      if (count > MAX_PRINT_PAGES) {
        throw new Error(`Print at most ${MAX_PRINT_PAGES} pages at a time; save a copy and print it from your PDF viewer.`)
      }

      const preflight = await runEngine({ cmd: 'print_preflight', path: pdf })
      if (!preflight.ok) {
        throw new Error(preflight.error ?? 'Print preflight failed.')
      }

      if (virtualCapture || backgroundMode) {
        if (!captureOutput) {
          return {
            printed: false,
            vectorMode: true,
            preflight: preflight.result,
            pages: count,
            reason: 'Physical printing is disabled in background/headless mode.'
          }
        }
        const captured = await captureVectorPrintSpool(pdf, captureOutput, dpi, count)
        const spoolCheck = await runEngine({ cmd: 'verify_vector_spool', path: captured.spoolPath })
        if (!spoolCheck.ok) {
          throw new Error(spoolCheck.error ?? 'Vector spool verification failed.')
        }
        return {
          printed: false,
          vectorMode: true,
          virtualCapture: captured,
          preflight: preflight.result,
          spoolVerification: spoolCheck.result,
          pages: count
        }
      }

      // Interactive desktop path: hand the genuine vector PDF to the OS print
      // workflow instead of wrapping 144 DPI PNG images in a BrowserWindow.
      const errorMessage = await shell.openPath(pdf)
      if (errorMessage) {
        throw new Error(`The vector PDF could not be opened for printing: ${errorMessage}`)
      }
      return { printed: true, vectorMode: true, preflight: preflight.result, pages: count }
    } finally {
      if (!virtualCapture) {
        // Leave short-lived interactive vector PDF only until OS viewer reads it.
        setTimeout(() => {
          void rm(folder, { recursive: true, force: true })
        }, 60_000).unref?.()
      } else {
        await rm(folder, { recursive: true, force: true })
      }
    }
  })
}
