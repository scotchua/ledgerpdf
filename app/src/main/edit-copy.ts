import { createHash, randomUUID } from 'node:crypto'
import { createReadStream } from 'node:fs'
import { realpath, stat } from 'node:fs/promises'
import path from 'node:path'
import { ipcMain, type Dialog, type IpcMainInvokeEvent, type WebContents } from 'electron'
import { fontDetailsMatch, originalDigitDetailsMatch, type EditFontStrategy } from '../shared/edit-copy'
import type { EditCopyContinued, EditCopyEdit, EditCopyPreview, EditCopySaved, EditCopyTargets,
  ImageCopyEdit, ImageCopyPreview, ImageCopyReplacement, ImageCopyTargets } from '../shared/edit-copy'

interface PickedFile { chosen: string; canonical: string; dev: number; ino: number }
interface ReplacementSelection extends PickedFile { id: string; sha256: string }
/** The exact file this selection just saved. `id` is the only thing the renderer ever holds. */
interface ProducedCopy extends PickedFile { id: string; sha256: string }
type PreviewPin =
  | { kind: 'text'; previewId: string; edit: EditCopyEdit }
  | { kind: 'image'; previewId: string; edit: ImageCopyEdit }

interface SourceSelection extends PickedFile {
  id: string
  preview?: PreviewPin
  previewGeneration: number
  replacement?: ReplacementSelection
  saving?: boolean
  /** Set only on a selection made by `editCopy:continue`: every read must see this digest. */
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

function imageFields(raw: unknown): ImageCopyEdit {
  if (typeof raw !== 'object' || !raw) throw new Error('Select an image use and a replacement PNG.')
  const { expectedSha256, pageIndex, targetId, replacementId, expectedReplacementSha256 } = raw as ImageCopyEdit
  if (typeof targetId !== 'string' || !targetId || targetId.length > 256 ||
      typeof replacementId !== 'string' || !replacementId || replacementId.length > 256) {
    throw new Error('Select an image use and a replacement PNG.')
  }
  return { expectedSha256: revision(expectedSha256), pageIndex: nonnegative(pageIndex),
    targetId, replacementId, expectedReplacementSha256: revision(expectedReplacementSha256) }
}

function sameTextEdit(a: EditCopyEdit, b: EditCopyEdit): boolean {
  return a.expectedSha256 === b.expectedSha256 && a.pageIndex === b.pageIndex &&
    a.targetId === b.targetId && a.operation === b.operation && a.replacement === b.replacement &&
    a.fontStrategy === b.fontStrategy
}

function sameImageEdit(a: ImageCopyEdit, b: ImageCopyEdit): boolean {
  return a.expectedSha256 === b.expectedSha256 && a.pageIndex === b.pageIndex &&
    a.targetId === b.targetId && a.replacementId === b.replacementId &&
    a.expectedReplacementSha256 === b.expectedReplacementSha256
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
export function registerEditCopyIpc({ assertTrusted, runEngine, dialog, defaultDir, hiddenDevTest }: Dependencies): void {
  const selections = new WeakMap<WebContents, SourceSelection>()
  let scriptedSaves: { raw: string; paths: string[]; used: number } | null = null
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
    if (!source || id !== source.id || !await stillPicked(source)) {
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

  async function replacementFor(source: SourceSelection, raw: ImageCopyEdit): Promise<ReplacementSelection> {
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

  ipcMain.handle('editCopy:open', async (event) => {
    assertTrusted(event)
    if (selections.get(event.sender)?.saving) throw new Error('Finish saving the current copy first.')
    const chosen = await pickPdf('Choose a saved PDF to edit as a copy', 'WPT_DEV_EDIT_COPY_SOURCE')
    if (!chosen) return null
    assertTrusted(event)
    if (selections.get(event.sender)?.saving) throw new Error('Finish saving the current copy first.')
    let picked: PickedFile
    try { picked = await pickedFile(chosen) }
    catch { throw new Error('Choose a saved PDF that is still available.') }
    const source = { id: randomUUID(), ...picked, previewGeneration: 0 }
    selections.set(event.sender, source)
    return { sourceId: source.id, name: path.basename(chosen) }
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

  ipcMain.handle('imageCopy:choose', async (event, id: unknown): Promise<ImageCopyReplacement | null> => {
    const source = await sourceFor(event, id)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const generation = ++source.previewGeneration
    delete source.preview
    delete source.replacement
    const scripted = hiddenDevTest && process.env.WPT_DEV_IMAGE_COPY_PNG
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
    source.replacement = replacement
    return { replacementId: replacement.id, name: path.basename(chosen), sha256: replacement.sha256 }
  })

  ipcMain.handle('imageCopy:targets', async (event, id: unknown, index: unknown, hash: unknown, offset: unknown) => {
    const source = await sourceFor(event, id)
    return imageEngine<ImageCopyTargets>({ cmd: 'image_copy_targets', path: source.canonical,
      pageIndex: nonnegative(index), expectedSha256: boundDigest(source, hash),
      targetOffset: nonnegative(offset ?? 0), includePageImage: !offset })
  })

  ipcMain.handle('imageCopy:preview', async (event, id: unknown, raw: unknown) => {
    const source = await sourceFor(event, id)
    const edit = imageFields(raw)
    assertPinned(source, edit.expectedSha256)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const replacement = await replacementFor(source, edit)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const generation = ++source.previewGeneration
    delete source.preview
    const result = await imageEngine<ImageCopyPreview>({ cmd: 'image_copy_preview', path: source.canonical,
      pageIndex: edit.pageIndex, targetId: edit.targetId, expectedSha256: edit.expectedSha256,
      replacementPath: replacement.canonical, expectedReplacementSha256: replacement.sha256, includeImages: true })
    if (await sourceFor(event, id) !== source || source.previewGeneration !== generation ||
        source.replacement !== replacement || await replacementFor(source, edit) !== replacement ||
        result.replacementSha256 !== replacement.sha256) {
      throw new Error('The selected PDF or PNG changed. Preview it again.')
    }
    if (result.sha256 !== edit.expectedSha256 || result.pageIndex !== edit.pageIndex ||
        result.targetId !== edit.targetId) throw new Error('The image target changed. Preview it again.')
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
    selections.set(event.sender, next)
    return { sourceId: next.id, name: path.basename(next.chosen), sha256: produced.sha256 }
  })
}
