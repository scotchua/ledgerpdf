import { chmod, lstat, mkdtemp, open, readFile, realpath, rm, writeFile } from 'node:fs/promises'
import {
  closeSync,
  constants as fsConstants,
  fchmodSync,
  fstatSync,
  lstatSync,
  openSync,
  readFileSync,
  writeFileSync,
  type BigIntStats
} from 'node:fs'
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
import {
  cleanupEditCopyStage,
  createEditCopyStage,
  publishEditCopyStage,
  sha256FileSync,
  type EditCopyStage
} from '../mcp/edit-copy-file'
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
    ...[...registeredAdapters].map((adapter) => Promise.resolve(adapter.cleanupLeftovers?.()).catch(() => false)),
    ...[...leftoverSourceStages.entries()].map(async ([directory, id]) => {
      if (await removeSourceStage(directory, id)) leftoverSourceStages.delete(directory)
    })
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

const SOURCE_CHANGED = 'The prepared print copy changed after preflight; nothing was saved.'
const SOURCE_STAGE_PREFIX = 'ledgerpdf-print-src-'
const MAX_SOURCE_BYTES = 128 * 1024 * 1024

/** The exact preflight bytes, with the digest they were checked against. */
export interface VerifiedPrintSource {
  bytes: Buffer
  sha256: string
}

/**
 * True when the name itself (from lstat) is a regular file, not a link, and is
 * the file behind the open handle. O_NOFOLLOW does not exist on Windows, so
 * reads check this before and after instead of relying on the open to refuse.
 *
 * Only the file number is compared here: Windows can report the volume
 * differently for a name and for a handle. Callers compare the volume between
 * two readings of the name.
 */
function nameIsOpenedFile(name: BigIntStats, opened: BigIntStats): boolean {
  return name.isFile() && opened.isFile() && name.ino === opened.ino
}

/**
 * Read the prepared PDF once, without following a link, and return its bytes
 * only if their digest is the preflight source digest. Anything else (a changed,
 * replaced, missing, linked or oversized file, or a digest that is not usable)
 * is refused, so changed content is never carried forward.
 */
export async function readPreflightSource(sourcePdf: string, expectedSha256: unknown): Promise<VerifiedPrintSource> {
  const expected = typeof expectedSha256 === 'string' ? expectedSha256.toLowerCase() : ''
  if (!/^[0-9a-f]{64}$/.test(expected)) throw new Error(SOURCE_CHANGED)
  let handle: Awaited<ReturnType<typeof open>> | null = null
  try {
    const nameBefore = await lstat(sourcePdf, { bigint: true })
    if (!nameBefore.isFile()) throw new Error(SOURCE_CHANGED)
    handle = await open(sourcePdf, fsConstants.O_RDONLY | (fsConstants.O_NOFOLLOW ?? 0))
    const info = await handle.stat({ bigint: true })
    if (!nameIsOpenedFile(nameBefore, info) || info.size > BigInt(MAX_SOURCE_BYTES)) throw new Error(SOURCE_CHANGED)
    const bytes = await handle.readFile()
    if (BigInt(bytes.length) !== info.size || sha256Hex(bytes) !== expected) throw new Error(SOURCE_CHANGED)
    const nameAfter = await lstat(sourcePdf, { bigint: true })
    if (!nameIsOpenedFile(nameAfter, info) || nameAfter.dev !== nameBefore.dev) throw new Error(SOURCE_CHANGED)
    return { bytes, sha256: expected }
  } catch {
    throw new Error(SOURCE_CHANGED)
  } finally {
    await handle?.close().catch(() => undefined)
  }
}

/** Private source stages an earlier capture could not remove, retried by cleanup. */
const leftoverSourceStages = new Map<string, { dev: bigint; ino: bigint }>()

/** Removes a private source stage only while it is still the exact folder that was made. */
async function removeSourceStage(directory: string, id: { dev: bigint; ino: bigint }): Promise<boolean> {
  try {
    const before = await observeFolder(directory)
    if (before.kind === 'absent') return true
    if (before.kind === 'error') return false
    if (!before.isDirectory || before.dev !== id.dev || before.ino !== id.ino) return false
    await rm(directory, { recursive: true, force: true })
    return (await observeFolder(directory)).kind === 'absent'
  } catch {
    return false
  }
}

/**
 * Generate a PDF spool copy at `stagedPath` without sending any job to a
 * physical printer. On macOS this routes through CUPS `cupsfilter`
 * (`application/pdf`) when available; otherwise it writes the prepared PDF
 * bytes unchanged.
 *
 * `source` holds the exact bytes already checked against the preflight source
 * digest (see `readPreflightSource`). They are written to a private source
 * stage that only this call uses; the filter reads that copy and the fallback
 * writes the checked bytes themselves, so a later change to the prepared file
 * cannot alter what is consumed. The private copy is re-hashed after the filter
 * runs, and a mismatch is refused. The stage is removed on every path and
 * `state.sourceStageRemoved` reports whether that removal was confirmed.
 *
 * `stagedPath` must be a NEW path inside a private staging folder, never a
 * user-visible destination: creation is exclusive (it fails if anything is
 * already there), so this function cannot replace an existing file. The result
 * is not verified here and `dpi` is only the requested setting.
 *
 * `output` is the exact buffer that was generated (the accepted filter output,
 * otherwise the checked source bytes). The file at `stagedPath` can change as
 * soon as it is written, so the caller must hold it to `output`, never the
 * other way round (see `captureAndPublish`).
 */
export async function captureVectorPrintSpool(
  source: VerifiedPrintSource,
  stagedPath: string,
  dpi: number,
  pages: number,
  state: { sourceStageRemoved: boolean } = { sourceStageRemoved: true }
): Promise<{ captured: VirtualSpoolCaptureResult; output: Buffer }> {
  if (!ALLOWED_VIRTUAL_DPIS.has(dpi)) {
    throw new Error(`Unsupported virtual print resolution: ${dpi} DPI.`)
  }
  const sourceStage = await mkdtemp(path.join(os.tmpdir(), SOURCE_STAGE_PREFIX))
  state.sourceStageRemoved = false
  try {
    await chmod(sourceStage, 0o700).catch(() => undefined)
    const made = await observeFolder(sourceStage)
    if (made.kind !== 'present' || !made.isDirectory) throw new Error('The copy for printing could not be made safely.')
    const stageId = { dev: made.dev, ino: made.ino }
    try {
      const privateSource = path.join(sourceStage, 'source.pdf')
      await writeFile(privateSource, source.bytes, { flag: 'wx', mode: 0o400 })
      let filtered: Buffer | null = null
      if (process.platform === 'darwin') {
        try {
          const { stdout } = await execFileAsync(
            '/usr/sbin/cupsfilter',
            ['-m', 'application/pdf', '-o', `Resolution=${dpi}dpi`, privateSource],
            { encoding: 'buffer', maxBuffer: 128 * 1024 * 1024, timeout: 30_000 }
          )
          if (stdout && stdout.length > 8 && stdout.subarray(0, 5).toString('ascii') === '%PDF-') filtered = stdout
        } catch {
          filtered = null
        }
        // Whatever the filter read must still be the checked bytes, or its output is not used.
        const privateNow = await readFile(privateSource).catch(() => null)
        if (!privateNow || sha256Hex(privateNow) !== source.sha256) throw new Error(SOURCE_CHANGED)
      }
      // The generation fallback (unchanged bytes) applies only when the filter
      // produced nothing usable. It runs before anything is written to stagedPath.
      const mode: VirtualSpoolCaptureResult['mode'] = filtered ? 'cupsfilter_pdf' : 'vector_pdf_passthrough'
      const output = filtered ?? source.bytes
      await writeFile(stagedPath, output, { flag: 'wx' })
      const info = await lstat(stagedPath)
      if (!info.isFile()) throw new Error('The staged print copy is not a regular file.')
      return { captured: { spoolPath: stagedPath, dpi, mode, pages, bytes: output.length }, output }
    } finally {
      state.sourceStageRemoved = await removeSourceStage(sourceStage, stageId)
      if (!state.sourceStageRemoved) leftoverSourceStages.set(sourceStage, stageId)
    }
  } catch (err) {
    // The folder could not even be identified, so nothing here may remove it blindly.
    if (!state.sourceStageRemoved && !leftoverSourceStages.has(sourceStage)) {
      const seen = await observeFolder(sourceStage)
      if (seen.kind === 'absent') state.sourceStageRemoved = true
    }
    throw err
  }
}

const OVERWRITE_REFUSAL = 'Refusing to overwrite an existing file. Choose a new PDF name; nothing was saved.'

/** What the engine said about the staged bytes, reduced to the facts the result may claim. */
interface StagedAssessment {
  verification: VectorSpoolVerification
  /**
   * True only when the report lists every page from 1 to the page count exactly
   * once as having visible vector content, and no page as scanned, hybrid
   * (vector content with images) or unknown (blank, hidden or unverifiable).
   * This is what the engine observed from rendered evidence. It does not show
   * that a page has no images, and it never reflects what a printer receives.
   */
  vectorOnEveryPage: boolean
  /** Valid, distinct, in-range scanned-image page numbers from the report. */
  rasterPages: number[]
  /** Valid, distinct, in-range pages with both visible vector content and images. */
  hybridPages: number[]
  /** Valid, distinct, in-range pages where neither was confirmed (blank, hidden or unverifiable). */
  unknownPages: number[]
  /** Valid, distinct, in-range page numbers the report counted as having visible vector content. */
  vectorPageCount: number
  /** Pages the report places in neither list (after dropping invalid entries). */
  uncoveredPageCount: number
  /** False when a page list held a duplicate, out-of-range or non-integer entry. */
  pageListsValid: boolean
  /** Images the report counted, or null when it gave no usable count. */
  imageCount: number | null
}

/** Distinct integer page numbers within 1..expectedPages; `clean` is false if any entry was dropped. */
function validPageNumbers(list: unknown[], expectedPages: number): { pages: Set<number>; clean: boolean } {
  const pages = new Set<number>()
  let clean = true
  for (const entry of list) {
    if (typeof entry !== 'number' || !Number.isInteger(entry) || entry < 1 || entry > expectedPages || pages.has(entry)) {
      clean = false
      continue
    }
    pages.add(entry)
  }
  return { pages, clean }
}

/** Image count from the report (per page, or a single total), only when every figure is a usable count. */
function reportedImageCount(v: VectorSpoolVerification): number | null {
  const usable = (n: unknown): n is number => typeof n === 'number' && Number.isInteger(n) && n >= 0
  if (Array.isArray(v.pages) && v.pages.length > 0) {
    let total = 0
    for (const page of v.pages as unknown[]) {
      const count = (page as { imageCount?: unknown } | null)?.imageCount
      if (!usable(count)) return usable(v.imageCount) ? v.imageCount : null
      total += count
    }
    return total
  }
  return usable(v.imageCount) ? v.imageCount : null
}

function assessStagedVerification(report: unknown, stagedSha256: string, expectedPages: number): StagedAssessment {
  if (typeof report !== 'object' || report === null) {
    throw new Error('The saved copy could not be verified, so nothing was saved.')
  }
  const v = report as VectorSpoolVerification
  if (typeof v.spool_sha256 !== 'string' || v.spool_sha256.toLowerCase() !== stagedSha256) {
    throw new Error('The verification report does not match the bytes that were prepared, so nothing was saved.')
  }
  if (v.pageCount !== expectedPages) {
    throw new Error('The prepared copy does not have the expected page count, so nothing was saved.')
  }
  const raster = Array.isArray(v.rasterWrappedPages) ? v.rasterWrappedPages : null
  const vectorPages = Array.isArray(v.vectorPages) ? v.vectorPages : null
  // Reports from before hybrid and unknown pages were tracked omit these lists; absent means none.
  const hybrid = v.hybridPages === undefined ? [] : Array.isArray(v.hybridPages) ? v.hybridPages : null
  const unknown = v.unknownPages === undefined ? [] : Array.isArray(v.unknownPages) ? v.unknownPages : null
  if (!raster || !vectorPages || !hybrid || !unknown || typeof v.isVectorPreserved !== 'boolean') {
    throw new Error('The verification report is incomplete, so nothing was saved.')
  }
  const vectorSet = validPageNumbers(vectorPages, expectedPages)
  const rasterSet = validPageNumbers(raster, expectedPages)
  const hybridSet = validPageNumbers(hybrid, expectedPages)
  const unknownSet = validPageNumbers(unknown, expectedPages)
  const rasterPages = [...rasterSet.pages].sort((a, b) => a - b)
  const hybridPages = [...hybridSet.pages].sort((a, b) => a - b)
  const unknownPages = [...unknownSet.pages].sort((a, b) => a - b)
  const covered = new Set([...vectorSet.pages, ...rasterSet.pages, ...hybridSet.pages, ...unknownSet.pages])
  const pageListsValid = vectorSet.clean && rasterSet.clean && hybridSet.clean && unknownSet.clean
  return {
    verification: v,
    // The flag alone is not trusted. Every page 1..N must appear in the vector list exactly once,
    // with no page-number entry that is repeated, out of range or not an integer, and no scanned,
    // hybrid or unknown page.
    vectorOnEveryPage:
      v.isVectorPreserved === true &&
      pageListsValid &&
      raster.length === 0 &&
      hybrid.length === 0 &&
      unknown.length === 0 &&
      vectorSet.pages.size === expectedPages,
    rasterPages,
    hybridPages,
    unknownPages,
    vectorPageCount: vectorSet.pages.size,
    uncoveredPageCount: expectedPages - covered.size,
    pageListsValid,
    imageCount: reportedImageCount(v)
  }
}

/** Plain language for what the verification found. Never claims more than the report says. */
function describeCapture(
  captured: VirtualSpoolCaptureResult,
  assessed: StagedAssessment,
  pages: number
): string {
  const how =
    captured.mode === 'cupsfilter_pdf'
      ? 'processed by the system PDF filter'
      : 'an unchanged copy of the prepared PDF'
  const dpiNote = `${captured.dpi} DPI was requested; the resolution of the saved file was not measured and no resampling was verified.`
  if (assessed.vectorOnEveryPage) {
    const imageNote =
      assessed.imageCount === null
        ? 'the check gave no image count'
        : `the report counted ${assessed.imageCount} image(s)`
    return `Saved a PDF copy (${how}) with zero physical print jobs. Verification detected some vector text or paths on each of the ${pages} page(s), confirmed by comparing page renders, and found no page that is only an image; images may still be present on those pages (${imageNote}), so this does not show the pages are free of images. ${dpiNote}`
  }
  const parts: string[] = []
  if (assessed.rasterPages.length) {
    parts.push(`page(s) ${assessed.rasterPages.join(', ')} are scanned images`)
  }
  if (assessed.hybridPages.length) {
    parts.push(`page(s) ${assessed.hybridPages.join(', ')} combine vector content with images`)
  }
  if (assessed.unknownPages.length) {
    parts.push(
      `page(s) ${assessed.unknownPages.join(', ')} could not be confirmed as vector or image content (blank, hidden or unverifiable)`
    )
  }
  if (assessed.uncoveredPageCount > 0) parts.push(`${assessed.uncoveredPageCount} page(s) have no vector text or paths`)
  if (!assessed.pageListsValid) {
    parts.push('the report listed a page number that is repeated, out of range or not a whole number')
  }
  const detail = parts.length ? parts.join('; ') : 'the check did not confirm vector content on every page'
  return `Saved a PDF copy (${how}) with zero physical print jobs, but it is NOT verified as all vector: ${detail}. ${assessed.vectorPageCount} of ${pages} page(s) are confirmed as having visible vector text or paths; images may still be present. ${dpiNote}`
}

/**
 * What the print source check found, for the system print result. Empty only when the
 * report confirms visible vector content on every page. An unreadable or contradictory
 * report is treated as not confirmed, never as vector.
 */
function describeSourceNote(assessed: StagedAssessment | null): string {
  if (assessed?.vectorOnEveryPage) return ''
  const sentences: string[] = []
  if (assessed?.rasterPages.length) {
    sentences.push(`Page(s) ${assessed.rasterPages.join(', ')} are scanned images in the source and print as images.`)
  }
  if (assessed?.hybridPages.length) {
    sentences.push(`Page(s) ${assessed.hybridPages.join(', ')} combine vector content with images and print partly as images.`)
  }
  if (assessed?.unknownPages.length) {
    sentences.push(
      `Page(s) ${assessed.unknownPages.join(', ')} could not be confirmed as vector or image content (blank, hidden or unverifiable), so no vector claim is made for them.`
    )
  }
  if (!assessed || assessed.uncoveredPageCount > 0 || !assessed.pageListsValid || sentences.length === 0) {
    sentences.push('The check did not confirm vector content on every page.')
  }
  const notVector = Boolean(assessed && (assessed.rasterPages.length || assessed.hybridPages.length))
  sentences.push(notVector ? 'The source is not fully vector.' : 'The source is not verified as fully vector.')
  return ` ${sentences.join(' ')}`
}

/** True when the path is inside the spool folder, which is removed when the action ends. */
async function isInsideFolder(file: string, folder: string): Promise<boolean> {
  try {
    const parent = await realpath(path.dirname(file))
    const root = await realpath(folder)
    const rel = path.relative(root, parent)
    return rel === '' || (!rel.startsWith('..') && !path.isAbsolute(rel))
  } catch {
    return false
  }
}

const STAGED_COPY_CHANGED = 'The prepared PDF changed before publication. Try again.'

/** Fixed text, never a path or file name. */
const PUBLICATION_UNCERTAIN =
  'The save could not be confirmed. A file may now be at the chosen destination, but it was not confirmed to hold the checked PDF, so do not use it. LedgerPDF did not remove anything there. Check that location, then save again under a new name.'

/** Something may be at the destination, so the result must not say that nothing was saved. */
class PublicationUncertainError extends Error {
  constructor() {
    super(PUBLICATION_UNCERTAIN)
    this.name = 'PublicationUncertainError'
  }
}

/** Reads a whole regular file through one handle, without following a link, with that handle's identity. */
function readRegularFile(file: string): { bytes: Buffer; dev: bigint; ino: bigint } {
  const nameBefore = lstatSync(file, { bigint: true })
  if (!nameBefore.isFile()) throw new Error('The PDF copy is not a regular file.')
  const fd = openSync(file, fsConstants.O_RDONLY | (fsConstants.O_NOFOLLOW ?? 0) | (fsConstants.O_NONBLOCK ?? 0))
  try {
    const before = fstatSync(fd, { bigint: true })
    if (!before.isFile() || before.size > BigInt(MAX_SOURCE_BYTES)) {
      throw new Error('The PDF copy exceeds the supported size or is not a regular file.')
    }
    if (!nameIsOpenedFile(nameBefore, before)) throw new Error('The PDF copy changed while it was read.')
    const bytes = readFileSync(fd)
    const after = fstatSync(fd, { bigint: true })
    if (BigInt(bytes.length) !== before.size || after.size !== before.size || after.mtimeNs !== before.mtimeNs) {
      throw new Error('The PDF copy changed while it was read.')
    }
    const nameAfter = lstatSync(file, { bigint: true })
    if (!nameIsOpenedFile(nameAfter, before) || nameAfter.dev !== nameBefore.dev) {
      throw new Error('The PDF copy changed while it was read.')
    }
    return { bytes, dev: before.dev, ino: before.ino }
  } finally {
    closeSync(fd)
  }
}

/** True only when the destination is the very file that was written here and holds exactly the checked bytes. */
function publishedAsChecked(target: string, own: { dev: bigint; ino: bigint }, bytes: Buffer): boolean {
  try {
    const published = readRegularFile(target)
    const entry = lstatSync(target, { bigint: true })
    return (
      published.dev === own.dev &&
      published.ino === own.ino &&
      entry.isFile() &&
      entry.ino === own.ino &&
      published.bytes.equals(bytes)
    )
  } catch {
    return false
  }
}

/**
 * After a link attempt that reported an error: false only when the file written
 * here is confirmed not to be at the destination. A name collision is somebody
 * else's entry unless it is this very file (a link can succeed and still report
 * an error). Anything that cannot be read counts as possibly published.
 */
function mayBePublished(target: string, own: { ino: bigint }, fd: number, collided: boolean): boolean {
  try {
    if (fstatSync(fd).nlink > 1) return true
    return lstatSync(target, { bigint: true }).ino === own.ino || !collided
  } catch (err) {
    return (err as NodeJS.ErrnoException).code !== 'ENOENT'
  }
}

/** Fixed text, never a path or file name. */
const PROTECTION_UNAVAILABLE =
  'The PDF copy could not be protected from changes while it was being saved, so nothing was saved. Choose another folder, then try again.'

/**
 * True when the host enforces Unix permission bits. Read from the host itself:
 * Windows has no user ids, and its folder access is not described by mode bits.
 */
const hasUnixPermissions = (): boolean => typeof process.geteuid === 'function'

/** Changes a mode through an open handle, best effort. */
function trySetMode(fd: number, mode: number): void {
  try {
    fchmodSync(fd, mode)
  } catch {
    // Callers that depend on the new mode check it themselves.
  }
}

/** Closes a handle once the outcome is decided; a failed close must not change that outcome. */
function closeQuietly(fd: number): void {
  try {
    closeSync(fd)
  } catch {
    // Nothing further can be done with the handle.
  }
}

/** True only when the open is really refused for lack of permission. Mode bits alone do not show that. */
function openIsDenied(file: string, flags: number): boolean {
  let fd: number
  try {
    fd = openSync(file, flags | (fsConstants.O_NOFOLLOW ?? 0), 0o600)
  } catch (err) {
    const code = (err as NodeJS.ErrnoException).code
    return code === 'EACCES' || code === 'EPERM'
  }
  closeQuietly(fd)
  return false
}

/** Opens the private folder itself, refusing a link or any folder other than the one that was made. */
function openStageFolder(stage: EditCopyStage): number {
  let fd: number
  try {
    fd = openSync(stage.directory, fsConstants.O_RDONLY | fsConstants.O_DIRECTORY | fsConstants.O_NOFOLLOW)
  } catch {
    throw new Error(PROTECTION_UNAVAILABLE)
  }
  try {
    const info = fstatSync(fd)
    if (info.isDirectory() && info.dev === stage.directoryIdentity.dev && info.ino === stage.directoryIdentity.ino) {
      return fd
    }
  } catch {
    // Refused below.
  }
  closeQuietly(fd)
  throw new Error(PROTECTION_UNAVAILABLE)
}

/**
 * Makes the private file and then its folder non-writable, through their open
 * handles only, and proves both took effect: the modes are read back, and
 * opening the file for writing and adding a file to the folder must both be
 * refused. Any doubt is a refusal. A probe file that could be created stays in
 * the private folder and is removed with it.
 *
 * Root is not bound by permission bits, so the two attempts prove nothing there
 * and are skipped. The modes are still set and checked.
 */
function protectStage(stage: EditCopyStage, folderFd: number, fileFd: number): void {
  let effective = false
  try {
    fchmodSync(fileFd, 0o400)
    fchmodSync(folderFd, 0o500)
    effective =
      (fstatSync(fileFd).mode & 0o222) === 0 &&
      (fstatSync(folderFd).mode & 0o222) === 0 &&
      (process.geteuid?.() === 0 ||
        (openIsDenied(stage.file, fsConstants.O_WRONLY) &&
          openIsDenied(
            path.join(stage.directory, 'write-check'),
            fsConstants.O_WRONLY | fsConstants.O_CREAT | fsConstants.O_EXCL
          )))
  } catch {
    effective = false
  }
  if (!effective) throw new Error(PROTECTION_UNAVAILABLE)
}

/**
 * Publish the checked buffer, not the file the engine read. The buffer is
 * written to a new file in `stage`, a private folder nothing else was told
 * about, and that file is linked into an absent destination name. Runs in one
 * turn with no await.
 *
 * On macOS and other Unix hosts both the file and its folder are non-writable
 * from before the final hash check until after the link. An ordinary write to
 * the file, or a rename, link or removal at its name, therefore fails instead
 * of reaching the destination. If that protection cannot be set and shown to
 * work, nothing is published. The folder is made writable again through the
 * same handle, so cleanup can remove it.
 *
 * Limits. Permission bits do not bind root, or a process of the same user that
 * first changes them back. They also do not stop the private folder itself from
 * being renamed within the destination folder, which has to stay writable. On
 * Windows only the file is marked read-only, best effort, and a swap in that
 * window is detected rather than prevented. The read-back below covers all of
 * these.
 *
 * The hash check before the link is not trusted alone: the destination is then
 * read back, and its identity and every byte must match. If they do not, the
 * destination is left as it is (removing by name could delete an unrelated
 * replacement) and `PublicationUncertainError` is thrown. Any other error means
 * nothing was published. All writes go through the handle that created the
 * file, never through a name that could have become a link.
 */
function publishCheckedBytes(stage: EditCopyStage, target: string, bytes: Buffer, sha256: string): void {
  const folderFd = hasUnixPermissions() ? openStageFolder(stage) : null
  try {
    const fd = openSync(
      stage.file,
      fsConstants.O_RDWR | fsConstants.O_CREAT | fsConstants.O_EXCL | (fsConstants.O_NOFOLLOW ?? 0),
      0o666
    )
    try {
      writeFileSync(fd, bytes)
      const own = fstatSync(fd, { bigint: true })
      let linkAttempted = false
      try {
        if (folderFd === null) trySetMode(fd, 0o400)
        else protectStage(stage, folderFd, fd)
        publishEditCopyStage(stage, target, sha256, () => {
          if (lstatSync(stage.file, { bigint: true }).ino !== own.ino) throw new Error(STAGED_COPY_CHANGED)
          linkAttempted = true
        })
      } catch (err) {
        const collided = /overwrite an existing/i.test((err as Error).message)
        if (linkAttempted && mayBePublished(target, own, fd, collided)) throw new PublicationUncertainError()
        if (collided) throw new Error(OVERWRITE_REFUSAL)
        throw err
      } finally {
        trySetMode(fd, Number(own.mode) & 0o777)
      }
      if (!publishedAsChecked(target, own, bytes)) throw new PublicationUncertainError()
    } finally {
      closeQuietly(fd)
    }
  } finally {
    if (folderFd !== null) {
      // If this fails the folder cannot be removed, and cleanup reports that.
      trySetMode(folderFd, 0o700)
      closeQuietly(folderFd)
    }
  }
}

/** Why a save failed. Operating system errors quote full paths, so only their code is passed on. */
function saveFailureText(err: unknown): string {
  const code = (err as NodeJS.ErrnoException).code
  if (typeof code !== 'string') return (err as Error).message.trim()
  return `The PDF copy could not be written to the chosen destination${/^[A-Z0-9_]+$/.test(code) ? ` (${code})` : ''}.`
}

/** Removes one private staging folder. False when it is not confirmed gone. */
function removeStage(stage: EditCopyStage): boolean {
  try {
    return cleanupEditCopyStage(stage)
  } catch {
    return false
  }
}

/**
 * Generate in a private staging folder beside the destination, verify the
 * actual staged bytes, then publish those same bytes to a NEW name only.
 * Nothing reaches the destination unless the digest and page count match the
 * engine's report, and an existing file or link (including one that appears
 * during verification) is never replaced. The generated bytes are held in
 * memory from before they are first written. The staged file must equal them
 * when it is first read, the engine's report must carry their digest, and they
 * are what is published, from a second private folder. A change to the staged
 * file at any point therefore cannot reach the destination (see
 * `publishCheckedBytes`). Both staging folders are removed whatever happens. A
 * refused publish is final: the unchanged-copy fallback applies only to generation.
 *
 * Before any of that, the prepared PDF is read once and its digest must equal
 * the preflight source digest; generation then consumes those exact bytes from
 * a private source stage, never the prepared file again. A changed source is
 * refused before a destination staging folder exists. The staged result is still
 * hashed and verified on its own, because filter output can differ from the source.
 */
async function captureAndPublish(
  runEngine: Dependencies['runEngine'],
  entry: PendingSpool,
  target: string,
  dpi: number,
  /** Set to the real result of removing the staging folders, on success and on every failure. */
  state: { stageRemoved: boolean }
): Promise<{ captured: VirtualSpoolCaptureResult; assessed: StagedAssessment }> {
  // Early refusal for the common case; the exclusive link below is the real guard.
  if ((await observeFolder(target)).kind !== 'absent') throw new Error(OVERWRITE_REFUSAL)
  if (await isInsideFolder(target, entry.folder)) {
    throw new Error('Choose a destination outside the temporary print folder; nothing was saved.')
  }
  // Nothing exists beside the destination yet, so a changed source leaves no trace there.
  const source = await readPreflightSource(entry.pdf, entry.preflight.source_sha256)
  const stage = createEditCopyStage(target)
  state.stageRemoved = false
  const sourceState = { sourceStageRemoved: true }
  let finalStage: EditCopyStage | null = null
  try {
    // `output` is the one copy that is checked against the engine's report and later published.
    // It comes from the generator, never from the staged file, which could already be another PDF.
    const { captured: generated, output } = await captureVectorPrintSpool(source, stage.file, dpi, entry.pages, sourceState)
    const stagedSha256 = sha256Hex(output)
    if (!readRegularFile(stage.file).bytes.equals(output)) throw new Error(STAGED_COPY_CHANGED)
    const check = await runEngine({ cmd: 'verify_vector_spool', path: stage.file })
    if (!check.ok) throw new Error(check.error ?? 'Vector spool verification failed.')
    const assessed = assessStagedVerification(check.result, stagedSha256, entry.pages)
    // A staged file that changed during verification is still refused outright.
    if (sha256FileSync(stage.file) !== stagedSha256) throw new Error(STAGED_COPY_CHANGED)
    finalStage = createEditCopyStage(target)
    if (
      finalStage.parent !== stage.parent ||
      finalStage.parentIdentity.dev !== stage.parentIdentity.dev ||
      finalStage.parentIdentity.ino !== stage.parentIdentity.ino
    ) {
      throw new Error('The destination folder changed while preparing this copy. Try again.')
    }
    publishCheckedBytes(finalStage, target, output, stagedSha256)
    return { captured: { ...generated, spoolPath: target }, assessed }
  } finally {
    // Every removal is attempted, whatever the others report.
    const finalRemoved = finalStage === null || removeStage(finalStage)
    const draftRemoved = removeStage(stage)
    state.stageRemoved = finalRemoved && draftRemoved && sourceState.sourceStageRemoved
  }
}

/**
 * Two-phase honest vector print workflow (DP-02):
 *   1. `print:preflight_prepare` exports a flattened vector PDF into a tracked
 *      0700 temp dir, runs `print_preflight`, and returns `{ spoolId, pages, preflight }`
 *      BEFORE any viewer handoff or virtual spool write.
 *   2. `print:execute` acts on the user's explicit choice:
 *        - `cancel`          -> deletes temp dir immediately; `outcome: 'cancelled'`
 *        - `virtual_capture` -> generates a PDF in a private staging folder (the DPI is
 *                               a request, not a measured resolution), verifies the staged
 *                               bytes (digest and page count against the engine report),
 *                               and only then links a private copy of those same bytes into a
 *                               NEW destination name and reads it back before reporting
 *                               success. An existing file or link is never replaced. If the
 *                               saved file cannot be confirmed the outcome is `failed` and the
 *                               reason says a file may be there. Deletes the temp
 *                               dir; `outcome: 'virtual_captured'`, with `vectorMode` true
 *                               only when the report lists every page once as having vector
 *                               text or paths and none as only an image (images may still be
 *                               present; mixed or scanned copies are saved and described as such).
 *                               The prepared PDF must first still match the preflight source
 *                               digest, and generation uses those exact checked bytes.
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
 *                               is true only when the report confirms visible vector content on
 *                               every page, with no scanned, hybrid or unknown (blank, hidden or
 *                               unverifiable) page (not a claim about device output), and `printed` only after the dialog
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
        vectorMode: false,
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
            vectorMode: false,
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
            vectorMode: false,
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
            vectorMode: false,
            cleanedUp,
            reason: 'Virtual spool save cancelled.'
          }
        }
        target = path.resolve(picked.filePath)
      }

      let captureResult: PrintExecuteResult
      // No staging folder exists until captureAndPublish makes one.
      const stageState = { stageRemoved: true }
      try {
        const { captured, assessed } = await captureAndPublish(runEngine, entry, target, dpi, stageState)
        captureResult = {
          ...base,
          outcome: 'virtual_captured',
          viewerHandoff: false,
          // True only when the report lists every page once as having vector text or paths and none as only an image.
          // Images may still be present on those pages.
          vectorMode: assessed.vectorOnEveryPage,
          virtualCapture: captured,
          spoolVerification: assessed.verification,
          cleanedUp: false,
          reason: describeCapture(captured, assessed, entry.pages)
        }
      } catch (err) {
        // Publication is the last step, so an error here means no output was saved,
        // except when the publication itself could not be confirmed. That is said as it is.
        const why = saveFailureText(err)
        const settled = err instanceof PublicationUncertainError || /nothing was saved/i.test(why)
        captureResult = {
          ...base,
          outcome: 'failed',
          viewerHandoff: false,
          vectorMode: false,
          cleanedUp: false,
          reason: settled ? why : `${why}${/[.!?]$/.test(why) ? '' : '.'} Nothing was saved.`
        }
      }
      // cleanedUp reports the real removals (spool folder and staging folder), never an assumption.
      const spoolRemoved = await disposeSpool(spoolId)
      return { ...captureResult, cleanedUp: spoolRemoved && stageState.stageRemoved }
    }

    // action === 'system_viewer' | 'system_print' -> hand the exact verified spool PDF to the OS print dialog.
    // Nothing is rasterized here. vectorMode is only ever true when the verification report confirms every page as vector.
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
        // An empty scanned-page list is not proof of vector: a blank, hidden-content or hybrid page
        // is in no other list. vectorMode needs the report to confirm every page as vector.
        const rasterNote = describeSourceNote(verified.assessed)
        if (result.status === 'submitted') {
          return {
            ...base,
            printed: true,
            outcome: 'printed',
            viewerHandoff: false,
            vectorMode: verified.assessed?.vectorOnEveryPage === true,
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
    /** Null when the report cannot be read as a page classification; the print still proceeds, with no vector claim. */
    assessed: StagedAssessment | null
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
    let assessed: StagedAssessment | null = null
    try {
      assessed = assessStagedVerification(verification, sha256, entry.pages)
    } catch {
      assessed = null
    }
    return { sha256, verification, assessed }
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
