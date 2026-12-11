import { randomUUID } from 'node:crypto'
import { lstat, realpath, stat } from 'node:fs/promises'
import { realpathSync, statSync } from 'node:fs'
import path from 'node:path'
import { BrowserWindow, ipcMain, type Dialog, type IpcMainInvokeEvent, type WebContents } from 'electron'
import { NATIVE_NOTE_MAX_PAGES, normalizeNoteAuthor, normalizeNoteContents,
  type NativeNoteOpenRequest } from '../shared/native-note'
import { TEXT_HIGHLIGHT_COLORS, rangeProblem, rangeText, textHighlightApplySchema, textHighlightInfoSchema,
  textHighlightPlanSchema, textHighlightPreviewSchema, visibleHighlightAuthor,
  type TextHighlightInfo, type TextHighlightPlan, type TextHighlightPreview, type TextHighlightSaved,
  type TextHighlightSelection } from '../shared/text-highlight'
import { cleanupEditCopyStage, createEditCopyStage, isEditCopyStagePath, publishEditCopyStage,
  sha256FileSync } from '../mcp/edit-copy-file'
import { authorizeNativeOriginal } from './edit-copy'

const MAX_SOURCE_BYTES = 128 * 1024 * 1024
const UNAVAILABLE = 'This page has no verified original PDF to highlight. Open the PDF itself.'

interface HighlightGrant {
  id: string
  chosen: string
  canonical: string
  dev: bigint
  ino: bigint
  sha256: string
  pageIndex: number
  rotate: number
  info: TextHighlightInfo
  generation: number
  preview?: { plan: TextHighlightPlan; result: TextHighlightPreview }
  saving: boolean
}

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showSaveDialog'>
  hiddenDevTest: boolean
  /**
   * Person-opened sources only (never an agent-pushed one): returns the granted
   * path or throws. Asked again before every read and before publication.
   */
  authorizeOriginal?: (path: string) => string
  /** The open binder's private de-marked sibling, held by the main process. */
  isActiveWorkingCopy?: (canonical: string) => boolean
  /** Test seam; the production cleanup still pins the private directory. */
  removeStage?: (directory: string) => void
}

class HighlightUserError extends Error {}
const refuse = (message: string): HighlightUserError => new HighlightUserError(message)

function safeEngineError(reason: unknown): HighlightUserError {
  const code = typeof reason === 'string' ? /\bHIGHLIGHT_[A-Z_]+\b/.exec(reason)?.[0] : undefined
  switch (code) {
    case 'HIGHLIGHT_SOURCE_CHANGED': return refuse('The PDF changed. Reopen the page before highlighting.')
    case 'HIGHLIGHT_OUTPUT_EXISTS': return refuse('That destination already exists. Choose a new PDF filename.')
    case 'HIGHLIGHT_INVALID_SELECTION': return refuse('Choose consecutive words on the page.')
    case 'HIGHLIGHT_STALE_SELECTION': return refuse('The words you chose no longer match the page. Select them again.')
    case 'HIGHLIGHT_UNSUPPORTED_PLACEMENT':
      return refuse('Those words cannot be highlighted exactly (hidden, covered, rotated or overlapping text). Choose other words.')
    case 'HIGHLIGHT_INVALID_TEXT': return refuse('Enter an author and a comment within the limits, without control characters.')
    case 'HIGHLIGHT_VERIFY_FAILED': return refuse('The highlight copy could not be verified. The source PDF was not modified.')
    case 'HIGHLIGHT_WRITE_FAILED': return refuse('The PDF copy could not be saved at that destination. Choose another filename or folder.')
    case 'HIGHLIGHT_UNSUPPORTED_PDF': return refuse('This PDF cannot safely receive a highlight copy. It may be encrypted, signed, layered or contain scripts.')
    default: return refuse('The highlight copy could not be prepared safely. The source PDF was not modified.')
  }
}

function safeBoundaryError(error: unknown): HighlightUserError {
  if (error instanceof HighlightUserError) return error
  if ((error as NodeJS.ErrnoException | null)?.code === 'EEXIST' ||
      (error instanceof Error && error.message.startsWith('Refusing to overwrite an existing destination')))
    return refuse('That destination already exists. Choose a new PDF filename.')
  return refuse('The highlight copy could not be prepared safely. The source PDF was not modified.')
}

function openRequest(raw: unknown): NativeNoteOpenRequest {
  if (typeof raw !== 'object' || !raw) throw refuse(UNAVAILABLE)
  const { path: file, sha256, pageCount, sourceIndex, rotate } = raw as Partial<NativeNoteOpenRequest>
  if (typeof file !== 'string' || !file || file.length > 4096 || file.includes('\0') || !path.isAbsolute(file) ||
      typeof sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(sha256) ||
      typeof pageCount !== 'number' || !Number.isSafeInteger(pageCount) || pageCount < 1 || pageCount > NATIVE_NOTE_MAX_PAGES ||
      typeof sourceIndex !== 'number' || !Number.isSafeInteger(sourceIndex) || sourceIndex < 0 || sourceIndex >= pageCount ||
      typeof rotate !== 'number' || ![0, 90, 180, 270].includes(rotate))
    throw refuse(UNAVAILABLE)
  return { path: file, sha256, pageCount, sourceIndex, rotate }
}

/**
 * The person's chosen word endpoints, normalized. The range is checked here against the words the
 * engine itself reported for this page, and the engine checks it again against the page text.
 */
function planFor(raw: unknown, grant: HighlightGrant): TextHighlightPlan {
  const { startWord, endWord, text, author, contents, color, style } =
    (typeof raw === 'object' && raw ? raw : {}) as Record<string, unknown>
  const words = grant.info.words
  const problem = typeof startWord === 'number' && typeof endWord === 'number'
    ? rangeProblem(words, startWord, endWord) : 'Choose consecutive words on the page.'
  if (problem) throw refuse(problem)
  const range = rangeText(words, startWord as number, endWord as number)
  if (text !== range) throw refuse('The words you chose no longer match the page. Select them again.')
  const note = typeof contents === 'string' ? normalizeNoteContents(contents) : contents
  const parsed = textHighlightPlanSchema.safeParse({
    source_sha256: grant.sha256, page_index: grant.pageIndex, binder_rotate: grant.rotate,
    start_word: startWord, end_word: endWord, expected_text: range,
    author: typeof author === 'string' ? normalizeNoteAuthor(author) : author,
    ...(note === '' || note === undefined ? {} : { contents: note }),
    color: (TEXT_HIGHLIGHT_COLORS as readonly unknown[]).includes(color) ? color : undefined,
    ...(style === undefined || style === 'highlight' ? {} : { style }), by: 'user'
  })
  if (!parsed.success) throw refuse('Choose the words and enter an author, a color and an optional comment within the limits.')
  return parsed.data
}

const samePlan = (a: TextHighlightPlan, b: TextHighlightPlan): boolean =>
  a.source_sha256 === b.source_sha256 && a.page_index === b.page_index && a.binder_rotate === b.binder_rotate &&
  a.start_word === b.start_word && a.end_word === b.end_word && a.expected_text === b.expected_text &&
  a.author === b.author && a.contents === b.contents && a.color === b.color && a.style === b.style && a.by === b.by

const sameBox = (a: readonly number[], b: readonly number[]): boolean =>
  a.length === b.length && a.every((value, index) => value === b[index])

function matchesInfo(raw: unknown, request: NativeNoteOpenRequest): TextHighlightInfo {
  const parsed = textHighlightInfoSchema.safeParse(raw)
  if (!parsed.success || !parsed.data.before_png || parsed.data.source_sha256 !== request.sha256 ||
      parsed.data.page_count !== request.pageCount || parsed.data.page_index !== request.sourceIndex ||
      parsed.data.binder_rotation !== request.rotate)
    throw refuse('The page could not be verified against the PDF. Reopen the page.')
  return parsed.data
}

function matchesPreview(raw: unknown, grant: HighlightGrant, plan: TextHighlightPlan): TextHighlightPreview {
  const parsed = textHighlightPreviewSchema.safeParse(raw)
  const info = grant.info
  if (!parsed.success || !parsed.data.before_png || !parsed.data.after_png ||
      parsed.data.source_sha256 !== grant.sha256 || parsed.data.page_count !== info.page_count ||
      parsed.data.page_index !== grant.pageIndex || parsed.data.binder_rotation !== grant.rotate ||
      parsed.data.rotation !== info.rotation || !sameBox(parsed.data.crop_box, info.crop_box) ||
      !sameBox(parsed.data.display_size, info.display_size) ||
      parsed.data.start_word !== plan.start_word || parsed.data.end_word !== plan.end_word ||
      parsed.data.text !== plan.expected_text || parsed.data.color !== plan.color ||
      parsed.data.style !== (plan.style ?? 'highlight') ||
      parsed.data.attribution !== 'user' ||
      parsed.data.author !== visibleHighlightAuthor(plan.author, 'user') || parsed.data.contents !== plan.contents)
    throw refuse('The highlight preview does not match this page and selection. Preview again.')
  return parsed.data
}

function matchesApply(raw: unknown, pin: NonNullable<HighlightGrant['preview']>, output: string): string {
  const parsed = textHighlightApplySchema.safeParse(raw)
  const preview = pin.result
  if (!parsed.success || parsed.data.output_path !== output || parsed.data.preview_id !== preview.preview_id ||
      parsed.data.source_sha256 !== preview.source_sha256 || parsed.data.page_index !== preview.page_index ||
      parsed.data.binder_rotation !== preview.binder_rotation ||
      parsed.data.start_word !== preview.start_word || parsed.data.end_word !== preview.end_word ||
      parsed.data.text !== preview.text || parsed.data.line_count !== preview.line_count ||
      parsed.data.rects.length !== preview.rects.length ||
      parsed.data.rects.some((rect, at) => !sameBox(rect, preview.rects[at])) ||
      parsed.data.color !== preview.color || parsed.data.style !== preview.style ||
      parsed.data.author !== preview.author ||
      parsed.data.contents !== preview.contents || parsed.data.attribution !== preview.attribution)
    throw refuse('The engine reported a save, but the highlight copy could not be verified. Check the destination before trying again.')
  return parsed.data.output_sha256
}

async function picked(chosen: string): Promise<{ canonical: string; dev: bigint; ino: bigint }> {
  const canonical = await realpath(chosen)
  const info = await stat(canonical, { bigint: true })
  if (!info.isFile() || info.size > BigInt(MAX_SOURCE_BYTES) || path.extname(canonical).toLowerCase() !== '.pdf')
    throw new Error('Choose a saved PDF up to 128 MiB.')
  return { canonical, dev: info.dev, ino: info.ino }
}

async function stillPicked(grant: HighlightGrant): Promise<boolean> {
  try {
    const current = await picked(grant.chosen)
    return current.canonical === grant.canonical && current.dev === grant.dev && current.ino === grant.ino
  } catch { return false }
}

async function destination(output: string, grant: HighlightGrant): Promise<string> {
  const selected = path.resolve(output)
  if (path.extname(selected).toLowerCase() !== '.pdf' || selected === grant.chosen || selected === grant.canonical)
    throw refuse('Choose a new PDF filename for the highlight copy.')
  try {
    await lstat(selected)
    throw refuse('That destination already exists. Choose a new PDF filename.')
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw safeBoundaryError(error)
  }
  return selected
}

/**
 * Highlight chosen printed words on a SEPARATE copy of the PDF behind the page being viewed. The
 * renderer's record of the page and its word endpoints are only claims; the source is the exact
 * file, bytes and physical page the person opened, proven again here against the person's own
 * input grant, and the engine derives every quadrilateral from that page's own text. The original
 * and the open binder are never written; the copy is published only to a new file the person
 * names in a native save dialog. Canceling that dialog changes nothing.
 */
export function registerTextHighlightIpc({ assertTrusted, runEngine, dialog, hiddenDevTest, authorizeOriginal,
  isActiveWorkingCopy, removeStage }: Dependencies): void {
  const grants = new WeakMap<WebContents, HighlightGrant>()
  /** Latest open request per window, so a slow earlier one cannot replace a later one. */
  const choices = new WeakMap<WebContents, number>()
  const watched = new WeakSet<WebContents>()
  const pdfFilter = [{ name: 'PDF document', extensions: ['pdf'] }]

  async function grantFor(event: IpcMainInvokeEvent, id: unknown): Promise<HighlightGrant> {
    assertTrusted(event)
    const grant = grants.get(event.sender)
    if (!grant || grant.id !== id || !await stillPicked(grant)) throw refuse('Open the page again to highlight text.')
    return grant
  }

  /** Synchronous, so publication can call it in the same turn as the final link. */
  function currentSync(event: IpcMainInvokeEvent, grant: HighlightGrant, pin?: NonNullable<HighlightGrant['preview']>): void {
    try {
      assertTrusted(event)
      if (event.sender.isDestroyed?.() || grants.get(event.sender) !== grant || (pin && grant.preview !== pin))
        throw refuse('The highlight changed. Preview it again.')
      if (!authorizeOriginal || authorizeNativeOriginal(grant.chosen, authorizeOriginal) !== grant.canonical)
        throw refuse('The PDF is no longer one you opened in this session. Reopen the page.')
      const canonical = realpathSync.native(grant.chosen)
      const info = statSync(canonical, { bigint: true })
      if (canonical !== grant.canonical || !info.isFile() || info.dev !== grant.dev || info.ino !== grant.ino ||
          info.size > BigInt(MAX_SOURCE_BYTES) || sha256FileSync(canonical, MAX_SOURCE_BYTES) !== grant.sha256)
        throw refuse('The PDF changed. Reopen the page before highlighting.')
    } catch (error) { throw safeBoundaryError(error) }
  }

  async function engine(command: object): Promise<unknown> {
    try {
      const reply = await runEngine(command)
      if (!reply.ok || !reply.result) throw safeEngineError(reply.error)
      return reply.result
    } catch (error) {
      if (error instanceof HighlightUserError) throw error
      throw safeEngineError(undefined)
    }
  }

  ipcMain.handle('textHighlight:open', async (event, raw: unknown): Promise<TextHighlightSelection> => {
    assertTrusted(event)
    if (!watched.has(event.sender)) {
      const sender = event.sender
      const revoke = (): void => {
        grants.delete(sender)
        choices.set(sender, (choices.get(sender) ?? 0) + 1)
      }
      sender.on('did-navigate', revoke)
      sender.on('render-process-gone', revoke)
      sender.once('destroyed', revoke)
      watched.add(sender)
    }
    if (grants.get(event.sender)?.saving) throw refuse('Finish saving the current highlight copy first.')
    const request = openRequest(raw)
    const choice = (choices.get(event.sender) ?? 0) + 1
    choices.set(event.sender, choice)
    const live = (): void => {
      assertTrusted(event)
      if (choices.get(event.sender) !== choice || grants.get(event.sender)?.saving)
        throw refuse('The page selection changed. Open the page again.')
    }
    if (!authorizeOriginal) throw refuse(UNAVAILABLE)
    const chosen = path.resolve(request.path)
    let canonical: string
    try { canonical = authorizeNativeOriginal(chosen, authorizeOriginal) }
    catch { throw refuse('This page’s PDF was not opened from your computer in this session. Open the PDF itself.') }
    if (path.extname(chosen).toLowerCase() !== '.pdf' || path.extname(canonical).toLowerCase() !== '.pdf')
      throw refuse('This page does not come from a PDF.')
    if (isActiveWorkingCopy?.(canonical) || [chosen, canonical].some(isEditCopyStagePath))
      throw refuse('This page is stored in the binder’s own working PDF, not an original. Open the original PDF.')
    let file: { canonical: string; dev: bigint; ino: bigint }
    try { file = await picked(chosen) }
    catch { throw refuse('The PDF is no longer available. Open the PDF itself.') }
    if (file.canonical !== canonical) throw refuse('The PDF moved or was replaced. Open the PDF itself.')
    try {
      if (sha256FileSync(canonical, MAX_SOURCE_BYTES) !== request.sha256) throw new Error('changed')
    } catch { throw refuse('The PDF has changed since it was added to the binder. Open the PDF itself.') }
    live()
    const native = await engine({ cmd: 'text_highlight_info', path: canonical, source_sha256: request.sha256,
      page_index: request.sourceIndex, binder_rotate: request.rotate, include_images: true })
    const info = matchesInfo(native, request)
    live()
    let regranted = false
    try { regranted = authorizeNativeOriginal(chosen, authorizeOriginal) === canonical } catch { /* grant withdrawn */ }
    const latest = await picked(chosen).catch(() => null)
    if (!regranted || !latest || latest.canonical !== canonical || latest.dev !== file.dev || latest.ino !== file.ino)
      throw refuse('The PDF moved or was replaced. Open the PDF itself.')
    live()
    try {
      if (sha256FileSync(canonical, MAX_SOURCE_BYTES) !== request.sha256) throw new Error('changed')
    } catch { throw refuse('The PDF changed while the page was being read. Open the page again.') }
    const prior = grants.get(event.sender)
    if (prior) ++prior.generation
    const grant: HighlightGrant = { id: randomUUID(), chosen, canonical, dev: file.dev, ino: file.ino,
      sha256: request.sha256, pageIndex: request.sourceIndex, rotate: request.rotate, info, generation: 0,
      saving: false }
    grants.set(event.sender, grant)
    return { highlightId: grant.id, name: path.basename(chosen), ...info }
  })

  ipcMain.handle('textHighlight:close', (event, id: unknown) => {
    assertTrusted(event)
    const grant = grants.get(event.sender)
    if (grant && grant.id === id && !grant.saving) {
      ++grant.generation
      delete grant.preview
      grants.delete(event.sender)
    }
  })

  ipcMain.handle('textHighlight:preview', async (event, id: unknown, raw: unknown): Promise<TextHighlightPreview> => {
    const grant = await grantFor(event, id)
    if (grant.saving) throw refuse('Finish saving the current highlight copy first.')
    const plan = planFor(raw, grant)
    const generation = ++grant.generation
    delete grant.preview
    const native = await engine({ cmd: 'text_highlight_preview', path: grant.canonical, ...plan, include_images: true })
    if (await grantFor(event, id) !== grant || grant.generation !== generation)
      throw refuse('The selection changed while it was being previewed. Preview again.')
    const result = matchesPreview(native, grant, plan)
    currentSync(event, grant)
    grant.preview = { plan, result }
    return result
  })

  ipcMain.handle('textHighlight:save', async (event, id: unknown, raw: unknown, token: unknown): Promise<TextHighlightSaved | null> => {
    const grant = await grantFor(event, id)
    if (grant.saving) throw refuse('Finish saving the current highlight copy first.')
    const plan = planFor(raw, grant)
    grant.saving = true
    try {
      const pin = grant.preview
      if (!pin || typeof token !== 'string' || token !== pin.result.preview_id || !samePlan(plan, pin.plan))
        throw refuse('Preview this exact highlight before saving.')
      const { dir, name } = path.parse(grant.chosen)
      let output: string | null
      try {
        const scripted = hiddenDevTest && process.env.WPT_DEV_HIGHLIGHT_SAVE
        if (hiddenDevTest && process.env.WPT_DEV_HIGHLIGHT_SAVE_CANCEL === '1') output = null
        else if (scripted) output = path.resolve(scripted)
        else {
          const options: Electron.SaveDialogOptions = { title: 'Save the PDF with a highlight as a new copy',
            defaultPath: path.join(dir, name + ' - highlight.pdf'), filters: pdfFilter }
          const parent = BrowserWindow.fromWebContents(event.sender)
          const chosen = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options)
          output = chosen.canceled || !chosen.filePath ? null : path.resolve(chosen.filePath)
        }
      } catch { throw refuse('The save dialog could not open. Try again.') }
      // Canceling leaves the source, the preview and every file exactly as they were.
      if (!output) return null
      if (await grantFor(event, id) !== grant || grant.preview !== pin)
        throw refuse('Preview this highlight again before saving.')
      output = await destination(output, grant)
      currentSync(event, grant, pin)
      const stage = createEditCopyStage(output)
      let saved: TextHighlightSaved | undefined
      try {
        const native = await engine({ cmd: 'text_highlight_apply', path: grant.canonical, ...pin.plan,
          preview_id: pin.result.preview_id, output_path: stage.file, include_images: false })
        const outputSha256 = matchesApply(native, pin, stage.file)
        currentSync(event, grant, pin)
        // Hash of the staged bytes, source recheck and exclusive link share one turn:
        // a late source swap, grant withdrawal or an occupied name cannot publish.
        publishEditCopyStage(stage, output, outputSha256, () => currentSync(event, grant, pin))
        saved = { output, outputSha256 }
        delete grant.preview
        return saved
      } finally {
        let cleaned = false
        try { cleaned = cleanupEditCopyStage(stage, removeStage) } catch { /* report only the result status */ }
        if (!cleaned && saved) saved.cleanupIncomplete = true
      }
    } catch (error) {
      const safe = safeBoundaryError(error)
      if (/changed|open the page again/i.test(safe.message)) delete grant.preview
      throw safe
    } finally {
      grant.saving = false
    }
  })
}
