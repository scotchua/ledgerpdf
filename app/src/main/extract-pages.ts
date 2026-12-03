import { randomUUID } from 'node:crypto'
import { lstat, realpath, stat } from 'node:fs/promises'
import { realpathSync, statSync } from 'node:fs'
import path from 'node:path'
import { BrowserWindow, ipcMain, type Dialog, type IpcMainInvokeEvent, type WebContents } from 'electron'
import { extractApplySchema, extractInfoSchema, extractPlanSchema, extractPreviewSchema,
  type ExtractInfo, type ExtractPlan, type ExtractPreview, type ExtractSaved,
  type ExtractSelection } from '../shared/extract-pages'
import { cropPageApplySchema, cropPageInfoSchema, cropPagePlanSchema, cropPagePreviewSchema,
  type CropPageInfo, type CropPagePlan, type CropPagePreview } from '../shared/crop-page'
import { searchableCopyApplySchema, searchableCopyBackendSchema, searchableCopyInfoSchema,
  searchableCopyPreviewSchema, type SearchableCopyBackend, type SearchableCopyPreview } from '../shared/searchable-copy'
import { cleanupEditCopyStage, createEditCopyStage, publishEditCopyStage,
  sha256FileSync } from '../mcp/edit-copy-file'

const MAX_SOURCE_BYTES = 128 * 1024 * 1024
interface PickedPdf { chosen: string; canonical: string; dev: bigint; ino: bigint }
interface SourceGrant extends PickedPdf {
  id: string
  info: ExtractInfo
  generation: number
  preview?: { plan: ExtractPlan; result: ExtractPreview }
  cropInfo?: CropPageInfo
  cropPreview?: { plan: CropPagePlan; result: CropPagePreview }
  searchablePreview?: { pageIndex: number; result: SearchableCopyPreview }
  devCropInfoFailedOnce?: boolean
  saving: boolean
}
interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  hiddenDevTest: boolean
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
  if (isActiveWorkingCopy?.(file.canonical)) return true
  return [file.chosen, file.canonical].some(location =>
    location.split(path.sep).some(part => /^\.ledgerpdf-edit-copy-/i.test(part)))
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
    case 'SEARCHABLE_NO_BACKEND': return refuse('On-device text recognition is unavailable. Check the local OCR installation and try again.')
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
  if ((error as NodeJS.ErrnoException | null)?.code === 'EEXIST')
    return refuse('That destination already exists. Choose a new PDF filename.')
  return refuse('The PDF copy could not be prepared safely. The source PDF was not modified.')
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
  removeStage, isActiveWorkingCopy }: Dependencies): void {
  const sources = new WeakMap<WebContents, SourceGrant>()
  const choices = new WeakMap<WebContents, number>()
  const watched = new WeakSet<WebContents>()
  const pdfFilter = [{ name: 'PDF document', extensions: ['pdf'] }]

  async function sourceFor(event: IpcMainInvokeEvent, id: unknown): Promise<SourceGrant> {
    assertTrusted(event)
    const source = sources.get(event.sender)
    if (!source || source.id !== id || !await stillPicked(source))
      throw refuse('Choose the saved PDF again.')
    return source
  }

  function currentSourceSync(event: IpcMainInvokeEvent, source: SourceGrant,
    pin?: NonNullable<SourceGrant['preview']>): void {
    try {
      assertTrusted(event)
      if (event.sender.isDestroyed?.() || sources.get(event.sender) !== source ||
          (pin && source.preview !== pin))
        throw refuse('The extraction selection changed. Preview the pages again.')
      const canonical = realpathSync(source.chosen)
      const info = statSync(canonical, { bigint: true })
      if (canonical !== source.canonical || !info.isFile() || info.dev !== source.dev ||
          info.ino !== source.ino || info.size > BigInt(MAX_SOURCE_BYTES) ||
          sha256FileSync(canonical, MAX_SOURCE_BYTES) !== source.info.source_sha256)
        throw refuse('The selected PDF changed. Choose it again before extracting pages.')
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

  ipcMain.handle('extractPages:open', async (event, mode: unknown = 'extract'): Promise<ExtractSelection | null> => {
    assertTrusted(event)
    if (mode !== 'extract' && mode !== 'crop' && mode !== 'searchable')
      throw refuse('Choose a PDF copy operation.')
    if (!watched.has(event.sender)) {
      const sender = event.sender
      const revoke = (): void => {
        sources.delete(sender)
        choices.set(sender, (choices.get(sender) ?? 0) + 1)
      }
      sender.on('did-navigate', revoke)
      sender.on('render-process-gone', revoke)
      sender.once('destroyed', revoke)
      watched.add(sender)
    }
    if (sources.get(event.sender)?.saving) throw refuse('Finish saving the current copy first.')
    const choice = (choices.get(event.sender) ?? 0) + 1
    choices.set(event.sender, choice)
    let chosen: string | null
    try {
      const scripted = hiddenDevTest && (mode === 'searchable'
        ? process.env.WPT_DEV_SEARCHABLE_SOURCE || process.env.WPT_DEV_EXTRACT_SOURCE
        : mode === 'crop' ? process.env.WPT_DEV_CROP_SOURCE || process.env.WPT_DEV_EXTRACT_SOURCE
        : process.env.WPT_DEV_EXTRACT_SOURCE)
      if (scripted) chosen = path.resolve(scripted)
      else {
        const options: Electron.OpenDialogOptions = { title: mode === 'searchable'
          ? 'Choose a scanned PDF for a searchable copy' : mode === 'crop'
          ? 'Choose a saved PDF to crop a page' : 'Choose a saved PDF to extract pages',
          properties: ['openFile'], filters: pdfFilter }
        const parent = BrowserWindow.fromWebContents(event.sender)
        const result = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options)
        chosen = result.canceled || !result.filePaths[0] ? null : path.resolve(result.filePaths[0])
      }
    } catch { throw refuse('The PDF picker could not open. Try again.') }
    if (!chosen) return null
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
    const raw = await engine({ cmd: mode === 'searchable' ? 'searchable_copy_info' : 'extract_info',
      path: file.canonical }, mode === 'searchable' ? safeSearchableEngineError : safeEngineError)
    const checked = (mode === 'searchable' ? searchableCopyInfoSchema : extractInfoSchema).safeParse(raw)
    if (!checked.success) throw new Error('The PDF page count or labels could not be verified.')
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
    } catch (error) { throw safeBoundaryError(error) }
    const prior = sources.get(event.sender)
    if (prior) { ++prior.generation; delete prior.preview; delete prior.cropInfo; delete prior.cropPreview; delete prior.searchablePreview }
    const grant: SourceGrant = { ...file, id: randomUUID(), info: checked.data,
      generation: 0, saving: false }
    sources.set(event.sender, grant)
    return { sourceId: grant.id, name: path.basename(chosen), ...grant.info }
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
}
