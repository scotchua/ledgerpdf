import { randomUUID } from 'node:crypto'
import { lstat, realpath, stat } from 'node:fs/promises'
import { realpathSync, statSync } from 'node:fs'
import path from 'node:path'
import { BrowserWindow, ipcMain, type Dialog, type IpcMainInvokeEvent, type WebContents } from 'electron'
import { extractApplySchema, extractInfoSchema, extractPlanSchema, extractPreviewSchema,
  type ExtractInfo, type ExtractPlan, type ExtractPreview, type ExtractSaved,
  type ExtractSelection } from '../shared/extract-pages'
import { cleanupEditCopyStage, createEditCopyStage, publishEditCopyStage,
  sha256FileSync } from '../mcp/edit-copy-file'

const MAX_SOURCE_BYTES = 128 * 1024 * 1024
interface PickedPdf { chosen: string; canonical: string; dev: bigint; ino: bigint }
interface SourceGrant extends PickedPdf {
  id: string
  info: ExtractInfo
  generation: number
  preview?: { plan: ExtractPlan; result: ExtractPreview }
  saving: boolean
}
interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  hiddenDevTest: boolean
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
function safeBoundaryError(error: unknown): ExtractUserError {
  if (error instanceof ExtractUserError) return error
  if ((error as NodeJS.ErrnoException | null)?.code === 'EEXIST')
    return refuse('That destination already exists. Choose a new PDF filename.')
  return refuse('The PDF copy could not be prepared safely. The source PDF was not modified.')
}

async function destination(output: string, source: SourceGrant): Promise<string> {
  const selected = path.resolve(output)
  if (path.extname(selected).toLowerCase() !== '.pdf' ||
      selected === source.chosen || selected === source.canonical)
    throw refuse('Choose a new PDF filename for the extracted pages.')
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

/** A person-selected source and output, separate from the open binder. */
export function registerExtractPagesIpc({ assertTrusted, runEngine, dialog, hiddenDevTest,
  removeStage }: Dependencies): void {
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

  async function engine(command: object): Promise<unknown> {
    try {
      const reply = await runEngine(command)
      if (!reply.ok || !reply.result) throw safeEngineError(reply.error)
      return reply.result
    } catch (error) {
      if (error instanceof ExtractUserError) throw error
      throw safeEngineError(undefined)
    }
  }

  ipcMain.handle('extractPages:open', async (event): Promise<ExtractSelection | null> => {
    assertTrusted(event)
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
      const scripted = hiddenDevTest && process.env.WPT_DEV_EXTRACT_SOURCE
      if (scripted) chosen = path.resolve(scripted)
      else {
        const options: Electron.OpenDialogOptions = { title: 'Choose a saved PDF to extract pages',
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
    const raw = await engine({ cmd: 'extract_info', path: file.canonical })
    const checked = extractInfoSchema.safeParse(raw)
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
    if (prior) { ++prior.generation; delete prior.preview }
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
      sources.delete(event.sender)
    }
  })

  ipcMain.handle('extractPages:invalidate', (event, id: unknown) => {
    assertTrusted(event)
    const source = sources.get(event.sender)
    if (source && source.id === id && !source.saving) {
      ++source.generation
      delete source.preview
    }
  })

  ipcMain.handle('extractPages:preview', async (event, id: unknown, raw: unknown) => {
    const source = await sourceFor(event, id)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const plan = requestedPlan(raw, source.info)
    const generation = ++source.generation
    delete source.preview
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
}
