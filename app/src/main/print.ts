import { chmod, copyFile, lstat, mkdtemp, readFile, rm, stat, writeFile } from 'node:fs/promises'
import { execFile } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { promisify } from 'node:util'
import os from 'node:os'
import path from 'node:path'
import { BrowserWindow, ipcMain, session, type Dialog, type IpcMainInvokeEvent } from 'electron'
import {
  SAVE_VECTOR_HINT,
  createElectronPdfPrintAdapter,
  sha256Hex,
  type ElectronPrintHost,
  type InteractivePrintAdapter
} from './print-system'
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
  /**
   * Interactive OS print boundary. Defaults to the Electron PDF viewer adapter
   * (macOS and Windows). Tests inject a mock so no dialog or printer is reached.
   */
  systemPrint?: InteractivePrintAdapter
  /** Test seam for the spool folder removal. Defaults to a recursive remove. */
  removeFolder?: (folder: string) => Promise<void>
}

const MAX_PRINT_PAGES = 500
const ALLOWED_VIRTUAL_DPIS = new Set([300, 600, 1200])

interface PendingSpool {
  folder: string
  pdf: string
  pages: number
  preflight: PrintPreflightReport
  webContentsId: number
  /** Device and inode of the spool folder as created. Removal only ever runs against this exact folder. */
  folderId: { dev: bigint; ino: bigint }
  disposed: boolean
  /** Set once a non-cancel action takes the spool. A spool is single-use. */
  claimed: boolean
  /** A window-gone trigger arrived while claimed; the owning action disposes. */
  disposeRequested: boolean
  /** Removes the spool folder. Injectable so tests can prove a failed removal is reported. */
  removeFolder: (folder: string) => Promise<void>
  /** In-flight removal shared by every caller. Cleared again if the removal fails so it can be retried. */
  removal: Promise<boolean> | null
}

const pendingSpools = new Map<string, PendingSpool>()
let devCaptureSequenceIndex = 0

const defaultRemoveFolder = (folder: string): Promise<void> => rm(folder, { recursive: true, force: true })

type FolderObservation = { kind: 'absent' } | { kind: 'error' } | { kind: 'present'; isDirectory: boolean; dev: bigint; ino: bigint }

/** Reads what is at the path without following a link. Never throws. */
async function observeFolder(folder: string): Promise<FolderObservation> {
  try {
    const info = await lstat(folder, { bigint: true })
    return { kind: 'present', isDirectory: info.isDirectory(), dev: info.dev, ino: info.ino }
  } catch (err) {
    return (err as NodeJS.ErrnoException).code === 'ENOENT' ? { kind: 'absent' } : { kind: 'error' }
  }
}

/**
 * True only when the folder is confirmed gone after the removal finished. The
 * removal runs only while the path is still the exact folder this process made
 * (same device and inode, a real directory). A path that was replaced, or whose
 * identity cannot be read, is left alone and never reported as cleaned up.
 */
async function removeSpoolFolder(entry: PendingSpool): Promise<boolean> {
  try {
    const before = await observeFolder(entry.folder)
    if (before.kind === 'absent') return true
    if (before.kind === 'error') return false
    if (!before.isDirectory || before.dev !== entry.folderId.dev || before.ino !== entry.folderId.ino) return false
    await entry.removeFolder(entry.folder)
    return (await observeFolder(entry.folder)).kind === 'absent'
  } catch {
    return false
  }
}

/** A spool still held by a running action (its dialog or save may be reading it). */
const spoolInUse = (entry: PendingSpool): boolean => entry.claimed && !entry.disposed

/**
 * Remove the spool folder and resolve only after the removal finished. The
 * spool stays pending (and is retried by later cleanup) until the folder is
 * confirmed gone, so the pending count never reaches zero ahead of the disk and
 * a failed removal returns false. `deferIfClaimed` is for external triggers
 * (window destroyed, navigation): while an action still holds the spool the
 * consumer (print dialog, save) may be reading it, so the action's own cleanup runs.
 */
async function disposeSpool(spoolId: string, opts: { deferIfClaimed?: boolean } = {}): Promise<boolean> {
  const entry = pendingSpools.get(spoolId)
  if (!entry) return true
  if (entry.removal) return entry.removal
  if (opts.deferIfClaimed && entry.claimed) {
    entry.disposeRequested = true
    return false
  }
  entry.disposed = true
  const removal = (async (): Promise<boolean> => {
    const removed = await removeSpoolFolder(entry)
    if (removed) pendingSpools.delete(spoolId)
    else entry.removal = null
    return removed
  })()
  entry.removal = removal
  return removal
}

/** Adapters whose leftover private copies are retried by cleanup (including before quit). */
const registeredAdapters = new Set<InteractivePrintAdapter>()

/**
 * Retries every spool folder and every private copy an earlier print could not
 * remove. Both are always attempted, and the returned promise settles only after
 * every removal finished (so a caller that quits next does not race the disk).
 * Nothing still in use is touched: a spool an action holds is left to that
 * action, and the adapter skips a private copy a window is still reading.
 */
export async function cleanupPendingPrintSpools(): Promise<void> {
  const entries = [...pendingSpools.entries()]
  await Promise.all([
    ...entries.map(([id, entry]) => {
      if (entry.removal) return entry.removal
      if (spoolInUse(entry)) return false
      return disposeSpool(id)
    }),
    ...[...registeredAdapters].map((adapter) => Promise.resolve(adapter.cleanupLeftovers?.()).catch(() => false))
  ])
}

export function pendingPrintSpoolCount(): number {
  return pendingSpools.size
}

/** Private print copies not yet confirmed removed (in use or left over). */
export function pendingPrivateCopyCount(): number {
  let total = 0
  for (const adapter of registeredAdapters) total += adapter.pendingPrivateCopies?.() ?? 0
  return total
}

/** Fixed text, never a path or file name. */
const CLEANUP_WARNING =
  'Warning: a temporary print file could not be removed yet. LedgerPDF will try again when it closes.'

/** A result that says it cleaned up must have; otherwise the person is told, whatever the outcome. */
function withCleanupWarning(result: PrintExecuteResult): PrintExecuteResult {
  if (result.cleanedUp) return result
  return { ...result, reason: result.reason ? `${result.reason} ${CLEANUP_WARNING}` : CLEANUP_WARNING }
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
 *        - `system_viewer` / `system_print`
 *                            -> refused in background/headless mode (no dialog, no app).
 *                               In interactive mode the exact spool is re-hashed and
 *                               re-verified (`verify_vector_spool`), then sent
 *                               unchanged to Chromium's built-in PDF viewer, which opens
 *                               the OS print dialog, through the
 *                               `InteractivePrintAdapter` (macOS and Windows). The
 *                               person confirms in that dialog. The app does not
 *                               rasterize; what the OS and driver receive is not known.
 *                               Where no adapter is available the request is refused
 *                               and the vector save option is offered. `vectorMode`
 *                               is true only for a verified vector source with no raster
 *                               wrapped pages (not a claim about device output), and `printed` only after the dialog
 *                               reports submission (never proof of paper output).
 */
export function registerPrintIpc({
  assertTrusted,
  runEngine,
  assertSourcesAllowed,
  dialog,
  hiddenDevTest = false,
  authorizeOutput,
  systemPrint,
  removeFolder = defaultRemoveFolder
}: Dependencies): void {
  const printAdapter: InteractivePrintAdapter =
    systemPrint ?? createElectronPdfPrintAdapter({ electron: { BrowserWindow, session } as unknown as ElectronPrintHost })
  registeredAdapters.add(printAdapter)
  // No quit hook here. Quit cleanup is part of the one bounded will-quit wait in
  // index.ts (quit-cleanup.ts), which calls cleanupPendingPrintSpools.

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
      const made = await observeFolder(folder)
      if (made.kind !== 'present' || !made.isDirectory) {
        throw new Error('The copy for printing could not be made safely.')
      }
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
        folderId: { dev: made.dev, ino: made.ino },
        disposed: false,
        claimed: false,
        disposeRequested: false,
        removeFolder,
        removal: null
      }
      pendingSpools.set(spoolId, entry)

      const cleanupOnGone = (): void => {
        void disposeSpool(spoolId, { deferIfClaimed: true })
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
    if (entry.claimed) {
      throw new Error('This print copy is already in use. Run Print preflight again for another print.')
    }
    if (action === 'cancel') return withCleanupWarning(await executeAction(entry, spoolId, action, dpiRaw, captureOutputRaw))

    // Single use: the first non-cancel action owns the spool until it finishes.
    entry.claimed = true
    try {
      return withCleanupWarning(await executeAction(entry, spoolId, action, dpiRaw, captureOutputRaw))
    } catch (err) {
      // A refusal before any consumer touched the spool (for example an
      // unauthorized output path) leaves it available for a corrected retry,
      // unless its window went away meanwhile.
      if (entry.disposeRequested) await disposeSpool(spoolId)
      else if (!entry.disposed) entry.claimed = false
      throw err
    }
  }

  async function executeAction(
    entry: PendingSpool,
    spoolId: string,
    action: 'cancel' | 'virtual_capture' | 'system_viewer' | 'system_print',
    dpiRaw: unknown,
    captureOutputRaw: unknown
  ): Promise<PrintExecuteResult> {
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

      let captureResult: PrintExecuteResult
      try {
        const captured = await captureVectorPrintSpool(entry.pdf, target, dpi, entry.pages)
        const spoolCheck = await runEngine({ cmd: 'verify_vector_spool', path: captured.spoolPath })
        if (!spoolCheck.ok) {
          throw new Error(spoolCheck.error ?? 'Vector spool verification failed.')
        }
        captureResult = {
          ...base,
          outcome: 'virtual_captured',
          viewerHandoff: false,
          vectorMode: true,
          virtualCapture: captured,
          spoolVerification: spoolCheck.result as VectorSpoolVerification,
          cleanedUp: false,
          reason: `Captured ${dpi} DPI vector spool (${captured.mode}) with zero physical print jobs.`
        }
      } catch (err) {
        captureResult = {
          ...base,
          outcome: 'failed',
          viewerHandoff: false,
          vectorMode: true,
          cleanedUp: false,
          reason: (err as Error).message
        }
      }
      // cleanedUp reports the real removal, never an assumption.
      return { ...captureResult, cleanedUp: await disposeSpool(spoolId) }
    }

    // action === 'system_viewer' | 'system_print' -> hand the exact verified spool PDF to the OS print dialog.
    // Nothing is rasterized here. vectorMode is only ever true for a verified spool with no raster-wrapped pages.
    if (backgroundMode) {
      const cleanedUp = await disposeSpool(spoolId)
      return {
        ...base,
        outcome: 'failed',
        viewerHandoff: false,
        vectorMode: false,
        cleanedUp,
        reason: 'System print dialog and physical printing are disabled in background/headless mode.'
      }
    }

    const availability = printAdapter.isAvailable()
    if (!availability.available) {
      const cleanedUp = await disposeSpool(spoolId)
      return {
        ...base,
        outcome: 'failed',
        viewerHandoff: false,
        vectorMode: false,
        cleanedUp,
        reason: availability.reason
      }
    }

    // Whether the adapter's own private copy was removed. It attempts that itself
    // before it settles; a copy it could not remove stays tracked for a retry.
    let privateCopyRemoved = true
    const systemResult = await (async (): Promise<PrintExecuteResult> => {
      try {
        const verified = await verifyExactSpool(entry)
        const result = await printAdapter.print({ pdfPath: entry.pdf, sha256: verified.sha256, pages: entry.pages })
        if (result.privateCopyRemoved === false) privateCopyRemoved = false
        const rasterNote = verified.rasterWrappedPages.length
          ? ` Page(s) ${verified.rasterWrappedPages.join(', ')} are scanned images in the source and print as images; the source is not fully vector.`
          : ''
        if (result.status === 'submitted') {
          return {
            ...base,
            printed: true,
            outcome: 'printed',
            viewerHandoff: false,
            vectorMode: verified.rasterWrappedPages.length === 0,
            spoolVerification: verified.verification,
            cleanedUp: false,
            reason:
              'The verified PDF was sent unchanged to the built-in PDF viewer, and the system print dialog reported submission to the OS print system. What the OS and printer driver receive, and the device output, depend on the system and printer; this is not proof of paper output.' +
              rasterNote
          }
        }
        if (result.status === 'cancelled') {
          return {
            ...base,
            outcome: 'cancelled',
            viewerHandoff: false,
            vectorMode: false,
            spoolVerification: verified.verification,
            cleanedUp: false,
            reason: 'System print dialog was cancelled; no print job was submitted.'
          }
        }
        return {
          ...base,
          outcome: 'failed',
          viewerHandoff: false,
          vectorMode: false,
          spoolVerification: verified.verification,
          cleanedUp: false,
          reason: `${result.reason} ${SAVE_VECTOR_HINT}`
        }
      } catch (err) {
        return {
          ...base,
          outcome: 'failed',
          viewerHandoff: false,
          vectorMode: false,
          cleanedUp: false,
          reason: `${(err as Error).message} ${SAVE_VECTOR_HINT}`
        }
      }
    })()
    // The adapter has settled, so the consumer is finished with the file.
    // The spool removal is attempted whatever the print outcome or the private copy result.
    // cleanedUp is true only when both removals succeeded; the outcome above is not changed by it.
    const spoolRemoved = await disposeSpool(spoolId)
    return { ...systemResult, cleanedUp: spoolRemoved && privateCopyRemoved }
  }

  /**
   * Prove the file about to be printed is the file that was preflighted, and
   * that the engine confirms it keeps vector content. Any mismatch refuses.
   */
  async function verifyExactSpool(entry: PendingSpool): Promise<{
    sha256: string
    verification: VectorSpoolVerification
    rasterWrappedPages: number[]
  }> {
    const readHash = async (): Promise<string> => sha256Hex(await readFile(entry.pdf))
    const sha256 = await readHash()
    if (sha256 !== entry.preflight.source_sha256) {
      throw new Error('The prepared print copy changed after preflight; nothing was sent to print.')
    }
    await chmod(entry.pdf, 0o400).catch(() => undefined)
    const check = await runEngine({ cmd: 'verify_vector_spool', path: entry.pdf })
    if (!check.ok || !check.result) {
      throw new Error(check.error ?? 'The print copy could not be verified as vector; nothing was sent to print.')
    }
    const verification = check.result as VectorSpoolVerification
    const raster = verification.rasterWrappedPages
    if (verification.spool_sha256 !== sha256 || verification.pageCount !== entry.pages || !Array.isArray(raster)) {
      throw new Error('The print copy did not match its verification report; nothing was sent to print.')
    }
    if ((await readHash()) !== sha256) {
      throw new Error('The prepared print copy changed during verification; nothing was sent to print.')
    }
    return {
      sha256,
      verification,
      rasterWrappedPages: raster.filter((p): p is number => typeof p === 'number')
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
