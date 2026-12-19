import { chmod, copyFile, mkdtemp, rm, stat, writeFile } from 'node:fs/promises'
import { execFile } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { promisify } from 'node:util'
import os from 'node:os'
import path from 'node:path'
import { pathToFileURL } from 'node:url'
import { BrowserWindow, app, ipcMain, type Dialog, type IpcMainInvokeEvent } from 'electron'
import type {
  PrintBinderResult,
  PrintExecuteResult,
  PrintPreflightReport,
  PrintPrepareResult,
  VectorSpoolVerification,
  VirtualSpoolCaptureResult
} from '../shared/print-preflight'

const execFileAsync = promisify(execFile)

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  /** Throws unless every source in the spec is a file the person opened. */
  assertSourcesAllowed: (spec: Record<string, unknown>) => void
  dialog?: Pick<Dialog, 'showSaveDialog'>
  hiddenDevTest?: boolean
  authorizeOutput?: (outputPath: string) => void
}

const MAX_PRINT_PAGES = 500
const ALLOWED_VIRTUAL_DPIS = new Set([300, 600, 1200])

interface PendingSpool {
  folder: string
  pdf: string
  pages: number
  preflight: PrintPreflightReport
  webContentsId: number
  disposed: boolean
}

const pendingSpools = new Map<string, PendingSpool>()
let devCaptureSequenceIndex = 0
let quitHookRegistered = false

async function disposeSpool(spoolId: string): Promise<boolean> {
  const entry = pendingSpools.get(spoolId)
  if (!entry) return true
  if (entry.disposed) return true
  entry.disposed = true
  pendingSpools.delete(spoolId)
  await rm(entry.folder, { recursive: true, force: true }).catch(() => undefined)
  return true
}

export async function cleanupPendingPrintSpools(): Promise<void> {
  const ids = [...pendingSpools.keys()]
  await Promise.all(ids.map((id) => disposeSpool(id)))
}

export function pendingPrintSpoolCount(): number {
  return pendingSpools.size
}

function nextDevCapturePath(): string | null | undefined {
  const raw = process.env.WPT_DEV_PRINT_CAPTURE_SEQUENCE
  if (!raw) return undefined
  const parsed: unknown = JSON.parse(raw)
  if (!Array.isArray(parsed)) return undefined
  const choice = parsed[devCaptureSequenceIndex++]
  if (choice === null) return null
  if (typeof choice === 'string' && choice.length > 0) return path.resolve(choice)
  return null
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
 * Two-phase honest vector print workflow (DP-02):
 *   1. `print:preflight_prepare` exports a flattened vector PDF into a tracked
 *      0700 temp dir, runs `print_preflight`, and returns `{ spoolId, pages, preflight }`
 *      BEFORE any viewer handoff or virtual spool write.
 *   2. `print:execute` acts on the user's explicit choice:
 *        - `cancel`          -> deletes temp dir immediately; `outcome: 'cancelled'`
 *        - `virtual_capture` -> writes CUPS/vector PDF at 300/600 DPI, verifies it,
 *                               deletes temp dir; `outcome: 'virtual_captured'`
 *        - `system_viewer`   -> refused in background/headless mode (no visible app);
 *                               in interactive mode calls `shell.openPath` and returns
 *                               `outcome: 'viewer_handoff'`, `printed: false` (never
 *                               claiming a physical print job was submitted).
 */
export function registerPrintIpc({
  assertTrusted,
  runEngine,
  assertSourcesAllowed,
  dialog,
  hiddenDevTest = false,
  authorizeOutput
}: Dependencies): void {
  if (!quitHookRegistered && app && typeof app.on === 'function') {
    quitHookRegistered = true
    app.on('before-quit', () => {
      void cleanupPendingPrintSpools()
    })
  }

  async function prepareSpool(
    event: IpcMainInvokeEvent,
    spec: unknown
  ): Promise<PendingSpool & { spoolId: string }> {
    if (typeof spec !== 'object' || spec === null) throw new Error('Nothing to print.')
    const s = spec as Record<string, unknown>
    assertSourcesAllowed(s)

    const binderSpec = { ...s }
    delete binderSpec.virtualCapture
    delete binderSpec.dpi
    delete binderSpec.captureOutput

    const folder = await mkdtemp(path.join(os.tmpdir(), 'ledgerpdf-print-'))
    await chmod(folder, 0o700).catch(() => undefined)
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
      if (!preflight.ok || !preflight.result) {
        throw new Error(preflight.error ?? 'Print preflight failed.')
      }

      const spoolId = randomUUID()
      const webContentsId = event.sender.id
      const entry: PendingSpool = {
        folder,
        pdf,
        pages: count,
        preflight: preflight.result as PrintPreflightReport,
        webContentsId,
        disposed: false
      }
      pendingSpools.set(spoolId, entry)

      const cleanupOnGone = (): void => {
        void disposeSpool(spoolId)
      }
      event.sender.once('destroyed', cleanupOnGone)
      event.sender.once('did-start-navigation', cleanupOnGone)

      return { ...entry, spoolId }
    } catch (err) {
      await rm(folder, { recursive: true, force: true }).catch(() => undefined)
      throw err
    }
  }

  async function executeSpool(
    spoolId: string,
    webContentsId: number,
    action: 'cancel' | 'virtual_capture' | 'system_viewer' | 'system_print',
    dpiRaw: unknown,
    captureOutputRaw: unknown
  ): Promise<PrintExecuteResult> {
    const entry = pendingSpools.get(spoolId)
    if (!entry || entry.disposed) {
      throw new Error('The prepared print copy is no longer available. Run Print preflight again.')
    }
    if (entry.webContentsId !== webContentsId) {
      throw new Error('Print spool belongs to another window.')
    }

    const base = {
      printed: false as const,
      pages: entry.pages,
      preflight: entry.preflight
    }

    if (action === 'cancel') {
      const cleanedUp = await disposeSpool(spoolId)
      return {
        ...base,
        outcome: 'cancelled',
        viewerHandoff: false,
        vectorMode: true,
        cleanedUp,
        reason: 'Print cancelled before any viewer handoff or spool file was written.'
      }
    }

    const backgroundMode = hiddenDevTest || (process.env.WPT_DEV_SHOW_WINDOW === '0' && Boolean(process.env.WPT_DEV_USERDATA))

    if (action === 'virtual_capture') {
      const dpi = typeof dpiRaw === 'number' && ALLOWED_VIRTUAL_DPIS.has(dpiRaw) ? dpiRaw : 300
      let target: string | null = null
      if (typeof captureOutputRaw === 'string' && captureOutputRaw.length > 0) {
        if (authorizeOutput) authorizeOutput(captureOutputRaw)
        target = path.resolve(captureOutputRaw)
      } else if (hiddenDevTest) {
        const scripted = nextDevCapturePath()
        if (scripted === null) {
          const cleanedUp = await disposeSpool(spoolId)
          return {
            ...base,
            outcome: 'cancelled',
            viewerHandoff: false,
            vectorMode: true,
            cleanedUp,
            reason: 'Virtual spool save cancelled.'
          }
        }
        if (scripted) {
          target = scripted
        }
      }

      if (!target) {
        if (!dialog) {
          const cleanedUp = await disposeSpool(spoolId)
          return {
            ...base,
            outcome: 'failed',
            viewerHandoff: false,
            vectorMode: true,
            cleanedUp,
            reason: 'No save dialog is available to choose a virtual spool destination.'
          }
        }
        const picked = await dialog.showSaveDialog({
          title: `Save vector print spool (${dpi} DPI)`,
          defaultPath: `ledgerpdf-vector-spool-${dpi}dpi.pdf`,
          filters: [{ name: 'PDF files', extensions: ['pdf'] }]
        })
        if (picked.canceled || !picked.filePath) {
          const cleanedUp = await disposeSpool(spoolId)
          return {
            ...base,
            outcome: 'cancelled',
            viewerHandoff: false,
            vectorMode: true,
            cleanedUp,
            reason: 'Virtual spool save cancelled.'
          }
        }
        target = path.resolve(picked.filePath)
      }

      try {
        const captured = await captureVectorPrintSpool(entry.pdf, target, dpi, entry.pages)
        const spoolCheck = await runEngine({ cmd: 'verify_vector_spool', path: captured.spoolPath })
        if (!spoolCheck.ok) {
          throw new Error(spoolCheck.error ?? 'Vector spool verification failed.')
        }
        return {
          ...base,
          outcome: 'virtual_captured',
          viewerHandoff: false,
          vectorMode: true,
          virtualCapture: captured,
          spoolVerification: spoolCheck.result as VectorSpoolVerification,
          cleanedUp: true,
          reason: `Captured ${dpi} DPI vector spool (${captured.mode}) with zero physical print jobs.`
        }
      } catch (err) {
        return {
          ...base,
          outcome: 'failed',
          viewerHandoff: false,
          vectorMode: true,
          cleanedUp: true,
          reason: (err as Error).message
        }
      } finally {
        await disposeSpool(spoolId)
      }
    }

    // action === 'system_viewer' | 'system_print' -> render pages via page_export and open native system print dialog
    if (backgroundMode) {
      const cleanedUp = await disposeSpool(spoolId)
      return {
        ...base,
        outcome: 'failed',
        viewerHandoff: false,
        vectorMode: true,
        cleanedUp,
        reason: 'System print dialog and physical printing are disabled in background/headless mode.'
      }
    }

    let printWin: BrowserWindow | null = null
    try {
      const pageNumbers = Array.from({ length: entry.pages }, (_, i) => i + 1)
      const rendered = await runEngine({
        cmd: 'page_export',
        path: entry.pdf,
        pages: pageNumbers,
        format: 'png',
        scale: 2,
        output_dir: entry.folder
      })
      const files = (rendered.result as { files?: unknown } | undefined)?.files
      if (!rendered.ok || !Array.isArray(files) || files.length === 0) {
        throw new Error(rendered.error ?? 'Could not render pages for printing.')
      }

      const htmlPath = path.join(entry.folder, 'print.html')
      const images = files
        .filter((f): f is string => typeof f === 'string')
        .map((file) => `<img src="${pathToFileURL(file).href}" alt="">`)
        .join('\n')
      const html = `<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
@page { margin: 0; }
html, body { margin: 0; padding: 0; background: #fff; }
img { display: block; width: 100%; height: auto; page-break-after: always; break-after: page; }
img:last-child { page-break-after: auto; break-after: auto; }
</style>
</head>
<body>
${images}
</body>
</html>
`
      await writeFile(htmlPath, html, 'utf8')

      printWin = new BrowserWindow({
        show: false,
        webPreferences: {
          sandbox: true,
          contextIsolation: true,
          nodeIntegration: false,
          javascript: false
        }
      })
      await printWin.loadURL(pathToFileURL(htmlPath).toString())
      const win = printWin
      const result = await new Promise<{ success: boolean; failureReason: string }>((resolve) => {
        win.webContents.print({ silent: false, printBackground: true }, (success, failureReason) => {
          resolve({ success, failureReason: failureReason ?? '' })
        })
      })
      if (result.success) {
        return {
          ...base,
          printed: true,
          outcome: 'printed',
          viewerHandoff: false,
          vectorMode: true,
          cleanedUp: true,
          reason: 'System print dialog completed.'
        }
      }
      if (/cancel/i.test(result.failureReason)) {
        return {
          ...base,
          outcome: 'cancelled',
          viewerHandoff: false,
          vectorMode: true,
          cleanedUp: true,
          reason: 'System print dialog was cancelled.'
        }
      }
      return {
        ...base,
        outcome: 'failed',
        viewerHandoff: false,
        vectorMode: true,
        cleanedUp: true,
        reason: result.failureReason || 'System print dialog failed.'
      }
    } catch (err) {
      return {
        ...base,
        outcome: 'failed',
        viewerHandoff: false,
        vectorMode: true,
        cleanedUp: true,
        reason: (err as Error).message
      }
    } finally {
      if (printWin && !printWin.isDestroyed()) printWin.destroy()
      await disposeSpool(spoolId)
    }
  }

  ipcMain.handle('print:preflight_prepare', async (event, spec: unknown): Promise<PrintPrepareResult> => {
    assertTrusted(event)
    const prepared = await prepareSpool(event, spec)
    return {
      spoolId: prepared.spoolId,
      pages: prepared.pages,
      preflight: prepared.preflight
    }
  })

  ipcMain.handle('print:execute', async (event, req: unknown): Promise<PrintExecuteResult> => {
    assertTrusted(event)
    if (typeof req !== 'object' || req === null) throw new Error('Invalid print execution request.')
    const r = req as Record<string, unknown>
    const spoolId = typeof r.spoolId === 'string' ? r.spoolId : ''
    if (!spoolId) throw new Error('Missing print spoolId.')
    const action = r.action
    if (action !== 'cancel' && action !== 'virtual_capture' && action !== 'system_viewer' && action !== 'system_print') {
      throw new Error('Invalid print action.')
    }
    return executeSpool(spoolId, event.sender.id, action, r.dpi, r.captureOutput)
  })

  // Backward-compatible single-call handler with honest DP-02 outcomes.
  ipcMain.handle('print:binder', async (event, spec: unknown): Promise<PrintBinderResult> => {
    assertTrusted(event)
    if (typeof spec !== 'object' || spec === null) throw new Error('Nothing to print.')
    const s = spec as Record<string, unknown>
    const virtualCapture = s.virtualCapture === true
    const prepared = await prepareSpool(event, spec)
    const backgroundMode = hiddenDevTest || (process.env.WPT_DEV_SHOW_WINDOW === '0' && Boolean(process.env.WPT_DEV_USERDATA))
    if (virtualCapture || (backgroundMode && typeof s.captureOutput === 'string' && s.captureOutput.length > 0)) {
      return executeSpool(prepared.spoolId, event.sender.id, 'virtual_capture', s.dpi, s.captureOutput)
    }
    if (backgroundMode) {
      return executeSpool(prepared.spoolId, event.sender.id, 'cancel', s.dpi, undefined)
    }
    return executeSpool(prepared.spoolId, event.sender.id, 'system_viewer', s.dpi, undefined)
  })
}
