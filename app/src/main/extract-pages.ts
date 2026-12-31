import { createHash, randomUUID } from 'node:crypto'
import { lstat, realpath, stat } from 'node:fs/promises'
import { realpathSync, statSync } from 'node:fs'
import path from 'node:path'
import { BrowserWindow, ipcMain, type Dialog, type IpcMainInvokeEvent, type WebContents } from 'electron'
import { bookmarkSectionIndices, extractApplySchema, extractInfoSchema, extractPlanSchema, extractPreviewSchema,
  type ExtractInfo, type ExtractPlan, type ExtractPreview, type ExtractSaved,
  type ExtractSelection } from '../shared/extract-pages'
import { cropPageApplySchema, cropPageInfoSchema, cropPagePlanSchema, cropPagePreviewSchema,
  type CropPageInfo, type CropPagePlan, type CropPagePreview } from '../shared/crop-page'
import { searchableCopyApplySchema, searchableCopyBackendSchema, searchableCopyInfoSchema,
  searchableCopyPreviewSchema, type SearchableCopyBackend, type SearchableCopyPreview } from '../shared/searchable-copy'
import { redactionBatchApplySchema, redactionBatchAreasSchema, redactionBatchPreviewSchema,
  sameRedactionAreas, type RedactionBatchPreview, redactionCopyApplySchema, redactionCopyInfoSchema, redactionCopyPreviewSchema,
  redactionCopyRectSchema, redactionOutputByteLimit, type RedactionCopyPreview } from '../shared/redaction-copy'
import { cleanupEditCopyStage, createEditCopyStage, publishEditCopyStage,
  isEditCopyStagePath, sha256FileSync } from '../mcp/edit-copy-file'
import {
  OpenDocumentOriginalError,
  isApplicationPrivateOriginal,
  parseOpenDocumentOriginalRequest,
  reverifyOpenDocumentOriginal,
  verifyOpenDocumentOriginal,
  type VerifiedOpenDocument
} from './open-document-original'

const MAX_SOURCE_BYTES = 128 * 1024 * 1024
interface PickedPdf { chosen: string; canonical: string; dev: bigint; ino: bigint }
interface SourceGrant extends PickedPdf {
  id: string
  redaction: boolean
  info: ExtractInfo
  generation: number
  preview?: { plan: ExtractPlan; result: ExtractPreview }
  cropInfo?: CropPageInfo
  cropPreview?: { plan: CropPagePlan; result: CropPagePreview }
  searchablePreview?: { pageIndex: number; result: SearchableCopyPreview }
  redactionBatch?: {
    batchId: string
    areas: RedactionBatchPreview['areas']
    reviewed: Map<number, string>
    displayed?: { page: number; receipt: string }
  }
  redactionPreview?: RedactionCopyPreview
  redactionPage?: { index: number; width: number; height: number; pngDigest: string }
  devCropInfoFailedOnce?: boolean
  saving: boolean
}
interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  hiddenDevTest: boolean
  /** Person-opened inputs only, never an agent-pushed source. */
  authorizeOriginal?: (path: string) => string
  /** The open binder's private de-marked sibling, held by the main process. */
  isActiveWorkingCopy?: (canonical: string) => boolean
  /** Test seam; the production cleanup still pins the private directory. */
  removeStage?: (directory: string) => void
}

async function picked(chosen: string): Promise<PickedPdf> {
  const canonical = await realpath(chosen)
  const info = await stat(canonical, { bigint: true })
  if (!info.isFile() || info.size > BigInt(MAX_SOURCE_BYTES) ||
      path.extname(chosen).toLowerCase() !== '.pdf')
    throw new Error('Choose a saved PDF up to 128 MiB.')
  return { chosen, canonical, dev: info.dev, ino: info.ino }
}

async function stillPicked(file: PickedPdf): Promise<boolean> {
  try {
    const current = await picked(file.chosen)
    return current.canonical === file.canonical && current.dev === file.dev && current.ino === file.ino
  } catch { return false }
}

function isApplicationPrivatePdf(file: PickedPdf, isActiveWorkingCopy?: (canonical: string) => boolean): boolean {
  return isApplicationPrivateOriginal(file.chosen, file.canonical, isActiveWorkingCopy) ||
    [file.chosen, file.canonical].some(isEditCopyStagePath)
}

class ExtractUserError extends Error {}
function refuse(message: string): ExtractUserError { return new ExtractUserError(message) }
function safeEngineError(reason: unknown): ExtractUserError {
  const code = typeof reason === 'string' ? /\bEXTRACT_[A-Z_]+\b/.exec(reason)?.[0] : undefined
  switch (code) {
    case 'EXTRACT_SOURCE_CHANGED': return refuse('The selected PDF changed. Choose it again before extracting pages.')
    case 'EXTRACT_OUTPUT_EXISTS': return refuse('That destination already exists. Choose a new PDF filename.')
    case 'EXTRACT_UNSUPPORTED_PDF': return refuse('This PDF cannot be safely extracted as a copy. Choose an ordinary saved PDF.')
    case 'EXTRACT_INVALID_PAGES': return refuse('The selected page order is unavailable. Review the pages and preview again.')
    default: return refuse('Pages could not be extracted safely. The source PDF was not modified.')
  }
}
function safeCropEngineError(reason: unknown): ExtractUserError {
  const code = typeof reason === 'string' ? /\bCROP_[A-Z_]+\b/.exec(reason)?.[0] : undefined
  switch (code) {
    case 'CROP_SOURCE_CHANGED': return refuse('The selected PDF changed. Choose it again before cropping.')
    case 'CROP_OUTPUT_EXISTS': return refuse('That destination already exists. Choose a new PDF filename.')
    case 'CROP_INVALID_MARGINS': return refuse('Enter four nonnegative margins with up to three decimal places, leaving visible page area.')
    case 'CROP_VERIFY_FAILED': return refuse('The cropped copy could not be verified. The source PDF was not modified.')
    case 'CROP_WRITE_FAILED': return refuse('The cropped PDF could not be saved at that destination. Choose another filename or folder.')
    case 'CROP_UNSUPPORTED_PDF': return refuse('This PDF cannot be safely cropped as a copy. Choose an ordinary saved PDF.')
    default: return refuse('The cropped copy could not be prepared safely. The source PDF was not modified.')
  }
}
function safeSearchableEngineError(reason: unknown): ExtractUserError {
  const code = typeof reason === 'string' ? /\bSEARCHABLE_[A-Z_]+\b/.exec(reason)?.[0] : undefined
  switch (code) {
    case 'SEARCHABLE_SOURCE_CHANGED': return refuse('The selected PDF changed. Choose it again before making a searchable copy.')
    case 'SEARCHABLE_OUTPUT_EXISTS': return refuse('That destination already exists. Choose a new PDF filename.')
    case 'SEARCHABLE_NO_BACKEND': return refuse('The chosen program for reading scanned pages is not available on this computer. Choose another one. If it is Tesseract, reinstall LedgerPDF on Windows, or install Tesseract on other computers.')
    case 'SEARCHABLE_READ_FAILED': return refuse('The program that reads scanned pages failed or took too long on this page. Try it again.')
    case 'SEARCHABLE_PAGE_FAILED': return refuse('This page could not be drawn, so it could not be read. The source PDF was not modified.')
    case 'SEARCHABLE_NO_TEXT': return refuse('No readable words were found on this page. Try another scanned page.')
    case 'SEARCHABLE_ALREADY_SEARCHABLE': return refuse('This page already has native searchable text. Choose a scanned page.')
    case 'SEARCHABLE_UNSUPPORTED_PDF': return refuse('This PDF cannot safely receive a searchable copy. Choose an ordinary saved PDF.')
    case 'SEARCHABLE_VERIFY_FAILED': return refuse('The searchable copy could not be verified. The source PDF was not modified.')
    case 'SEARCHABLE_TOO_MANY_WORDS': return refuse('This page exceeds the limit of 800 recognized words. Choose another page.')
    case 'SEARCHABLE_WRITE_FAILED': return refuse('The searchable PDF could not be saved at that destination. Choose another filename or folder.')
    default: return refuse('The searchable copy could not be prepared safely. The source PDF was not modified.')
  }
}
function safeBoundaryError(error: unknown): ExtractUserError {
  if (error instanceof ExtractUserError) return error
  if (error instanceof OpenDocumentOriginalError) return refuse(error.message)
  if ((error as NodeJS.ErrnoException | null)?.code === 'EEXIST')
    return refuse('That destination already exists. Choose a new PDF filename.')
  return refuse('The PDF copy could not be prepared safely. The source PDF was not modified.')
}

function redactionError(reason: unknown): ExtractUserError {
  const code = typeof reason === 'string' ? /\bREDACTION_[A-Z_]+\b/.exec(reason)?.[0] : ''
  switch (code) {
    case 'REDACTION_UNSUPPORTED_PDF': return refuse('Choose an eligible ordinary PDF within the page and image limits.')
    case 'REDACTION_INVALID_RECT': return refuse('Choose a rectangle with positive width and height inside the page.')
    case 'REDACTION_SOURCE_CHANGED': return refuse('The PDF or redaction preview changed. Choose your source and preview again.')
    case 'REDACTION_OUTPUT_EXISTS': return refuse('That filename is already in use. Choose a new PDF filename.')
    case 'REDACTION_WRITE_FAILED': return refuse('Could not save the redacted copy. Choose another new filename or folder.')
    default: return refuse('The image-only redacted copy could not be verified.')
  }
}

async function destination(output: string, source: SourceGrant, purpose = 'extracted pages'): Promise<string> {
  const selected = path.resolve(output)
  if (path.extname(selected).toLowerCase() !== '.pdf' ||
      selected === source.chosen || selected === source.canonical)
    throw refuse(`Choose a new PDF filename for the ${purpose}.`)
  try {
    await lstat(selected)
    throw refuse('That destination already exists. Choose a new PDF filename.')
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw safeBoundaryError(error)
  }
  return selected
}

function requestedPlan(raw: unknown, info: ExtractInfo): ExtractPlan {
  const parsed = extractPlanSchema.safeParse(raw)
  if (!parsed.success || parsed.data.source_sha256 !== info.source_sha256 ||
      parsed.data.page_indices.some(index => index >= info.page_count))
    throw refuse('Review 1–100 distinct physical pages in the selected PDF.')
  if (parsed.data.section_id) {
    let expected: number[]
    try { expected = bookmarkSectionIndices(info, parsed.data.section_id) }
    catch (error) { throw refuse(error instanceof Error ? error.message : 'Choose a section from the current PDF.') }
    if (expected.length !== parsed.data.page_indices.length ||
        expected.some((page, i) => page !== parsed.data.page_indices[i]))
      throw refuse('The bookmark section and physical pages do not match. Select the section again.')
  }
  return parsed.data
}

function matchesPreview(raw: unknown, source: SourceGrant, plan: ExtractPlan): ExtractPreview {
  const parsed = extractPreviewSchema.safeParse(raw)
  if (!parsed.success || parsed.data.source_sha256 !== source.info.source_sha256 ||
      parsed.data.page_count !== source.info.page_count ||
      parsed.data.page_indices.length !== plan.page_indices.length ||
      parsed.data.page_indices.some((index, position) => index !== plan.page_indices[position] ||
        parsed.data.labels[position] !== source.info.labels[index]))
    throw refuse('The extraction preview does not match these pages. Preview again.')
  return parsed.data
}

function matchesApply(raw: unknown, pin: NonNullable<SourceGrant['preview']>, output: string): string {
  const parsed = extractApplySchema.safeParse(raw)
  if (!parsed.success || parsed.data.output_path !== output ||
      parsed.data.source_sha256 !== pin.result.source_sha256 ||
      parsed.data.page_count !== pin.result.page_count ||
      parsed.data.preview_id !== pin.result.preview_id ||
      parsed.data.omitted_bookmarks !== pin.result.omitted_bookmarks ||
      parsed.data.omitted_links !== pin.result.omitted_links ||
      parsed.data.page_indices.length !== pin.plan.page_indices.length ||
      parsed.data.page_indices.some((index, position) => index !== pin.plan.page_indices[position] ||
        parsed.data.labels[position] !== pin.result.labels[position]))
    throw refuse('The engine reported a save, but the extracted PDF could not be verified. Check the destination before trying again.')
  return parsed.data.output_sha256
}

function requestedCropPlan(raw: unknown, source: SourceGrant): CropPagePlan {
  const parsed = cropPagePlanSchema.safeParse(raw)
  if (!parsed.success || parsed.data.source_sha256 !== source.info.source_sha256 ||
      parsed.data.page_index >= source.info.page_count)
    throw refuse('Choose a physical page and enter four valid crop margins.')
  const info = source.cropInfo
  if (!info || info.page_index !== parsed.data.page_index)
    throw refuse('Inspect this physical page before previewing a crop.')
  const margins = parsed.data.margins
  if (info.display_size[0] - margins.left - margins.right < 1 ||
      info.display_size[1] - margins.top - margins.bottom < 1)
    throw refuse('Leave at least one visible point in both directions.')
  return parsed.data
}

function sameBox(a: number[], b: number[]): boolean {
  return a.length === b.length && a.every((value, index) => value === b[index])
}

function matchesCropInfo(raw: unknown, source: SourceGrant, pageIndex: number): CropPageInfo {
  const parsed = cropPageInfoSchema.safeParse(raw)
  if (!parsed.success || !parsed.data.before_png ||
      parsed.data.source_sha256 !== source.info.source_sha256 ||
      parsed.data.page_count !== source.info.page_count ||
      parsed.data.page_index !== pageIndex ||
      parsed.data.label !== source.info.labels[pageIndex])
    throw refuse('The physical page preview could not be verified. Choose the PDF again.')
  return parsed.data
}

function matchesCropPreview(raw: unknown, source: SourceGrant, plan: CropPagePlan): CropPagePreview {
  const parsed = cropPagePreviewSchema.safeParse(raw)
  const info = source.cropInfo
  if (!parsed.success || !info || !parsed.data.before_png || !parsed.data.after_png ||
      parsed.data.source_sha256 !== source.info.source_sha256 ||
      parsed.data.page_count !== source.info.page_count ||
      parsed.data.page_index !== plan.page_index || parsed.data.label !== info.label ||
      parsed.data.rotation !== info.rotation ||
      !sameBox(parsed.data.media_box, info.media_box) ||
      !sameBox(parsed.data.crop_box, info.crop_box) ||
      !sameBox(parsed.data.display_size, info.display_size) ||
      Object.keys(plan.margins).some(key =>
        parsed.data.margins[key as keyof typeof plan.margins] !== plan.margins[key as keyof typeof plan.margins]))
    throw refuse('The cropped page preview does not match this page and margin plan. Preview again.')
  return parsed.data
}

function matchesCropApply(raw: unknown, pin: NonNullable<SourceGrant['cropPreview']>, output: string): string {
  const parsed = cropPageApplySchema.safeParse(raw)
  const preview = pin.result
  if (!parsed.success || parsed.data.output_path !== output ||
      parsed.data.preview_id !== preview.preview_id ||
      parsed.data.source_sha256 !== preview.source_sha256 ||
      parsed.data.page_count !== preview.page_count ||
      parsed.data.page_index !== preview.page_index ||
      parsed.data.label !== preview.label || parsed.data.rotation !== preview.rotation ||
      !sameBox(parsed.data.media_box, preview.media_box) ||
      !sameBox(parsed.data.crop_box, preview.crop_box) ||
      !sameBox(parsed.data.display_size, preview.display_size) ||
      !sameBox(parsed.data.new_crop_box, preview.new_crop_box) ||
      !sameBox(parsed.data.new_display_size, preview.new_display_size) ||
      Object.keys(pin.plan.margins).some(key =>
        parsed.data.margins[key as keyof typeof pin.plan.margins] !== pin.plan.margins[key as keyof typeof pin.plan.margins]))
    throw refuse('The engine reported a save, but the cropped PDF could not be verified. Check the destination before trying again.')
  return parsed.data.output_sha256
}

function matchesSearchablePreview(raw: unknown, source: SourceGrant, pageIndex: number,
  requestedBackend?: SearchableCopyBackend): SearchableCopyPreview {
  const parsed = searchableCopyPreviewSchema.safeParse(raw)
  if (!parsed.success || !parsed.data.before_png || !parsed.data.after_png ||
      parsed.data.source_sha256 !== source.info.source_sha256 ||
      parsed.data.page_count !== source.info.page_count ||
      parsed.data.page_index !== pageIndex ||
      parsed.data.label !== source.info.labels[pageIndex] ||
      (requestedBackend && parsed.data.backend !== requestedBackend))
    throw refuse('The searchable page preview could not be verified. Preview this page again.')
  return parsed.data
}

function matchesSearchableApply(raw: unknown, pin: NonNullable<SourceGrant['searchablePreview']>,
  output: string): string {
  const parsed = searchableCopyApplySchema.safeParse(raw)
  const preview = pin.result
  if (!parsed.success || parsed.data.output_path !== output ||
      parsed.data.source_sha256 !== preview.source_sha256 ||
      parsed.data.page_count !== preview.page_count ||
      parsed.data.page_index !== preview.page_index || parsed.data.label !== preview.label ||
      parsed.data.backend !== preview.backend || parsed.data.word_count !== preview.word_count ||
      parsed.data.confidence_floor !== preview.confidence_floor ||
      parsed.data.preview_id !== preview.preview_id)
    throw refuse('The searchable PDF could not be verified after saving. Check the destination before trying again.')
  return parsed.data.output_sha256
}

/** A person-selected source and output, separate from the open binder. */
export function registerExtractPagesIpc({ assertTrusted, runEngine, dialog, hiddenDevTest,
  removeStage, authorizeOriginal, isActiveWorkingCopy }: Dependencies): void {
  const sources = new WeakMap<WebContents, SourceGrant>()
  const choices = new WeakMap<WebContents, number>()
  const watched = new WeakSet<WebContents>()
  const pdfFilter = [{ name: 'PDF document', extensions: ['pdf'] }]

  async function sourceFor(event: IpcMainInvokeEvent, id: unknown, redaction = false): Promise<SourceGrant> {
    assertTrusted(event)
    const source = sources.get(event.sender)
    if (!source || source.id !== id || source.redaction !== redaction || !await stillPicked(source))
      throw refuse('Choose the saved PDF again.')
    return source
  }

  function currentSourceSync(event: IpcMainInvokeEvent, source: SourceGrant,
    pin?: NonNullable<SourceGrant['preview']>): void {
    try {
      assertTrusted(event)
      if (event.sender.isDestroyed?.() || sources.get(event.sender) !== source ||
          (pin && source.preview !== pin))
        throw refuse(source.redaction ? 'The redaction source changed. Choose it and preview again.' :
          'The extraction selection changed. Preview the pages again.')
      // Match fs.promises.realpath used when the source was picked, including Windows 8.3 paths.
      const canonical = realpathSync.native(source.chosen)
      const info = statSync(canonical, { bigint: true })
      if (canonical !== source.canonical || !info.isFile() || info.dev !== source.dev ||
          info.ino !== source.ino || info.size > BigInt(MAX_SOURCE_BYTES) ||
          sha256FileSync(canonical, MAX_SOURCE_BYTES) !== source.info.source_sha256)
        throw refuse(source.redaction ? 'The selected PDF changed. Choose it again before redacting the copy.' :
          'The selected PDF changed. Choose it again before extracting pages.')
    } catch (error) { throw safeBoundaryError(error) }
  }

  function currentCropSync(event: IpcMainInvokeEvent, source: SourceGrant,
    pin?: NonNullable<SourceGrant['cropPreview']>): void {
    currentSourceSync(event, source)
    if (pin && source.cropPreview !== pin)
      throw refuse('The crop selection changed. Preview this page and margins again.')
  }

  function currentSearchableSync(event: IpcMainInvokeEvent, source: SourceGrant,
    pin?: NonNullable<SourceGrant['searchablePreview']>): void {
    currentSourceSync(event, source)
    if (pin && source.searchablePreview !== pin)
      throw refuse('The searchable-page selection changed. Preview this page again.')
  }

  async function engine(command: object, errorFor: (reason: unknown) => ExtractUserError = safeEngineError): Promise<unknown> {
    try {
      const reply = await runEngine(command)
      if (!reply.ok || !reply.result) throw errorFor(reply.error)
      return reply.result
    } catch (error) {
      if (error instanceof ExtractUserError) throw error
      throw errorFor(undefined)
    }
  }

  function watchSender(sender: WebContents): void {
    if (watched.has(sender)) return
    const revoke = (): void => {
      sources.delete(sender)
      choices.set(sender, (choices.get(sender) ?? 0) + 1)
    }
    sender.on('did-navigate', revoke)
    sender.on('render-process-gone', revoke)
    sender.once('destroyed', revoke)
    watched.add(sender)
  }

  async function inspectAndGrant(
    event: IpcMainInvokeEvent,
    mode: 'extract' | 'crop' | 'searchable' | 'redact',
    choice: number,
    chosen: string,
    verified?: VerifiedOpenDocument
  ): Promise<ExtractSelection> {
    assertTrusted(event)
    if (choices.get(event.sender) !== choice || sources.get(event.sender)?.saving)
      throw refuse('The PDF selection changed. Choose it again.')
    let file: PickedPdf
    try { file = await picked(chosen) }
    catch (error) {
      if (error instanceof Error && error.message.includes('128 MiB')) throw refuse('Choose a saved PDF up to 128 MiB.')
      throw refuse('Choose an available saved PDF.')
    }
    if (isApplicationPrivatePdf(file, isActiveWorkingCopy))
      throw refuse('Choose an ordinary saved PDF, not a binder working copy or temporary draft.')
    if (verified && (file.canonical !== verified.canonical || file.dev !== verified.dev || file.ino !== verified.ino))
      throw refuse('The original PDF moved or was replaced. Choose the PDF yourself.')
    const inspection = mode === 'redact'
      ? { cmd: 'redaction_copy_info', error: redactionError, schema: redactionCopyInfoSchema }
      : mode === 'searchable'
        ? { cmd: 'searchable_copy_info', error: safeSearchableEngineError, schema: searchableCopyInfoSchema }
        : { cmd: 'extract_info', error: safeEngineError, schema: extractInfoSchema }
    const raw = await engine({ cmd: inspection.cmd, path: file.canonical }, inspection.error)
    const checked = inspection.schema.safeParse(raw)
    if (!checked.success) throw new Error('The PDF page count or labels could not be verified.')
    if (verified && (checked.data.source_sha256 !== verified.sha256 || checked.data.page_count !== verified.pageCount))
      throw refuse('The original PDF no longer matches the binder’s record. Choose the PDF yourself.')
    let latest: PickedPdf
    try { latest = await picked(chosen) }
    catch { throw refuse('The selected PDF changed while it was being inspected. Choose it again.') }
    assertTrusted(event)
    if (choices.get(event.sender) !== choice || latest.canonical !== file.canonical ||
        latest.dev !== file.dev || latest.ino !== file.ino || sources.get(event.sender)?.saving)
      throw refuse('The PDF selection changed. Choose it again.')
    try {
      if (sha256FileSync(file.canonical, MAX_SOURCE_BYTES) !== checked.data.source_sha256)
        throw refuse('The selected PDF changed while it was being inspected. Choose it again.')
      if (verified) {
        await reverifyOpenDocumentOriginal(verified, {
          authorizeOriginal, isActiveWorkingCopy, maxBytes: MAX_SOURCE_BYTES
        })
      }
    } catch (error) { throw safeBoundaryError(error) }
    assertTrusted(event)
    if (choices.get(event.sender) !== choice || sources.get(event.sender)?.saving)
      throw refuse('The PDF selection changed. Choose it again.')
    const prior = sources.get(event.sender)
    if (prior) { ++prior.generation; delete prior.preview; delete prior.cropInfo; delete prior.cropPreview; delete prior.searchablePreview }
    const grant: SourceGrant = { ...file, id: randomUUID(), redaction: mode === 'redact', info: checked.data,
      generation: 0, saving: false }
    sources.set(event.sender, grant)
    return { sourceId: grant.id, name: path.basename(chosen), ...grant.info }
  }

  ipcMain.handle('extractPages:open', async (event, mode: unknown = 'extract'): Promise<ExtractSelection | null> => {
    assertTrusted(event)
    if (mode !== 'extract' && mode !== 'crop' && mode !== 'searchable' && mode !== 'redact')
      throw refuse('Choose a PDF copy operation.')
    watchSender(event.sender)
    if (sources.get(event.sender)?.saving) throw refuse('Finish saving the current copy first.')
    const choice = (choices.get(event.sender) ?? 0) + 1
    choices.set(event.sender, choice)
    let chosen: string | null
    try {
      const scripted = hiddenDevTest && (mode === 'redact' ? process.env.WPT_DEV_REDACTION_SOURCE : mode === 'searchable'
        ? process.env.WPT_DEV_SEARCHABLE_SOURCE || process.env.WPT_DEV_EXTRACT_SOURCE
        : mode === 'crop' ? process.env.WPT_DEV_CROP_SOURCE || process.env.WPT_DEV_EXTRACT_SOURCE
        : process.env.WPT_DEV_EXTRACT_SOURCE)
      if (scripted) chosen = path.resolve(scripted)
      else {
        const options: Electron.OpenDialogOptions = { title: mode === 'redact' ? 'Choose a PDF to redact as a separate image-only copy' : mode === 'searchable'
          ? 'Choose a scanned PDF for a searchable copy' : mode === 'crop'
          ? 'Choose a saved PDF to crop a page' : 'Choose a saved PDF to extract pages',
          properties: ['openFile'], filters: pdfFilter }
        const parent = BrowserWindow.fromWebContents(event.sender)
        const result = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options)
        chosen = result.canceled || !result.filePaths[0] ? null : path.resolve(result.filePaths[0])
      }
    } catch { throw refuse('The PDF picker could not open. Try again.') }
    if (!chosen) return null
    return inspectAndGrant(event, mode, choice, chosen)
  })

  ipcMain.handle('extractPages:openOriginal', async (
    event, raw: unknown, mode: unknown = 'extract'
  ): Promise<ExtractSelection & { pageIndex: number }> => {
    assertTrusted(event)
    if (mode !== 'extract' && mode !== 'crop' && mode !== 'searchable' && mode !== 'redact')
      throw refuse('Choose a PDF copy operation.')
    watchSender(event.sender)
    if (sources.get(event.sender)?.saving) throw refuse('Finish saving the current copy first.')
    const request = parseOpenDocumentOriginalRequest(raw)
    const choice = (choices.get(event.sender) ?? 0) + 1
    choices.set(event.sender, choice)
    const verified = await verifyOpenDocumentOriginal(request, {
      authorizeOriginal, isActiveWorkingCopy, maxBytes: MAX_SOURCE_BYTES
    })
    const selection = await inspectAndGrant(event, mode, choice, verified.chosen, verified)
    return { ...selection, pageIndex: verified.sourceIndex }
  })

  ipcMain.handle('extractPages:info', async (event, id: unknown) => {
    const source = await sourceFor(event, id)
    if (source.saving || source.redaction) throw refuse('Choose the saved PDF again to extract pages.')
    if (source.info.bookmark_sections_status) return source.info
    const generation = source.generation
    const raw = await engine({ cmd: 'extract_info', path: source.canonical }, safeEngineError)
    const verified = extractInfoSchema.safeParse(raw)
    if (!verified.success || verified.data.source_sha256 !== source.info.source_sha256 ||
        verified.data.page_count !== source.info.page_count ||
        verified.data.labels.some((label, i) => label !== source.info.labels[i]) ||
        await sourceFor(event, id) !== source || source.generation !== generation || source.saving)
      throw refuse('The selected PDF changed. Choose it again before extracting pages.')
    currentSourceSync(event, source)
    source.info = verified.data
    return source.info
  })

  ipcMain.handle('extractPages:close', (event, id: unknown) => {
    assertTrusted(event)
    const source = sources.get(event.sender)
    if (source && source.id === id && !source.saving) {
      ++source.generation
      delete source.cropInfo
      delete source.cropPreview
      delete source.searchablePreview
      sources.delete(event.sender)
    }
  })

  ipcMain.handle('extractPages:invalidate', (event, id: unknown) => {
    assertTrusted(event)
    const source = sources.get(event.sender)
    if (source && source.id === id && !source.saving) {
      ++source.generation
      delete source.preview
      delete source.cropPreview
      delete source.searchablePreview
      delete source.redactionPreview
      delete source.redactionBatch
    }
  })

  ipcMain.handle('extractPages:preview', async (event, id: unknown, raw: unknown) => {
    const source = await sourceFor(event, id)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const plan = requestedPlan(raw, source.info)
    const generation = ++source.generation
    delete source.preview
    delete source.cropInfo
    delete source.cropPreview
    delete source.searchablePreview
    const native = await engine({ cmd: 'extract_preview', path: source.canonical, ...plan })
    if (await sourceFor(event, id) !== source || source.generation !== generation)
      throw new Error('The extraction preview changed. Preview the page order again.')
    const result = matchesPreview(native, source, plan)
    currentSourceSync(event, source)
    source.preview = { plan, result }
    return result
  })

  ipcMain.handle('extractPages:save', async (event, id: unknown, raw: unknown, token: unknown) => {
    const source = await sourceFor(event, id)
    if (source.saving) throw refuse('Finish saving the current copy first.')
    const plan = requestedPlan(raw, source.info)
    source.saving = true
    try {
      const pin = source.preview
      if (!pin || token !== pin.result.preview_id ||
          plan.source_sha256 !== pin.plan.source_sha256 ||
          plan.section_id !== pin.plan.section_id ||
          plan.page_indices.length !== pin.plan.page_indices.length ||
          plan.page_indices.some((index, position) => index !== pin.plan.page_indices[position]))
        throw refuse('Preview this exact page order before saving.')
      const { dir, name } = path.parse(source.chosen)
      let output: string | null
      try {
        const scripted = hiddenDevTest && process.env.WPT_DEV_EXTRACT_SAVE
        if (scripted) output = path.resolve(scripted)
        else {
          const options: Electron.SaveDialogOptions = { title: 'Save extracted pages as a new PDF',
            defaultPath: path.join(dir, name + ' - extracted.pdf'), filters: pdfFilter }
          const parent = BrowserWindow.fromWebContents(event.sender)
          const chosen = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options)
          output = chosen.canceled || !chosen.filePath ? null : path.resolve(chosen.filePath)
        }
      } catch { throw refuse('The save dialog could not open. Try again.') }
      if (!output) return null
      if (await sourceFor(event, id) !== source || source.preview !== pin)
        throw refuse('Preview this page order again before saving.')
      output = await destination(output, source)
      currentSourceSync(event, source, pin)
      const stage = createEditCopyStage(output)
      let saved: ExtractSaved | undefined
      try {
        const native = await engine({ cmd: 'extract_apply', path: source.canonical, ...plan,
          preview_id: pin.result.preview_id, output_path: stage.file })
        const outputSha256 = matchesApply(native, pin, stage.file)
        currentSourceSync(event, source, pin)
        // The helper hashes the *actual staged bytes* and links them into an
        // absent final name. Its callback is synchronous with the link, so a
        // late source swap or renderer teardown cannot publish old work.
        publishEditCopyStage(stage, output, outputSha256, () => currentSourceSync(event, source, pin))
        saved = { output, outputSha256 }
        delete source.preview
        return saved
      } finally {
        // Cleanup cannot turn a published PDF into an apparent failed save or
        // hide the original reason from an unsuccessful generation.
        let cleaned = false
        try { cleaned = cleanupEditCopyStage(stage, removeStage) } catch { /* report only the result status */ }
        if (!cleaned && saved) saved.cleanupIncomplete = true
      }
    } catch (error) {
      const safe = safeBoundaryError(error)
      if (/changed|choose the saved PDF again/i.test(safe.message))
        delete source.preview
      throw safe
    } finally {
      source.saving = false
    }
  })

  ipcMain.handle('cropPage:info', async (event, id: unknown, pageIndex: unknown): Promise<CropPageInfo> => {
    const source = await sourceFor(event, id)
    if (source.saving) throw refuse('Finish saving the current copy first.')
    if (!Number.isSafeInteger(pageIndex) || (pageIndex as number) < 0 ||
        (pageIndex as number) >= source.info.page_count)
      throw refuse('Choose a physical page in this PDF.')
    const generation = ++source.generation
    delete source.preview
    delete source.cropPreview
    delete source.cropInfo
    delete source.searchablePreview
    if (hiddenDevTest && process.env.WPT_DEV_CROP_INFO_FAIL_ONCE === '1' &&
        !source.devCropInfoFailedOnce) {
      source.devCropInfoFailedOnce = true
      throw refuse('The physical page could not be read. Retry this page.')
    }
    const native = await engine({ cmd: 'crop_page_info', path: source.canonical,
      source_sha256: source.info.source_sha256, page_index: pageIndex, include_images: true }, safeCropEngineError)
    if (await sourceFor(event, id) !== source || source.generation !== generation)
      throw refuse('The selected page changed. Inspect it again.')
    const info = matchesCropInfo(native, source, pageIndex as number)
    currentSourceSync(event, source)
    source.cropInfo = info
    return info
  })

  ipcMain.handle('cropPage:preview', async (event, id: unknown, raw: unknown): Promise<CropPagePreview> => {
    const source = await sourceFor(event, id)
    if (source.saving) throw refuse('Finish saving the current copy first.')
    const plan = requestedCropPlan(raw, source)
    const generation = ++source.generation
    delete source.preview
    delete source.cropPreview
    delete source.searchablePreview
    const native = await engine({ cmd: 'crop_page_preview', path: source.canonical,
      ...plan, include_images: true }, safeCropEngineError)
    if (await sourceFor(event, id) !== source || source.generation !== generation)
      throw refuse('The crop changed while it was being previewed. Preview again.')
    const result = matchesCropPreview(native, source, plan)
    currentSourceSync(event, source)
    source.cropPreview = { plan, result }
    return result
  })

  ipcMain.handle('cropPage:save', async (event, id: unknown, raw: unknown, token: unknown): Promise<ExtractSaved | null> => {
    const source = await sourceFor(event, id)
    if (source.saving) throw refuse('Finish saving the current copy first.')
    const plan = requestedCropPlan(raw, source)
    source.saving = true
    try {
      const pin = source.cropPreview
      if (!pin || token !== pin.result.preview_id ||
          plan.page_index !== pin.plan.page_index || plan.source_sha256 !== pin.plan.source_sha256 ||
          Object.keys(plan.margins).some(key =>
            plan.margins[key as keyof typeof plan.margins] !== pin.plan.margins[key as keyof typeof plan.margins]))
        throw refuse('Preview this exact crop before saving.')
      const { dir, name } = path.parse(source.chosen)
      let output: string | null
      try {
        const scripted = hiddenDevTest && process.env.WPT_DEV_CROP_SAVE
        if (scripted) output = path.resolve(scripted)
        else {
          const options: Electron.SaveDialogOptions = { title: 'Save cropped page as a new PDF',
            defaultPath: path.join(dir, name + ' - cropped.pdf'), filters: pdfFilter }
          const parent = BrowserWindow.fromWebContents(event.sender)
          const chosen = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options)
          output = chosen.canceled || !chosen.filePath ? null : path.resolve(chosen.filePath)
        }
      } catch { throw refuse('The save dialog could not open. Try again.') }
      if (!output) return null
      if (await sourceFor(event, id) !== source || source.cropPreview !== pin)
        throw refuse('Preview this crop again before saving.')
      output = await destination(output, source, 'cropped page')
      currentCropSync(event, source, pin)
      const stage = createEditCopyStage(output)
      let saved: ExtractSaved | undefined
      try {
        const native = await engine({ cmd: 'crop_page_apply', path: source.canonical,
          ...plan, preview_id: pin.result.preview_id, output_path: stage.file,
          include_images: false }, safeCropEngineError)
        const outputSha256 = matchesCropApply(native, pin, stage.file)
        currentCropSync(event, source, pin)
        publishEditCopyStage(stage, output, outputSha256, () => currentCropSync(event, source, pin))
        saved = { output, outputSha256 }
        delete source.cropPreview
        return saved
      } finally {
        let cleaned = false
        try { cleaned = cleanupEditCopyStage(stage, removeStage) } catch { /* report only result status */ }
        if (!cleaned && saved) saved.cleanupIncomplete = true
      }
    } catch (error) {
      const safe = safeBoundaryError(error)
      if (/changed|choose the saved PDF again/i.test(safe.message)) delete source.cropPreview
      throw safe
    } finally {
      source.saving = false
    }
  })

  ipcMain.handle('searchableCopy:preview', async (event, id: unknown, pageIndex: unknown,
    backend?: unknown): Promise<SearchableCopyPreview> => {
    const source = await sourceFor(event, id)
    if (source.saving) throw refuse('Finish saving the current copy first.')
    if (!Number.isSafeInteger(pageIndex) || (pageIndex as number) < 0 ||
        (pageIndex as number) >= source.info.page_count)
      throw refuse('Choose a physical page in this PDF.')
    if (backend !== undefined && !searchableCopyBackendSchema.safeParse(backend).success)
      throw refuse('Choose an available on-device text recognition backend.')
    const generation = ++source.generation
    delete source.preview
    delete source.cropInfo
    delete source.cropPreview
    delete source.searchablePreview
    const native = await engine({ cmd: 'searchable_copy_preview', path: source.canonical,
      source_sha256: source.info.source_sha256, page_index: pageIndex,
      ...(backend ? { backend } : {}), include_images: true }, safeSearchableEngineError)
    if (await sourceFor(event, id) !== source || source.generation !== generation)
      throw refuse('The searchable-page selection changed. Preview this page again.')
    const result = matchesSearchablePreview(native, source, pageIndex as number,
      backend as SearchableCopyBackend | undefined)
    currentSearchableSync(event, source)
    source.searchablePreview = { pageIndex: pageIndex as number, result }
    return result
  })

  ipcMain.handle('searchableCopy:save', async (event, id: unknown, pageIndex: unknown,
    token: unknown): Promise<ExtractSaved | null> => {
    const source = await sourceFor(event, id)
    if (source.saving) throw refuse('Finish saving the current copy first.')
    const pin = source.searchablePreview
    if (!pin || pin.pageIndex !== pageIndex || token !== pin.result.preview_id ||
        pin.result.word_count === 0)
      throw refuse('Preview this exact scanned page before saving.')
    source.saving = true
    try {
      const { dir, name } = path.parse(source.chosen)
      let output: string | null
      try {
        const scripted = hiddenDevTest && process.env.WPT_DEV_SEARCHABLE_SAVE
        if (scripted) output = path.resolve(scripted)
        else {
          const options: Electron.SaveDialogOptions = { title: 'Save searchable PDF as a new copy',
            defaultPath: path.join(dir, name + ' - searchable.pdf'), filters: pdfFilter }
          const parent = BrowserWindow.fromWebContents(event.sender)
          const chosen = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options)
          output = chosen.canceled || !chosen.filePath ? null : path.resolve(chosen.filePath)
        }
      } catch { throw refuse('The save dialog could not open. Try again.') }
      if (!output) return null
      if (await sourceFor(event, id) !== source || source.searchablePreview !== pin)
        throw refuse('Preview this scanned page again before saving.')
      output = await destination(output, source, 'searchable copy')
      currentSearchableSync(event, source, pin)
      const stage = createEditCopyStage(output)
      let saved: ExtractSaved | undefined
      try {
        const native = await engine({ cmd: 'searchable_copy_apply', path: source.canonical,
          source_sha256: source.info.source_sha256, page_index: pin.pageIndex,
          backend: pin.result.backend, preview_id: pin.result.preview_id,
          output_path: stage.file }, safeSearchableEngineError)
        const outputSha256 = matchesSearchableApply(native, pin, stage.file)
        currentSearchableSync(event, source, pin)
        publishEditCopyStage(stage, output, outputSha256,
          () => currentSearchableSync(event, source, pin))
        saved = { output, outputSha256 }
        delete source.searchablePreview
        return saved
      } finally {
        let cleaned = false
        try { cleaned = cleanupEditCopyStage(stage, removeStage) } catch { /* report only result status */ }
        if (!cleaned && saved) saved.cleanupIncomplete = true
      }
    } catch (error) {
      const safe = safeBoundaryError(error)
      if (/changed|choose the saved PDF again/i.test(safe.message)) delete source.searchablePreview
      throw safe
    } finally {
      source.saving = false
    }
  })

  function redactionPageNumber(raw: unknown, source: SourceGrant): number {
    if (typeof raw !== 'number' || !Number.isSafeInteger(raw) || raw < 0 || raw >= source.info.page_count)
      throw refuse('Choose a physical page in this PDF.')
    return raw
  }

  ipcMain.handle('redactionCopy:page', async (event, id: unknown, rawIndex: unknown) => {
    const source = await sourceFor(event, id, true)
    if (source.saving) throw refuse('Finish saving the current copy first.')
    const pageIndex = redactionPageNumber(rawIndex, source)
    const generation = ++source.generation
    delete source.redactionPage
    if (source.redactionBatch) delete source.redactionBatch.displayed
    delete source.redactionPreview
    const response = redactionCopyInfoSchema.safeParse(await engine({ cmd: 'redaction_copy_info',
      path: source.canonical, source_sha256: source.info.source_sha256, page_index: pageIndex,
      include_images: true }, redactionError))
    if (source.generation !== generation) throw refuse('The selected page changed.')
    currentSourceSync(event, source)
    if (!response.success || !response.data.before_png || !response.data.width_pixels || !response.data.height_pixels ||
        response.data.source_sha256 !== source.info.source_sha256 || response.data.page_index !== pageIndex ||
        response.data.page_count !== source.info.page_count || response.data.label !== source.info.labels[pageIndex])
      throw redactionError(undefined)
    source.redactionPage = { index: pageIndex, width: response.data.width_pixels, height: response.data.height_pixels,
      pngDigest: createHash('sha256').update(response.data.before_png).digest('hex') }
    return response.data
  })

  ipcMain.handle('redactionCopy:preview', async (event, id: unknown, rawIndex: unknown, rawRect: unknown) => {
    const source = await sourceFor(event, id, true)
    if (source.saving) throw refuse('Finish saving the current copy first.')
    const pageIndex = redactionPageNumber(rawIndex, source)
    const page = source.redactionPage
    const rect = redactionCopyRectSchema.safeParse(rawRect)
    if (!page || page.index !== pageIndex) throw refuse('Load the original page before placing the redaction.')
    if (!rect.success) throw redactionError('REDACTION_INVALID_RECT')
    const generation = ++source.generation
    delete source.redactionBatch
    delete source.redactionPreview
    const response = redactionCopyPreviewSchema.safeParse(await engine({ cmd: 'redaction_copy_preview',
      path: source.canonical, source_sha256: source.info.source_sha256, page_index: pageIndex,
      rect: rect.data, include_images: true }, redactionError))
    if (generation !== source.generation || page !== source.redactionPage) throw refuse('The selected redaction changed.')
    currentSourceSync(event, source)
    if (!response.success || !response.data.before_png || !response.data.after_png ||
        createHash('sha256').update(response.data.before_png).digest('hex') !== page.pngDigest ||
        response.data.page_index !== pageIndex || response.data.page_count !== source.info.page_count ||
        response.data.source_sha256 !== source.info.source_sha256 || response.data.label !== source.info.labels[pageIndex] ||
        response.data.width_pixels !== page.width || response.data.height_pixels !== page.height ||
        !sameBox(response.data.rect, rect.data)) throw redactionError(undefined)
    source.redactionPreview = response.data
    return response.data
  })

  ipcMain.handle('redactionBatch:preview', async (event, id: unknown, rawAreas: unknown, rawIndex: unknown) => {
    const source = await sourceFor(event, id, true)
    if (source.saving) throw refuse('Finish saving the current copy first.')
    const pageIndex = redactionPageNumber(rawIndex, source)
    const page = source.redactionPage
    const parsed = redactionBatchAreasSchema.safeParse(rawAreas)
    const previous = source.redactionBatch
    // Discard old authority before an asynchronous call or any rejection of a changed draft.
    if (!parsed.success || !previous || !sameRedactionAreas(previous.areas, parsed.data)) delete source.redactionBatch
    if (source.redactionBatch) delete source.redactionBatch.displayed
    delete source.redactionPreview
    const generation = ++source.generation
    if (!parsed.success || parsed.data.some(area => area.page_index >= source.info.page_count) ||
        !parsed.data.some(area => area.page_index === pageIndex))
      throw refuse('Choose 1 to 64 valid areas, including one on the page you want to review.')
    if (!page || page.index !== pageIndex) throw refuse('Load the original page before reviewing its redactions.')
    const result = redactionBatchPreviewSchema.safeParse(await engine({ cmd: 'redaction_batch_preview',
      path: source.canonical, source_sha256: source.info.source_sha256, areas: parsed.data,
      page_index: pageIndex, include_images: true }, redactionError))
    if (generation !== source.generation || page !== source.redactionPage) throw refuse('The redaction selection changed.')
    currentSourceSync(event, source)
    if (!result.success) throw redactionError(undefined)
    const preview = result.data
    if (!preview.before_png || !preview.after_png ||
        createHash('sha256').update(preview.before_png).digest('hex') !== page.pngDigest ||
        preview.source_sha256 !== source.info.source_sha256 || preview.page_index !== pageIndex ||
        preview.page_count !== source.info.page_count || preview.label !== source.info.labels[pageIndex] ||
        preview.width_pixels !== page.width || preview.height_pixels !== page.height ||
        !sameRedactionAreas(preview.areas, parsed.data)) throw redactionError(undefined)
    const pin = source.redactionBatch
    if (pin && (pin.batchId !== preview.batch_id ||
        !pin.areas.every((area, i) => sameBox(area.mask_pixels, preview.areas[i].mask_pixels)) ||
        (pin.reviewed.has(pageIndex) && pin.reviewed.get(pageIndex) !== preview.page_preview_id))) {
      delete source.redactionBatch
      throw refuse('The redacted pages changed. Review each affected page again.')
    }
    source.redactionBatch = { batchId: preview.batch_id, areas: preview.areas,
      reviewed: pin?.reviewed ?? new Map(), displayed: { page: pageIndex, receipt: preview.page_preview_id } }
    return preview
  })

  ipcMain.handle('redactionBatch:review', async (event, id: unknown, batchId: unknown, rawPage: unknown, receipt: unknown) => {
    const source = await sourceFor(event, id, true)
    const pin = source.redactionBatch
    currentSourceSync(event, source)
    if (source.saving || !pin || pin.batchId !== batchId || !pin.displayed ||
        pin.displayed.page !== rawPage || pin.displayed.receipt !== receipt ||
        source.redactionPage?.index !== rawPage)
      throw refuse('Preview this physical page again before marking it reviewed.')
    pin.reviewed.set(pin.displayed.page, pin.displayed.receipt)
  })

  ipcMain.handle('redactionBatch:save', async (event, id: unknown, batchId: unknown) => {
    const source = await sourceFor(event, id, true)
    const pin = source.redactionBatch
    if (!pin || pin.batchId !== batchId || pin.areas.some(area => !pin.reviewed.has(area.page_index)))
      throw refuse('Review every affected physical page before saving this copy.')
    const recheck = (): void => {
      currentSourceSync(event, source)
      if (source.redactionBatch !== pin) throw refuse('The redaction selection changed.')
    }
    return saveRedaction(event, source, recheck, async outputPath => {
      const reviewed = [...pin.reviewed].map(([page_index, page_preview_id]) => ({ page_index, page_preview_id }))
      const result = redactionBatchApplySchema.safeParse(await engine({ cmd: 'redaction_batch_apply',
        path: source.canonical, source_sha256: source.info.source_sha256, batch_id: pin.batchId,
        areas: pin.areas.map(({ page_index, rect }) => ({ page_index, rect })),
        reviewed_pages: reviewed, output_path: outputPath }, redactionError))
      if (!result.success || result.data.output_path !== outputPath || result.data.source_sha256 !== source.info.source_sha256 ||
          result.data.page_count !== source.info.page_count || result.data.batch_id !== pin.batchId ||
          !sameRedactionAreas(result.data.areas, pin.areas) ||
          !result.data.verified_pages.every(item => pin.reviewed.get(item.page_index) === item.page_preview_id) ||
          !result.data.areas.every((area, i) => sameBox(area.mask_pixels, pin.areas[i].mask_pixels)))
        throw redactionError(undefined)
      return result.data.output_sha256
    })
  })

  ipcMain.handle('redactionCopy:save', async (event, id: unknown, token: unknown): Promise<ExtractSaved | null> => {
    const source = await sourceFor(event, id, true)
    const pin = source.redactionPreview
    if (source.saving) throw refuse('Finish saving the current copy first.')
    if (!pin || token !== pin.preview_id) throw refuse('Preview the selected redaction before saving.')
    const recheck = (): void => {
      currentSourceSync(event, source)
      if (source.redactionPreview !== pin) throw refuse('The redaction changed. Preview the selected rectangle again.')
    }
    return saveRedaction(event, source, recheck, async outputPath => {
      const result = redactionCopyApplySchema.safeParse(await engine({ cmd: 'redaction_copy_apply',
        path: source.canonical, source_sha256: pin.source_sha256, page_index: pin.page_index,
        rect: pin.rect, preview_id: pin.preview_id, output_path: outputPath }, redactionError))
      if (!result.success || result.data.output_path !== outputPath || result.data.source_sha256 !== pin.source_sha256 ||
          result.data.page_count !== pin.page_count || result.data.page_index !== pin.page_index ||
          result.data.label !== pin.label || result.data.preview_id !== pin.preview_id ||
          result.data.width_pixels !== pin.width_pixels || result.data.height_pixels !== pin.height_pixels ||
          !sameBox(result.data.rect, pin.rect) || !sameBox(result.data.mask_pixels, pin.mask_pixels))
        throw redactionError(undefined)
      return result.data.output_sha256
    })
  })

  async function saveRedaction(event: IpcMainInvokeEvent, source: SourceGrant, recheck: () => void,
    apply: (outputPath: string) => Promise<string>): Promise<ExtractSaved | null> {
    if (source.saving) throw refuse('Finish saving the current copy first.')
    source.saving = true
    try {
      const scripted = hiddenDevTest && process.env.WPT_DEV_REDACTION_SAVE
      let output = scripted ? path.resolve(scripted) : null
      if (!output) {
        const { dir, name } = path.parse(source.chosen)
        const options: Electron.SaveDialogOptions = { title: 'Save image-only redacted PDF',
          defaultPath: path.join(dir, name + ' (redacted).pdf'), filters: pdfFilter }
        const parent = BrowserWindow.fromWebContents(event.sender)
        const choice = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options)
        if (choice.canceled || !choice.filePath) return null
        output = choice.filePath
      }
      output = await destination(output, source, 'redacted copy')
      recheck()
      const stage = createEditCopyStage(output)
      let saved: ExtractSaved | undefined
      let failure: ExtractUserError | undefined
      try {
        const outputSha256 = await apply(stage.file)
        publishEditCopyStage(stage, output, outputSha256, recheck, redactionOutputByteLimit)
        saved = { output, outputSha256 }
        delete source.redactionPreview
        delete source.redactionBatch
        return saved
      } catch (error) {
        failure = safeBoundaryError(error)
        throw failure
      } finally {
        const cleaned = cleanupEditCopyStage(stage, removeStage)
        if (saved && !cleaned) saved.cleanupIncomplete = true
        if (failure && !cleaned) throw refuse(failure.message + ' A private temporary copy may remain in the selected folder.')
      }
    } catch (error) {
      throw safeBoundaryError(error)
    } finally {
      source.saving = false
    }
  }
}
