import { createHash, randomUUID } from 'node:crypto'
import { createReadStream, realpathSync } from 'node:fs'
import { realpath, stat } from 'node:fs/promises'
import path from 'node:path'
import { ipcMain, type Dialog, type IpcMainInvokeEvent, type WebContents } from 'electron'
import { fontDetailsMatch, IMAGE_MOVE_AFTER, IMAGE_MOVE_BEFORE, IMAGE_RESIZE_AFTER, IMAGE_RESIZE_BEFORE,
  imageMoveProblem, imageResizeProblem, isPageRect, movedRectMatches, resizedRectMatches,
  originalDigitDetailsMatch, type EditFontStrategy } from '../shared/edit-copy'
import type { EditCopyContinued, EditCopyEdit, EditCopyOriginalRequest, EditCopyOriginalSelection,
  EditCopyPreview, EditCopyRecordedOrigin, EditCopySaved, EditCopyTargets, ImageCopyEdit, ImageCopyMoveEdit,
  ImageCopyMovePreview, ImageCopyReplaceEdit, ImageCopyReplacePreview, ImageCopyReplacement,
  ImageCopyResizeEdit, ImageCopyResizePreview, ImageCopyTargets } from '../shared/edit-copy'
import { isEditCopyStagePath, sha256FileSync } from '../mcp/edit-copy-file'

const MAX_ORIGINAL_BYTES = 128 * 1024 * 1024

interface PickedFile { chosen: string; canonical: string; dev: number; ino: number }
interface ReplacementSelection extends PickedFile { id: string; sha256: string }
/** The exact file this selection just saved. `id` is the only thing the renderer ever holds. */
interface ProducedCopy extends PickedFile { id: string; sha256: string }
/** Replacement, move and resize pins are distinct kinds, so none can authorize another's Save. */
type PreviewPin =
  | { kind: 'text'; previewId: string; edit: EditCopyEdit }
  | { kind: 'image'; previewId: string; edit: ImageCopyReplaceEdit }
  | { kind: 'image-move'; previewId: string; edit: ImageCopyMoveEdit;
      rect: ImageCopyMovePreview['rect']; movedRect: ImageCopyMovePreview['movedRect'] }
  | { kind: 'image-resize'; previewId: string; edit: ImageCopyResizeEdit;
      rect: ImageCopyResizePreview['rect']; resizedRect: ImageCopyResizePreview['resizedRect'] }

interface SourceSelection extends PickedFile {
  id: string
  preview?: PreviewPin
  previewGeneration: number
  replacement?: ReplacementSelection
  saving?: boolean
  /** Set on a continued copy or a validated replacement PDF: every read must see this digest. */
  pinnedSha256?: string
  produced?: ProducedCopy
}

const STALE_COPY = 'That saved copy is no longer the latest result in this window. Choose the PDF again to edit it.'
const MISSING_COPY = 'The saved copy is missing. Nothing was changed. Choose the PDF again if it was moved.'
const CHANGED_COPY = 'The saved copy changed after it was saved. Nothing was changed. Choose the PDF again to edit it.'
const PINNED_COPY = 'The saved copy changed. Continue from the saved copy again or choose the PDF again.'

/** Development-only list of save destinations, used in order. A JSON array of absolute, distinct paths. */
function scriptedSaveList(raw: string): string[] {
  let parsed: unknown
  try { parsed = JSON.parse(raw) } catch { parsed = null }
  if (!Array.isArray(parsed) || parsed.length < 1 || parsed.length > 8 ||
      !parsed.every(item => typeof item === 'string' && item && !item.includes('\0') && path.isAbsolute(item)) ||
      new Set(parsed.map(item => path.resolve(item as string))).size !== parsed.length) {
    throw new Error('Scripted save destinations must be 1 to 8 distinct absolute paths in a JSON array.')
  }
  return parsed.map(item => path.resolve(item as string))
}

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  defaultDir: () => Promise<string | undefined>
  hiddenDevTest: boolean
  /**
   * Main-process grant check for a binder page's original file. It must accept
   * only a path the person opened in this session (never an agent-pushed one),
   * confirm it still resolves to the granted file, and return that canonical path.
   * Without it the binder-page action refuses and manual choosing is unaffected.
   */
  authorizeOriginal?: (path: string) => string
  /** The open binder's private de-marked sibling, held by the main process. */
  isActiveWorkingCopy?: (canonical: string) => boolean
}

const ORIGINAL_UNAVAILABLE = 'This binder page has no verified original PDF. Choose the PDF yourself.'

/**
 * The Edit a copy boundary for a binder page's original. `authorize` keeps its existing
 * semantics (shared Binder Find check, grant spelling from the open-time realpath) and
 * still decides whether this exact path may be used at all. Its result may be spelled
 * differently from the native identity of the file (Windows 8.3 short names, an aliased
 * temp folder). Once it has authorized the path, return the native canonical path of
 * that same file, the spelling every native picked-file check uses, and refuse if the
 * granted spelling names any other file. Both the first authorization and the regrant
 * after the engine read go through here.
 */
export function authorizeNativeOriginal(
  chosen: string, authorize: (path: string) => string,
  native: (path: string) => string = realpathSync.native
): string {
  const granted = authorize(chosen)
  const canonical = native(chosen)
  if (native(granted) !== canonical) throw new Error('refused: opened source path has changed')
  return canonical
}

function originalRequest(raw: unknown): EditCopyOriginalRequest {
  if (typeof raw !== 'object' || !raw) throw new Error(ORIGINAL_UNAVAILABLE)
  const { path: file, sha256, pageCount, sourceIndex } = raw as Partial<EditCopyOriginalRequest>
  if (typeof file !== 'string' || !file || file.length > 4096 || file.includes('\0') || !path.isAbsolute(file) ||
      typeof sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(sha256) ||
      typeof pageCount !== 'number' || !Number.isSafeInteger(pageCount) || pageCount < 1 ||
      typeof sourceIndex !== 'number' || !Number.isSafeInteger(sourceIndex) || sourceIndex < 0 || sourceIndex >= pageCount)
    throw new Error(ORIGINAL_UNAVAILABLE)
  return { path: file, sha256, pageCount, sourceIndex }
}

const NO_RECORDED_ORIGIN = 'This binder page has no usable recorded original, so its page cannot be matched automatically. Choose the PDF yourself.'

function recordedOrigin(raw: unknown): EditCopyRecordedOrigin {
  if (typeof raw !== 'object' || !raw) throw new Error(NO_RECORDED_ORIGIN)
  const { sha256, sourceIndex } = raw as Partial<EditCopyRecordedOrigin>
  if (typeof sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(sha256) ||
      typeof sourceIndex !== 'number' || !Number.isSafeInteger(sourceIndex) || sourceIndex < 0)
    throw new Error(NO_RECORDED_ORIGIN)
  return { sha256, sourceIndex }
}

function revision(hash: unknown): string {
  if (typeof hash !== 'string' || !/^[0-9a-f]{64}$/.test(hash)) throw new Error('Open the current PDF revision again.')
  return hash
}

function nonnegative(value: unknown): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) throw new Error('Invalid page or result position.')
  return value
}

function chosenFont(value: unknown): EditFontStrategy | undefined {
  if (value === undefined || value === 'substitute-vera') return value
  throw new Error('Choose an available replacement font.')
}

function editFields(raw: unknown): EditCopyEdit {
  if (typeof raw !== 'object' || !raw) throw new Error('Select a text run to edit.')
  const { expectedSha256, pageIndex, targetId, operation, replacement, fontStrategy } = raw as EditCopyEdit
  if (typeof targetId !== 'string' || !targetId || targetId.length > 256)
    throw new Error('Choose a current text run.')
  const target = { expectedSha256: revision(expectedSha256), pageIndex: nonnegative(pageIndex), targetId }
  const strategy = chosenFont(fontStrategy)
  if (operation === 'remove' && strategy) throw new Error('Font substitution is available only for replacement.')
  if (operation === 'remove' && !('replacement' in raw)) return { ...target, operation }
  if ((operation !== undefined && operation !== 'replace') ||
      typeof replacement !== 'string' || !replacement.trim() || Array.from(replacement).length > 160) {
    throw new Error('Choose a text run and enter replacement text.')
  }
  // Keep only the data fields. Paths, operation names and attribution are owned by main.
  return { ...target, replacement, ...(strategy && { fontStrategy: strategy }) }
}

/**
 * Fields that make a request a move or a resize. Any of them on a request makes it one of those
 * operations or a refusal, so a replacement never carries them.
 */
const OPERATION_ONLY_FIELDS = ['operation', 'dxPt', 'dyPt', 'scalePct']
/** The complete set of fields a move may carry. Everything else (a PNG, a path, an actor) refuses. */
const MOVE_FIELDS = new Set(['expectedSha256', 'pageIndex', 'targetId', 'operation', 'dxPt', 'dyPt'])
const MIXED_MOVE = 'A move uses only the selected image use and two distances. ' +
  'It cannot be combined with a replacement PNG, a file path or other fields. Nothing was changed.'
/** The complete set of fields a resize may carry. Distances, a PNG, a path or an actor refuse. */
const RESIZE_FIELDS = new Set(['expectedSha256', 'pageIndex', 'targetId', 'operation', 'scalePct'])
const MIXED_RESIZE = 'A resize uses only the selected image use and one percentage. ' +
  'It cannot be combined with move distances, a replacement PNG, a file path or other fields. Nothing was changed.'

function imageFields(raw: unknown): ImageCopyEdit {
  if (typeof raw !== 'object' || !raw || Array.isArray(raw)) throw new Error('Select an image use and a replacement PNG.')
  if (Object.keys(raw).some(key => OPERATION_ONLY_FIELDS.includes(key))) {
    const fields = raw as Record<string, unknown>
    if (fields.operation === 'resize') return resizeFields(fields)
    return moveFields(fields)
  }
  const { expectedSha256, pageIndex, targetId, replacementId, expectedReplacementSha256 } = raw as ImageCopyReplaceEdit
  if (typeof targetId !== 'string' || !targetId || targetId.length > 256 ||
      typeof replacementId !== 'string' || !replacementId || replacementId.length > 256) {
    throw new Error('Select an image use and a replacement PNG.')
  }
  return { expectedSha256: revision(expectedSha256), pageIndex: nonnegative(pageIndex),
    targetId, replacementId, expectedReplacementSha256: revision(expectedReplacementSha256) }
}

/** A move is opt-in and exact: operation 'move', both distances, and nothing a replacement would carry. */
function moveFields(raw: Record<string, unknown>): ImageCopyMoveEdit {
  if (raw.operation !== 'move')
    throw new Error('Choose Replace image, Move image or Resize image. No other image operation is available.')
  if (Object.keys(raw).some(key => !MOVE_FIELDS.has(key))) throw new Error(MIXED_MOVE)
  const { expectedSha256, pageIndex, targetId, dxPt, dyPt } = raw
  if (typeof targetId !== 'string' || !targetId || targetId.length > 256)
    throw new Error('Select an image use to move.')
  const problem = imageMoveProblem(dxPt, dyPt)
  if (problem) throw new Error(problem)
  // Adding zero turns a negative zero into zero, so the engine sees one spelling.
  return { expectedSha256: revision(expectedSha256), pageIndex: nonnegative(pageIndex), targetId,
    operation: 'move', dxPt: (dxPt as number) + 0, dyPt: (dyPt as number) + 0 }
}

/** A resize is opt-in and exact: operation 'resize', one whole percentage, and nothing else. */
function resizeFields(raw: Record<string, unknown>): ImageCopyResizeEdit {
  if (raw.operation !== 'resize')
    throw new Error('Choose Replace image, Move image or Resize image. No other image operation is available.')
  if (Object.keys(raw).some(key => !RESIZE_FIELDS.has(key))) throw new Error(MIXED_RESIZE)
  const { expectedSha256, pageIndex, targetId, scalePct } = raw
  if (typeof targetId !== 'string' || !targetId || targetId.length > 256)
    throw new Error('Select an image use to resize.')
  const problem = imageResizeProblem(scalePct)
  if (problem) throw new Error(problem)
  return { expectedSha256: revision(expectedSha256), pageIndex: nonnegative(pageIndex), targetId,
    operation: 'resize', scalePct: scalePct as number }
}

function sameTextEdit(a: EditCopyEdit, b: EditCopyEdit): boolean {
  return a.expectedSha256 === b.expectedSha256 && a.pageIndex === b.pageIndex &&
    a.targetId === b.targetId && a.operation === b.operation && a.replacement === b.replacement &&
    a.fontStrategy === b.fontStrategy
}

function sameImageEdit(a: ImageCopyReplaceEdit, b: ImageCopyReplaceEdit): boolean {
  return a.expectedSha256 === b.expectedSha256 && a.pageIndex === b.pageIndex &&
    a.targetId === b.targetId && a.replacementId === b.replacementId &&
    a.expectedReplacementSha256 === b.expectedReplacementSha256
}

function sameMoveEdit(a: ImageCopyMoveEdit, b: ImageCopyMoveEdit): boolean {
  return a.operation === 'move' && b.operation === 'move' && a.expectedSha256 === b.expectedSha256 &&
    a.pageIndex === b.pageIndex && a.targetId === b.targetId && a.dxPt === b.dxPt && a.dyPt === b.dyPt
}

function sameResizeEdit(a: ImageCopyResizeEdit, b: ImageCopyResizeEdit): boolean {
  return a.operation === 'resize' && b.operation === 'resize' && a.expectedSha256 === b.expectedSha256 &&
    a.pageIndex === b.pageIndex && a.targetId === b.targetId && a.scalePct === b.scalePct
}

/**
 * A move or resize refusal that means the source PDF, or the chosen image use in it, changed.
 * Only a changed subject counts, so a specific refusal that merely ends "Nothing was changed."
 * (or "The original PDF was not changed.") keeps its own guidance.
 */
const SOURCE_CHANGED =
  /\b(?:PDF|source|file|document|target|occurrence)\s+(?:has\s+been\s+|has\s+|was\s+)?changed\b|sha.?256|fingerprint|revision/i

function sameRect(a: readonly number[], b: readonly number[]): boolean {
  return a.length === b.length && a.every((value, index) => value === b[index])
}

/**
 * Main's own check of an engine move result: the exact request, the move-only labels, no
 * replacement digest and a destination that is the original shifted as asked. Images are
 * required only when main asked for them.
 */
function moveResultMatches(result: unknown, edit: ImageCopyMoveEdit, images: boolean): result is ImageCopyMovePreview {
  if (typeof result !== 'object' || !result) return false
  const value = result as Partial<ImageCopyMovePreview> & Record<string, unknown>
  return value.operation === 'move' && value.sha256 === edit.expectedSha256 &&
    value.pageIndex === edit.pageIndex && value.targetId === edit.targetId &&
    value.dxPt === edit.dxPt && value.dyPt === edit.dyPt &&
    value.before === IMAGE_MOVE_BEFORE && value.after === IMAGE_MOVE_AFTER &&
    !('replacementSha256' in value) && !('replacementPath' in value) &&
    typeof value.previewId === 'string' && value.previewId.length > 0 && value.previewId.length <= 256 &&
    typeof value.affectedLinks === 'number' && Number.isSafeInteger(value.affectedLinks) && value.affectedLinks >= 0 &&
    isPageRect(value.rect) && movedRectMatches(value.rect, value.movedRect, edit.dxPt, edit.dyPt) &&
    (!images || (typeof value.beforeImage === 'string' && value.beforeImage.length > 0 &&
      typeof value.afterImage === 'string' && value.afterImage.length > 0))
}

/**
 * Main's own check of an engine resize result: the exact request and percentage, the
 * resize-only labels, no move distances, destination or replacement digest, and a resized
 * area that is the original scaled uniformly about the same center. Images are required only
 * when main asked for them.
 */
function resizeResultMatches(result: unknown, edit: ImageCopyResizeEdit, images: boolean): result is ImageCopyResizePreview {
  if (typeof result !== 'object' || !result) return false
  const value = result as Partial<ImageCopyResizePreview> & Record<string, unknown>
  return value.operation === 'resize' && value.sha256 === edit.expectedSha256 &&
    value.pageIndex === edit.pageIndex && value.targetId === edit.targetId &&
    value.scalePct === edit.scalePct &&
    value.before === IMAGE_RESIZE_BEFORE && value.after === IMAGE_RESIZE_AFTER &&
    !['replacementSha256', 'replacementPath', 'replacementId', 'expectedReplacementSha256',
      'dxPt', 'dyPt', 'movedRect'].some(key => key in value) &&
    typeof value.previewId === 'string' && value.previewId.length > 0 && value.previewId.length <= 256 &&
    typeof value.affectedLinks === 'number' && Number.isSafeInteger(value.affectedLinks) && value.affectedLinks >= 0 &&
    isPageRect(value.rect) && isPageRect(value.resizedRect) &&
    resizedRectMatches(value.rect, value.resizedRect, edit.scalePct) &&
    (!images || (typeof value.beforeImage === 'string' && value.beforeImage.length > 0 &&
      typeof value.afterImage === 'string' && value.afterImage.length > 0))
}

async function pickedFile(chosen: string): Promise<PickedFile> {
  const canonical = await realpath(chosen)
  const info = await stat(chosen)
  if (!info.isFile()) throw new Error('Choose a regular file again.')
  return { chosen, canonical, dev: info.dev, ino: info.ino }
}

async function stillPicked(file: PickedFile): Promise<boolean> {
  try {
    const current = await pickedFile(file.chosen)
    return current.canonical === file.canonical && current.dev === file.dev && current.ino === file.ino
  } catch { return false }
}

async function pngSha256(file: PickedFile): Promise<string> {
  const info = await stat(file.chosen)
  if (!info.isFile() || info.size < 1 || info.size > 16 * 1024 * 1024)
    throw new Error('Choose a PNG smaller than 16 MiB.')
  const digest = createHash('sha256')
  for await (const chunk of createReadStream(file.chosen)) digest.update(chunk)
  if (!await stillPicked(file)) throw new Error('The selected PNG changed. Choose it again.')
  return digest.digest('hex')
}

async function fileSha256(file: PickedFile): Promise<string> {
  const digest = createHash('sha256')
  for await (const chunk of createReadStream(file.chosen)) digest.update(chunk)
  if (!await stillPicked(file)) throw new Error('changed')
  return digest.digest('hex')
}

/** Re-prove, at the moment of use, that the saved copy is the very file and bytes main recorded. */
async function verifiedCopy(produced: ProducedCopy): Promise<PickedFile> {
  let current: PickedFile
  try { current = await pickedFile(produced.chosen) }
  catch { throw new Error(MISSING_COPY) }
  if (current.canonical !== produced.canonical || current.dev !== produced.dev || current.ino !== produced.ino)
    throw new Error(CHANGED_COPY)
  let digest: string
  try { digest = await fileSha256(current) } catch { throw new Error(CHANGED_COPY) }
  if (digest !== produced.sha256) throw new Error(CHANGED_COPY)
  return current
}

/** A continued selection reads one digest only. The renderer may repeat it, never choose another. */
function boundDigest(source: SourceSelection, hash: unknown): string | undefined {
  const given = hash === undefined ? undefined : revision(hash)
  if (!source.pinnedSha256) return given
  if (given !== undefined && given !== source.pinnedSha256) throw new Error(PINNED_COPY)
  return source.pinnedSha256
}

function assertPinned(source: SourceSelection, hash: string): void {
  if (source.pinnedSha256 && hash !== source.pinnedSha256) throw new Error(PINNED_COPY)
}

/** Separate from binder import and Save As grants. The original binder stays open. */
export function registerEditCopyIpc({ assertTrusted, runEngine, dialog, defaultDir, hiddenDevTest,
  authorizeOriginal, isActiveWorkingCopy }: Dependencies): void {
  const selections = new WeakMap<WebContents, SourceSelection>()
  let scriptedSaves: { raw: string; paths: string[]; used: number } | null = null
  /** Latest source choice per window, so a slow earlier choice cannot replace a later one. */
  const choices = new WeakMap<WebContents, number>()
  const filters = [{ name: 'PDF document', extensions: ['pdf'] }]
  const pngFilters = [{ name: 'PNG image', extensions: ['png'] }]

  async function pickPdf(title: string, variable: string): Promise<string | null> {
    if (hiddenDevTest && process.env[variable]) return path.resolve(process.env[variable]!)
    const chosen = await dialog.showOpenDialog({ title, defaultPath: await defaultDir(), properties: ['openFile'], filters })
    return chosen.canceled || !chosen.filePaths[0] ? null : path.resolve(chosen.filePaths[0])
  }

  /** Hidden development runs only. Additive: with the variable unset, the single-path variables apply. */
  function nextScriptedSave(): string | null {
    const raw = hiddenDevTest ? process.env.WPT_DEV_EDIT_COPY_SAVE_SEQUENCE : undefined
    if (!raw) return null
    if (!scriptedSaves || scriptedSaves.raw !== raw) scriptedSaves = { raw, paths: scriptedSaveList(raw), used: 0 }
    const next = scriptedSaves.paths[scriptedSaves.used++]
    if (!next) throw new Error('The scripted save destinations are used up.')
    return next
  }

  async function newDestination(source: SourceSelection, restoring: boolean, image = false): Promise<string | null> {
    const { dir, name } = path.parse(source.chosen)
    if (!restoring) {
      const listed = nextScriptedSave()
      if (listed) return listed
    }
    const scripted = hiddenDevTest && process.env[restoring ? 'WPT_DEV_EDIT_COPY_RESTORE'
      : image ? 'WPT_DEV_IMAGE_COPY_SAVE' : 'WPT_DEV_EDIT_COPY_SAVE']
    if (scripted) return path.resolve(scripted)
    const chosen = await dialog.showSaveDialog({
      title: restoring ? 'Save a new copy of the verified parent PDF' : 'Save edited PDF as a new file',
      defaultPath: path.join(dir, name + (restoring ? ' - restored.pdf' : ' - edited.pdf')), filters
    })
    return chosen.canceled || !chosen.filePath ? null : path.resolve(chosen.filePath)
  }

  async function sourceFor(event: IpcMainInvokeEvent, id: unknown): Promise<SourceSelection> {
    assertTrusted(event)
    const source = selections.get(event.sender)
    if (!source || id !== source.id || !await stillPicked(source) || selections.get(event.sender) !== source) {
      throw new Error('Select the saved PDF again.')
    }
    return source
  }

  async function engine<T>(command: object): Promise<T> {
    const response = await runEngine(command)
    if (!response.ok || !response.result) throw new Error(response.error || 'Could not edit this PDF.')
    return response.result as T
  }

  async function imageEngine<T>(command: object): Promise<T> {
    let response: Awaited<ReturnType<typeof runEngine>>
    try { response = await runEngine(command) }
    catch { throw new Error('The image edit could not be completed. The original PDF was not changed.') }
    if (response.ok && response.result) return response.result as T
    const reason = response.error ?? ''
    if (/changed|sha.?256|fingerprint|revision/i.test(reason))
      throw new Error('The PDF or replacement PNG changed. Choose the file again.')
    if (/destination already exists|choose a new filename/i.test(reason))
      throw new Error('That destination already exists. Choose a new PDF filename.')
    if (/folder that supports safely creating/i.test(reason))
      throw new Error('Choose a folder that can create a new PDF without replacing an existing file.')
    if (/aspect ratio/i.test(reason))
      throw new Error('The replacement PNG must match the selected image’s aspect ratio.')
    if (/opaque 8-bit RGB|actual 8-bit RGB PNG|transparent|transparency|alpha/i.test(reason))
      throw new Error('Choose an opaque 8-bit RGB PNG without transparent pixels.')
    if (/target|image use|not found|ambiguous/i.test(reason))
      throw new Error('That image use is unavailable. Load the page again.')
    if (/unsupported|png|format|size|16 MiB/i.test(reason))
      throw new Error('This PNG cannot replace the selected image use. Choose a valid PNG smaller than 16 MiB.')
    throw new Error('The image edit could not be completed. The original PDF was not changed.')
  }

  /**
   * Engine calls for a move. Refusals become a plain explanation of what blocked the move; the
   * engine's own text never reaches the renderer, so no path or internal detail can leak.
   */
  async function moveEngine(command: object): Promise<unknown> {
    let response: Awaited<ReturnType<typeof runEngine>>
    try { response = await runEngine(command) }
    catch { throw new Error('The image move could not be completed. The original PDF was not changed.') }
    if (response.ok && response.result) return response.result
    const reason = response.error ?? ''
    if (/preview changed|preview the image/i.test(reason))
      throw new Error('The preview changed. Preview the image move again.')
    if (SOURCE_CHANGED.test(reason))
      throw new Error('The PDF changed. Choose the file again.')
    if (/destination already exists|choose a new filename/i.test(reason))
      throw new Error('That destination already exists. Choose a new PDF filename.')
    if (/folder that supports safely creating/i.test(reason))
      throw new Error('Choose a folder that can create a new PDF without replacing an existing file.')
    if (/rotat|user ?unit|upright/i.test(reason))
      throw new Error('Images can be moved only on upright pages that use default PDF units. This page is not supported. Nothing was changed.')
    if (/annotation|link|comment|widget|form field/i.test(reason))
      throw new Error('A link, comment or form field touches this image or its new position, so it cannot be moved. Nothing was changed.')
    if (/did not visibly change the page/i.test(reason))
      throw new Error('The image would look unchanged. Try a larger distance. Nothing was changed.')
    if (/outside|leave the visible page|page edge|off the page|beyond the page|inside the (visible )?page|crop ?box|media ?box/i.test(reason))
      throw new Error('The moved image must stay fully inside the visible page. Try a smaller distance. Nothing was changed.')
    if (/blank|cover|obscur|expos|overlap|underneath|beneath|behind|later drawing|occlu/i.test(reason))
      throw new Error('The new position must be blank, and moving the image must not hide or reveal anything else on the page. ' +
        'Try a different distance. Nothing was changed.')
    if (/isolated|simple|q cm do q|transform|matrix|clip|form xobject|nested|skew|shear|inline|soft ?mask|smask|graphics state/i.test(reason))
      throw new Error('This image is not drawn as a simple, isolated placement, so it cannot be moved safely. Nothing was changed.')
    if (/dxPt|dyPt|distance|offset|decimal|1440|points/i.test(reason))
      throw new Error('Enter move distances of at most 1440 points with up to two decimals, not both zero.')
    if (/target|image use|not found|ambiguous|occurrence/i.test(reason))
      throw new Error('That image use is unavailable. Load the page again.')
    if (/unsupported|not supported|encrypt|signature|signed/i.test(reason))
      throw new Error('This PDF or image use is not supported for moving. Nothing was changed.')
    throw new Error('The image move could not be completed. The original PDF was not changed.')
  }

  /**
   * Engine calls for a resize, kept apart from moves. Refusals become a plain explanation of
   * what blocked the resize; the engine's own text never reaches the renderer.
   */
  async function resizeEngine(command: object): Promise<unknown> {
    let response: Awaited<ReturnType<typeof runEngine>>
    try { response = await runEngine(command) }
    catch { throw new Error('The image resize could not be completed. The original PDF was not changed.') }
    if (response.ok && response.result) return response.result
    const reason = response.error ?? ''
    if (/preview changed|preview the image/i.test(reason))
      throw new Error('The preview changed. Preview the image resize again.')
    if (SOURCE_CHANGED.test(reason))
      throw new Error('The PDF changed. Choose the file again.')
    if (/destination already exists|choose a new filename/i.test(reason))
      throw new Error('That destination already exists. Choose a new PDF filename.')
    if (/folder that supports safely creating/i.test(reason))
      throw new Error('Choose a folder that can create a new PDF without replacing an existing file.')
    if (/rotat|user ?unit|upright/i.test(reason))
      throw new Error('Images can be resized only on upright pages that use default PDF units. This page is not supported. Nothing was changed.')
    if (/annotation|link|comment|widget|form field/i.test(reason))
      throw new Error('A link, comment or form field touches this image or its new size, so it cannot be resized. Nothing was changed.')
    if (/did not visibly change the page/i.test(reason))
      throw new Error('The image would look unchanged. Try a larger change in size. Nothing was changed.')
    if (/outside|leave the visible page|page edge|off the page|beyond the page|inside the (visible )?page|crop ?box|media ?box/i.test(reason))
      throw new Error('The resized image must stay fully inside the visible page. Try a smaller size. Nothing was changed.')
    if (/blank|cover|obscur|expos|overlap|underneath|beneath|behind|later drawing|occlu/i.test(reason))
      throw new Error('The area the resized image covers must be blank, and resizing must not hide or reveal anything else on the page. ' +
        'Try a different size. Nothing was changed.')
    if (/isolated|simple|q cm do q|transform|matrix|clip|form xobject|nested|skew|shear|inline|soft ?mask|smask|graphics state/i.test(reason))
      throw new Error('This image is not drawn as a simple, isolated placement, so it cannot be resized safely. Nothing was changed.')
    if (/scalePct|percent|whole number|integer|10 to 400|10\.\.400/i.test(reason))
      throw new Error('Enter a whole percentage from 10 to 400, other than 100.')
    if (/target|image use|not found|ambiguous|occurrence/i.test(reason))
      throw new Error('That image use is unavailable. Load the page again.')
    if (/unsupported|not supported|encrypt|signature|signed/i.test(reason))
      throw new Error('This PDF or image use is not supported for resizing. Nothing was changed.')
    throw new Error('The image resize could not be completed. The original PDF was not changed.')
  }

  async function replacementFor(source: SourceSelection, raw: ImageCopyReplaceEdit): Promise<ReplacementSelection> {
    const replacement = source.replacement
    if (!replacement || raw.replacementId !== replacement.id || raw.expectedReplacementSha256 !== replacement.sha256)
      throw new Error('The selected PNG changed. Choose it again.')
    try {
      if (!await stillPicked(replacement) || await pngSha256(replacement) !== replacement.sha256)
        throw new Error('changed')
    } catch { throw new Error('The selected PNG changed. Choose it again.') }
    return replacement
  }

  /**
   * Record the file this selection just wrote, from main's own path and a digest main computed
   * itself and the engine agreed with. A newer save, or a failure to verify, supersedes any
   * earlier handle. Never throws: the save already succeeded.
   */
  async function remember(source: SourceSelection, output: string, engineSha256: unknown): Promise<string | undefined> {
    delete source.produced
    try {
      if (typeof engineSha256 !== 'string' || !/^[0-9a-f]{64}$/.test(engineSha256)) return undefined
      const picked = await pickedFile(output)
      if (await fileSha256(picked) !== engineSha256) return undefined
      const produced: ProducedCopy = { id: randomUUID(), ...picked, sha256: engineSha256 }
      source.produced = produced
      return produced.id
    } catch { return undefined }
  }

  ipcMain.handle('editCopy:open', async (event, mode: unknown = 'text') => {
    const previous = selections.get(event.sender)
    assertTrusted(event)
    if (selections.get(event.sender)?.saving) throw new Error('Finish saving the current copy first.')
    const choice = (choices.get(event.sender) ?? 0) + 1
    choices.set(event.sender, choice)
    const repick = hiddenDevTest && selections.has(event.sender) && process.env.WPT_DEV_EDIT_COPY_REPICK
    if (repick === 'cancel') return null
    const chosen = repick ? path.resolve(repick) :
      await pickPdf('Choose a saved PDF to edit as a copy', 'WPT_DEV_EDIT_COPY_SOURCE')
    if (!chosen) return null
    assertTrusted(event)
    if (selections.get(event.sender)?.saving) throw new Error('Finish saving the current copy first.')
    if (choices.get(event.sender) !== choice) throw new Error('The PDF selection changed. Choose it again.')
    let picked: PickedFile
    try { picked = await pickedFile(chosen) }
    catch { throw new Error('Choose a saved PDF that is still available.') }
    if (choices.get(event.sender) !== choice) throw new Error('The PDF selection changed. Choose it again.')
    // Leave an existing choice usable until the engine can actually read the new PDF.
    const source: SourceSelection = { id: randomUUID(), ...picked, previewGeneration: 0 }
    // Only protect a reviewed edit. Ordinary first picks and unreviewed switches
    // keep the normal lazy read. Probe the active editor without rendering twice.
    if (previous?.preview) {
      const args = { path: picked.canonical, pageIndex: 0, targetOffset: 0, targetLimit: 1, includePageImage: false }
      const result = mode === 'image'
        ? await imageEngine<ImageCopyTargets>({ cmd: 'image_copy_targets', ...args })
        : await engine<EditCopyTargets>({ cmd: 'edit_copy_targets', ...args })
      source.pinnedSha256 = revision(result.sha256)
      if (await fileSha256(picked) !== source.pinnedSha256)
        throw new Error('The PDF changed. Choose it again.')
    }
    assertTrusted(event)
    if (previous?.saving) throw new Error('Finish saving the current copy first.')
    if (choices.get(event.sender) !== choice || selections.get(event.sender) !== previous)
      throw new Error('The PDF selection changed. Choose it again.')
    selections.set(event.sender, source)
    return { sourceId: source.id, name: path.basename(chosen) }
  })

  /**
   * Open the exact original PDF behind one binder page at its physical page.
   * The renderer's record is only a claim. Identity here rests on the person's
   * own input grant for that exact path, the same file on disk, the recorded
   * SHA-256 of its bytes, and the PDF's own page count. A basename, a label or a
   * binder position never selects a file. Any doubt refuses without touching
   * the current selection, so choosing a PDF by hand always remains available.
   */
  ipcMain.handle('editCopy:openOriginal', async (event, raw: unknown): Promise<EditCopyOriginalSelection> => {
    assertTrusted(event)
    if (selections.get(event.sender)?.saving) throw new Error('Finish saving the current copy first.')
    const request = originalRequest(raw)
    const choice = (choices.get(event.sender) ?? 0) + 1
    choices.set(event.sender, choice)
    const refuse = (message: string): Error => new Error(message)
    const current = (): void => {
      assertTrusted(event)
      if (choices.get(event.sender) !== choice || selections.get(event.sender)?.saving)
        throw refuse('The PDF selection changed. Choose it again.')
    }
    if (!authorizeOriginal) throw refuse(ORIGINAL_UNAVAILABLE)
    const chosen = path.resolve(request.path)
    let canonical: string
    try { canonical = authorizeNativeOriginal(chosen, authorizeOriginal) }
    catch { throw refuse('This binder page’s original PDF was not opened from your computer in this session. Choose the PDF yourself.') }
    if (path.extname(chosen).toLowerCase() !== '.pdf' || path.extname(canonical).toLowerCase() !== '.pdf')
      throw refuse('This binder page does not come from a PDF. Choose the PDF yourself.')
    if (isActiveWorkingCopy?.(canonical) || [chosen, canonical].some(isEditCopyStagePath))
      throw refuse('This page is stored in the binder’s own working PDF, not an original. Choose the original PDF yourself.')
    let picked: PickedFile
    try { picked = await pickedFile(chosen) }
    catch { throw refuse('The original PDF is no longer available. Choose the PDF yourself.') }
    if (picked.canonical !== canonical) throw refuse('The original PDF moved or was replaced. Choose the PDF yourself.')
    try {
      if (sha256FileSync(canonical, MAX_ORIGINAL_BYTES) !== request.sha256) throw new Error('changed')
    } catch { throw refuse('The original PDF has changed since it was added to the binder. Choose the PDF yourself.') }
    current()
    // The engine pins the same bytes again, checks the physical page exists and
    // refuses unsupported PDFs with the usual explanation.
    const result = await engine<EditCopyTargets>({
      cmd: 'edit_copy_targets', path: canonical, pageIndex: request.sourceIndex,
      expectedSha256: request.sha256, targetOffset: 0, targetLimit: 1, includePageImage: false
    })
    if (result.sha256 !== request.sha256 || result.pageIndex !== request.sourceIndex ||
        result.pageCount !== request.pageCount)
      throw refuse('The original PDF no longer matches the binder’s record. Choose the PDF yourself.')
    current()
    let regranted = false
    try { regranted = authorizeNativeOriginal(chosen, authorizeOriginal) === canonical } catch { /* grant withdrawn or file moved */ }
    if (!regranted || !await stillPicked(picked))
      throw refuse('The original PDF moved or was replaced. Choose the PDF yourself.')
    current()
    const source: SourceSelection = { id: randomUUID(), ...picked, previewGeneration: 0 }
    selections.set(event.sender, source)
    return { sourceId: source.id, name: path.basename(chosen), folder: path.dirname(chosen),
      sha256: result.sha256, pageIndex: result.pageIndex, pageCount: result.pageCount }
  })

  /**
   * Check a PDF the person picks natively against what a reopened binder page
   * recorded: the original's SHA-256 and its 0-based physical page. The renderer
   * sends no path, so only this dialog can nominate a file. A name, a binder
   * number, a saved path or a nearby file never selects anything. Cancel returns
   * null. Any refusal leaves the current selection alone and never reuses the
   * rejected file, so the ordinary chooser stays available.
   */
  ipcMain.handle('editCopy:chooseOriginal', async (event, raw: unknown): Promise<EditCopyOriginalSelection | null> => {
    assertTrusted(event)
    if (selections.get(event.sender)?.saving) throw new Error('Finish saving the current copy first.')
    const recorded = recordedOrigin(raw)
    const choice = (choices.get(event.sender) ?? 0) + 1
    choices.set(event.sender, choice)
    const current = (): void => {
      assertTrusted(event)
      if (choices.get(event.sender) !== choice || selections.get(event.sender)?.saving)
        throw new Error('The PDF selection changed. Choose it again.')
    }
    let chosen: string | null
    try {
      // Hidden development only, and only for this picker: a deterministic cancel.
      chosen = hiddenDevTest && process.env.WPT_DEV_EDIT_COPY_PAGE_ORIGINAL_CANCEL === '1'
        ? null : await pickPdf('Choose the original PDF for this binder page', 'WPT_DEV_EDIT_COPY_PAGE_ORIGINAL')
    }
    catch { throw new Error('The PDF picker could not open. Try again.') }
    if (!chosen) return null
    current()
    if (path.extname(chosen).toLowerCase() !== '.pdf')
      throw new Error('That file is not a PDF, so it cannot be this page’s original. Your previous choice is unchanged.')
    let picked: PickedFile
    try { picked = await pickedFile(chosen) }
    catch { throw new Error('The chosen PDF is no longer available. Your previous choice is unchanged.') }
    if (path.extname(picked.canonical).toLowerCase() !== '.pdf')
      throw new Error('That file is not a PDF, so it cannot be this page’s original. Your previous choice is unchanged.')
    if (isActiveWorkingCopy?.(picked.canonical) || [chosen, picked.canonical].some(isEditCopyStagePath))
      throw new Error('That is the binder’s own working PDF, not the original. Choose the original PDF. Your previous choice is unchanged.')
    let digest: string
    try { digest = sha256FileSync(picked.canonical, MAX_ORIGINAL_BYTES) }
    catch { throw new Error('The chosen PDF could not be read to verify it. Your previous choice is unchanged.') }
    if (digest !== recorded.sha256)
      throw new Error('That PDF is not the original recorded for this page: its contents differ from the fingerprint saved in the binder. ' +
        'It was not used. Choose the original file, or choose a PDF to edit from page 1.')
    current()
    // The engine pins the same bytes again, requires the recorded physical page to
    // exist and refuses unsupported PDFs with the editor's usual explanation.
    let result: EditCopyTargets
    try {
      result = await engine<EditCopyTargets>({
        cmd: 'edit_copy_targets', path: picked.canonical, pageIndex: recorded.sourceIndex,
        expectedSha256: recorded.sha256, targetOffset: 0, targetLimit: 1, includePageImage: false
      })
    } catch (error) {
      const reason = error instanceof Error ? error.message : ''
      if (/existing source page/i.test(reason))
        throw new Error(`That PDF matches the recorded original but has no page ${recorded.sourceIndex + 1}, ` +
          'the physical page this binder page came from. It was not used.')
      throw error
    }
    if (result.sha256 !== recorded.sha256 || result.pageIndex !== recorded.sourceIndex ||
        !Number.isSafeInteger(result.pageCount) || result.pageCount <= recorded.sourceIndex)
      throw new Error('The chosen PDF no longer matches the binder’s record. It was not used.')
    current()
    if (!await stillPicked(picked)) throw new Error('The chosen PDF moved or was replaced. Choose it again.')
    current()
    const source: SourceSelection = { id: randomUUID(), ...picked, previewGeneration: 0 }
    selections.set(event.sender, source)
    return { sourceId: source.id, name: path.basename(chosen), folder: path.dirname(chosen),
      sha256: result.sha256, pageIndex: result.pageIndex, pageCount: result.pageCount }
  })

  ipcMain.handle('editCopy:targets', async (event, id: unknown, index: unknown, hash: unknown, offset: unknown, font: unknown) => {
    const source = await sourceFor(event, id)
    const strategy = chosenFont(font)
    const result = await engine<EditCopyTargets>({
      cmd: 'edit_copy_targets', path: source.canonical, pageIndex: nonnegative(index),
      expectedSha256: boundDigest(source, hash),
      targetOffset: nonnegative(offset ?? 0), includePageImage: !offset,
      ...(strategy && { fontStrategy: strategy })
    })
    if (!result.targets.every(target => (!target.fontStrategy || strategy === target.fontStrategy) &&
        fontDetailsMatch(target, target.fontStrategy) && originalDigitDetailsMatch(target, strategy)))
      throw new Error('The returned text targets did not match your font choice.')
    return result
  })

  ipcMain.handle('editCopy:preview', async (event, id: unknown, edit: unknown) => {
    const source = await sourceFor(event, id)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const request = editFields(edit)
    assertPinned(source, request.expectedSha256)
    const generation = ++source.previewGeneration
    delete source.preview
    const result = await engine<EditCopyPreview>({ cmd: 'edit_copy_preview', path: source.canonical, ...request })
    if (await sourceFor(event, id) !== source || source.previewGeneration !== generation)
      throw new Error('The selected edit changed. Preview it again.')
    if (result.sha256 !== request.expectedSha256 || result.pageIndex !== request.pageIndex ||
        result.targetId !== request.targetId || !fontDetailsMatch(result, request.fontStrategy) ||
        !originalDigitDetailsMatch(result, request.fontStrategy) || result.after !== (request.replacement ?? ''))
      throw new Error('The preview no longer matches this text edit. Preview it again.')
    source.preview = { kind: 'text', previewId: result.previewId, edit: request }
    return result
  })

  ipcMain.handle('editCopy:save', async (event, id: unknown, raw: unknown, previewId: unknown) => {
    const source = await sourceFor(event, id)
    const edit = editFields(raw)
    assertPinned(source, edit.expectedSha256)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    source.saving = true
    try {
      const pin = source.preview
      if (!pin || pin.kind !== 'text' || previewId !== pin.previewId || !sameTextEdit(edit, pin.edit))
        throw new Error('Preview the current change before saving.')
      const output = await newDestination(source, false)
      if (!output) return null
      if (await sourceFor(event, id) !== source || source.preview !== pin)
        throw new Error('Preview the current change again.')
      const saved = await engine<EditCopySaved>({ cmd: 'edit_copy_apply', ...edit, path: source.canonical, actor: 'user', previewId, output })
      const continueId = await remember(source, output, saved.outputSha256)
      return { output: saved.output, outputSha256: saved.outputSha256, ...(continueId ? { continueId } : {}) }
    } finally { source.saving = false }
  })

  ipcMain.handle('editCopy:restore', async (event, id: unknown, hash: unknown) => {
    const source = await sourceFor(event, id)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const expectedSha256 = revision(hash)
    assertPinned(source, expectedSha256)
    source.saving = true
    try {
      const original = await pickPdf('Choose the PDF this copy was edited from', 'WPT_DEV_EDIT_COPY_ORIGINAL')
      if (!original) return null
      const originalPath = await realpath(original)
      const output = await newDestination(source, true)
      if (!output) return null
      if (await sourceFor(event, id) !== source || await realpath(original) !== originalPath)
        throw new Error('Select the PDFs again.')
      return await engine<EditCopySaved>({ cmd: 'edit_copy_restore', path: source.canonical, expectedSha256, originalPath, output })
    } finally { source.saving = false }
  })

  ipcMain.handle('imageCopy:choose', async (event, id: unknown, previewId?: unknown): Promise<ImageCopyReplacement | null> => {
    const source = await sourceFor(event, id)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const generation = ++source.previewGeneration
    const pin = source.preview
    if (previewId !== undefined && (pin?.kind !== 'image' || pin.previewId !== previewId))
      throw new Error('The preview changed. Preview it again.')
    const repick = hiddenDevTest && source.replacement && process.env.WPT_DEV_IMAGE_COPY_REPICK
    if (repick === 'cancel') return null
    const scripted = repick || (hiddenDevTest && process.env.WPT_DEV_IMAGE_COPY_PNG)
    let chosen: string | null
    try {
      chosen = scripted ? path.resolve(scripted) : await dialog.showOpenDialog({
        title: 'Choose a local replacement PNG', defaultPath: await defaultDir(),
        properties: ['openFile'], filters: pngFilters
      }).then((result) => result.canceled || !result.filePaths[0] ? null : path.resolve(result.filePaths[0]))
    } catch { throw new Error('The PNG picker could not open. Try again.') }
    if (!chosen) return null
    if (await sourceFor(event, id) !== source || source.saving || source.previewGeneration !== generation)
      throw new Error('Select the PDF and PNG again.')
    if (path.extname(chosen).toLowerCase() !== '.png') throw new Error('Choose a PNG image.')
    let replacement: ReplacementSelection
    try {
      const picked = await pickedFile(chosen)
      replacement = { ...picked, id: randomUUID(), sha256: await pngSha256(picked) }
    } catch { throw new Error('Choose an unchanged PNG smaller than 16 MiB.') }
    if (await sourceFor(event, id) !== source || source.saving || source.previewGeneration !== generation)
      throw new Error('Select the PDF and PNG again.')
    if (previewId !== undefined && pin?.kind === 'image') {
      // Validate the candidate against the reviewed occurrence without consuming its Save pin.
      const edit = pin.edit
      const result = await imageEngine<ImageCopyReplacePreview>({ cmd: 'image_copy_preview', path: source.canonical,
        pageIndex: edit.pageIndex, targetId: edit.targetId, expectedSha256: edit.expectedSha256,
        replacementPath: replacement.canonical, expectedReplacementSha256: replacement.sha256, includeImages: false })
      if (result.sha256 !== edit.expectedSha256 || result.targetId !== edit.targetId ||
          result.pageIndex !== edit.pageIndex || result.replacementSha256 !== replacement.sha256 ||
          await pngSha256(replacement) !== replacement.sha256)
        throw new Error('The selected PDF or PNG changed. Preview it again.')
    }
    if (await sourceFor(event, id) !== source || source.saving || source.previewGeneration !== generation ||
        source.preview !== pin) throw new Error('Select the PDF and PNG again.')
    delete source.preview
    source.replacement = replacement
    return { replacementId: replacement.id, name: path.basename(chosen), sha256: replacement.sha256 }
  })

  ipcMain.handle('imageCopy:targets', async (event, id: unknown, index: unknown, hash: unknown, offset: unknown) => {
    const source = await sourceFor(event, id)
    return imageEngine<ImageCopyTargets>({ cmd: 'image_copy_targets', path: source.canonical,
      pageIndex: nonnegative(index), expectedSha256: boundDigest(source, hash),
      targetOffset: nonnegative(offset ?? 0), includePageImage: !offset })
  })

  /** Preview a move. Main builds the engine command from the checked fields only. */
  async function previewMove(event: IpcMainInvokeEvent, id: unknown, source: SourceSelection,
    edit: ImageCopyMoveEdit): Promise<ImageCopyMovePreview> {
    const generation = ++source.previewGeneration
    delete source.preview
    const result = await moveEngine({ cmd: 'image_copy_preview', path: source.canonical, operation: 'move',
      pageIndex: edit.pageIndex, targetId: edit.targetId, expectedSha256: edit.expectedSha256,
      dxPt: edit.dxPt, dyPt: edit.dyPt, includeImages: true })
    if (await sourceFor(event, id) !== source || source.previewGeneration !== generation || source.saving)
      throw new Error('The selected PDF or move changed. Preview it again.')
    if (!moveResultMatches(result, edit, true))
      throw new Error('The preview no longer matches this image move. Nothing was changed. Preview it again.')
    source.preview = { kind: 'image-move', previewId: result.previewId, edit,
      rect: [...result.rect], movedRect: [...result.movedRect] }
    return { sha256: result.sha256, pageIndex: result.pageIndex, targetId: result.targetId, operation: 'move',
      dxPt: result.dxPt, dyPt: result.dyPt, rect: result.rect, movedRect: result.movedRect,
      before: result.before, after: result.after, previewId: result.previewId, affectedLinks: result.affectedLinks,
      beforeImage: result.beforeImage, afterImage: result.afterImage }
  }

  /** Save a reviewed move. Only the exact pinned request, preview and destination may reach the engine. */
  async function saveMove(event: IpcMainInvokeEvent, id: unknown, source: SourceSelection,
    edit: ImageCopyMoveEdit, previewId: unknown): Promise<EditCopySaved | null> {
    const pin = source.preview
    if (!pin || pin.kind !== 'image-move' || typeof previewId !== 'string' || previewId !== pin.previewId ||
        !sameMoveEdit(edit, pin.edit)) throw new Error('Preview the current image move before saving.')
    const output = await newDestination(source, false, true)
    if (!output) return null
    if (await sourceFor(event, id) !== source || source.preview !== pin)
      throw new Error('Preview the current image move again.')
    // The reviewed move authorizes one save attempt. Spend it before the engine runs, so neither an
    // engine refusal nor a verification refusal leaves it replayable. Only a cancel keeps it.
    delete source.preview
    const saved = await moveEngine({ cmd: 'image_copy_apply', path: source.canonical, operation: 'move',
      pageIndex: pin.edit.pageIndex, targetId: pin.edit.targetId, expectedSha256: pin.edit.expectedSha256,
      dxPt: pin.edit.dxPt, dyPt: pin.edit.dyPt, actor: 'user', previewId: pin.previewId, output })
    const outputSha256 = (saved as Partial<EditCopySaved> | null)?.outputSha256
    if ((saved as Partial<EditCopySaved> | null)?.output !== output ||
        typeof outputSha256 !== 'string' || !/^[0-9a-f]{64}$/.test(outputSha256) ||
        !moveResultMatches(saved, pin.edit, false) || saved.previewId !== pin.previewId ||
        !sameRect(saved.rect, pin.rect) || !sameRect(saved.movedRect, pin.movedRect))
      throw new Error('The new PDF could not be verified as this image move. Check it before using it.')
    const continueId = await remember(source, output, outputSha256)
    return { output, outputSha256, ...(continueId ? { continueId } : {}) }
  }

  /** Preview a resize. Main builds the engine command from the checked fields only. */
  async function previewResize(event: IpcMainInvokeEvent, id: unknown, source: SourceSelection,
    edit: ImageCopyResizeEdit): Promise<ImageCopyResizePreview> {
    const generation = ++source.previewGeneration
    delete source.preview
    const result = await resizeEngine({ cmd: 'image_copy_preview', path: source.canonical, operation: 'resize',
      pageIndex: edit.pageIndex, targetId: edit.targetId, expectedSha256: edit.expectedSha256,
      scalePct: edit.scalePct, includeImages: true })
    if (await sourceFor(event, id) !== source || source.previewGeneration !== generation || source.saving)
      throw new Error('The selected PDF or resize changed. Preview it again.')
    if (!resizeResultMatches(result, edit, true))
      throw new Error('The preview no longer matches this image resize. Nothing was changed. Preview it again.')
    source.preview = { kind: 'image-resize', previewId: result.previewId, edit,
      rect: [...result.rect], resizedRect: [...result.resizedRect] }
    return { sha256: result.sha256, pageIndex: result.pageIndex, targetId: result.targetId, operation: 'resize',
      scalePct: result.scalePct, rect: result.rect, resizedRect: result.resizedRect,
      before: result.before, after: result.after, previewId: result.previewId, affectedLinks: result.affectedLinks,
      beforeImage: result.beforeImage, afterImage: result.afterImage }
  }

  /** Save a reviewed resize. Only the exact pinned request, preview and destination may reach the engine. */
  async function saveResize(event: IpcMainInvokeEvent, id: unknown, source: SourceSelection,
    edit: ImageCopyResizeEdit, previewId: unknown): Promise<EditCopySaved | null> {
    const pin = source.preview
    if (!pin || pin.kind !== 'image-resize' || typeof previewId !== 'string' || previewId !== pin.previewId ||
        !sameResizeEdit(edit, pin.edit)) throw new Error('Preview the current image resize before saving.')
    const output = await newDestination(source, false, true)
    if (!output) return null
    if (await sourceFor(event, id) !== source || source.preview !== pin)
      throw new Error('Preview the current image resize again.')
    // The reviewed resize authorizes one save attempt. Spend it before the engine runs, so neither an
    // engine refusal nor a verification refusal leaves it replayable. Only a cancel keeps it.
    delete source.preview
    const saved = await resizeEngine({ cmd: 'image_copy_apply', path: source.canonical, operation: 'resize',
      pageIndex: pin.edit.pageIndex, targetId: pin.edit.targetId, expectedSha256: pin.edit.expectedSha256,
      scalePct: pin.edit.scalePct, actor: 'user', previewId: pin.previewId, output })
    const outputSha256 = (saved as Partial<EditCopySaved> | null)?.outputSha256
    if ((saved as Partial<EditCopySaved> | null)?.output !== output ||
        typeof outputSha256 !== 'string' || !/^[0-9a-f]{64}$/.test(outputSha256) ||
        !resizeResultMatches(saved, pin.edit, false) || saved.previewId !== pin.previewId ||
        !sameRect(saved.rect, pin.rect) || !sameRect(saved.resizedRect, pin.resizedRect))
      throw new Error('The new PDF could not be verified as this image resize. Check it before using it.')
    const continueId = await remember(source, output, outputSha256)
    return { output, outputSha256, ...(continueId ? { continueId } : {}) }
  }

  ipcMain.handle('imageCopy:preview', async (event, id: unknown, raw: unknown) => {
    const source = await sourceFor(event, id)
    const edit = imageFields(raw)
    assertPinned(source, edit.expectedSha256)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    if (edit.operation === 'move') return previewMove(event, id, source, edit)
    if (edit.operation === 'resize') return previewResize(event, id, source, edit)
    const replacement = await replacementFor(source, edit)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const generation = ++source.previewGeneration
    delete source.preview
    const result = await imageEngine<ImageCopyReplacePreview>({ cmd: 'image_copy_preview', path: source.canonical,
      pageIndex: edit.pageIndex, targetId: edit.targetId, expectedSha256: edit.expectedSha256,
      replacementPath: replacement.canonical, expectedReplacementSha256: replacement.sha256, includeImages: true })
    if (await sourceFor(event, id) !== source || source.previewGeneration !== generation ||
        source.replacement !== replacement || await replacementFor(source, edit) !== replacement ||
        result.replacementSha256 !== replacement.sha256) {
      throw new Error('The selected PDF or PNG changed. Preview it again.')
    }
    if (result.sha256 !== edit.expectedSha256 || result.pageIndex !== edit.pageIndex ||
        result.targetId !== edit.targetId || result.operation !== undefined)
      throw new Error('The image target changed. Preview it again.')
    source.preview = { kind: 'image', previewId: result.previewId, edit }
    return result
  })

  ipcMain.handle('imageCopy:save', async (event, id: unknown, raw: unknown, previewId: unknown) => {
    const source = await sourceFor(event, id)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const edit = imageFields(raw)
    assertPinned(source, edit.expectedSha256)
    source.saving = true
    try {
      if (edit.operation === 'move') return await saveMove(event, id, source, edit, previewId)
      if (edit.operation === 'resize') return await saveResize(event, id, source, edit, previewId)
      const pin = source.preview
      if (!pin || pin.kind !== 'image' || previewId !== pin.previewId || !sameImageEdit(edit, pin.edit))
        throw new Error('Preview the current image replacement before saving.')
      const replacement = await replacementFor(source, edit)
      const output = await newDestination(source, false, true)
      if (!output) return null
      if (await sourceFor(event, id) !== source || source.preview !== pin ||
          source.replacement !== replacement) throw new Error('Preview the current image replacement again.')
      await replacementFor(source, edit)
      const saved = await imageEngine<EditCopySaved>({ cmd: 'image_copy_apply', path: source.canonical,
        pageIndex: edit.pageIndex, targetId: edit.targetId, expectedSha256: edit.expectedSha256,
        replacementPath: replacement.canonical, expectedReplacementSha256: replacement.sha256,
        actor: 'user', previewId, output })
      if (saved.output !== output || !/^[0-9a-f]{64}$/.test(saved.outputSha256))
        throw new Error('The new PDF could not be verified after saving.')
      const continueId = await remember(source, output, saved.outputSha256)
      return { output: saved.output, outputSha256: saved.outputSha256, ...(continueId ? { continueId } : {}) }
    } finally { source.saving = false }
  })

  /**
   * Start a fresh selection from the exact file this window just saved. The renderer sends
   * only two opaque ids; the path, identity and digest were recorded by main at save time and
   * are proven again here. Nothing is written. Every later read stays pinned to that digest.
   */
  ipcMain.handle('editCopy:continue', async (event, id: unknown, continueId: unknown): Promise<EditCopyContinued> => {
    assertTrusted(event)
    const source = selections.get(event.sender)
    const produced = source?.produced
    if (!source || typeof id !== 'string' || id !== source.id || typeof continueId !== 'string' ||
        !produced || continueId !== produced.id) throw new Error(STALE_COPY)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    source.saving = true
    let verified: PickedFile
    try { verified = await verifiedCopy(produced) }
    finally { source.saving = false }
    assertTrusted(event)
    if (selections.get(event.sender) !== source || source.produced !== produced || source.saving)
      throw new Error(STALE_COPY)
    // A new selection: no preview, replacement PNG, saving state or saved copy carries over.
    const next: SourceSelection = { id: randomUUID(), ...verified, previewGeneration: 0, pinnedSha256: produced.sha256 }
    // A chooser still waiting on the person must not replace this newer selection.
    choices.set(event.sender, (choices.get(event.sender) ?? 0) + 1)
    selections.set(event.sender, next)
    return { sourceId: next.id, name: path.basename(next.chosen), sha256: produced.sha256 }
  })
}
