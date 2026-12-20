import { createHash, randomUUID } from 'node:crypto'
import { chmod, lstat, mkdtemp, readFile, rm, rmdir, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

/**
 * Interactive system print boundary.
 *
 * The only thing that crosses it is the exact verified spool PDF (path plus
 * SHA-256). Nothing is rasterized, re-exported or rewritten on the way to the
 * OS print dialog, so page boxes, rotations, mixed sizes, fonts, text, line
 * work and annotations are whatever the verified spool contains.
 *
 * The production adapter hashes the spool, writes those exact bytes to its own
 * private read-only copy (so a pathname swapped after the hash cannot change
 * what is printed), loads that copy in a locked-down, hidden Electron window,
 * waits for a positive signal that Chromium's PDF viewer has actually loaded
 * that document (the trusted viewer frame is a direct child of the print copy
 * and its viewer reports loadState 'success', progress 100, the expected page
 * count and the PDF embed), then calls `webContents.print({ silent: false })`.
 * A viewer frame that exists but is still loading shows only the file name in
 * the print output, so the frame alone is never enough. On timeout, a load
 * error, an unknown viewer shape or a page count mismatch the adapter fails
 * closed and nothing is printed.
 * Chromium's PDF viewer owns the print job, so the OS print dialog (macOS and
 * Windows) is the person's own confirmation. There is no shell, no external
 * program and no silent path. Tests inject a mock adapter and never reach an
 * OS dialog.
 */

export interface InteractivePrintRequest {
  /** Absolute path of the exact verified spool PDF. The adapter must not modify it. */
  pdfPath: string
  /** SHA-256 (hex) of the verified spool bytes. */
  sha256: string
  pages: number
}

export type InteractivePrintResult = (
  | { status: 'submitted' }
  | { status: 'cancelled' }
  | { status: 'failed'; reason: string }
) & {
  /**
   * Set to false only when the adapter made a private copy of the spool and
   * could not remove it. Absent means there is nothing left behind. It never
   * changes the status above: a submitted job stays submitted.
   */
  privateCopyRemoved?: boolean
}

export type InteractivePrintAvailability = { available: true } | { available: false; reason: string }

export interface InteractivePrintAdapter {
  readonly id: string
  /** Cheap, side-effect-free check. Must never open a dialog or a window. */
  isAvailable(): InteractivePrintAvailability
  /**
   * Show the OS print dialog for the exact spool and resolve only after the
   * consumer is finished with the file (dialog closed and job handed over, or
   * cancelled, or failed). The caller deletes the spool after this settles.
   */
  print(request: InteractivePrintRequest): Promise<InteractivePrintResult>
  /**
   * Retries removal of private copies an earlier print could not remove. Never
   * touches a copy that is still in use. Resolves true when none are left.
   */
  cleanupLeftovers?(): Promise<boolean>
  /** Private copies this adapter has made and not yet confirmed removed (in use or left over). */
  pendingPrivateCopies?(): number
}

/** The slice of Electron's WebFrameMain the readiness check reads. */
export interface PrintFrameLike {
  readonly url: string
  readonly frames?: readonly PrintFrameLike[]
  readonly parent?: PrintFrameLike | null
  readonly routingId?: number
  readonly processId?: number
  /** Runs in this frame only. Only ever called with the constant probe script. */
  executeJavaScript?(code: string): Promise<unknown>
}

export interface PrintWebContentsLike {
  /** Frame tree root. Missing or unreadable means the viewer cannot be confirmed. */
  readonly mainFrame?: PrintFrameLike | null
  print(
    options: { silent: boolean; printBackground?: boolean },
    callback: (success: boolean, failureReason?: string) => void
  ): void
  setWindowOpenHandler(handler: () => { action: 'deny' }): void
  on(event: string, listener: (...args: unknown[]) => void): unknown
  removeListener(event: string, listener: (...args: unknown[]) => void): unknown
}

export interface PrintWindowLike {
  webContents: PrintWebContentsLike
  loadURL(url: string): Promise<void>
  isDestroyed(): boolean
  destroy(): void
}

export interface PrintSessionLike {
  webRequest: {
    onBeforeRequest(
      listener: (details: { url: string }, callback: (response: { cancel: boolean }) => void) => void
    ): void
  }
  setPermissionRequestHandler(
    handler: (webContents: unknown, permission: unknown, callback: (granted: boolean) => void) => void
  ): void
}

export interface ElectronPrintHost {
  BrowserWindow: new (options: Record<string, unknown>) => PrintWindowLike
  session?: { fromPartition(partition: string): PrintSessionLike }
}

export interface ElectronPdfPrintOptions {
  electron: ElectronPrintHost
  platform?: NodeJS.Platform
  /**
   * Longest total wait, after the document load, for the PDF viewer to report a
   * loaded document with the expected page count. Every probe call is bounded by
   * what is left of it. On expiry the print fails closed.
   */
  viewerReadyTimeoutMs?: number
  /** Legacy name for viewerReadyTimeoutMs. It never skips the readiness check. */
  viewerSettleMs?: number
  /** Gap between probes while the viewer still reports loading. A frame event wakes the loop sooner. */
  viewerPollMs?: number
  /**
   * Test seam for removing the private copy. Receives the copy file and its
   * folder, both created by this adapter. Defaults to removing the file and then
   * the (then empty) folder, never anything else. The result is always checked
   * against the disk, so a seam that returns without removing is reported.
   */
  removeCopy?: (folder: string, file: string) => Promise<void>
}

type FileId = { dev: bigint; ino: bigint }

/** One private copy folder this adapter made, tracked until it is confirmed gone. */
interface PrivateCopy {
  folder: string
  file: string
  /** Identity of the folder and file as created. Null only if it could not be read. */
  folderId: FileId | null
  fileId: FileId | null
  /** True while a print window may still be reading the copy. Retries never touch it. */
  inUse: boolean
  /** In-flight removal shared by every caller. */
  removal: Promise<boolean> | null
}

const defaultRemoveCopy = async (folder: string, file: string): Promise<void> => {
  await rm(file, { force: true })
  await rmdir(folder)
}

async function readId(target: string): Promise<{ id: FileId; isDirectory: boolean; isFile: boolean } | 'absent' | 'error'> {
  try {
    const info = await lstat(target, { bigint: true })
    return { id: { dev: info.dev, ino: info.ino }, isDirectory: info.isDirectory(), isFile: info.isFile() }
  } catch (err) {
    return (err as NodeJS.ErrnoException).code === 'ENOENT' ? 'absent' : 'error'
  }
}

const sameId = (a: FileId, b: FileId): boolean => a.dev === b.dev && a.ino === b.ino

/** Chromium's built-in PDF viewer extension. Its frame appears under the PDF document. */
export const PDF_VIEWER_EXTENSION_ID = 'mhjfbmdgcfjbbpaeojofohoefgiehjai'
export const PDF_VIEWER_INDEX_PATH = '/index.html'
export const PDF_VIEWER_EMBED_TYPE = 'application/x-google-chrome-pdf'
export const DEFAULT_VIEWER_READY_TIMEOUT_MS = 15_000
export const DEFAULT_VIEWER_POLL_MS = 50
const MAX_PROBE_REPLY_CHARS = 2000

/**
 * The only script this module ever executes, and only in the one validated
 * viewer frame. It is a constant: no value from the document, the path or the
 * user is interpolated into it. It reads state and returns a JSON string. It
 * never touches the viewer's viewport (that getter throws before the document
 * is ready).
 */
export const PDF_VIEWER_PROBE_SCRIPT = `(() => {
  try {
    const viewer = document.querySelector('pdf-viewer');
    if (!viewer) return JSON.stringify({ hasViewer: false, readyState: document.readyState });
    const root = viewer.shadowRoot;
    const embed = root ? root.querySelector('embed') : null;
    return JSON.stringify({
      hasViewer: true,
      readyState: document.readyState,
      loadState: viewer.loadState_,
      loadProgress: viewer.loadProgress_,
      docLength: viewer.docLength_,
      embedType: embed ? embed.type : null
    });
  } catch (error) {
    return JSON.stringify({ hasViewer: 'error' });
  }
})()`
export const SYSTEM_PRINT_PLATFORMS: ReadonlySet<string> = new Set(['darwin', 'win32'])
export const SAVE_VECTOR_HINT =
  'Choose Save vector spool to keep a vector PDF you can print from your PDF viewer.'

export function sha256Hex(bytes: Uint8Array): string {
  return createHash('sha256').update(bytes).digest('hex')
}

function isSameFile(url: string, expectedPath: string): boolean {
  try {
    const parsed = new URL(url)
    return parsed.protocol === 'file:' && fileURLToPath(parsed) === expectedPath
  } catch {
    return false
  }
}

/**
 * The built-in viewer URL: the exact trusted extension origin and its index
 * page. A query or hash is allowed (the viewer carries the document address
 * there); credentials, a port, another host or another path are not.
 */
function isPdfViewerUrl(url: string): boolean {
  try {
    const parsed = new URL(url)
    return (
      parsed.protocol === 'chrome-extension:' &&
      parsed.hostname === PDF_VIEWER_EXTENSION_ID &&
      parsed.pathname === PDF_VIEWER_INDEX_PATH &&
      parsed.username === '' &&
      parsed.password === '' &&
      parsed.port === ''
    )
  } catch {
    return false
  }
}

function sameFrame(a: PrintFrameLike, b: PrintFrameLike): boolean {
  if (a === b) return true
  return (
    typeof a.routingId === 'number' &&
    typeof a.processId === 'number' &&
    a.routingId === b.routingId &&
    a.processId === b.processId
  )
}

export type ViewerFrameLookup =
  | { kind: 'found'; frame: PrintFrameLike }
  | { kind: 'absent' }
  | { kind: 'unknown' }

/**
 * Finds the one frame the probe may run in. Bound to the exact trusted viewer
 * URL, to the top frame being this exact private copy, and to the viewer being
 * a direct child of that top frame (a viewer-looking frame nested elsewhere is
 * never used). Two viewer frames, or a parent link that points anywhere other
 * than the print copy, is an unknown shape and refuses.
 */
export function findSpoolViewerFrame(wc: PrintWebContentsLike, spoolPath: string): ViewerFrameLookup {
  try {
    const main = wc.mainFrame
    if (!main || !isSameFile(main.url, spoolPath)) return { kind: 'absent' }
    const matches = (main.frames ?? []).filter((child) => isPdfViewerUrl(child.url))
    if (matches.length === 0) return { kind: 'absent' }
    if (matches.length > 1) return { kind: 'unknown' }
    const frame = matches[0]
    if (frame.parent !== undefined) {
      const parent = frame.parent
      if (!parent || !(sameFrame(parent, main) || (parent.url === main.url && isSameFile(parent.url, spoolPath)))) {
        return { kind: 'unknown' }
      }
    }
    return { kind: 'found', frame }
  } catch {
    // A destroyed frame or contents cannot confirm anything.
    return { kind: 'absent' }
  }
}

export type ViewerVerdict =
  | { kind: 'ready' }
  | { kind: 'pending'; issue: string }
  | { kind: 'refuse'; reason: string }

const REFUSAL_TAIL = 'nothing was sent to the print dialog.'
const UNKNOWN_SHAPE_REASON = `The PDF viewer reported a state this build does not recognize; ${REFUSAL_TAIL}`
const LOAD_ERROR_REASON = `The PDF viewer reported that it could not load the verified print copy; ${REFUSAL_TAIL}`
/** `issue` is always one of this module's fixed strings, never text from the page. */
const viewerTimeoutReason = (issue: string): string =>
  `The PDF viewer did not finish loading the verified print copy in time (${issue}); ${REFUSAL_TAIL}`
const VIEWER_GONE_REASON = `The PDF viewer stopped before it finished loading; ${REFUSAL_TAIL}`

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/**
 * Judges one probe reply. Ready only for a complete document whose viewer
 * reports loadState 'success', progress 100, the expected page count and the
 * PDF embed. Fields the viewer has not set yet are pending (polled inside the
 * deadline). A viewer error, a page count mismatch at readiness, or a shape
 * outside the known one refuses instead of guessing.
 */
export function evaluateViewerProbe(raw: unknown, expectedPages: number): ViewerVerdict {
  const unrecognized: ViewerVerdict = { kind: 'refuse', reason: UNKNOWN_SHAPE_REASON }
  if (typeof raw !== 'string' || raw.length > MAX_PROBE_REPLY_CHARS) return unrecognized
  let state: unknown
  try {
    state = JSON.parse(raw)
  } catch {
    return unrecognized
  }
  if (!isRecord(state) || typeof state.readyState !== 'string') return unrecognized
  if (state.hasViewer === false) {
    // Before the document is complete the viewer element may not exist yet.
    return state.readyState === 'complete'
      ? unrecognized
      : { kind: 'pending', issue: 'the viewer element is not present yet' }
  }
  if (state.hasViewer !== true) return unrecognized
  const { loadState, loadProgress, docLength, embedType } = state
  // The viewer initializes its fields one at a time. A field that is not set yet
  // (absent or null) is a transient startup state, not a bad shape. A field that
  // is set to the wrong type is never transient and refuses.
  const unset = (value: unknown): boolean => value === undefined || value === null
  if (!unset(loadState) && typeof loadState !== 'string') return unrecognized
  if (!unset(loadProgress) && (typeof loadProgress !== 'number' || !Number.isFinite(loadProgress))) return unrecognized
  if (!unset(docLength) && (typeof docLength !== 'number' || !Number.isInteger(docLength) || docLength < 0)) {
    return unrecognized
  }
  if (embedType !== undefined && embedType !== null && typeof embedType !== 'string') return unrecognized

  if (loadState === 'failed') return { kind: 'refuse', reason: LOAD_ERROR_REASON }
  if (unset(loadState)) return { kind: 'pending', issue: 'the viewer has not started loading the document' }
  if (loadState === 'loading') return { kind: 'pending', issue: 'the viewer is still loading the document' }
  if (loadState !== 'success') return unrecognized
  // Success is reported, but readiness needs positive proof: progress 100, then the page count.
  if (unset(loadProgress)) return { kind: 'pending', issue: 'the viewer has not reported its load progress yet' }
  if (loadProgress !== 100) return unrecognized
  if (unset(docLength)) return { kind: 'pending', issue: 'the viewer has not reported the page count yet' }
  if (docLength !== expectedPages) {
    return {
      kind: 'refuse',
      reason: `The PDF viewer loaded ${docLength} page(s) but ${expectedPages} were expected; ${REFUSAL_TAIL}`
    }
  }
  if (unset(embedType)) return { kind: 'pending', issue: 'the viewer has not attached the PDF embed yet' }
  if (embedType !== PDF_VIEWER_EMBED_TYPE) return unrecognized
  if (state.readyState !== 'complete') return { kind: 'pending', issue: 'the viewer page is not complete yet' }
  return { kind: 'ready' }
}

type ViewerOutcome = { ready: true } | { ready: false; reason: string }

const TIMED_OUT = Symbol('probe-timed-out')

/** Races a probe call against the time left. A hung or failing call cannot stall the print. */
async function boundedCall(call: () => Promise<unknown>, ms: number): Promise<unknown | typeof TIMED_OUT> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const started = (async () => call())()
  started.catch(() => undefined)
  try {
    return await Promise.race([
      started,
      new Promise<typeof TIMED_OUT>((resolve) => {
        timer = setTimeout(() => resolve(TIMED_OUT), Math.max(0, ms))
      })
    ])
  } finally {
    if (timer) clearTimeout(timer)
  }
}

/**
 * Starts listening before the document loads. `wait` then asks the one
 * validated viewer frame whether it actually loaded the expected document,
 * repeating until it does, the viewer reports an error or a mismatch, the
 * process dies, or the total time runs out. Frame events only wake the loop
 * early; they never count as readiness. There is no fixed delay: a ready
 * viewer is acted on at once.
 */
function watchPdfViewer(wc: PrintWebContentsLike, spoolPath: string, expectedPages: number, pollMs: number) {
  let gone = false
  let wake: (() => void) | null = null
  const onFrame = (): void => wake?.()
  const onGone = (): void => {
    gone = true
    wake?.()
  }
  wc.on('did-frame-finish-load', onFrame)
  wc.on('render-process-gone', onGone)

  const pause = (ms: number): Promise<void> =>
    new Promise<void>((resolve) => {
      const done = (): void => {
        clearTimeout(timer)
        wake = null
        resolve()
      }
      const timer = setTimeout(done, Math.max(0, ms))
      wake = done
    })

  const refuse = (reason: string): ViewerOutcome => ({ ready: false, reason })

  return {
    async wait(totalMs: number): Promise<ViewerOutcome> {
      const deadline = Date.now() + Math.max(0, totalMs)
      let lastIssue = 'the viewer frame has not appeared'
      for (;;) {
        if (gone) return refuse(VIEWER_GONE_REASON)
        const remaining = deadline - Date.now()
        if (remaining <= 0) return refuse(viewerTimeoutReason(lastIssue))

        const lookup = findSpoolViewerFrame(wc, spoolPath)
        if (lookup.kind === 'unknown') return refuse(UNKNOWN_SHAPE_REASON)
        if (lookup.kind === 'found') {
          const frame = lookup.frame
          if (typeof frame.executeJavaScript !== 'function') return refuse(UNKNOWN_SHAPE_REASON)
          let reply: unknown
          let threw = false
          try {
            reply = await boundedCall(() => frame.executeJavaScript!(PDF_VIEWER_PROBE_SCRIPT), remaining)
          } catch {
            // A frame that is not ready to run script yet. Bounded by the deadline.
            reply = TIMED_OUT
            threw = true
            lastIssue = 'the viewer frame could not run the readiness check yet'
          }
          if (gone) return refuse(VIEWER_GONE_REASON)
          if (reply !== TIMED_OUT) {
            // The frame must still be the same bound frame after the await.
            const after = findSpoolViewerFrame(wc, spoolPath)
            if (after.kind === 'unknown') return refuse(UNKNOWN_SHAPE_REASON)
            if (after.kind === 'found' && sameFrame(after.frame, frame)) {
              const verdict = evaluateViewerProbe(reply, expectedPages)
              if (verdict.kind === 'ready') return { ready: true }
              if (verdict.kind === 'refuse') return refuse(verdict.reason)
              lastIssue = verdict.issue
            } else {
              lastIssue = 'the viewer frame changed while it was checked'
            }
          } else if (!threw) {
            lastIssue = 'the viewer frame did not answer the readiness check'
          }
        } else {
          lastIssue = 'the viewer frame has not appeared'
        }
        await pause(Math.min(pollMs, Math.max(0, deadline - Date.now())))
      }
    },
    dispose(): void {
      wake = null
      wc.removeListener('did-frame-finish-load', onFrame)
      wc.removeListener('render-process-gone', onGone)
    }
  }
}

export function createElectronPdfPrintAdapter(options: ElectronPdfPrintOptions): InteractivePrintAdapter {
  const { electron } = options
  const platform = options.platform ?? process.platform
  const viewerReadyTimeoutMs = options.viewerReadyTimeoutMs ?? options.viewerSettleMs ?? DEFAULT_VIEWER_READY_TIMEOUT_MS
  const viewerPollMs = options.viewerPollMs ?? DEFAULT_VIEWER_POLL_MS

  const isAvailable = (): InteractivePrintAvailability => {
    if (!SYSTEM_PRINT_PLATFORMS.has(platform)) {
      return {
        available: false,
        reason: `Vector printing through the system print dialog is available on macOS and Windows only. ${SAVE_VECTOR_HINT}`
      }
    }
    if (!electron.session || typeof electron.BrowserWindow !== 'function') {
      return {
        available: false,
        reason: `The system print dialog is not available in this build. ${SAVE_VECTOR_HINT}`
      }
    }
    return { available: true }
  }

  const removeCopy = options.removeCopy ?? defaultRemoveCopy
  const copies = new Map<string, PrivateCopy>()

  /**
   * One removal attempt. True only when the copy is confirmed gone from its
   * path. Removal runs only while the folder and the copy file are provably the
   * ones this adapter created (same device and inode, a real directory and a
   * regular file). A folder or file that was replaced, moved aside, or whose
   * identity was never or cannot now be read is left untouched and reported as
   * NOT removed: our copy may still be on disk under another name, so success
   * is never claimed. Only the copy file and its empty folder are ever removed,
   * never anything else that may sit beside them.
   */
  const attemptRemoval = async (copy: PrivateCopy): Promise<boolean> => {
    const folder = await readId(copy.folder)
    if (folder === 'absent') return true
    if (folder === 'error') return false
    if (!folder.isDirectory || !copy.folderId || !sameId(folder.id, copy.folderId)) return false
    const file = await readId(copy.file)
    if (file === 'error') return false
    if (file !== 'absent' && (!copy.fileId || !file.isFile || !sameId(file.id, copy.fileId))) return false
    try {
      await removeCopy(copy.folder, copy.file)
    } catch {
      // The disk decides below.
    }
    return (await readId(copy.folder)) === 'absent'
  }

  const removeTracked = (copy: PrivateCopy): Promise<boolean> => {
    if (copy.removal) return copy.removal
    const removal = attemptRemoval(copy)
      .catch(() => false)
      .then((removed) => {
        if (removed) copies.delete(copy.folder)
        copy.removal = null
        return removed
      })
    copy.removal = removal
    return removal
  }

  const cleanupLeftovers = async (): Promise<boolean> => {
    await Promise.all([...copies.values()].filter((copy) => !copy.inUse).map((copy) => removeTracked(copy)))
    return [...copies.values()].every((copy) => copy.inUse)
  }

  const core = {
    async run(request: InteractivePrintRequest, ctx: { privateCopyRemoved: boolean }): Promise<InteractivePrintResult> {
      const availability = isAvailable()
      if (!availability.available) return { status: 'failed', reason: availability.reason }
      if (!Number.isInteger(request.pages) || request.pages < 1) {
        return { status: 'failed', reason: 'The expected page count is missing; nothing was sent to the print dialog.' }
      }

      // The bytes handed to the OS are the bytes that were verified. Re-hash
      // immediately before the window is created; refuse on any difference.
      let bytes: Buffer
      try {
        bytes = await readFile(request.pdfPath)
      } catch {
        return { status: 'failed', reason: 'The verified print copy could not be read.' }
      }
      if (bytes.length < 8 || bytes.subarray(0, 5).toString('latin1') !== '%PDF-') {
        return { status: 'failed', reason: 'The print copy is not a PDF; nothing was sent to the print dialog.' }
      }
      if (sha256Hex(bytes) !== request.sha256) {
        return {
          status: 'failed',
          reason: 'The verified print copy changed before the print dialog; nothing was sent to print.'
        }
      }

      // The pathname can be swapped after the hash, so the window never loads
      // request.pdfPath. It loads a private read-only copy of the bytes that
      // were just hashed, and the copy is read back and hashed again.
      let copy: PrivateCopy | null = null
      let win: PrintWindowLike | null = null
      let viewer: ReturnType<typeof watchPdfViewer> | null = null
      try {
        const copyDir = await mkdtemp(path.join(tmpdir(), 'ledgerpdf-print-view-'))
        const spoolPath = path.join(copyDir, 'print-vector.pdf')
        // Tracked from the moment the folder exists, so every outcome reports its removal.
        copy = { folder: copyDir, file: spoolPath, folderId: null, fileId: null, inUse: true, removal: null }
        copies.set(copyDir, copy)
        const madeFolder = await readId(copyDir)
        if (madeFolder !== 'absent' && madeFolder !== 'error') copy.folderId = madeFolder.id
        await chmod(copyDir, 0o700).catch(() => undefined)
        await writeFile(spoolPath, bytes, { flag: 'wx', mode: 0o400 })
        const madeFile = await readId(spoolPath)
        if (madeFile !== 'absent' && madeFile !== 'error') copy.fileId = madeFile.id
        if (sha256Hex(await readFile(spoolPath)) !== request.sha256) {
          return { status: 'failed', reason: 'The private print copy did not match the verified bytes; nothing was sent to print.' }
        }
        const spoolUrl = pathToFileURL(spoolPath).href
        const allowRequest = (url: string): boolean => {
          try {
            const parsed = new URL(url)
            if (parsed.protocol === 'file:') return fileURLToPath(parsed) === spoolPath
            // The built-in PDF viewer is served from internal schemes. No network, ever.
            return !['http:', 'https:', 'ws:', 'wss:', 'ftp:'].includes(parsed.protocol)
          } catch {
            return false
          }
        }

        const ses = electron.session!.fromPartition(`ledgerpdf-print-${randomUUID()}`)
        ses.webRequest.onBeforeRequest((details, callback) => callback({ cancel: !allowRequest(details.url) }))
        ses.setPermissionRequestHandler((_webContents, _permission, callback) => callback(false))

        win = new electron.BrowserWindow({
          show: false,
          webPreferences: {
            sandbox: true,
            contextIsolation: true,
            nodeIntegration: false,
            webSecurity: true,
            allowRunningInsecureContent: false,
            // Needed only for Chromium's built-in PDF viewer. No other plugin ships.
            plugins: true,
            spellcheck: false,
            session: ses
          }
        })
        const wc = win.webContents
        wc.setWindowOpenHandler(() => ({ action: 'deny' }))
        wc.on('will-navigate', (event: unknown) => {
          ;(event as { preventDefault?: () => void } | null)?.preventDefault?.()
        })

        // Listen first so an early frame event wakes the check, then load the copy.
        viewer = watchPdfViewer(wc, spoolPath, request.pages, viewerPollMs)
        await win.loadURL(spoolUrl)
        const readiness = await viewer.wait(viewerReadyTimeoutMs)
        if (!readiness.ready) return { status: 'failed', reason: readiness.reason }
        if (win.isDestroyed()) {
          return { status: 'failed', reason: 'The print window closed before the dialog; nothing was sent to print.' }
        }

        const target = win
        return await new Promise<InteractivePrintResult>((resolve) => {
          // silent: false is the person's own confirmation in the OS dialog.
          target.webContents.print({ silent: false, printBackground: true }, (success, failureReason) => {
            if (success) resolve({ status: 'submitted' })
            else if (/cancel/i.test(failureReason ?? '')) resolve({ status: 'cancelled' })
            else resolve({ status: 'failed', reason: failureReason || 'The system print dialog failed.' })
          })
        })
      } catch (err) {
        return { status: 'failed', reason: (err as Error).message || 'The system print dialog failed.' }
      } finally {
        try {
          if (viewer) viewer.dispose()
        } catch {
          // Cleanup below must still run.
        }
        try {
          if (win && !win.isDestroyed()) win.destroy()
        } catch {
          // Cleanup below must still run.
        }
        if (copy) {
          // The window is gone, so the copy is no longer in use. A failed removal
          // is reported to the caller and stays tracked for a later retry.
          copy.inUse = false
          ctx.privateCopyRemoved = await removeTracked(copy)
        }
      }
    }
  }

  return {
    id: 'electron-pdf-viewer-system-dialog',
    isAvailable,
    cleanupLeftovers,
    pendingPrivateCopies: () => copies.size,
    async print(request: InteractivePrintRequest): Promise<InteractivePrintResult> {
      const ctx = { privateCopyRemoved: true }
      const result = await core.run(request, ctx)
      return ctx.privateCopyRemoved ? result : { ...result, privateCopyRemoved: false }
    }
  }
}
