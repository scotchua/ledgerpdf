import { createHash } from 'node:crypto'
import { createReadStream, existsSync, realpathSync } from 'node:fs'
import { mkdir, mkdtemp, readFile, rm, stat, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { pathToFileURL } from 'node:url'
import {
  BrowserWindow,
  Menu,
  app,
  dialog as electronDialog,
  ipcMain,
  net,
  protocol,
  shell,
  type IpcMainEvent,
  type IpcMainInvokeEvent,
  type WebContents
} from 'electron'
import { buildAppMenuTemplate } from './app-menu'
import {
  atomicWriteJson,
  binderRecoveryPathFor,
  originalRecoveryPathFor,
  orderRecovery,
  hideFromUser,
  isPrivateWorkingPdf,
  readSessionWithRecovery,
  workingCopyPathFor
} from './persistence'
import { restrictedProcessEnv, runJsonCommand } from '../shared/json-process'
import { clearRecents, readRecents, rememberBinder } from './recents'
import { configuredDocumentsDir } from './documents-dir'
import {
  readAgentWriteMode,
  readMarkSizes,
  readPreparerInitials,
  writeAgentWriteMode,
  writeMarkSize,
  writePreparerInitials
} from './preferences'
import { APPROVAL_TIMEOUT_MS, ApprovalQueue, CHANGED, type Approval } from './live-approval'
import { DAMAGED_CHANGE, describeLiveChange, isDamagedBinder, LIVE_PUSH_UNCONFIRMED, type AgentWriteMode } from '../shared/live-approval'
import type { LivePushContext } from './live-host'
import { liveSignoffChange } from '../renderer/src/section-signoff'
import {
  isPathInsideRoot,
  readAgentRoots,
  readAgentRootsSync,
  writeAgentRoots
} from '../shared/agent-roots'
import { cropPages, deletePages, rotatePages, toSaved, type Session } from '../renderer/src/session'
import { uncroppedPages } from '../shared/page-crop'
import { agentConnectCommand, unstableInstallReason } from '../shared/agent-connect'
import { readStampLibraryFile, writeStampLibraryFileExclusive } from '../shared/stamp-library-file'
import type { StampLibrary } from '../shared/stamp-library'
import { checkGraphicAsset, type GraphicAsset } from '../shared/graphic-stamps'
import { argvOpenTarget } from '../shared/argv-open'
import { acquireBinderLock, type BinderLease } from '../shared/binder-lock'
import { authorizeBinderFindSource, findBinderBatch } from './binder-find'
import { createPersonOpenedAuthorizer } from './open-document-original'
import { listBinderComments, safeCommentsError } from './source-comments'
import { COMMENTS_MAX_LIMIT, type BinderComment } from '../shared/source-comments'
import { COMMENT_SUMMARY_MAX_ROWS, commentSummaryCsv } from '../shared/comment-summary'
import { registerEditCopyIpc } from './edit-copy'
import { registerNativeEditorIpc, type DocumentFiles } from './native-editor'
import {
  assertNotOriginalHash,
  DESTINATION_ORIGINAL as IS_ORIGINAL,
  DESTINATION_UNREADABLE as DESTINATION_UNREAD,
  DocumentEdits
} from './document-edits'
import { documentFileName, EDITS_FOLDER_UNUSABLE, type ReplaceAnswer, type SaveOverOriginalResult } from '../shared/document-edit'
import { registerDocumentOcrIpc } from './document-ocr'
import { registerExceptionWorkbookIpc } from './exception-register'
import { registerFormCopyIpc } from './form-copy'
import { registerPdfToolsIpc } from './pdf-tools'
import { registerClipboardPasteIpc } from './clipboard-paste'
import {
  cleanupPendingPrintSpools,
  pendingPrintSpoolCount,
  pendingPrivateCopyCount,
  registerPrintIpc
} from './print'
import { registerQuitCleanup } from './quit-cleanup'
import { registerPrintPreflightIpc } from './print-preflight'
import { registerPdfAExportIpc } from './pdfa-export'
import { registerTextRedactionIpc } from './text-redaction'
import { registerCommentExchangeIpc } from './comment-exchange'
import { registerPdfSignaturesIpc } from './pdf-signatures'
import { registerFormAuthorIpc } from './form-author'
import { registerDocumentPropertiesIpc } from './document-properties'
import { registerExtractPagesIpc } from './extract-pages'
import { registerNativeNoteIpc } from './native-note'
import { registerTextHighlightIpc } from './text-highlight'
import { registerCommentReplyIpc } from './comment-reply'
import { registerComparePagesIpc } from './compare-pages'
import { registerRevisionRollforwardIpc } from './revision-rollforward'
import { registerDocumentIntelligenceIpc } from './document-intelligence'
import { registerProductionIpc } from './production'
import { registerSplitPdfIpc } from './split-pdf'
import { registerPdfAccessibilityIpc } from './pdf-accessibility'
import { registerRecipientPagePreviewIpc } from './recipient-page-preview'
import { checkedIndexPreview, parseIndexPlan } from '../shared/bookmark-index'
import { DOC_EXTS, IMAGE_EXTS, SHEET_EXTS, SOURCE_EXTS, isSourcePath } from '../shared/source-types'
import {
  RENDERER_ENTRY_URL,
  RENDERER_SCHEME,
  rendererAssetPath
} from './renderer-protocol'

/**
 * Main process. Owns ALL filesystem and subprocess access; the renderer gets a
 * deliberately narrow IPC surface (see ../preload/index.ts).
 *
 * Security posture (this app will hold client tax documents):
 *  - contextIsolation on, nodeIntegration off, sandboxed renderer
 *  - the renderer may only read/probe paths the USER explicitly chose this
 *    session (`allowedInputs`), and may only write to a path the user picked in
 *    a save dialog (`allowedOutputs`)
 *  - no telemetry, no network calls, nothing leaves the machine
 */

/**
 * A closed pipe must never take the app down.
 *
 * Launched from a terminal, stdout and stderr are pipes owned by the parent.
 * When that parent goes away — the shell closes, `npm run dev` is interrupted —
 * the next write fails with EPIPE. Node emits that on the stream, and an
 * unhandled stream error in the main process is an uncaught exception, which
 * Electron reports as "A JavaScript error occurred in the main process" over a
 * running app with unsaved work in it.
 *
 * Diagnostics are not worth a crash. Only EPIPE is swallowed; anything else
 * still surfaces, so this cannot hide a real fault.
 */
for (const stream of [process.stdout, process.stderr]) {
  stream.on('error', (error: NodeJS.ErrnoException) => {
    if (error?.code === 'EPIPE') return
    throw error
  })
}

const isDev = !app.isPackaged
const packageUiSmoke = !isDev && process.argv.includes('--wpt-package-ui-smoke')
/** Either headless verification run. Not a person launching the app. */
const packageSmoke = packageUiSmoke || (!isDev && process.argv.includes('--wpt-package-smoke'))

// Automated runs render and capture a real Chromium page without activating a
// native window. A developer can opt into a visible isolated run for debugging.
const backgroundTest = packageSmoke || (isDev && Boolean(process.env.WPT_DEV_USERDATA) &&
  process.env.WPT_DEV_SHOW_WINDOW !== '1')
if (process.platform === 'darwin' && backgroundTest) app.setActivationPolicy('prohibited')

// A native file chooser or alert can activate the app even when its binder
// window is hidden. Scripted dialog responses are handled at their call sites.
const dialog: Pick<Electron.Dialog, 'showOpenDialog' | 'showSaveDialog' | 'showMessageBox'> = backgroundTest ? {
  showOpenDialog: async () => ({ canceled: true, filePaths: [] as string[] }),
  showSaveDialog: async () => ({ canceled: true, filePath: '' }),
  showMessageBox: async (...args: [Electron.MessageBoxOptions] | [Electron.BaseWindow, Electron.MessageBoxOptions]) => {
    const options = args.length === 2 ? args[1] : args[0]
    return { response: options.cancelId ?? 0, checkboxChecked: false }
  }
} : electronDialog

/**
 * Identity. Without this Electron calls itself "Electron" in the menu bar,
 * ⌘-Tab and the Dock — confusing when what you are actually running is a
 * binder full of client workpapers. Set before `ready` so the name is in place
 * by the time the app menu is built.
 */
app.setName('LedgerPDF')

/**
 * Treat the packaged renderer as an ordinary secure web origin rather than a
 * privileged file:// page. This declaration must happen before app.ready;
 * the narrowly contained handler itself is installed after ready below.
 */
protocol.registerSchemesAsPrivileged([
  {
    scheme: RENDERER_SCHEME,
    privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true }
  }
])

/**
 * Dev seam: give a headless run its own userData directory.
 *
 * Preferences now persist across binders — the preparer's initials among them —
 * which makes any test that depends on "no initials stored yet" both fragile
 * and destructive. Fragile because it passes once and then never again, having
 * stored the answer on its first run; destructive because the state it stores
 * is the developer's own. The scripted placement smoke hit exactly that: green
 * on its first run, then failing identically for the wrong reason.
 *
 * Set before `whenReady`, because Electron resolves userData lazily on first
 * use and moving it afterwards would leave earlier reads pointing elsewhere.
 */
const isolatedUserData = isDev
  ? process.env.WPT_DEV_USERDATA
  : packageSmoke
    ? process.env.WPT_PACKAGE_SMOKE_USERDATA
    : undefined
if (isolatedUserData) {
  app.setPath('userData', path.resolve(isolatedUserData))
}

/**
 * A binder opened from Finder or Explorer.
 *
 * macOS delivers it through `open-file`, which can fire BEFORE the window
 * exists, so the path is held until there is somewhere to send it. Windows and
 * Linux pass it in argv instead. Registered here rather than inside `ready` for
 * the same reason: the event arrives early.
 */
let pendingOpen: string | null = null

/**
 * Paths the OPERATING SYSTEM asked us to open — Finder's double-click and Open
 * With, and a file handed to a second launch.
 *
 * The renderer echoes the path back through `binder:open`, and main accepts it
 * only if it is one main itself delivered. That is what keeps this from becoming
 * a "read any file you name" capability: the renderer cannot invent an entry
 * here, and each is consumed on use.
 */
const osRequestedOpens = new Set<string>()

function requestOpen(target: string): void {
  osRequestedOpens.add(target)
  const win = BrowserWindow.getAllWindows()[0]
  if (!win || win.isDestroyed() || win.webContents.isLoading()) {
    pendingOpen = target
    return
  }
  win.webContents.send('binder:openPath', target)
  if (!backgroundTest) win.focus()
}

app.on('open-file', (event, filePath) => {
  event.preventDefault()
  const target = path.resolve(filePath)
  if (!quitCleanup.reopenLater(target)) requestOpen(target)
})

/** Marks a start this app asked for itself, so macOS reads the file to open from argv too. */
const STARTED_AGAIN = '--started-again'

/**
 * Windows and Linux hand a double-clicked file to a COLD launch in argv —
 * there is no open-file event. `second-instance` below covers the warm
 * launch; this covers the cold one. The pair is what kept "double-click
 * never worked in a packaged build" invisible: anyone testing casually has
 * the app already running and takes the warm path, which worked.
 * (Same class as the two bugs commented further down at the recents fix.)
 */
if ((process.platform !== 'darwin' || process.argv.includes(STARTED_AGAIN)) && !packageSmoke) {
  const coldOpen = argvOpenTarget(process.argv)
  if (coldOpen) requestOpen(path.resolve(coldOpen))
}

/**
 * Printed to stderr when a scripted run cannot get the single-instance lock, so
 * the verifier can name the cause instead of guessing from missing files.
 * Matched literally in `app/scripts/smoke.mjs` — the two are bundled separately,
 * so this is a shared literal by agreement rather than a shared import.
 */
const SINGLE_INSTANCE_LOCK_HELD = 'WPT_SINGLE_INSTANCE_LOCK_HELD'

/**
 * A second launch hands its file to the running instance rather than starting
 * again.
 *
 * Skipped for a packaged smoke run. That is headless verification, not somebody
 * opening a binder, and the lock is claimed here at module load — before
 * `whenReady`, so before the smoke ever runs. If anything else holds it, this
 * process calls `app.quit()` and exits 0 having produced no output at all,
 * which a verifier cannot distinguish from a healthy app that said nothing.
 */
if (!packageSmoke) {
  if (!app.requestSingleInstanceLock()) {
    // A human double-clicking a second PDF wants the running app to open it,
    // and nothing needs saying. A VERIFIER is the other case, and silence has
    // cost real coverage: this path quit with code 0 and no output, so the dev
    // smoke's "app ran and exited cleanly" PASSED while the screenshot and the
    // export never happened — two missing-file failures pointing at the export
    // code, when the actual cause was an app already running. Three runs over
    // two days reported themselves that way, and two commits shipped saying
    // their GUI coverage "could not run".
    //
    // So when the environment says a scripted run is watching, say why and
    // exit non-zero. The marker is matched literally in app/scripts/smoke.mjs.
    if (process.env.WPT_DEV_EXIT || process.env.WPT_DEV_SHOT) {
      process.stderr.write(`${SINGLE_INSTANCE_LOCK_HELD}\n`)
      app.exit(1)
    } else {
      app.quit()
    }
  } else {
    app.on('second-instance', (_e, argv, workingDirectory) => {
      const target = argvOpenTarget(argv)
      // A relative path belongs to the SECOND launch's directory, not ours.
      const file = target ? path.resolve(workingDirectory || process.cwd(), target) : undefined
      if (!quitCleanup.reopenLater(file) && file) requestOpen(file)
    })
  }
}

/** Repo root. Dev: out/main -> out -> app -> repo. Packaged: resources/. */
function repoRoot(): string {
  return isDev ? path.resolve(__dirname, '../../..') : process.resourcesPath
}

function engineDir(): string {
  return path.join(repoRoot(), 'engine')
}

/**
 * Development uses the checked-out virtualenv. A packaged build carries a
 * platform-native, one-folder PyInstaller sidecar in Resources/engine so the
 * CPA workstation does not need Python or project dependencies installed.
 */
function engineCommand(): { executable: string; args: string[]; cwd: string } {
  if (isDev) {
    const cwd = engineDir()
    const venv = path.join(cwd, '.venv')
    const executable =
      process.platform === 'win32'
        ? path.join(venv, 'Scripts', 'python.exe')
        : path.join(venv, 'bin', 'python')
    return { executable, args: ['-m', 'workpaper_engine.cli'], cwd }
  }

  const cwd = path.join(process.resourcesPath, 'engine')
  const executable = path.join(cwd, process.platform === 'win32' ? 'workpaper-engine.exe' : 'workpaper-engine')
  return { executable, args: [], cwd }
}

/** The Dock icon. Optional — a missing file must never stop the app starting. */
function appIconPath(): string | null {
  const candidates = [
    path.join(repoRoot(), 'app', 'resources', 'icon.png'),
    path.join(process.resourcesPath ?? '', 'icon.png')
  ]
  return candidates.find((p) => p && existsSync(p)) ?? null
}

/** Files the user explicitly opened. Gate for every read/probe. */
const allowedInputs = new Set<string>()
/** Canonical identity at a person-initiated open; live agent grants never enter this map. */
const openedInputCanonical = new Map<string, string>()
/** Exact files in the last accepted live push, distinct from dialog grants. */
const agentSessionCanonical = new Map<string, string>()
function authorizeOpenedInput(p: string): void {
  const abs = path.resolve(p)
  allowedInputs.add(abs)
  try { openedInputCanonical.set(abs, realpathSync(abs)) } catch { /* a missing legacy source stays unreadable */ }
}

/** Whether this name still leads to the file it did when the person opened it. */
function stillOpenedFile(abs: string): boolean {
  try { return openedInputCanonical.get(abs) === realpathSync(abs) } catch { return false }
}

function openedSearchSource(p: string): string {
  return authorizeBinderFindSource(p, {
    allowedInputs, openedInputCanonical, agentSessionCanonical,
    currentAgentRoots: readAgentRootsSync()
  })
}
/** Paths the user picked in a save dialog. Gate for every write. */
const allowedOutputs = new Set<string>()
/** Session paths chosen in a save/open dialog. Existing saves must stay here. */
const allowedSessions = new Set<string>()
/** binder path -> its de-marked working copy, for cleanup on close. */
const openWorkingCopies = new Map<string, string>()
/**
 * The bytes of each open binder as this app last read or wrote them. Save
 * replaces the file only while it still holds those bytes, so a newer version
 * another program or a sync put there is never lost.
 */
const knownBinderBytes = new Map<string, string>()
/**
 * One Save As: the window that asked and the ticket that window made for it.
 * Only the export carrying the same ticket may use the answer, once.
 */
interface SaveAsAsk { ticket: string; windowId: number }
let latestAsk: SaveAsAsk | undefined
/** The version on disk the person agreed to replace in that Save As. */
let saveYes: (SaveAsAsk & { output: string }) | undefined
const SAVE_UNANSWERED = 'LedgerPDF did not get a yes to replacing this file, so nothing was saved. Save again.'
let agreedReplacement: (SaveAsAsk & { output: string; sha256: string }) | undefined
/**
 * What was at the name picked for a copy to send: the bytes the person agreed
 * to replace, or null for nothing. A binder saved there since is never replaced.
 * A file that could not be read has no entry, and a copy without one is refused.
 */
const copyDestinations = new Map<string, string | null>()
const DESTINATION_TAKEN =
  'Another file was saved with this name after you chose it, so LedgerPDF did not replace it. Choose a different name.'
const BINDER_CHANGED =
  'Another program changed this binder after you opened it, so LedgerPDF did not save over it. ' +
  'Use Save As with a new name to keep both versions.'

async function sha256OfFile(file: string): Promise<string | undefined> {
  try {
    const hash = createHash('sha256')
    for await (const chunk of createReadStream(file)) hash.update(chunk as Buffer)
    return hash.digest('hex')
  } catch {
    return undefined
  }
}
/** binder path -> the cross-process lease held for as long as it is open. */
const binderLocks = new Map<string, BinderLease>()
const closingBinders = new Map<string, Promise<void>>()
/**
 * An export from the moment it is asked for, before it has a lock, until its
 * lock is settled. Closing or opening a binder waits for the ones that write it
 * or read its working copy.
 */
interface ExportInProgress {
  output: string
  sources: Set<string>
  /** Writes a working binder, not a copy to send. */
  editable: boolean
  windowId: number
  windowClosed: boolean
  /** Whether the file was written. Never rejects. */
  done: Promise<boolean>
  finish: (written: boolean) => void
}
const exportsInProgress = new Set<ExportInProgress>()

/**
 * Register an export. Call it before anything is awaited. `earlier` is what it
 * must wait for: only work that began before it, so two can never wait for
 * each other.
 */
function beginExport(output: string, sources: string[], editable: boolean, windowId: number):
{ mine: ExportInProgress; earlier: Promise<unknown> } {
  const earlier = Promise.all([
    closingBinders.get(output)?.catch(() => {}),
    ...[...exportsInProgress].filter((other) => other.output === output).map((other) => other.done)
  ])
  let settle = (_written: boolean): void => {}
  const done = new Promise<boolean>((resolve) => { settle = resolve })
  const mine: ExportInProgress = {
    output, sources: new Set(sources), editable, windowId, windowClosed: false, done,
    finish: (written) => { exportsInProgress.delete(mine); settle(written) }
  }
  exportsInProgress.add(mine)
  return { mine, earlier }
}

/** The app's own folder for edited pages, and for the autosave of a PDF that was never saved. */
const editsFolder = (): string => path.join(app.getPath('userData'), 'document-edits')

/** Aborted only on a committed quit, so in-flight OCR or page-edit runs stop promptly. */
const quitEdits = new AbortController()
const editEngineRuns = new Set<Promise<unknown>>()
const stopEditWriters = async (): Promise<void> => {
  quitEdits.abort()
  if (!editEngineRuns.size) return
  let timer: ReturnType<typeof setTimeout> | undefined
  await Promise.race([
    Promise.allSettled([...editEngineRuns]),
    new Promise<void>((resolve) => { timer = setTimeout(resolve, 2600) })
  ]).finally(() => clearTimeout(timer))
}

/** The private files the open document is made of once it has been edited. */
const documentEdits = new DocumentEdits({
  ledger: () => path.join(app.getPath('userData'), 'document-edits.json'),
  dir: editsFolder,
  settled: () => Promise.all([...exportsInProgress].map((one) => one.done)),
  stopWriters: stopEditWriters
})

/** Wait until nothing is writing or closing this binder, so opening it reads the version that stays. */
async function binderSettled(absolute: string): Promise<void> {
  for (;;) {
    const busy = closingBinders.get(absolute) ??
      [...exportsInProgress].find((other) => other.output === absolute)?.done
    if (!busy) return
    await busy
  }
}

// Only an editable Save to the exact leased path can reuse its lease.
// A different name for that file would acquire an independent lock.
async function assertBinderDestination(output: string, editable: boolean, sources: string[]): Promise<void> {
  const protectedPaths = new Set([...openWorkingCopies.values(), ...sources])
  for (const file of new Set([...binderLocks.keys(), ...openWorkingCopies.keys()])) {
    if (editable && file === output && binderLocks.has(file)) continue
    protectedPaths.add(file)
  }
  await assertNotOneOf(output, protectedPaths, 'This file belongs to an open binder. Choose a different name.')
}

/** 0-based page numbers from the window. */
const pageList = (raw: unknown): number[] =>
  Array.isArray(raw) ? raw.filter((page): page is number => Number.isSafeInteger(page) && page >= 0) : []

const textList = (raw: unknown): string[] => Array.isArray(raw) ? raw.filter((item): item is string => typeof item === 'string') : []

/**
 * `originals` can be places a saved file only remembers. One that is gone, or on
 * a drive that is not connected, must not stop a save, so it is compared by name.
 */
async function assertNotOriginal(output: string, originals: string[]): Promise<void> {
  const target = await stat(output, { bigint: true }).catch(() => null)
  if (!target) return // nothing there to replace
  // An edited copy can be moved together with its original.
  const beside = [...binderLocks.keys()].flatMap((binder) => originals.map((file) =>
    path.join(path.dirname(binder), file.split(/[\\/]/).pop() ?? '')))
  const same = await Promise.all([...new Set([...originals, ...beside])].map(async (file) => {
    if (file === output) return true
    const other = await stat(file, { bigint: true }).catch(() => null)
    return !!other && other.dev === target.dev && other.ino === target.ino
  }))
  if (same.includes(true)) throw new Error(IS_ORIGINAL)
}

/** Refuse a destination that is one of these files, whatever name or link leads to it. */
async function assertNotOneOf(output: string, protectedPaths: ReadonlySet<string>, message: string): Promise<void> {
  if (!protectedPaths.size) return
  const collision = new Error(message)
  if (protectedPaths.has(output)) throw collision
  const identity = async (file: string) => {
    try { return await stat(file, { bigint: true }) }
    catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
      throw new Error('Could not verify the destination. Choose a new file name.')
    }
  }
  const target = await identity(output)
  if (!target) return
  for (const file of protectedPaths) {
    const active = await identity(file)
    if (!active) continue
    if (target.dev === active.dev && target.ino === active.ino) throw collision
  }
}

async function claimBinder(binder: string): Promise<{ lease: BinderLease; acquired: boolean }> {
  const absolute = path.resolve(binder)
  const existing = binderLocks.get(absolute)
  if (existing) return { lease: existing, acquired: false }
  const lease = await acquireBinderLock(absolute)
  binderLocks.set(absolute, lease)
  return { lease, acquired: true }
}

/** Give back this one lease. A later window may hold a newer lease on the same binder. */
async function releaseBinderLease(lease: BinderLease): Promise<void> {
  if (binderLocks.get(lease.binder) === lease) binderLocks.delete(lease.binder)
  await lease.release().catch(() => {})
}

/**
 * Drop the sibling files a binder needs only while it is open.
 *
 * The working copy is derived data and must not outlive the session that made
 * it — a stray de-marked copy of client workpapers left in an engagement folder
 * is exactly the kind of thing a firm should never find. The autosave sibling
 * goes too, because a clean save means there is nothing left to recover. A
 * binder that never reached the window keeps it: nobody has seen it yet.
 */
const unfinishedOpens = new Set<string>()
/**
 * PDFs a person opened that are not LedgerPDF files, with the bytes they held.
 * Until the first Save such a document has no file of its own, so its autosave
 * is in the app's folder.
 */
const openOriginals = new Map<string, { sha256: string; recovery: string }>()
/** The autosaves of those documents this window wrote or restored. They go when the document does. */
const originalAutosaves = new Map<string, symbol>()

async function dropOriginalAutosave(original: string): Promise<void> {
  const token = originalAutosaves.get(original)
  const recovery = openOriginals.get(original)?.recovery
  if (recovery) await orderRecovery(original, async () => {
    await rm(recovery, { force: true })
    await documentEdits.recoveryRemoved(recovery)
  })
  // A document opened again in the meantime may have written a newer one.
  if (originalAutosaves.get(original) === token) originalAutosaves.delete(original)
}

/** The window is gone. A save that failed with nobody left to tell keeps the autosave for the next open. */
async function dropOriginalAutosaves(): Promise<void> {
  const originals = [...originalAutosaves.keys()]
  if (!originals.length) return
  const written = await Promise.all([...exportsInProgress].filter((one) => one.editable).map((one) => one.done))
  await Promise.all(originals.map((original) => written.includes(false)
    ? originalAutosaves.delete(original) : dropOriginalAutosave(original).catch(() => {})))
}

/** Working copies the engine is writing now. They must not outlive the binder either. */
const copiesInProgress = new Map<string, Promise<unknown>>()

async function releaseBinder(binder: string, preserveAutosave = false): Promise<void> {
  const absolute = path.resolve(binder)
  const closing = closingBinders.get(absolute)
  if (closing) return closing
  // Only a binder opened or saved by this main process has siblings or a lease
  // to release. A trusted-but-compromised renderer must not turn this into a
  // generic "delete the recovery-shaped sibling of any path" capability.
  if (!openWorkingCopies.has(absolute) && !binderLocks.has(absolute)) return
  const working = openWorkingCopies.get(absolute)
  const copying = copiesInProgress.get(absolute)
  const lease = binderLocks.get(absolute)
  const copy = working ?? workingCopyPathFor(absolute)
  // These still need the working copy, the lock or the version this binder was opened from.
  const writing = [...exportsInProgress].filter((other) => other.output === absolute || other.sources.has(copy))
  const keepAutosave = preserveAutosave || unfinishedOpens.has(absolute)
  openWorkingCopies.delete(absolute)
  unfinishedOpens.delete(absolute)
  if (agreedReplacement?.output === absolute) agreedReplacement = undefined
  const cleanup = (async () => {
    // A save that failed with no window left to say so leaves its autosave, so the next open offers the work.
    const written = await Promise.all(writing.map((other) => other.done))
    const lost = writing.some((other, i) => other.editable && !written[i])
    await Promise.all([
      copying || working
        ? Promise.resolve(copying).catch(() => {}).then(() => rm(copy, { force: true })).catch(() => {})
        : undefined,
      orderRecovery(absolute, async () => {
        if (!keepAutosave && !lost) {
          const recovery = binderRecoveryPathFor(absolute)
          await rm(recovery, { force: true }).catch(() => {})
          await documentEdits.recoveryRemoved(recovery).catch(() => {})
        }
      })
    ])
    knownBinderBytes.delete(absolute)
    if (lease) await releaseBinderLease(lease)
  })()
  closingBinders.set(absolute, cleanup)
  try {
    await cleanup
  } finally {
    closingBinders.delete(absolute)
  }
}

function openedBinderPath(binder: unknown): string {
  if (typeof binder !== 'string') throw new Error('refused: invalid binder path')
  const absolute = path.resolve(binder)
  if (closingBinders.has(absolute) || (!openWorkingCopies.has(absolute) && !binderLocks.has(absolute))) {
    throw new Error('refused: binder is not open in this process')
  }
  return absolute
}

/** The open document an autosave belongs to: a binder, or a PDF that has not been saved yet. */
function openedDocumentPath(document: unknown): string {
  if (typeof document === 'string') {
    const absolute = path.resolve(document)
    const binder = closingBinders.has(absolute) || openWorkingCopies.has(absolute) || binderLocks.has(absolute)
    if (!binder && openOriginals.has(absolute)) return absolute
  }
  return openedBinderPath(document)
}
let rendererDirty = false
let rendererWorkspaceDirty = false
/** Live access started once by whichever dev seam fires first. */
let liveAnnounced = false
const trustedWebContents = new Set<number>()

function assertTrustedIpc(event: IpcMainInvokeEvent | IpcMainEvent): void {
  if (
    !trustedWebContents.has(event.sender.id) ||
    (event.senderFrame && event.senderFrame !== event.sender.mainFrame)
  ) {
    throw new Error('refused IPC from an untrusted renderer')
  }
}

function assertAllowed(set: Set<string>, p: unknown, what: string): string {
  if (typeof p !== 'string' || !set.has(path.resolve(p))) {
    throw new Error(`refused: ${what} not user-authorized this session`)
  }
  return path.resolve(p)
}

// ----------------------------------------------------------------- sidecar

interface EngineOk {
  ok: true
  [k: string]: unknown
}
interface EngineErr {
  ok: false
  error: string
  cancelled?: boolean
  trace?: string
}

/** Spawn the Python engine for one bounded JSON command. */
async function runEngine(
  command: unknown,
  opts?: { signal?: AbortSignal; checkpointPath?: string; outputPaths?: string[]; timeoutMs?: number; tempDir?: string }
): Promise<EngineOk | EngineErr> {
  const engine = engineCommand()
  const temp = opts?.tempDir ? { TMPDIR: opts.tempDir, TEMP: opts.tempDir, TMP: opts.tempDir } : {}
  const result = await runJsonCommand<(EngineOk | EngineErr) & { warnings?: string }>({
    executable: engine.executable,
    args: engine.args,
    cwd: engine.cwd,
    env: restrictedProcessEnv({ ...(isDev ? { PYTHONPATH: engine.cwd } : {}), ...temp }),
    command,
    signal: opts?.signal,
    checkpointPath: opts?.checkpointPath,
    outputPaths: opts?.outputPaths,
    timeoutMs: opts?.timeoutMs
  })
  // Engine stderr on a successful call is a warning, not noise — a discarded
  // PageCopyWarning is how dropped form fields stayed invisible.
  if (result.warnings) console.warn(`[engine warning] ${result.warnings}`)
  return result
}

/** File/library boundaries must agree with the engine's decoded pixel identity. */
async function verifyCanonicalGraphicStamp(raw: GraphicAsset): Promise<GraphicAsset> {
  if (!raw || typeof raw !== 'object') throw new Error('Invalid graphic stamp artwork.')
  checkGraphicAsset(raw.id, raw)
  // A hidden desktop test holds verification open so Cancel can be exercised
  // before the renderer commits an imported palette. Never delay packaged runs.
  const testDelay = isDev ? Number(process.env.WPT_DEV_GRAPHIC_VERIFY_DELAY_MS ?? 0) : 0
  if (Number.isInteger(testDelay) && testDelay > 0 && testDelay <= 2000) {
    await new Promise<void>((resolve) => setTimeout(resolve, testDelay))
  }
  const checked = await runEngine({ cmd: 'verify_stamp_asset', asset: raw })
  if (!checked.ok || !checked.asset || typeof checked.asset !== 'object') {
    throw new Error(`Cannot verify graphic stamp: ${checked.error ?? 'unreadable PNG'}`)
  }
  const asset = checked.asset as GraphicAsset
  if (asset.id !== raw.id || asset.width !== raw.width || asset.height !== raw.height) {
    throw new Error('Graphic stamp artwork does not match its saved identity.')
  }
  return asset
}

// --------------------------------------------------------------------- IPC


// ------------------------------------------------------- live agent access

/**
 * The renderer owns the binder — the undo stack, the autosave timer, and the
 * window someone is looking at. So live access asks it for the session and
 * hands changes back, rather than keeping a second copy that would fight the
 * first.
 *
 * Electron has no main->renderer invoke, so requests carry an id and the
 * renderer replies on one channel.
 */
let liveWindow: BrowserWindow | null = null
let liveWindowReady = false
let liveWindowBlock: string | null = null
let liveSeq = 0
interface PendingLiveRequest {
  windowId: number
  request: Record<string, unknown>
  sent: boolean
  resolve: (payload: unknown) => void
  reject: (error: Error) => void
  timer: NodeJS.Timeout
}
const livePending = new Map<number, PendingLiveRequest>()

function sendLiveRequest(id: number): void {
  const pending = livePending.get(id)
  const win = liveWindow
  if (!pending || pending.sent || !liveWindowReady || !win || win.isDestroyed()) return
  if (pending.windowId !== win.webContents.id) return
  pending.sent = true
  win.webContents.send('live:request', pending.request)
}

function rejectLiveRequests(windowId: number, message: string): void {
  for (const [id, pending] of livePending) {
    if (pending.windowId !== windowId) continue
    livePending.delete(id)
    clearTimeout(pending.timer)
    pending.reject(new Error(message))
  }
}

function askRenderer(
  kind: 'pull' | 'push',
  payload?: unknown,
  focus?: string | null,
  expectedRevision?: number,
  expectedDocumentId?: string
): Promise<unknown> {
  const win = liveWindow
  if (!win || win.isDestroyed()) {
    return Promise.reject(
      new Error(
        'live agent access ended because the binder window closed; reopen the binder and turn live access on again'
      )
    )
  }
  if (liveWindowBlock) return Promise.reject(new Error(liveWindowBlock))
  const id = ++liveSeq
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      const pending = livePending.get(id)
      livePending.delete(id)
      reject(
        new Error(
          pending?.sent
            // The window may have started applying before the timer fired, so
            // this must not claim that nothing changed.
            ? kind === 'push' ? LIVE_PUSH_UNCONFIRMED : 'the binder window did not respond'
            : 'the binder window did not become ready'
        )
      )
    }, 15_000)
    livePending.set(id, {
      windowId: win.webContents.id,
      request: {
        id,
        kind,
        payload,
        ...(focus ? { focus } : {}),
        ...(typeof expectedRevision === 'number' ? { expectedRevision } : {}),
        ...(expectedDocumentId ? { expectedDocumentId } : {}),
        // The agent stops being answered at the timer above. A window that wakes
        // up late refuses the change instead of applying it unannounced.
        deadline: Date.now() + 14_000
      },
      sent: false,
      resolve,
      reject,
      timer
    })
    sendLiveRequest(id)
  })
}

/**
 * Authorize the source files a session names.
 *
 * The renderer has no generic read capability — it may only read paths a user
 * action authorized. A session arriving from a live agent names files this
 * process never opened a dialog for, so drawing them was refused and the page
 * showed "file not user-authorized this session" while the agent reported
 * success.
 *
 * Only paths that exist and are source types are authorized, and only from a
 * session that came through the authenticated live socket the user turned on
 * deliberately. Same rule the older session-open path already used: opening a
 * session authorizes the files it names, never a path string on its own.
 */
function authorizeSessionSources(session: unknown): Map<string, string> {
  const admitted = new Map<string, string>()
  if (typeof session !== 'object' || session === null) return admitted
  const sources = (session as { sources?: unknown }).sources
  if (!Array.isArray(sources)) return admitted
  const pages = (session as { pages?: unknown }).pages
  const usedSources = new Set(Array.isArray(pages)
    ? pages.map((page) => (page as { source?: unknown })?.source).filter((id): id is string => typeof id === 'string')
    : [])
  const roots = readAgentRootsSync()
  const refused: string[] = []
  for (const source of sources) {
    const sourceId = (source as { id?: unknown })?.id
    if (typeof sourceId !== 'string' || !usedSources.has(sourceId)) continue
    const candidate = (source as { path?: unknown })?.path
    if (typeof candidate !== 'string' || !isSourcePath(candidate)) continue
    const abs = path.resolve(candidate)
    if (!existsSync(abs)) continue
    const canonical = realpathSync(abs)
    const opened = openedInputCanonical.get(abs)
    if (opened !== undefined) {
      if (opened !== canonical) throw new Error('The opened source path changed. Reopen the source before continuing.')
      continue
    }
    if (!roots.some((root) => isPathInsideRoot(root, canonical))) {
      refused.push(canonical)
      continue
    }
    // Stage exact source identities only. A failed/stale push must not extend
    // the ordinary renderer read gate or the desktop Find gate.
    admitted.set(abs, canonical)
  }
  if (refused.length) {
    throw new Error(
      `live agent requested source(s) outside the approved folders: ${refused.join(', ')}`
    )
  }
  return admitted
}

/**
 * Changes waiting for a person, when they asked to be asked. Only the binder
 * window hears about them, and only it can decide one (`live:approvals:decide`).
 */
const liveApprovals = new ApprovalQueue((view) => {
  if (liveWindow && !liveWindow.isDestroyed()) liveWindow.webContents.send('live:approvals', view)
})

/**
 * Read from disk once, then held here. Re-reading per change would let anything
 * that can write a file in the profile switch asking off while the app runs.
 */
let agentWriteMode: Promise<AgentWriteMode> | null = null
function currentAgentWriteMode(): Promise<AgentWriteMode> {
  agentWriteMode ??= readAgentWriteMode(app.getPath('userData'))
  return agentWriteMode
}

async function setAgentWriteMode(value: unknown): Promise<AgentWriteMode> {
  if (value !== 'direct' && value !== 'ask') throw new Error('Choose direct or ask.')
  // Asking takes effect before it is saved; letting go waits until it is.
  if (value === 'ask') agentWriteMode = Promise.resolve('ask')
  await writeAgentWriteMode(app.getPath('userData'), value)
  agentWriteMode = Promise.resolve(value)
  return value
}

interface PulledBinder {
  session: unknown
  path: string | null
  documentId?: string
  currentPage?: string | null
  revision?: number
}

function approvalTimeoutMs(): number {
  const dev = isDev ? Number(process.env.WPT_DEV_APPROVAL_TIMEOUT_MS) : NaN
  return Number.isFinite(dev) && dev > 0 ? dev : APPROVAL_TIMEOUT_MS
}

/** Hold one change until the person decides. Rejects unless they approve it. */
async function askPerson(
  session: unknown,
  expectedRevision: number | undefined,
  from: LivePushContext
): Promise<{ approval: Approval; documentId: string }> {
  // An older MCP process would give up after 20 seconds and tell its agent the
  // change failed while it was still on screen here, so it cannot be held.
  if (!from.canWait || expectedRevision === undefined) {
    throw new Error('This agent connection is outdated. Restart the agent, then retry.')
  }
  const now = (await askRenderer('pull')) as PulledBinder
  // Refuse now what could not apply anyway, instead of asking a person about it.
  if (now.revision !== expectedRevision || !now.documentId) throw new Error(CHANGED)
  const signoffRefusal = liveSignoffChange(now.session as Session, session)
  if (signoffRefusal) throw new Error(signoffRefusal)
  // It may have gone while the binder was being read, after its withdrawal ran.
  if (!from.connected()) throw new Error('Live access to this binder ended. The change was not applied.')
  const timeoutMs = approvalTimeoutMs()
  const decision = liveApprovals.request({
    ...describeLiveChange(now.session as Session, session as Session, { rotatePages, cropPages, deletePages }),
    connection: from.connection,
    agent: `${from.agent || 'An agent that gave no name'} (connection ${from.connection})`,
    revision: expectedRevision,
    documentId: now.documentId,
    timeoutMs
  })
  from.waiting(timeoutMs)
  return { approval: await decision, documentId: now.documentId }
}

/**
 * THE choke point. Every agent change to the open binder arrives here, whatever
 * tool made it: a batch, an undo of a run and a single tick are all one push.
 * The window accepts a push from nowhere else.
 */
async function applyLivePush(
  session: unknown,
  focus: string | null,
  expectedRevision: number | undefined,
  from: LivePushContext
): Promise<void> {
  // Before a person is asked about it, and before the renderer is asked to draw it.
  if (isDamagedBinder(session)) throw new Error(DAMAGED_CHANGE)
  let admitted = authorizeSessionSources(session)
  let approval: Approval | undefined
  let documentId: string | undefined
  if ((await currentAgentWriteMode()) !== 'direct') {
    ;({ approval, documentId } = await askPerson(session, expectedRevision, from))
  }
  try {
    // A folder approval can be withdrawn while a change waits.
    if (approval) admitted = authorizeSessionSources(session)
    const reply = (await askRenderer('push', session, focus, expectedRevision, documentId)) as {
      ok?: boolean
      error?: string
    }
    if (reply?.ok !== true) throw new Error(reply?.error ?? 'the binder rejected the change')
    // Keep the pre-existing renderer gate canonical. Commit only after the
    // renderer accepted this exact session; Find separately tracks its files.
    for (const canonical of admitted.values()) allowedInputs.add(canonical)
    agentSessionCanonical.clear()
    for (const [file, canonical] of admitted) agentSessionCanonical.set(file, canonical)
    approval?.finish()
  } catch (error) {
    approval?.finish(String((error as Error).message ?? error))
    throw error
  }
}

/** Turn live agent access on or off. Off is the default and the safe state. */
async function setLiveAccess(on: boolean): Promise<{ on: boolean; socketPath?: string }> {
  const { startLive, stopLive, liveStatus } = await import('./live-host')
  // Main is the authority on this state and announces every change. The
  // indicator is security-relevant, so it must never be able to say "off"
  // while the socket is open — which it did when a path other than the button
  // enabled it.
  const announce = (state: { on: boolean; socketPath?: string }): typeof state => {
    if (liveWindow && !liveWindow.isDestroyed()) liveWindow.webContents.send('live:state', state)
    return state
  }
  if (!on) {
    await stopLive()
    return announce({ on: false })
  }
  const already = liveStatus()
  if (already) return announce({ on: true, socketPath: already.socketPath })
  const started = await startLive({
    pull: async () => ({
      ...((await askRenderer('pull')) as PulledBinder),
      writeMode: await currentAgentWriteMode(),
      openEdits: documentEdits.openEdits()
    }),
    push: applyLivePush,
    withdraw: (connection) => liveApprovals.withdraw(connection),
    stopping: () => liveApprovals.close('Live access to this binder ended.')
  })
  return announce({ on: true, socketPath: started.socketPath })
}

/**
 * The renderer must be able to PULL this security-relevant state.
 *
 * A broadcast is not durable: one sent before React subscribes is lost, and a
 * window recreated after ⌘W starts with fresh renderer state. Never expose the
 * live handle itself here because it also carries the authentication token.
 */
async function currentLiveAccess(): Promise<{ on: boolean; socketPath?: string }> {
  const { liveStatus } = await import('./live-host')
  const status = liveStatus()
  return status ? { on: true, socketPath: status.socketPath } : { on: false }
}

async function openBinderAt(target: string, window: WebContents): Promise<unknown> {

    // ---- the older two-file format: read it so the user can convert it once
    if (path.extname(target).toLowerCase() === '.json') {
      allowedSessions.add(target)
      const read = await readSessionWithRecovery(target)
      // Opening a session authorizes only the PDF/image paths it explicitly
      // references. The renderer never gets a generic string-to-file capability.
      for (const raw of [read.session, read.recoverySession]) {
        if (typeof raw !== 'object' || raw === null) continue
        const sources = (raw as { sources?: unknown }).sources
        if (!Array.isArray(sources)) continue
        for (const source of sources) {
          const candidate = (source as { path?: unknown })?.path
          if (typeof candidate === 'string' && isSourcePath(candidate)) {
            authorizeOpenedInput(candidate)
          }
        }
      }
      return { kind: 'legacy' as const, path: target, ...read }
    }

    // ---- a binder
    authorizeOpenedInput(target)
    // Saving writes back over this same file, so it is an authorized output too.
    allowedOutputs.add(target)

    // A PDF with no session is an ordinary file someone wants to work on, which
    // is the normal way a binder starts. Hand it back for import, not an error.
    const asPlain = async (found: { reason?: string; flattened?: boolean }): Promise<unknown> => {
      if (found.flattened) {
        const result = await dialog.showMessageBox({
          type: 'warning',
          title: 'This is a flattened copy',
          message: `${path.basename(target)} is a copy for sending, not the editable binder.`,
          detail:
            'Its LedgerPDF marks and note icons are printed permanently into the pages. They cannot be clicked, edited, or recovered from this copy. Open the editable binder if you need the comments.\n\nYou can still open this PDF as a new binder and add new marks of your own.',
          buttons: ['Cancel', 'Open as a new binder'],
          defaultId: 0,
          cancelId: 0,
          noLink: true
        })
        if (result.response !== 1) return null
      }
      return {
        kind: 'plain' as const,
        path: target,
        reason: found.reason,
        ...(found.flattened ? { flattened: true } : {})
      }
    }

    let claimed: { lease: BinderLease; acquired: boolean }
    try {
      await binderSettled(target)
      claimed = await claimBinder(target)
    } catch (error) {
      // A folder that can only be read has no room for the lock. An ordinary PDF needs none:
      // nothing is written beside it, and its first Save goes wherever the person picks.
      if (['EACCES', 'EPERM', 'EROFS'].includes((error as NodeJS.ErrnoException).code ?? '')) {
        const looked = await runEngine({ cmd: 'open_binder', path: target })
        const found = looked.ok ? (looked as EngineOk).binder as { found: boolean; reason?: string; flattened?: boolean } : undefined
        if (found && !found.found) return asPlain(found)
      }
      return { kind: 'error' as const, path: target, error: String((error as Error).message) }
    }
    if (claimed.acquired) unfinishedOpens.add(target)
    const releaseFailedOpen = async (): Promise<void> => {
      if (!claimed.acquired || binderLocks.get(target) !== claimed.lease) return
      unfinishedOpens.delete(target)
      await releaseBinderLease(claimed.lease)
    }
    // The window can close while the engine is still reading.
    const abandoned = (): boolean => closingBinders.has(target) || binderLocks.get(target) !== claimed.lease
    const closedMeanwhile = { kind: 'error' as const, path: target, error: 'The window closed before the binder finished opening.' }
    // It closed while the lock was being taken, so its cleanup never saw this binder.
    if (window.isDestroyed()) {
      await releaseFailedOpen()
      return closedMeanwhile
    }

    const opened = await runEngine({ cmd: 'open_binder', path: target })
    if (!opened.ok) {
      await releaseFailedOpen()
      return { kind: 'error' as const, path: target, error: (opened as EngineErr).error }
    }
    const info = (opened as EngineOk).binder as {
      found: boolean
      reason?: string
      flattened?: boolean
      payload_intact?: boolean
      geometry_matches?: boolean
      pages_reordered?: boolean
      changed_evidence_page_ids?: string[]
      changed_linked_evidence_page_ids?: string[]
      page_ids?: unknown
      file_sha256?: unknown
      session?: unknown
    }
    if (abandoned()) return closedMeanwhile

    if (!info.found) {
      await releaseFailedOpen()
      return asPlain(info)
    }

    if (info.payload_intact !== true) {
      await releaseFailedOpen()
      return { kind: 'error' as const, path: target, error: 'The saved review data is damaged. The original binder was preserved.' }
    }
    // The digest of the bytes the session came from. The working copy is made
    // from the same bytes or not at all, and Save compares the file with them.
    const openedBytes = typeof info.file_sha256 === 'string' ? info.file_sha256 : undefined
    const working = workingCopyPathFor(target)
    const copying = runEngine({ cmd: 'clean_copy', path: target, output: working,
      ...(openedBytes ? { expected_sha256: openedBytes } : {}) })
    copiesInProgress.set(target, copying)
    const cleaned = await copying.finally(() => {
      if (copiesInProgress.get(target) === copying) copiesInProgress.delete(target)
    })
    if (abandoned()) return closedMeanwhile
    if (!cleaned.ok) {
      await releaseFailedOpen()
      return { kind: 'error' as const, path: target, error: (cleaned as EngineErr).error }
    }
    openWorkingCopies.set(target, working)
    if (openedBytes) knownBinderBytes.set(target, openedBytes)
    authorizeOpenedInput(working)
    await hideFromUser(working)
    void rememberBinder(app.getPath('userData'), target).catch(() => {})

    // An autosave sibling means the app closed without a save. Its date proves
    // nothing: another program may have written the binder since. Hand both to the renderer and let the user choose; never silently
    // prefer one over the other.
    const pendingAutosave = await readPendingAutosave(target, binderRecoveryPathFor(target), openedBytes)

    return {
      kind: 'binder' as const,
      path: target,
      workingPath: working,
      session: info.session,
      payloadIntact: info.payload_intact === true,
      geometryMatches: info.geometry_matches === true,
      pagesReordered: info.pages_reordered === true,
      ...(Array.isArray(info.page_ids)
        ? { pageIds: info.page_ids.map((id) => (typeof id === 'string' ? id : null)) } : {}),
      uncroppedPages: uncroppedPages((cleaned as { result?: unknown }).result),
      changedEvidencePageIds: Array.isArray(info.changed_evidence_page_ids)
        ? info.changed_evidence_page_ids.filter((id): id is string => typeof id === 'string')
        : [],
      // The tape-linked subset. An older engine without it reports linked pages only.
      changedLinkedEvidencePageIds: (Array.isArray(info.changed_linked_evidence_page_ids)
        ? info.changed_linked_evidence_page_ids
        : Array.isArray(info.changed_evidence_page_ids) ? info.changed_evidence_page_ids : [])
        .filter((id): id is string => typeof id === 'string'),
      ...(pendingAutosave !== undefined ? { pendingAutosave } : {})
    }
}

/** The autosave beside this document, or undefined when there is none. */
function readPendingAutosave(target: string, recoveryPath: string, openedBytes: string | undefined): Promise<unknown> {
  return orderRecovery(target, async () => {
    // A corrupt recovery is still recovery evidence. Hand a deliberately
    // invalid wrapper to the renderer so it stops and offers Preserve or
    // explicit Discard instead of opening normally and deleting it later.
    const unreadable = { error: 'recovery file cannot be read' }
    let text: string
    try {
      text = await readFile(recoveryPath, 'utf8')
    } catch (error) {
      // No autosave sibling is the normal case, and only this read can say so.
      return (error as NodeJS.ErrnoException).code === 'ENOENT' ? undefined : unreadable
    }
    let saved: unknown
    try { saved = JSON.parse(text) } catch { return unreadable }
    if (typeof saved !== 'object' || saved === null) return unreadable
    const madeFor = (saved as { binderSha256?: unknown }).binderSha256
    if (typeof madeFor === 'string') {
      const binderMatches = madeFor === openedBytes
      // Edited pages are in private files of their own. Let the window read only those that are still
      // intact, and none at all for an autosave of some other version.
      const availableEdits = binderMatches ? await documentEdits.available(recoveryPath,
        (saved as { session?: { sources?: unknown } | null }).session?.sources) : []
      for (const file of availableEdits) authorizeOpenedInput(file)
      return { ...saved, availableEdits, binderMatches }
    }
    // An older autosave names no version. Unless its date shows the binder was
    // not written since, it may have been made from another one.
    const newer = await Promise.all([stat(recoveryPath), stat(target)])
      .then(([recovery, binder]) => recovery.mtimeMs > binder.mtimeMs, () => false)
    return { ...saved, availableEdits: [], ...(newer ? {} : { binderMatches: false }) }
  })
}

function registerIpc(): void {
  ipcMain.on('live:ready', (e) => {
    assertTrustedIpc(e)
    const senderId = e.sender.id
    const accept = (): void => {
      if (
        !liveWindow ||
        liveWindow.isDestroyed() ||
        senderId !== liveWindow.webContents.id
      ) {
        return
      }
      liveWindowReady = true
      for (const id of livePending.keys()) sendLiveRequest(id)
    }
    const devDelay = isDev ? Number(process.env.WPT_DEV_LIVE_READY_DELAY_MS) : NaN
    if (Number.isFinite(devDelay) && devDelay > 0) setTimeout(accept, devDelay)
    else accept()
  })

  ipcMain.on('live:reply', (e, id: unknown, payload: unknown) => {
    assertTrustedIpc(e)
    const pending = typeof id === 'number' ? livePending.get(id) : undefined
    if (pending && pending.windowId === e.sender.id) {
      livePending.delete(id as number)
      clearTimeout(pending.timer)
      pending.resolve(payload)
    }
  })

  ipcMain.handle('live:set', async (e, on: unknown) => {
    assertTrustedIpc(e)
    return setLiveAccess(on === true)
  })

  ipcMain.handle('live:get', async (e) => {
    assertTrustedIpc(e)
    return currentLiveAccess()
  })

  // Asking before each agent change. These four are the only way to read or
  // change the setting or to decide a waiting change, and only the binder
  // window's own page can call them. The agent socket has no such verb.
  const assertBinderWindow = (e: IpcMainInvokeEvent): void => {
    assertTrustedIpc(e)
    if (!liveWindow || liveWindow.isDestroyed() || e.sender.id !== liveWindow.webContents.id) {
      throw new Error('refused: not the binder window')
    }
  }
  ipcMain.handle('live:write-mode:get', async (e) => {
    assertBinderWindow(e)
    return currentAgentWriteMode()
  })
  ipcMain.handle('live:write-mode:set', async (e, mode: unknown) => {
    assertBinderWindow(e)
    return setAgentWriteMode(mode)
  })
  ipcMain.handle('live:approvals:get', (e) => {
    assertBinderWindow(e)
    return liveApprovals.view()
  })
  ipcMain.handle('live:approvals:decide', (e, id: unknown, decision: unknown) => {
    assertBinderWindow(e)
    return liveApprovals.decide(id, decision)
  })
  ipcMain.on('live:binder-changed', (e, revision: unknown, documentId: unknown) => {
    // Sent, not invoked: a throw here would have no caller to reach.
    if (!trustedWebContents.has(e.sender.id) || e.sender.id !== liveWindow?.webContents.id) return
    if (typeof revision === 'number' && typeof documentId === 'string') {
      liveApprovals.binderChanged(revision, documentId)
    }
  })

  ipcMain.handle('engine:ping', (event) => {
    assertTrustedIpc(event)
    return runEngine({ cmd: 'ping' })
  })
  ipcMain.handle('engine:bookmarkIndexPreview', async (event, raw: unknown) => {
    assertTrustedIpc(event)
    const plan = parseIndexPlan(raw)
    const reply = await runEngine({ cmd: 'bookmark_index_preview', binder: plan })
    if (!reply.ok) throw new Error(reply.error)
    return checkedIndexPreview(reply.result, plan)
  })

  ipcMain.handle('dialog:openPdfs', async (event) => {
    assertTrustedIpc(event)
    const res = await dialog.showOpenDialog({
      title: 'Add files to binder',
      defaultPath: configuredDocumentsDir(),
      properties: ['openFile', 'multiSelections'],
      filters: [
        { name: 'Workpaper sources', extensions: [...SOURCE_EXTS] },
        { name: 'PDF', extensions: ['pdf'] },
        { name: 'Spreadsheets', extensions: [...SHEET_EXTS] },
        { name: 'Documents', extensions: [...DOC_EXTS] },
        { name: 'Images', extensions: [...IMAGE_EXTS] }
      ]
    })
    if (res.canceled) return []
    for (const p of res.filePaths) authorizeOpenedInput(p)
    return res.filePaths
  })

  /** Authorize paths extracted by the preload from genuine dropped Files. */
  ipcMain.handle('files:registerDropped', (event, paths: unknown) => {
    assertTrustedIpc(event)
    if (!Array.isArray(paths)) return []
    const ok: string[] = []
    for (const p of paths) {
      if (typeof p === 'string' && isSourcePath(p) && existsSync(path.resolve(p))) {
        const abs = path.resolve(p)
        authorizeOpenedInput(abs)
        ok.push(abs)
      }
    }
    return ok
  })

  /** Source bytes for rendering: a PDF for PDF.js, or an image for the canvas. */
  ipcMain.handle('fs:readSource', async (_e, p: unknown) => {
    assertTrustedIpc(_e)
    const abs = assertAllowed(allowedInputs, p, 'file')
    // The renderer draws with PDF.js, so a spreadsheet's own bytes (a ZIP) get
    // it "Invalid PDF structure" — import, text and export all worked and only
    // the thing a person looks at did not. Hand back the pages the sheet
    // BECOMES, which are the same pages the export writes.
    if ([...SHEET_EXTS, ...DOC_EXTS].some((ext) => abs.toLowerCase().endsWith(`.${ext}`))) {
      const res = await runEngine({ cmd: 'materialize', path: abs })
      if (!res.ok || typeof res.pdf_base64 !== 'string') {
        throw new Error(`could not read ${path.basename(abs)}: ${String(res.error ?? 'no pages')}`)
      }
      return new Uint8Array(Buffer.from(res.pdf_base64, 'base64'))
    }
    const buf = await readFile(abs)
    return new Uint8Array(buf)
  })

  ipcMain.handle('engine:probe', async (_e, p: unknown) => {
    assertTrustedIpc(_e)
    const abs = assertAllowed(allowedInputs, p, 'file')
    return runEngine({ cmd: 'probe', path: abs })
  })

  ipcMain.handle('engine:pageWords', async (_e, p: unknown, sourceIndex: unknown, expectedSha256: unknown) => {
    assertTrustedIpc(_e)
    if (typeof p !== 'string') throw new Error('refused: invalid source path')
    const abs = openedSearchSource(p)
    if (!Number.isSafeInteger(sourceIndex) || (sourceIndex as number) < 0) {
      throw new Error('refused: invalid source page index')
    }
    if (typeof expectedSha256 !== 'string' || !/^[0-9a-f]{64}$/i.test(expectedSha256)) {
      throw new Error('refused: missing source fingerprint')
    }
    const probe = await runEngine({ cmd: 'probe', path: abs })
    if (!probe.ok || (probe.probe as { fingerprint?: { sha256?: string } } | undefined)?.fingerprint?.sha256?.toLowerCase() !== expectedSha256.toLowerCase()) {
      throw new Error('refused: source file has changed')
    }
    const text = await runEngine({ cmd: 'text', path: abs, pages: [sourceIndex], words: true, ocr: false,
      validated_pdf_words: true, ...(path.extname(abs).toLowerCase() === '.pdf' ? { expected_sha256: expectedSha256 } : {}) })
    assertTrustedIpc(_e)
    if (openedSearchSource(p) !== abs) throw new Error('refused: source grant changed during extraction')
    const after = await runEngine({ cmd: 'probe', path: abs })
    assertTrustedIpc(_e)
    if (openedSearchSource(p) !== abs) throw new Error('refused: source grant changed during extraction')
    if (!after.ok || (after.probe as { fingerprint?: { sha256?: string } } | undefined)?.fingerprint?.sha256?.toLowerCase() !== expectedSha256.toLowerCase()) {
      throw new Error('refused: source file changed during extraction')
    }
    return text
  })

  ipcMain.handle('binder:findBatch', async (event, request: unknown) => {
    assertTrustedIpc(event)
    const result = await findBinderBatch(request, { authorizePath: openedSearchSource, runEngine })
    assertTrustedIpc(event)
    return result
  })

  // Same person-opened / live-granted source gate as Find; read-only, no binder state.
  ipcMain.handle('binder:comments', async (event, request: unknown) => {
    assertTrustedIpc(event)
    // Errors can carry file paths; only fixed text crosses to the renderer.
    const result = await listBinderComments(request, { authorizePath: openedSearchSource, runEngine })
      .catch((error: unknown) => { throw new Error(safeCommentsError(error)) })
    assertTrustedIpc(event)
    return result
  })

  // Comment summary: re-reads every listed comment through the same gate, then saves a CSV.
  ipcMain.handle('binder:commentsExport', async (event, request: unknown) => {
    assertTrustedIpc(event)
    // Every refusal starts with "refused: " and names no path, so the panel can show it as is.
    const pages = (typeof request === 'object' && request ? (request as { pages?: unknown }).pages : undefined)
    if (!Array.isArray(pages) || pages.length === 0) throw new Error('refused: Open a binder with PDF pages first.')
    // The export covers exactly what the panel's kind filter shows; no kind means every listed comment.
    const kind = (request as { kind?: unknown }).kind
    if (kind !== undefined && kind !== 'Text' && kind !== 'Highlight' && kind !== 'Underline' && kind !== 'StrikeOut')
      throw new Error('refused: Unknown comment type.')
    const rows: BinderComment[] = []
    let cursor: string | undefined
    for (let hop = 0; hop < 1000; hop += 1) {
      const result = await listBinderComments(
        { pages, limit: COMMENTS_MAX_LIMIT, ...(kind ? { kind } : {}), ...(cursor ? { cursor } : {}) },
        { authorizePath: openedSearchSource, runEngine })
        .catch((error: unknown) => { throw new Error(safeCommentsError(error)) })
      rows.push(...result.comments)
      if (rows.length > COMMENT_SUMMARY_MAX_ROWS)
        throw new Error(`refused: More than ${COMMENT_SUMMARY_MAX_ROWS} comments are listed; too many to export.`)
      cursor = result.nextCursor
      if (!cursor) break
    }
    if (cursor) throw new Error('refused: The comment listing did not finish. Try again.')
    if (rows.length === 0) throw new Error('refused: No listed comments to export.')
    const names = new Map<string, string>()
    for (const page of pages as Array<{ pageId?: unknown; path?: unknown }>)
      if (typeof page.pageId === 'string' && typeof page.path === 'string') names.set(page.pageId, path.basename(page.path))
    const csv = commentSummaryCsv(rows, row => names.get(row.pageId) ?? '')
    assertTrustedIpc(event)
    let file: string
    if (isDev && backgroundTest && process.env.WPT_DEV_COMMENTS_EXPORT_SAVE) {
      file = path.resolve(process.env.WPT_DEV_COMMENTS_EXPORT_SAVE)
    } else {
      const chosen = await dialog.showSaveDialog({
        title: 'Export comment summary',
        defaultPath: path.join((await defaultSaveDir()) ?? '', 'Comment summary.csv'),
        filters: [{ name: 'CSV', extensions: ['csv'] }]
      })
      if (chosen.canceled || !chosen.filePath) return null
      file = path.resolve(chosen.filePath)
    }
    if (path.extname(file).toLowerCase() !== '.csv') throw new Error('refused: Choose a file name ending in .csv.')
    // Exclusive create: a file at that name, even one made after the save dialog closed, is never replaced.
    try {
      await writeFile(file, csv, { encoding: 'utf8', flag: 'wx' })
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'EEXIST')
        throw new Error('refused: That file already exists. Choose a new file name; existing files are never replaced.')
      throw new Error('refused: The comment summary could not be saved there.')
    }
    return { output: file, count: rows.length }
  })

  /**
   * Where "Save binder as" should point on a machine we know nothing about.
   *
   * This used to pass a bare filename and let the OS choose the folder. On
   * Windows the OS chooses the shell Documents folder, and OneDrive's Known
   * Folder Move redirects exactly that — so the default landed a client
   * workpaper in a folder syncing to a CONSUMER Microsoft account, with no
   * business data-protection agreement behind it. A pilot user accepting the
   * default would have moved client data off the machine without being told,
   * from an app whose headline claim is that nothing does.
   *
   * So the directory is chosen here rather than delegated, in the order a
   * preparer would expect:
   *   1. wherever they last kept a binder,
   *   2. else the engagement folder they opened these documents from,
   *   3. else home — deliberately NOT `getPath('documents')`, which is the
   *      redirected one.
   * A `suggested` value that already names a directory is left alone.
   * `WPT_DOCUMENTS_DIR`, when set, outranks all three (see documents-dir.ts).
   */
  const defaultSaveDir = async (): Promise<string | undefined> => {
    const pinned = configuredDocumentsDir()
    if (pinned) return pinned
    try {
      const recents = await readRecents(app.getPath('userData'))
      const lastPresent = recents.find((r) => r.present !== false && existsSync(path.dirname(r.path)))
      if (lastPresent) return path.dirname(lastPresent.path)
    } catch {}
    // The sources the user authorized this session are, by definition, folders
    // they chose on purpose — which is what an engagement folder is.
    for (const input of [...allowedInputs].reverse()) {
      if (documentEdits.owns(input)) continue
      const dir = path.dirname(input)
      if (existsSync(dir)) return dir
    }
    return app.getPath('home')
  }

  if (isDev) {
    const pinned = configuredDocumentsDir()
    if (pinned) console.log(`[dev] file dialogs default to ${pinned}`)
  }

  const isActiveWorkingCopy = (canonical: string): boolean => [...openWorkingCopies.values()].some(working => {
    try { return realpathSync.native(working) === canonical } catch { return false }
  })
  // Person-opened inputs only, with no agent roots or agent-pushed sources.
  // Shared by every PDF tool that starts on the open binder page's original PDF.
  const authorizeOpenOriginal = createPersonOpenedAuthorizer({ allowedInputs, openedInputCanonical })
  registerEditCopyIpc({
    assertTrusted: assertTrustedIpc, runEngine, dialog, defaultDir: defaultSaveDir, hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal,
    isActiveWorkingCopy
  })
  const document: DocumentFiles = {
    isCurrent: (canonical) => isActiveWorkingCopy(canonical) || documentEdits.owns(canonical),
    create: (near) => documentEdits.create(near),
    accept: async (file) => {
      await documentEdits.written(file)
      authorizeOpenedInput(file)
    },
    discard: (files) => documentEdits.discard(files),
    origin: (canonical) => documentEdits.originOf(canonical)
  }
  const runDocumentEditEngine = (
    command: unknown,
    opts?: { timeoutMs?: number }
  ): Promise<EngineOk | EngineErr> => {
    const run = (async (): Promise<EngineOk | EngineErr> => {
      let tempDir: string
      try {
        tempDir = await documentEdits.scratch()
      } catch {
        return { ok: false, error: EDITS_FOLDER_UNUSABLE, ...(quitEdits.signal.aborted ? { cancelled: true } : {}) }
      }
      try {
        return await runEngine(command, { ...opts, signal: quitEdits.signal, tempDir })
      } finally {
        await documentEdits.dropScratch(tempDir)
      }
    })()
    editEngineRuns.add(run)
    const done = (): void => { editEngineRuns.delete(run) }
    run.then(done, done)
    return run
  }
  registerNativeEditorIpc({
    assertTrusted: assertTrustedIpc,
    runEngine: runDocumentEditEngine,
    dialog,
    defaultDir: defaultSaveDir,
    hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal,
    isActiveWorkingCopy,
    readApprovedRoots: readAgentRoots,
    document
  })
  registerDocumentOcrIpc({
    assertTrusted: assertTrustedIpc,
    runEngine: runDocumentEditEngine,
    authorizeOriginal: authorizeOpenOriginal,
    isActiveWorkingCopy,
    document
  })
  registerExceptionWorkbookIpc({ assertTrusted: assertTrustedIpc, runEngine, dialog, defaultDir: defaultSaveDir, hiddenDevTest: isDev && backgroundTest })
  registerFormCopyIpc({
    assertTrusted: assertTrustedIpc, runEngine, dialog, hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal, isActiveWorkingCopy
  })
  registerPdfToolsIpc({
    assertTrusted: assertTrustedIpc, runEngine, dialog, hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal, isActiveWorkingCopy
  })
  registerClipboardPasteIpc({ assertTrusted: assertTrustedIpc, authorize: authorizeOpenedInput })
  registerPrintIpc({
    assertTrusted: assertTrustedIpc,
    runEngine,
    dialog,
    hiddenDevTest: isDev && backgroundTest,
    authorizeOutput: (p) => { assertAllowed(allowedOutputs, p, 'output file') },
    assertSourcesAllowed: (spec) => {
      const sources = (spec.sources ?? {}) as Record<string, unknown>
      for (const v of Object.values(sources)) assertAllowed(allowedInputs, v, 'source file')
    }
  })
  registerFormAuthorIpc({
    assertTrusted: assertTrustedIpc, runEngine, dialog, hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal, isActiveWorkingCopy
  })
  registerExtractPagesIpc({
    assertTrusted: assertTrustedIpc, runEngine, dialog, hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal, isActiveWorkingCopy
  })
  registerNativeNoteIpc({
    assertTrusted: assertTrustedIpc, runEngine, dialog, hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal,
    isActiveWorkingCopy
  })
  registerTextHighlightIpc({
    assertTrusted: assertTrustedIpc, runEngine, dialog, hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal,
    isActiveWorkingCopy
  })
  registerCommentReplyIpc({
    assertTrusted: assertTrustedIpc, runEngine, dialog, hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal,
    isActiveWorkingCopy
  })
  registerPdfAccessibilityIpc({
    assertTrusted: assertTrustedIpc, runEngine, dialog, hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal, isActiveWorkingCopy
  })
  registerPrintPreflightIpc({
    assertTrusted: assertTrustedIpc,
    assertReadable: (p) => { assertAllowed(allowedInputs, p, 'source file') },
    runEngine
  })
  registerPdfAExportIpc({
    assertTrusted: assertTrustedIpc,
    assertReadable: (p) => { assertAllowed(allowedInputs, p, 'source file') },
    assertWritable: (p) => { assertAllowed(allowedOutputs, p, 'output file') },
    allowInput: (p) => { allowedInputs.add(path.resolve(p)) },
    allowOutput: (p) => { allowedOutputs.add(path.resolve(p)) },
    dialog,
    hiddenDevTest: isDev && backgroundTest,
    runEngine
  })
  registerTextRedactionIpc({
    assertTrusted: assertTrustedIpc,
    assertReadable: (p) => { assertAllowed(allowedInputs, p, 'source file') },
    assertWritable: (p) => { assertAllowed(allowedOutputs, p, 'output file') },
    allowInput: (p) => { allowedInputs.add(path.resolve(p)) },
    allowOutput: (p) => { allowedOutputs.add(path.resolve(p)) },
    dialog,
    hiddenDevTest: isDev && backgroundTest,
    runEngine
  })
  registerCommentExchangeIpc({
    assertTrusted: assertTrustedIpc,
    assertReadable: (p) => { assertAllowed(allowedInputs, p, 'source file') },
    assertWritable: (p) => { assertAllowed(allowedOutputs, p, 'output file') },
    allowInput: (p) => { allowedInputs.add(path.resolve(p)) },
    allowOutput: (p) => { allowedOutputs.add(path.resolve(p)) },
    dialog,
    hiddenDevTest: isDev && backgroundTest,
    runEngine
  })
  registerPdfSignaturesIpc({
    assertTrusted: assertTrustedIpc,
    assertReadable: (p) => { assertAllowed(allowedInputs, p, 'source file') },
    assertWritable: (p) => { assertAllowed(allowedOutputs, p, 'output file') },
    allowInput: (p) => { allowedInputs.add(path.resolve(p)) },
    allowOutput: (p) => { allowedOutputs.add(path.resolve(p)) },
    dialog,
    hiddenDevTest: isDev && backgroundTest,
    runEngine
  })
  registerDocumentPropertiesIpc({
    assertTrusted: assertTrustedIpc, runEngine, dialog, hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal, isActiveWorkingCopy
  })
  const { readSelectedPair } = registerComparePagesIpc({
    assertTrusted: assertTrustedIpc, runEngine, dialog, hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal, isActiveWorkingCopy
  })
  registerRevisionRollforwardIpc({ assertTrusted: assertTrustedIpc, runEngine, dialog, readSelectedPair, hiddenDevTest: isDev && backgroundTest })
  registerDocumentIntelligenceIpc({
    assertTrusted: assertTrustedIpc,
    runEngine,
    dialog,
    readApprovedRoots: readAgentRoots,
    defaultDir: defaultSaveDir,
    stateDir: () => path.join(app.getPath('userData'), 'document-intelligence'),
    hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal,
    openedFiles: () => allowedInputs,
    isActiveWorkingCopy
  })
  registerProductionIpc({
    assertTrusted: assertTrustedIpc,
    runEngine,
    dialog,
    readApprovedRoots: readAgentRoots,
    defaultDir: defaultSaveDir,
    hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal,
    isActiveWorkingCopy
  })
  registerSplitPdfIpc({
    assertTrusted: assertTrustedIpc,
    runEngine,
    dialog,
    readApprovedRoots: readAgentRoots,
    hiddenDevTest: isDev && backgroundTest,
    authorizeOriginal: authorizeOpenOriginal,
    isActiveWorkingCopy
  })
  // The same input grants the reader and the export writer use; no output grant is involved.
  registerRecipientPagePreviewIpc({
    ipcMain,
    assertTrusted: assertTrustedIpc,
    runEngine,
    authorizeSource: (candidate) => assertAllowed(allowedInputs, candidate, 'source file')
  })

  let testSaveIndex = 0
  const chosen = async (abs: string, ask: SaveAsAsk | undefined): Promise<string> => {
    allowedOutputs.add(abs)
    if (!ask) {
      copyDestinations.delete(abs)
      const found = existsSync(abs) ? await sha256OfFile(abs) : null
      if (found !== undefined) copyDestinations.set(abs, found)
      return abs
    }
    // Picking the open binder's own name in the Save As window is the person's
    // yes to replacing the version that is on disk now. A copy to send is
    // refused at that name, so choosing it says nothing about the binder.
    if (knownBinderBytes.has(abs)) {
      const current = await sha256OfFile(abs)
      // Reading the file takes time. A later Save As, or this window closing, ends this one.
      if (current && latestAsk === ask) agreedReplacement = { ...ask, output: abs, sha256: current }
    }
    return abs
  }
  ipcMain.handle('dialog:saveBinderAs', async (_e, suggested: unknown, ticket: unknown) => {
    assertTrustedIpc(_e)
    const ask = typeof ticket === 'string' && ticket ? { ticket, windowId: _e.sender.id } : undefined
    latestAsk = ask
    agreedReplacement = undefined
    if (isDev && backgroundTest && process.env.WPT_DEV_BINDER_SAVE_SEQUENCE) {
      const choices: unknown = JSON.parse(process.env.WPT_DEV_BINDER_SAVE_SEQUENCE)
      const next = Array.isArray(choices) ? choices[testSaveIndex++] : null
      if (typeof next !== 'string' || !next) return null
      return chosen(path.resolve(next), ask)
    }
    if (isDev && backgroundTest && process.env.WPT_DEV_BOOKMARK_INDEX_SAVE) {
      const scripted = path.resolve(process.env.WPT_DEV_BOOKMARK_INDEX_SAVE)
      const delay = Number(process.env.WPT_DEV_BOOKMARK_INDEX_SAVE_DELAY_MS)
      if (Number.isInteger(delay) && delay > 0 && delay <= 2_000) {
        await new Promise<void>(resolve => setTimeout(resolve, delay))
      }
      return chosen(scripted, ask)
    }
    const name = typeof suggested === 'string' ? suggested : 'binder.pdf'
    const already = path.dirname(name)
    const defaultPath =
      already && already !== '.' ? name : path.join((await defaultSaveDir()) ?? '', path.basename(name))
    const res = await dialog.showSaveDialog({
      // "Save", not "Export". The binder PDF IS the document — "Export" is the
      // vocabulary of the two-file model this deliberately moved away from.
      title: 'Save binder as',
      defaultPath,
      filters: [{ name: 'PDF', extensions: ['pdf'] }]
    })
    if (res.canceled || !res.filePath) return null
    return chosen(path.resolve(res.filePath), ask)
  })

  /**
   * Save over the file the document was opened from. Only ever on a yes to this
   * question. Picking that file in a Save window is not one.
   *
   * The old bytes are copied to a private file first, because the undo history
   * still shows them. The export then replaces the original only while it still
   * holds the bytes that were opened.
   */
  // A plain Save never replaces a file by itself, however often the person has saved it. The default is a separate copy.
  ipcMain.handle('binder:askReplace', async (_e, binder: unknown, ticket: unknown): Promise<ReplaceAnswer> => {
    assertTrustedIpc(_e)
    const target = assertAllowed(allowedOutputs, binder, 'output path')
    if (typeof ticket !== 'string' || !ticket) throw new Error('refused: invalid save request')
    saveYes = undefined
    const answer = await askReplace(_e, target)
    // The yes is for this one save. The export refuses to replace an open binder without it.
    if (answer === 'replace') saveYes = { ticket, windowId: _e.sender.id, output: target }
    return answer
  })
  const askReplace = async (_e: IpcMainInvokeEvent, target: string): Promise<ReplaceAnswer> => {
    if (!existsSync(target)) return 'replace'
    // A hidden test has nobody to answer. One that is about this question sets the answer.
    if (isDev && backgroundTest) {
      const scripted = process.env.WPT_DEV_REPLACE_RESPONSE
      return scripted === 'copy' || scripted === 'cancel' ? scripted : 'replace'
    }
    const window = BrowserWindow.fromWebContents(_e.sender)
    const question = {
      type: 'question' as const,
      title: 'Save',
      message: `Replace ${path.basename(target)}?`,
      detail: 'You can save a separate copy instead. If you replace it, LedgerPDF does not keep the old version.',
      buttons: ['Save a Copy…', 'Replace', 'Cancel'], defaultId: 0, cancelId: 2, noLink: true
    }
    const { response } = await (window ? dialog.showMessageBox(window, question) : dialog.showMessageBox(question))
    return response === 0 ? 'copy' : response === 1 ? 'replace' : 'cancel'
  }

  ipcMain.handle('document:saveOverOriginal', async (_e, original: unknown, sha256: unknown, ticket: unknown, kept: unknown):
  Promise<SaveOverOriginalResult> => {
    assertTrustedIpc(_e)
    const target = assertAllowed(allowedInputs, original, 'original file')
    if (typeof sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(sha256) || typeof ticket !== 'string' || !ticket) {
      throw new Error('refused: invalid save request')
    }
    if (path.extname(target).toLowerCase() !== '.pdf' || isPrivateWorkingPdf(target) || documentEdits.owns(target) ||
        !stillOpenedFile(target) || openOriginals.get(target)?.sha256 !== sha256) {
      return { ok: false, error: 'The original PDF moved or was replaced. Use Save As with a new name.' }
    }
    const changed = { ok: false as const,
      error: 'Another program changed the original after you opened it, so LedgerPDF did not save over it. Use Save As with a new name.' }
    if (await sha256OfFile(target) !== sha256) return changed
    // A save builds a new file from the pages. Never let that destroy something only the original holds.
    const checked = await runEngine({ cmd: 'replace_check', path: target, expected_sha256: sha256, kept_pages: pageList(kept) })
    if (!checked.ok) {
      return await sha256OfFile(target) !== sha256 ? changed
        : { ok: false, error: 'LedgerPDF could not check what the original holds, so it did not save over it. Use Save As with a new name.' }
    }
    const holds = checked.result as { signed: boolean; blocked: string[]; dropped: string[] }
    if (holds.signed) {
      return { ok: false, error: 'The original is digitally signed, or has a place for a signature, and saving over it would destroy that. Use Save As with a new name.' }
    }
    if (holds.blocked.length) {
      return { ok: false, error: `The original has ${holds.blocked.join(' and ')}, which a saved LedgerPDF file cannot keep. Use Save As with a new name.` }
    }
    const scripted = isDev && backgroundTest ? process.env.WPT_DEV_SAVE_OVER_RESPONSE : undefined
    const window = BrowserWindow.fromWebContents(_e.sender)
    const question = {
      type: 'warning' as const,
      title: 'Save over the original',
      message: `Save over ${path.basename(target)}?`,
      detail: 'The original is replaced with what you have open now. LedgerPDF does not keep the old version.' +
        (holds.dropped.length ? ` The saved file will not have the original’s ${holds.dropped.join(' or ')}.` : ''),
      buttons: ['Cancel', 'Save over original'], defaultId: 0, cancelId: 0, noLink: true
    }
    const response = scripted ? (scripted === 'replace' ? 1 : 0)
      : (await (window ? dialog.showMessageBox(window, question) : dialog.showMessageBox(question))).response
    if (response !== 1) return { ok: false, cancelled: true }
    const snapshot = await documentEdits.snapshot(target, sha256).catch(() => undefined)
    if (!snapshot) {
      return await sha256OfFile(target) !== sha256 ? changed
        : { ok: false, error: 'LedgerPDF could not prepare the save. Check the free space on that drive.' }
    }
    authorizeOpenedInput(snapshot)
    const ask = { ticket, windowId: _e.sender.id }
    latestAsk = ask
    agreedReplacement = { ...ask, output: target, sha256 }
    allowedOutputs.add(target)
    return { ok: true, snapshot }
  })

  ipcMain.handle('engine:export', async (_e, spec: unknown, ticket: unknown, history: unknown) => {
    assertTrustedIpc(_e)
    // The yes ends with this attempt, whether or not it gets as far as writing.
    const agreed = agreedReplacement
    agreedReplacement = undefined
    const yes = saveYes
    saveYes = undefined
    if (typeof spec !== 'object' || spec === null) {
      return { ok: false, error: 'bad spec' }
    }
    const s = spec as Record<string, unknown>
    const output = assertAllowed(allowedOutputs, s.output, 'output path')
    // Sources must all be user-authorized inputs.
    const sources = (s.sources ?? {}) as Record<string, unknown>
    const sourcePaths = Object.values(sources).map(v => assertAllowed(allowedInputs, v, 'source file'))
    // The engine interprets any nonempty string as true, even "false".
    if (s.flatten !== undefined && typeof s.flatten !== 'boolean') {
      return { ok: false, error: 'Invalid flatten setting.' }
    }
    const retain = s.session != null && !s.flatten
    const answered = (one: SaveAsAsk & { output: string } | undefined): boolean =>
      one !== undefined && one.ticket === ticket && one.windowId === _e.sender.id && one.output === output
    if (retain && knownBinderBytes.has(output) && existsSync(output) && !answered(agreed) && !answered(yes)) {
      return { ok: false, error: SAVE_UNANSWERED }
    }
    const picked = retain ? undefined : copyDestinations.get(output)
    if (!retain && picked === undefined) return { ok: false, error: DESTINATION_UNREAD }
    // Nothing above waits, so the window cannot close or reopen this binder unseen.
    const { mine, earlier } = beginExport(output, sourcePaths, retain, _e.sender.id)
    if (!retain) copyDestinations.delete(output)
    let claimed: { lease: BinderLease; acquired: boolean }
    try {
      await earlier
      const replaces = agreed && agreed.ticket === ticket && agreed.windowId === mine.windowId && agreed.output === output
      // Every file the document or its undo history was made from is still the
      // person's original, whether or not a page of it is being saved now. Only
      // Save over original may replace one. A saved binder remembers where its
      // originals were and what they held, and either one is enough.
      if (!(retain && (replaces || knownBinderBytes.has(output)))) {
        const { files, sha256s } = (history ?? {}) as { files?: unknown; sha256s?: unknown }
        await assertNotOriginal(output, [
          ...documentEdits.openEdits().map((edit) => edit.origin), ...textList(files).map((file) => path.resolve(file))
        ])
        await assertNotOriginalHash(output, textList(sha256s))
      }
      await assertBinderDestination(output, retain, sourcePaths)
      claimed = await claimBinder(output)
    } catch (error) {
      mine.finish(false)
      return { ok: false, error: String((error as Error).message) }
    }
    let result: Awaited<ReturnType<typeof runEngine>>
    let succeeded = false
    try {
      const agreedHere = agreed && agreed.ticket === ticket && agreed.windowId === mine.windowId && agreed.output === output
      const known = !retain ? undefined : agreedHere ? agreed.sha256 : knownBinderBytes.get(output)
      // A binder that was moved or deleted is written again, unless another
      // file takes its name while this one is being made.
      const guard = !retain
        ? typeof picked === 'string' ? { sha256: picked } : { must_not_exist: true }
        : known && (existsSync(output) ? { sha256: known } : { must_not_exist: true })
      const { output_guard: _notFromTheWindow, ...binder } = s
      result = await runEngine({ cmd: 'export', binder: { ...binder, output,
        ...(guard ? { output_guard: guard } : {}) } })
      succeeded = result.ok
      // Once the window has let go of the binder, what it wrote says nothing
      // about the version a later window has open.
      if (result.ok && retain && binderLocks.get(output) === claimed.lease) {
        const written = (result as { result?: { output_sha256?: unknown } }).result?.output_sha256
        if (typeof written === 'string') knownBinderBytes.set(output, written)
        else knownBinderBytes.delete(output)
      } else if (!result.ok && guard && /export destination (changed|appeared)/.test((result as EngineErr).error)) {
        result = { ok: false, error: retain ? BINDER_CHANGED : DESTINATION_TAKEN }
      }
    } finally {
      // A working binder keeps its lease until it is closed. Flattened copies
      // and failed Save As attempts need only a write-duration lock.
      if (claimed.acquired && (!retain || !succeeded || mine.windowClosed)) await releaseBinderLease(claimed.lease)
      mine.finish(succeeded)
    }
    // A binder you just saved is one you will want back. A flattened copy is
    // not — it cannot be reopened for editing, so offering it later would be
    // offering a dead end.
    if (result.ok && retain) {
      void rememberBinder(app.getPath('userData'), output).catch(() => {})
    }
    return result
  })

  /**
   * Autosave for an open binder.
   *
   * Writes the small JSON sibling, never the binder itself — re-writing a
   * several-hundred-page PDF after every edit is not something to do on a timer.
   * The binder is written when the user saves.
   */
  ipcMain.handle('recents:list', async (e) => {
    assertTrustedIpc(e)
    return readRecents(app.getPath('userData'))
  })

  ipcMain.handle('recents:clear', async (e) => {
    assertTrustedIpc(e)
    await clearRecents(app.getPath('userData'))
  })

  /**
   * The preparer's initials, remembered across binders.
   *
   * Asked once on a machine rather than once per binder — see preferences.ts
   * for why they do not belong to the document.
   */
  ipcMain.handle('prefs:initials:get', async (e) => {
    assertTrustedIpc(e)
    return readPreparerInitials(app.getPath('userData'))
  })

  /** Returns the value as stored, so the renderer shows what was actually kept. */
  ipcMain.handle('prefs:initials:set', async (e, value: unknown) => {
    assertTrustedIpc(e)
    return writePreparerInitials(app.getPath('userData'), value)
  })

  ipcMain.handle('prefs:mark-sizes:get', async (e) => {
    assertTrustedIpc(e)
    return readMarkSizes(app.getPath('userData'))
  })

  ipcMain.handle('prefs:mark-size:set', async (e, key: unknown, size: unknown) => {
    assertTrustedIpc(e)
    return writeMarkSize(app.getPath('userData'), key, size)
  })

  /**
   * The folders a standalone agent may read and write.
   *
   * NOT stored in Electron's userData with the other preferences, and that is
   * deliberate: the MCP server is a separate process that must not import
   * Electron, so it cannot ask for `app.getPath('userData')`. Both sides import
   * shared/agent-roots.ts instead, which derives one product-name-independent
   * location — the same reasoning, and the same directory, as the live endpoint.
   */
  ipcMain.handle('agent:roots:get', async (e) => {
    assertTrustedIpc(e)
    return readAgentRoots()
  })

  /**
   * Approve a folder. A DIALOG, never a path from the renderer: this is the
   * §7216 decision, and it should be the same gesture as choosing where to save
   * a binder — deliberate, visible, and impossible for a page to make on the
   * user's behalf. Accepting a string here would let any renderer bug widen what
   * an agent can read.
   */
  ipcMain.handle('agent:roots:add', async (e) => {
    assertTrustedIpc(e)
    const res = await dialog.showOpenDialog({
      title: 'Approve a folder for agent access',
      defaultPath: configuredDocumentsDir(),
      message:
        'A standalone agent will be able to read documents and create or update LedgerPDF files in this folder.',
      buttonLabel: 'Approve folder',
      properties: ['openDirectory', 'createDirectory']
    })
    if (res.canceled || res.filePaths.length === 0) return readAgentRoots()
    const current = await readAgentRoots()
    return writeAgentRoots([...current, ...res.filePaths])
  })

  /** Withdraw one. Takes effect on the agent's next request, not on restart. */
  ipcMain.handle('agent:roots:remove', async (e, value: unknown) => {
    assertTrustedIpc(e)
    const target = typeof value === 'string' ? path.resolve(value) : ''
    const current = await readAgentRoots()
    return writeAgentRoots(current.filter((root) => root !== target))
  })

  /**
   * The command that registers this app as an MCP server, ready to copy.
   *
   * Built HERE rather than in the renderer because only main knows where the app
   * actually is, and the answer differs between a dev run and an installed one.
   * `ELECTRON_RUN_AS_NODE` makes the app binary behave as node, which is what
   * lets an installed build serve MCP at all: the bundle lives inside app.asar,
   * where a system `node` cannot reach it — and requiring a Node install would
   * exclude most of the people this is for.
   */
  ipcMain.handle('agent:connect-command', async (e) => {
    assertTrustedIpc(e)
    const bundle = isDev
      ? path.join(repoRoot(), 'app', 'out', 'mcp-server.cjs')
      : path.join(process.resourcesPath, 'app.asar', 'out', 'mcp-server.cjs')
    const runner = isDev ? 'node' : process.execPath
    const command = agentConnectCommand({ isDev, runner, bundle })
    // From a mounted DMG or a translocated run, the baked path dies with the
    // session — offer the move-to-Applications instruction, not the command.
    const unstable = isDev ? null : unstableInstallReason(process.resourcesPath, process.platform)
    return unstable ? { ...command, unstableReason: unstable } : command
  })

  ipcMain.handle('binder:autosave', async (_e, binder: unknown, session: unknown) => {
    assertTrustedIpc(_e)
    const target = openedDocumentPath(binder)
    const unsaved = !binderLocks.has(target) && !openWorkingCopies.has(target)
    if (unsaved) originalAutosaves.set(target, Symbol(target))
    else assertAllowed(allowedOutputs, binder, 'binder path')
    const recovery = (unsaved ? openOriginals.get(target)?.recovery : undefined) ?? binderRecoveryPathFor(target)
    // The bytes this work was built on: recovery never lands on another binder.
    const binderSha256 = unsaved ? openOriginals.get(target)?.sha256 : knownBinderBytes.get(target)
    const snapshot = { binder: target, savedAt: new Date().toISOString(), ...(binderSha256 ? { binderSha256 } : {}),
      session: toSaved(session as Session) }
    return orderRecovery(target, async () => {
      const files = snapshot.session.sources.map((source) => source.path)
      await documentEdits.recoveryNames(recovery, files, true)
      await atomicWriteJson(recovery, snapshot, { keepRecovery: false })
      await documentEdits.recoveryNames(recovery, files)
      // A dot prefix hides this on macOS and does nothing on Windows.
      await hideFromUser(recovery)
      return recovery
    })
  })

  /**
   * Write the tickmark legend to a markdown file and return its path.
   *
   * Main picks the location; the renderer only supplies text. The file name is
   * the content's own hash so regenerating an unchanged legend reuses the same
   * file: an imported source is FINGERPRINTED, and rewriting one in place under
   * a session that already points at it is how a binder starts reporting that
   * its own source was tampered with.
   *
   * A legend contains tickmark letters and their meanings — no client data —
   * which is why userData is the right home for it rather than the engagement
   * folder the working copies live in.
   */
  ipcMain.handle('binder:writeLegendDoc', async (event, markdown: unknown) => {
    assertTrustedIpc(event)
    if (typeof markdown !== 'string' || !markdown.trim()) throw new Error('empty legend')
    const dir = path.join(app.getPath('userData'), 'legend')
    await mkdir(dir, { recursive: true })
    const hash = createHash('sha256').update(markdown).digest('hex').slice(0, 12)
    const target = path.join(dir, `Tickmark Legend ${hash}.md`)
    if (!existsSync(target)) await writeFile(target, markdown, 'utf8')
    // Authorize the file we just wrote, or the renderer's very next call —
    // probe it, so it can become a page — is refused by the input gate. That
    // gate exists to stop a renderer naming arbitrary paths; this path was
    // chosen HERE, from content the renderer already had, so authorizing it
    // grants nothing the renderer did not already hold.
    //
    // Found by running the feature, not by reading the code: every model check
    // was green because none of them cross this boundary.
    authorizeOpenedInput(target)
    return target
  })

  // A reusable stamp palette crosses the renderer boundary only through a
  // person-selected file. Main enforces the v1 64 KiB or v2 8 MiB cap and creates a new file
  // exclusively, so a stale save dialog cannot replace unrelated contents.
  ipcMain.handle('stampLibrary:open', async (event) => {
    assertTrustedIpc(event)
    const scripted = isDev ? process.env.WPT_DEV_STAMP_LIBRARY_OPEN : undefined
    const chosen = scripted ? null : await dialog.showOpenDialog({
      title: 'Import stamp library',
      defaultPath: (await defaultSaveDir()) ?? app.getPath('home'),
      properties: ['openFile'],
      filters: [{ name: 'LedgerPDF stamp library', extensions: ['json'] }]
    })
    if (!scripted && (chosen?.canceled || !chosen?.filePaths[0])) return null
    return readStampLibraryFile(path.resolve(scripted ?? chosen!.filePaths[0]), verifyCanonicalGraphicStamp)
  })

  ipcMain.handle('stampLibrary:save', async (event, raw: unknown) => {
    assertTrustedIpc(event)
    const scripted = isDev ? process.env.WPT_DEV_STAMP_LIBRARY_SAVE : undefined
    const chosen = scripted ? null : await dialog.showSaveDialog({
      title: 'Export stamp library',
      defaultPath: path.join((await defaultSaveDir()) ?? app.getPath('home'), 'Stamp Library.wptstamps.json'),
      filters: [{ name: 'LedgerPDF stamp library', extensions: ['json'] }]
    })
    if (!scripted && (chosen?.canceled || !chosen?.filePath)) return null
    const selected = path.resolve(scripted ?? chosen!.filePath)
    const target = /\.wptstamps\.json$/i.test(selected) ? selected : selected.replace(/\.json$/i, '') + '.wptstamps.json'
    await writeStampLibraryFileExclusive(target, raw as StampLibrary, verifyCanonicalGraphicStamp)
    return target
  })

  ipcMain.handle('graphicStamp:choose', async (event) => {
    assertTrustedIpc(event)
    // The environment seam is confined to a dev launch and still requires a
    // person-style button click in the renderer. Hidden tests never show a dialog.
    const scripted = isDev ? process.env.WPT_DEV_GRAPHIC_STAMP : undefined
    let chosenPath: string | undefined = scripted ? path.resolve(scripted) : undefined
    if (!chosenPath) {
      const chosen = await dialog.showOpenDialog({
        title: 'Choose graphic stamp PNG',
        defaultPath: configuredDocumentsDir(),
        properties: ['openFile'],
        filters: [{ name: 'PNG image', extensions: ['png'] }]
      })
      if (chosen.canceled || !chosen.filePaths[0]) return null
      chosenPath = path.resolve(chosen.filePaths[0])
    }
    if (path.extname(chosenPath).toLowerCase() !== '.png') return { ok: false, error: 'Choose a PNG file.' }
    const info = await stat(chosenPath)
    if (!info.isFile() || info.size > 1024 * 1024) {
      return { ok: false, error: 'Graphic stamp must be a PNG of at most 1 MiB.' }
    }
    const result = await runEngine({ cmd: 'canonicalize_stamp', path: chosenPath })
    if (!result.ok) return { ok: false, error: result.error }
    const asset = result.asset as GraphicAsset
    checkGraphicAsset(asset.id, asset)
    return { ok: true, asset }
  })

  ipcMain.handle('graphicStamp:fromDrawing', async (event, pngBase64: unknown) => {
    assertTrustedIpc(event)
    if (typeof pngBase64 !== 'string' || !/^[A-Za-z0-9+/]+=*$/.test(pngBase64)) {
      return { ok: false, error: 'The drawing could not be read.' }
    }
    const bytes = Buffer.from(pngBase64, 'base64')
    if (bytes.length === 0 || bytes.length > 1024 * 1024) {
      return { ok: false, error: 'Graphic stamp must be a PNG of at most 1 MiB.' }
    }
    const folder = await mkdtemp(path.join(app.getPath('temp'), 'ledgerpdf-signature-'))
    try {
      const drawn = path.join(folder, 'signature.png')
      await writeFile(drawn, bytes, { flag: 'wx' })
      const result = await runEngine({ cmd: 'canonicalize_stamp', path: drawn })
      if (!result.ok) return { ok: false, error: result.error }
      const asset = result.asset as GraphicAsset
      checkGraphicAsset(asset.id, asset)
      return { ok: true, asset }
    } finally {
      await rm(folder, { recursive: true, force: true })
    }
  })

  ipcMain.handle('graphicStamp:verify', async (event, asset: unknown) => {
    assertTrustedIpc(event)
    return verifyCanonicalGraphicStamp(asset as GraphicAsset)
  })

  /** Discard the working copy and autosave sibling once a binder is closed. */
  ipcMain.handle('binder:release', async (_e, binder: unknown) => {
    assertTrustedIpc(_e)
    if (typeof binder !== 'string') return
    await releaseBinder(path.resolve(binder))
  })

  /** Cancel an open attempt without destroying the crash-recovery evidence. */
  ipcMain.handle('binder:releasePreservingAutosave', async (event, binder: unknown) => {
    assertTrustedIpc(event)
    await releaseBinder(openedBinderPath(binder), true)
  })

  /** The reviewer explicitly chose the last saved binder over the autosave. */
  ipcMain.handle('binder:discardAutosave', async (event, binder: unknown) => {
    assertTrustedIpc(event)
    const target = openedDocumentPath(binder)
    if (!binderLocks.has(target) && !openWorkingCopies.has(target)) return dropOriginalAutosave(target)
    // Saved over the original: the work done before that save is in the file now.
    if (originalAutosaves.has(target)) await dropOriginalAutosave(target)
    await orderRecovery(target, async () => {
      await rm(binderRecoveryPathFor(target), { force: true })
      await documentEdits.recoveryRemoved(binderRecoveryPathFor(target))
    })
  })

  /**
   * A PDF was opened as a new document. Returns the bytes it holds and the
   * autosave a crash left, if there is one.
   */
  ipcMain.handle('document:openOriginal', async (event, file: unknown) => {
    assertTrustedIpc(event)
    if (typeof file !== 'string') throw new Error('refused: invalid document path')
    const target = path.resolve(file)
    // Only a PDF a person opened, never one an agent named.
    authorizeOpenOriginal(target)
    if (path.extname(target).toLowerCase() !== '.pdf' || isPrivateWorkingPdf(target) || documentEdits.owns(target)) {
      throw new Error('refused: not an original PDF')
    }
    const sha256 = await sha256OfFile(target)
    if (!sha256) throw new Error('The PDF could not be read.')
    // Work this window already agreed to discard is not offered again.
    const recovery = originalRecoveryPathFor(target, editsFolder())
    const pendingAutosave = originalAutosaves.has(target) ? undefined : await readPendingAutosave(target, recovery, sha256)
    openOriginals.set(target, { sha256, recovery })
    return { sha256, ...(pendingAutosave !== undefined ? { pendingAutosave } : {}) }
  })

  /** What a separate copy of this original will not have, so the person can be told. */
  ipcMain.handle('document:notInCopy', async (event, file: unknown, kept: unknown): Promise<string[]> => {
    assertTrustedIpc(event)
    const target = typeof file === 'string' ? path.resolve(file) : ''
    const sha256 = openOriginals.get(target)?.sha256
    if (!sha256) return []
    authorizeOpenOriginal(target)
    const checked = await runEngine({ cmd: 'replace_check', path: target, expected_sha256: sha256, kept_pages: pageList(kept) })
    if (!checked.ok) return []
    const holds = checked.result as { signed: boolean; blocked: string[] }
    return [...(holds.signed ? ['a digital signature'] : []), ...holds.blocked]
  })

  /** The name of the open document while it has work no save or autosave holds, or null. */
  ipcMain.on('document:unsavedWork', (event, name: unknown) => {
    assertTrustedIpc(event)
    void documentEdits.noteUnsaved(typeof name === 'string' && name ? documentFileName(name).slice(0, 255) : undefined).catch(() => {})
  })

  /**
   * Open a saved binder — or an older `.wptsession.json`, once, so nothing
   * made before the single-file model is stranded.
   *
   * For a binder this does three things the renderer cannot: recovers the
   * embedded session, writes the de-marked working copy the app renders from,
   * and reports whether the pages moved since the session was written.
   */
  /**
   * The renderer drains a cold-start open once it is ready to handle it.
   *
   * Returns the path a double-click or Open With handed us before the window
   * existed, or null. It stays in `osRequestedOpens`, so the follow-up
   * `binder:open` call is honoured exactly as a warm one is.
   */
  ipcMain.handle('binder:consumePendingOpen', async (event) => {
    assertTrustedIpc(event)
    const target = pendingOpen
    pendingOpen = null
    return target
  })

  ipcMain.handle('binder:open', async (event, devPath: unknown) => {
    assertTrustedIpc(event)
    const asked = typeof devPath === 'string' && devPath ? path.resolve(devPath) : ''

    /**
     * A binder the OS asked us to open.
     *
     * THIS IS WHY DOUBLE-CLICK NEVER WORKED IN A PACKAGED BUILD. The path
     * argument was conceived purely as a dev seam and gated behind `isDev`, so
     * in a shipped app Finder's path was thrown away and a file picker opened
     * instead — asking the person to choose the file they had just chosen. On a
     * running instance the picker even opened behind the frontmost app, so it
     * looked like nothing happened at all. "Save it, double-click to reopen" is
     * the whole point of the single-file binder, and it worked only from source.
     *
     * Accepting only paths main itself delivered keeps the renderer from naming
     * arbitrary files, which is what the isDev gate was really protecting.
     */
    if (asked && osRequestedOpens.has(asked)) {
      osRequestedOpens.delete(asked)
      return openBinderAt(asked, event.sender)
    }
    /**
     * A binder from "Pick up where you left off".
     *
     * Same bug as the Finder one above, one door along, and it survived that
     * fix: a recents click hands main a path, which in a packaged build matched
     * neither branch and fell through to the file picker — so clicking a binder
     * by name opened a dialog asking the person to find the binder they had
     * just clicked. It worked from source the whole time, because `isDev`
     * accepted any path.
     *
     * The list is read from MAIN's own file, not from anything the renderer
     * sent. That is what makes this safe and is the same rule as the OS branch:
     * the renderer cannot name a file main did not already record, so it gains
     * no ability to open arbitrary paths. Every entry got there by the user
     * opening or saving that binder in the first place.
     */
    if (asked) {
      const known = await readRecents(app.getPath('userData'))
      if (known.some((r) => path.resolve(r.path) === asked)) return openBinderAt(asked, event.sender)
    }
    // Dev seam: open a binder without the dialog, so the single-file reopen
    // path can be driven headlessly. Dev builds only.
    if (isDev && asked) {
      return openBinderAt(asked, event.sender)
    }
    // Exercise the normal Open command without displaying a native picker.
    if (!asked && isDev && backgroundTest && process.env.WPT_DEV_BINDER_PICK) {
      return openBinderAt(path.resolve(process.env.WPT_DEV_BINDER_PICK), event.sender)
    }
    const res = await dialog.showOpenDialog({
      title: 'Open binder',
      defaultPath: configuredDocumentsDir(),
      properties: ['openFile'],
      filters: [
        { name: 'Workpaper binder', extensions: ['pdf'] },
        { name: 'Older session file', extensions: ['json'] }
      ]
    })
    if (res.canceled || !res.filePaths[0]) return null
    return openBinderAt(path.resolve(res.filePaths[0]), event.sender)
  })

  /**
   * Hidden-development chooser answers for independent UI tests, in order.
   *
   * Exists only when this is a development build in the private background
   * mode (the same guard that stubs every native dialog above), so a packaged
   * app or a person's visible window can never be steered by it. Entries are
   * separated by the platform path delimiter; an empty entry, or running out of
   * entries, answers as Cancel. A scripted answer still passes the same source
   * type check and the same read grant as a path chosen in the real dialog.
   */
  let scriptedRelinkIndex = 0
  const scriptedRelinkAnswers = (): string[] | null =>
    isDev && backgroundTest && process.env.WPT_DEV_RELINK_SOURCE !== undefined
      ? process.env.WPT_DEV_RELINK_SOURCE.split(path.delimiter)
      : null

  ipcMain.handle('dialog:relinkSource', async (_e, sourceName: unknown) => {
    assertTrustedIpc(_e)
    let chosen: string | undefined
    const scripted = scriptedRelinkAnswers()
    if (scripted) {
      const answer = scripted[scriptedRelinkIndex++]
      console.log(`[dev] relink choice: ${answer ? 'file' : 'cancel'}`)
      chosen = answer || undefined
    } else {
      const res = await dialog.showOpenDialog({
        title: `Locate ${typeof sourceName === 'string' ? sourceName : 'missing source'}`,
        defaultPath: configuredDocumentsDir(),
        properties: ['openFile'],
        filters: [
          { name: 'Workpaper sources', extensions: [...SOURCE_EXTS] },
          { name: 'PDF', extensions: ['pdf'] },
          { name: 'Spreadsheets', extensions: [...SHEET_EXTS] },
          { name: 'Documents', extensions: [...DOC_EXTS] },
          { name: 'Images', extensions: [...IMAGE_EXTS] }
        ]
      })
      chosen = res.canceled ? undefined : res.filePaths[0]
    }
    if (!chosen) return null
    const target = path.resolve(chosen)
    if (!isSourcePath(target)) return null
    authorizeOpenedInput(target)
    return target
  })

  ipcMain.handle('session:confirmDiscard', async (event) => {
    assertTrustedIpc(event)
    if (!rendererDirty) return true
    const result = await dialog.showMessageBox({
      type: 'warning',
      title: 'Unsaved workpaper changes',
      message: 'This binder has changes that have not been saved.',
      detail: 'Continue only if you want to discard those changes.',
      buttons: ['Keep editing', 'Discard changes'],
      defaultId: 0,
      cancelId: 0,
      noLink: true
    })
    return result.response === 1
  })

  ipcMain.handle(
    'session:chooseAutosave',
    async (event, binder: unknown, savedAt: unknown, recoverable: unknown, notRestored: unknown) => {
      assertTrustedIpc(event)
      const target = openedDocumentPath(binder)
      const original = !binderLocks.has(target) && !openWorkingCopies.has(target)
      const canRecover = recoverable === true
      const parsedAt = typeof savedAt === 'string' ? new Date(savedAt) : null
      const when = parsedAt && Number.isFinite(parsedAt.getTime()) ? parsedAt.toLocaleString() : null

      // Focused UI checks can choose without automating a native dialog. This
      // seam is development-only and never exists in a packaged release.
      const scripted = isDev ? process.env.WPT_DEV_RECOVERY_RESPONSE : undefined
      if (scripted === 'cancel' || scripted === 'saved' || (scripted === 'recover' && canRecover)) {
        // The harness must prove the renderer reached this prompt. The dev
        // launcher can exit 0 even when Electron could not start at all.
        console.log(`[dev] recovery choice: ${scripted}`)
        return scripted
      }

      if (!canRecover) {
        const result = await dialog.showMessageBox({
          type: 'warning',
          title: 'Unsaved page changes need attention',
          message: `${path.basename(target)} has unsaved work that this version cannot safely restore.`,
          detail:
            `${when ? `Autosaved ${when}. ` : ''}` +
            (original ? 'It cannot be matched to this PDF. ' : 'Its pages cannot be matched to the saved binder. ') +
            `Cancel preserves the recovery file. Open ${original ? 'the PDF' : 'the last saved binder'} only if you intend to discard those unsaved changes.`,
          buttons: ['Cancel', original ? 'Open the PDF and discard recovery' : 'Open saved binder and discard recovery'],
          defaultId: 0,
          cancelId: 0,
          noLink: true
        })
        return result.response === 1 ? 'saved' : 'cancel'
      }

      const result = await dialog.showMessageBox({
        type: 'warning',
        title: 'Recover unsaved changes?',
        message: `${path.basename(target)} has unsaved changes from a previous LedgerPDF session.`,
        detail:
          `${when ? `Autosaved ${when}. ` : ''}` +
          (typeof notRestored === 'string' && notRestored
            ? `Everything can be recovered except ${notRestored.slice(0, 200)}. ` : '') +
          `Recover them and Save to make them permanent, or open ${original ? 'the PDF as it is' : 'the last saved binder'} and discard them.`,
        buttons: ['Recover unsaved changes', original ? 'Open without them' : 'Open saved binder', 'Cancel'],
        defaultId: 0,
        cancelId: 2,
        noLink: true
      })
      return result.response === 0 ? 'recover' : result.response === 1 ? 'saved' : 'cancel'
    }
  )

  // Releasing a rejected incoming binder must not revoke access to the
  // live sources still in the active document. Only a real switch does.
  ipcMain.on('session:documentReplaced', (event, binder: unknown, files: unknown) => {
    assertTrustedIpc(event)
    void documentEdits.keepOnly(Array.isArray(files) ? files.filter((file) => typeof file === 'string') : [])
    if (typeof binder === 'string') unfinishedOpens.delete(path.resolve(binder))
    agentSessionCanonical.clear()
  })

  /** The private files the open document and its undo history still read. */
  ipcMain.on('document:editsInUse', (event, files: unknown) => {
    assertTrustedIpc(event)
    void documentEdits.stillUsed(textList(files))
  })

  /** Versions made for the document that it did not take, because it changed in the meantime. */
  ipcMain.on('document:editsNotUsed', (event, files: unknown) => {
    assertTrustedIpc(event)
    void documentEdits.notUsed(textList(files))
  })

  /** The bytes of the open binder as this window last read or wrote them. A document saved from it remembers them. */
  ipcMain.handle('session:binderSha256', (event, binder: unknown): string | undefined => {
    assertTrustedIpc(event)
    return knownBinderBytes.get(openedBinderPath(binder))
  })

  ipcMain.on('session:setDirty', (_e, dirty: unknown, workspaceDirty: unknown) => {
    assertTrustedIpc(_e)
    rendererDirty = dirty === true
    rendererWorkspaceDirty = workspaceDirty === true
  })

  ipcMain.handle('shell:reveal', (_e, p: unknown) => {
    assertTrustedIpc(_e)
    const target = assertAllowed(allowedOutputs, p, 'revealed output')
    if (isDev && backgroundTest) return
    shell.showItemInFolder(target)
  })

  /**
   * Dev smoke-test hook. The renderer reports when it has finished loading a
   * binder; with WPT_DEV_SHOT set we snapshot the window to a PNG (and quit if
   * WPT_DEV_EXIT is set). Lets the GUI be verified without a human clicking, and
   * without OS screen-recording permission. Dev builds only.
   */
  ipcMain.on('dev:rendered', async (e, loaded: unknown) => {
    assertTrustedIpc(e)
    // Dev seam, preloading case: a binder named in WPT_DEV_OPEN is loading, so
    // live access waits for THIS report. Advertising the socket at ready let a
    // harness attach before the fixture finished importing and pull an empty
    // binder — a race that passed or failed by which side won. When nothing is
    // preloading, ready already started live below; setLiveAccess is
    // idempotent enough that the guard here is what prevents a double start.
    if (isDev && process.env.WPT_DEV_LIVE === '1' && process.env.WPT_DEV_OPEN && !liveAnnounced) {
      liveAnnounced = true
      try {
        const live = await setLiveAccess(true)
        console.log(`[dev] live agent access at ${live.socketPath}`)
      } catch (error) {
        console.error(`[dev] live agent access failed: ${String(error)}`)
      }
    }
    // A screenshot only proves the window painted. Report the binder the
    // renderer actually holds, so the packaged check can fail on an empty one.
    if (packageUiSmoke) {
      const shape = (loaded ?? {}) as { pages?: unknown; sources?: unknown; exported?: unknown }
      const pages = typeof shape.pages === 'number' ? shape.pages : 0
      const sources = typeof shape.sources === 'number' ? shape.sources : 0
      console.log(`[package-smoke] renderer ${e.sender.getURL()}`)
      console.log(`[package-smoke] loaded ${pages} pages from ${sources} sources`)
      if (typeof shape.exported === 'string') {
        console.log(`[package-smoke] export ${shape.exported}`)
      }
    }
    const shot = isDev
      ? process.env.WPT_DEV_SHOT
      : packageUiSmoke
        ? process.env.WPT_PACKAGE_SMOKE_SHOT
        : undefined
    if (!shot) return
    const wc = e.sender
    // Give thumbnails/canvas a beat to paint before snapshotting.
    await new Promise((r) => setTimeout(r, 1800))
    try {
      const image = await wc.capturePage()
      await writeFile(path.resolve(shot), image.toPNG())
      console.log(`[dev] captured window -> ${shot}`)
    } catch (err) {
      console.error('[dev] capture failed', err)
    }
    if ((isDev && process.env.WPT_DEV_EXIT) || packageUiSmoke) app.quit()
  })
}

// ------------------------------------------------------------------ window

function createWindow(): void {
  let allowWindowClose = false
  const win = new BrowserWindow({
    width: 1440,
    height: 920,
    minWidth: 600,
    minHeight: 700,
    backgroundColor: '#F7F6F2',
    title: 'LedgerPDF',
    show: false,
    focusable: !backgroundTest,
    skipTaskbar: backgroundTest,
    webPreferences: {
      backgroundThrottling: !backgroundTest,
      preload: path.join(__dirname, '../preload/index.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true
    }
  })
  const windowContentsId = win.webContents.id
  trustedWebContents.add(windowContentsId)
  liveWindow = win
  liveWindowReady = false
  liveWindowBlock = null
  win.webContents.on('did-start-loading', () => {
    if (liveWindow !== win) return
    liveWindowReady = false
    liveApprovals.close('The binder window reloaded.')
  })
  win.webContents.once('destroyed', () => {
    trustedWebContents.delete(windowContentsId)
    if (liveWindow === win) liveApprovals.close('The binder window closed.')
    rejectLiveRequests(windowContentsId, 'the binder window closed')
  })

  // The tape's explicit Copy buttons need sanitized text writes. Grant only
  // that permission to this window's own main frame at the loaded app URL;
  // every other browser permission remains denied (including clipboard read).
  const rendererUrl = isDev && process.env.ELECTRON_RENDERER_URL
    ? process.env.ELECTRON_RENDERER_URL : RENDERER_ENTRY_URL
  const allowClipboardWrite = (
    webContents: Electron.WebContents | null, permission: string,
    requestingUrl: string | undefined, isMainFrame: boolean
  ): boolean => {
    if (permission !== 'clipboard-sanitized-write' || !webContents || !trustedWebContents.has(webContents.id) ||
        !isMainFrame || !requestingUrl) return false
    try {
      const requested = new URL(requestingUrl)
      const expected = new URL(rendererUrl)
      return requested.protocol === expected.protocol && requested.host === expected.host &&
        requested.pathname === expected.pathname
    } catch {
      return false
    }
  }
  win.webContents.session.setPermissionRequestHandler((wc, permission, callback, details) =>
    callback(allowClipboardWrite(wc, permission, details.requestingUrl, details.isMainFrame)))
  win.webContents.session.setPermissionCheckHandler((wc, permission, _origin, details) =>
    allowClipboardWrite(wc, permission, details.requestingUrl, details.isMainFrame))
  win.webContents.on('will-attach-webview', (event) => event.preventDefault())
  win.webContents.on('will-navigate', (event) => event.preventDefault())

  win.once('ready-to-show', () => {
    if (!backgroundTest) win.show()
    /**
     * Dev seam: close the window after N ms, leaving the process running.
     *
     * That is the state macOS leaves behind on ⌘W — app alive, live socket still
     * listening, nothing to push to — and it is not reachable from a script any
     * other way, which is why the bug it produces reached a real user before it
     * reached a test. Dev builds only.
     */
    if (isDev && process.env.WPT_DEV_CLOSE_WINDOW_MS) {
      const after = Number(process.env.WPT_DEV_CLOSE_WINDOW_MS)
      if (Number.isFinite(after)) setTimeout(() => win.close(), Math.max(0, after))
    }
    // pendingOpen is NOT pushed here any more, and that was a real cold-start
    // bug. `ready-to-show` fires when the page can paint, which is NOT a promise
    // that the renderer's `binder:openPath` listener has been attached — that
    // happens in a React mount effect, a beat later. A push landing in the gap
    // was silently dropped, so a cold double-click showed the file picker while
    // a warm one (listener long since attached) worked. The renderer now PULLS
    // via `binder:consumePendingOpen` once it is ready, which cannot race.
    // Dev seam: WPT_DEV_OPEN="/a.pdf:/b.pdf" preloads a binder so the import →
    // organize → export flow can be exercised without clicking through dialogs.
    // Dev builds only; packaged builds ignore it.
    const preopen = isDev
      ? process.env.WPT_DEV_OPEN
      : packageUiSmoke
        ? process.env.WPT_PACKAGE_SMOKE_OPEN
        : undefined
    // With a shot requested but nothing to open, still hand the renderer an
    // empty payload so it snapshots and exits. The empty screen carries the
    // recent-binders list now, and had no headless coverage at all.
    /**
     * Packaged seam: open the FIRST ENTRY of "Pick up where you left off", by
     * the same call the row's click makes.
     *
     * Packaged on purpose, and it cannot be covered in dev. The dev branch of
     * `binder:open` accepts any path, so a dev-mode check passes against a
     * shipped app that opens a file picker instead — which is exactly how
     * clicking a recent binder reached real use broken.
     */
    if (packageUiSmoke && process.env.WPT_PACKAGE_SMOKE_RECENT) {
      win.webContents.send('dev:open', { paths: [], seedMarks: false, openRecent: true })
    }
    if (!preopen && isDev && (process.env.WPT_DEV_SHOT || process.env.WPT_DEV_REOPEN)) {
      // Empty payload, but carry reopen: the single-file reopen path is driven
      // WITHOUT importing anything first, which is how a person opens a saved
      // binder. Without this, WPT_DEV_REOPEN only fired when WPT_DEV_OPEN was
      // also set, so the reopen seam could not reproduce a cold "just open a
      // binder" — the exact path a user reported broken.
      const exportTo = process.env.WPT_DEV_EXPORT
        ? path.resolve(process.env.WPT_DEV_EXPORT)
        : undefined
      if (exportTo) allowedOutputs.add(exportTo)
      win.webContents.send('dev:open', {
        paths: [],
        exportTo,
        seedMarks: false,
        reopen: process.env.WPT_DEV_REOPEN
      })
    }
    if (preopen) {
      const paths = preopen
        .split(path.delimiter)
        .map((p) => path.resolve(p.trim()))
        .filter(isSourcePath)
      for (const p of paths) authorizeOpenedInput(p)
      // Optional: lets the smoke test drive a real export through IPC + the
      // engine without a save dialog. The packaged variant matters more than
      // the dev one — until it existed, no export had ever run through the
      // *frozen* sidecar on Windows, which is precisely where the read-only
      // fsync bug that broke every Windows export was hiding. Same gate as
      // the preopen above: an explicit argv flag no shipped app is launched
      // with, plus an env var, and the path still goes through allowedOutputs.
      const exportEnv = isDev
        ? process.env.WPT_DEV_EXPORT
        : packageUiSmoke
          ? process.env.WPT_PACKAGE_SMOKE_EXPORT
          : undefined
      const exportTo = exportEnv ? path.resolve(exportEnv) : undefined
      if (exportTo) allowedOutputs.add(exportTo)
      win.webContents.send('dev:open', {
        paths,
        exportTo,
        seedMarks: isDev && !!process.env.WPT_DEV_MARKS,
        preflight: isDev && !!process.env.WPT_DEV_PREFLIGHT,
        reopen: isDev ? process.env.WPT_DEV_REOPEN : undefined,
        // A scripted run through the REAL placeTool, rather than around it.
        // WPT_DEV_MARKS above calls addMark directly, which is why placeTool
        // had no coverage at all and collected three defects in two days — a
        // blank author, a mark that moved when a stray click landed behind the
        // initials prompt, and a keyboard race. Only a person clicking found
        // any of them. Format: "tick@0.7,0.3;tick@0.1,0.9;answer:RV".
        place: isDev ? process.env.WPT_DEV_PLACE : undefined
      })
    }
  })

  // Never let the app navigate away or spawn windows — it is a local tool.
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))

  let closePromptOpen = false
  // Set while a quit is in progress so a dirty-close "Discard changes" can
  // finish the quit instead of leaving a windowless app running on macOS.
  let quitRequested = false
  const noteQuit = (): void => {
    quitRequested = true
  }
  app.on('before-quit', noteQuit)
  const startClosing = (): void => {
    liveWindowReady = false
    liveWindowBlock = 'the binder window is closing; retry after reopening the binder and enabling live access'
    liveApprovals.close('The binder window closed.')
    rejectLiveRequests(windowContentsId, liveWindowBlock)
  }

  win.on('close', (event) => {
    if (
      allowWindowClose ||
      (!rendererDirty && !rendererWorkspaceDirty) ||
      (isDev && process.env.WPT_DEV_EXIT) ||
      packageUiSmoke
    ) {
      startClosing()
      return
    }
    event.preventDefault()
    if (closePromptOpen) return
    closePromptOpen = true
    liveWindowBlock =
      'the reviewer has an unsaved-changes dialog open; dismiss it, then retry'
    rejectLiveRequests(windowContentsId, liveWindowBlock)
    void (async () => {
      let choice: number
      const devHold = isDev ? Number(process.env.WPT_DEV_CLOSE_DIALOG_HOLD_MS) : NaN
      if (Number.isFinite(devHold) && devHold >= 0) {
        await new Promise((resolve) => setTimeout(resolve, devHold))
        choice = process.env.WPT_DEV_CLOSE_DIALOG_RESPONSE === 'discard' ? 1 : 0
      } else {
        const result = await dialog.showMessageBox(win, {
          type: 'warning',
          title: 'Unsaved workpaper changes',
          message: rendererWorkspaceDirty
            ? rendererDirty ? 'The binder and an open workspace have unsaved changes.' : 'An open workspace has unsaved changes.'
            : 'The binder has unsaved changes.',
          detail: 'Keep editing to save your work before closing.',
          buttons: ['Keep editing', 'Discard changes'],
          defaultId: 0,
          cancelId: 0,
          noLink: true
        })
        choice = result.response
      }
      closePromptOpen = false
      if (choice === 0) {
        liveWindowBlock = null
        quitRequested = false
        return
      }
      allowWindowClose = true
      startClosing()
      if (quitRequested) app.quit()
      else win.close()
    })().catch(() => {
      closePromptOpen = false
      liveWindowBlock = null
    })
  })

  win.on('closed', () => {
    app.removeListener('before-quit', noteQuit)
    if (latestAsk?.windowId === windowContentsId) latestAsk = undefined
    for (const other of exportsInProgress) if (other.windowId === windowContentsId) other.windowClosed = true
    if (liveWindow !== win) return
    agentSessionCanonical.clear()
    void dropOriginalAutosaves()
    void documentEdits.keepOnly([])
    // macOS keeps running with no window. The binder is closed either way, so
    // its private copy and its lock go now instead of waiting for Quit.
    for (const binder of new Set([...openWorkingCopies.keys(), ...binderLocks.keys()])) {
      void releaseBinder(binder).catch(() => {})
    }
    liveWindow = null
    liveWindowReady = false
    liveWindowBlock = null
    rendererDirty = false
    rendererWorkspaceDirty = false
    // Live access belongs to the exact binder window that enabled it. A fresh
    // window starts with newSession(); keeping the socket alive would let an
    // agent believe it was still editing the closed binder.
    void setLiveAccess(false).catch(() => {})
  })

  const devUrl = process.env.ELECTRON_RENDERER_URL
  if (isDev && devUrl) {
    void win.loadURL(devUrl)
  } else {
    void win.loadURL(RENDERER_ENTRY_URL)
  }
}

function registerRendererProtocol(): void {
  const rendererRoot = path.resolve(__dirname, '../renderer')
  protocol.handle(RENDERER_SCHEME, (request) => {
    if (request.method !== 'GET' && request.method !== 'HEAD') {
      return new Response(null, { status: 405, headers: { Allow: 'GET, HEAD' } })
    }
    const target = rendererAssetPath(rendererRoot, request.url)
    if (!target) return new Response(null, { status: 404 })
    return net.fetch(pathToFileURL(target).toString(), { method: request.method })
  })
}

app.whenReady().then(async () => {
  // Release-pipeline health check: exercises the packaged main-process path and
  // bundled native engine without opening client files or exposing dev IPC.
  if (!isDev && process.argv.includes('--wpt-package-smoke')) {
    // A packaged Windows app is a GUI-subsystem binary, so main-process stdout
    // never reaches the parent's pipe: the verifier saw exit 0 with both streams
    // empty and could not tell a healthy engine from silence. Report through a
    // file when one is named — the same way the UI smoke already hands back its
    // screenshot and its export.
    const reportTo = process.env.WPT_PACKAGE_SMOKE_REPORT
    const report = async (line: string): Promise<void> => {
      console.log(line)
      if (!reportTo) return
      // Create the parent: the caller's directory may be gitignored and absent
      // on a clean checkout, and a swallowed ENOENT here reads downstream as a
      // dead app rather than a missing folder.
      await mkdir(path.dirname(reportTo), { recursive: true }).catch(() => {})
      await writeFile(reportTo, line, 'utf8').catch(() => {})
    }
    const result = await runEngine({ cmd: 'ping' })
    if (!result.ok) {
      console.error(`[package-smoke] ${result.error}`)
      await report(`[package-smoke] FAILED ${String(result.error)}`)
      app.exit(1)
      return
    }
    await report(`[package-smoke] engine ${String(result.version)} ready`)
    app.exit(0)
    return
  }

  // Dock icon, macOS only. In dev this is the difference between a generic
  // Electron diamond and something recognisable in ⌘-Tab.
  if (process.platform === 'darwin' && app.dock) {
    const icon = appIconPath()
    if (icon) app.dock.setIcon(icon)
  }
  if (!isDev) registerRendererProtocol()
  Menu.setApplicationMenu(
    Menu.buildFromTemplate(
      buildAppMenuTemplate({
        platform: process.platform,
        isDev,
        onAction: (action) => {
          const target = BrowserWindow.getFocusedWindow() ?? liveWindow
          if (target && !target.isDestroyed()) {
            target.webContents.send('menu:action', action)
          }
        }
      })
    )
  )
  const lostIn = await documentEdits.startUp()
  registerIpc()
  createWindow()
  if (lostIn) {
    console.log('[recovery] some work was not kept')
    void dialog.showMessageBox({
      type: 'warning',
      title: 'Your last changes were not kept',
      message: `LedgerPDF closed before it could keep your last changes to ${lostIn}.`,
      detail: 'Open it again to see what is there now. If LedgerPDF kept any of your earlier unsaved work, it offers that back.',
      buttons: ['OK'], defaultId: 0, noLink: true
    })
  }
  // Dev seam, empty-start case: WPT_DEV_LIVE with nothing preloading brings
  // live access up at launch — an app started empty never fires dev:rendered,
  // which is where the preloading case starts it (see registerIpc; ordering
  // matters there, and the race is documented on that block).
  if (isDev && process.env.WPT_DEV_LIVE === '1' && !process.env.WPT_DEV_OPEN) {
    liveAnnounced = true
    try {
      const live = await setLiveAccess(true)
      console.log(`[dev] live agent access at ${live.socketPath}`)
    } catch (error) {
      console.error(`[dev] live agent access failed: ${String(error)}`)
    }
  }
  app.on('activate', () => {
    // The app is only waiting for a save before it quits. It opens again after that.
    if (quitCleanup.reopenLater()) return
    if (BrowserWindow.getAllWindows().length === 0) createWindow()
  })
})

// Never leave a live socket or its token behind for the next process to find.
// `will-quit` misses a signalled shutdown, which is exactly how a socket
// survived a killed dev run — so the signals are handled too. (It is
// `will-quit` rather than `before-quit` so a cancelled quit at the
// unsaved-changes prompt does not leave the socket closed while the
// indicator still says on.) SIGKILL cannot
// be caught; a client that dials a dead socket falls back to standalone.
const stopLiveQuietly = (): void => {
  void import('./live-host')
    .then(({ stopLive }) => stopLive())
    .catch(() => {})
}
app.on('will-quit', stopLiveQuietly)
for (const signal of ['SIGINT', 'SIGTERM'] as const) {
  process.on(signal, () => {
    stopLiveQuietly()
    app.quit()
  })
}

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit()
})

/**
 * Never leave a de-marked copy of client workpapers behind. Best effort and
 * synchronous-ish: a crash can still strand one, which is why opening a binder
 * overwrites any working copy already sitting beside it.
 */
// `will-quit`, not `before-quit`: Electron fires `before-quit` BEFORE it asks
// each window to close, so a cleanup there ran before the unsaved-changes
// prompt and still ran when the person chose "Keep editing" — deleting the
// autosave, releasing the binder lease and dropping the working copy under a
// window that stayed open. `will-quit` fires only once every window has
// actually closed and the quit is committed.
// Temporary print files (the spool and the adapter's private copy) ride the
// same single bounded wait, so a print file is gone before the process exits
// and a quit the person cancels leaves them alone. See quit-cleanup.ts.
const quitCleanup = registerQuitCleanup(app, {
  openBinders: () => new Set([...openWorkingCopies.keys(), ...binderLocks.keys(), ...closingBinders.keys()]),
  startAgain: (file) => app.relaunch({
    args: [...(app.isPackaged ? [] : process.argv.slice(1).filter((arg) => arg !== STARTED_AGAIN && !argvOpenTarget(['', arg]))),
      STARTED_AGAIN, ...(file ? [file] : [])]
  }),
  savesInProgress: () => [...exportsInProgress].map((one) => one.done),
  releaseBinder: (binder) => releaseBinder(binder),
  hasPrintWork: () => pendingPrintSpoolCount() > 0 || pendingPrivateCopyCount() > 0 || documentEdits.pending() || originalAutosaves.size > 0,
  cleanupPrint: () => Promise.all([cleanupPendingPrintSpools(), dropOriginalAutosaves(), documentEdits.keepOnly([]), documentEdits.quitCleanup()])
})
