import { randomUUID } from 'node:crypto'
import { lstat, realpath, stat } from 'node:fs/promises'
import { realpathSync, statSync } from 'node:fs'
import path from 'node:path'
import { BrowserWindow, ipcMain, type Dialog, type IpcMainInvokeEvent, type WebContents } from 'electron'
import { commentReplyApplySchema, commentReplyInfoSchema, commentReplyPlanSchema,
  commentReplyPreviewSchema, type CommentReplyDraft, type CommentReplyInfo, type CommentReplyOpenRequest,
  type CommentReplyPlan, type CommentReplyPreview, type CommentReplySaved,
  type CommentReplySelection } from '../shared/comment-reply'
import { NATIVE_NOTE_MAX_PAGES, normalizeNoteAuthor, normalizeNoteContents,
  visibleNoteAuthor } from '../shared/native-note'
import { cleanupEditCopyStage, createEditCopyStage, isEditCopyStagePath, publishEditCopyStage,
  sha256FileSync } from '../mcp/edit-copy-file'
import { authorizeNativeOriginal } from './edit-copy'

const MAX_SOURCE_BYTES = 128 * 1024 * 1024
const UNAVAILABLE = 'This comment has no verified original PDF to reply in. Open the PDF itself.'

interface ReplyGrant {
  id: string
  chosen: string
  canonical: string
  dev: bigint
  ino: bigint
  sha256: string
  pageIndex: number
  rotate: number
  parentId: string
  info: CommentReplyInfo
  generation: number
  preview?: { plan: CommentReplyPlan; result: CommentReplyPreview }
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

class ReplyUserError extends Error {}
const refuse = (message: string): ReplyUserError => new ReplyUserError(message)

function safeEngineError(reason: unknown): ReplyUserError {
  const code = typeof reason === 'string' ? /\bREPLY_[A-Z_]+\b/.exec(reason)?.[0] : undefined
  switch (code) {
    case 'REPLY_SOURCE_CHANGED': return refuse('The PDF changed. Reload the comments before replying.')
    case 'REPLY_OUTPUT_EXISTS': return refuse('That destination already exists. Choose a new PDF filename.')
    case 'REPLY_INVALID_PARENT':
    case 'REPLY_PARENT_NOT_FOUND': return refuse('That comment is no longer in its PDF. Reload the comments.')
    case 'REPLY_PARENT_UNSUPPORTED': return refuse('This comment cannot receive a reply because of how its PDF stores it.')
    case 'REPLY_LIMIT_REACHED': return refuse('This comment already has as many replies as can be listed.')
    case 'REPLY_INVALID_TEXT': return refuse('Enter an author and reply text within the limits, without control characters.')
    case 'REPLY_VERIFY_FAILED': return refuse('The reply copy could not be verified. The source PDF was not modified.')
    case 'REPLY_WRITE_FAILED': return refuse('The PDF copy could not be saved at that destination. Choose another filename or folder.')
    case 'REPLY_UNSUPPORTED_PDF': return refuse('This PDF cannot safely receive a reply copy. It may be encrypted, signed, layered or contain scripts.')
    default: return refuse('The reply copy could not be prepared safely. The source PDF was not modified.')
  }
}

function safeBoundaryError(error: unknown): ReplyUserError {
  if (error instanceof ReplyUserError) return error
  if ((error as NodeJS.ErrnoException | null)?.code === 'EEXIST' ||
      (error instanceof Error && error.message.startsWith('Refusing to overwrite an existing destination')))
    return refuse('That destination already exists. Choose a new PDF filename.')
  return refuse('The reply copy could not be prepared safely. The source PDF was not modified.')
}

function openRequest(raw: unknown): CommentReplyOpenRequest {
  if (typeof raw !== 'object' || !raw) throw refuse(UNAVAILABLE)
  const { path: file, sha256, pageCount, sourceIndex, rotate, parentId } = raw as Partial<CommentReplyOpenRequest>
  if (typeof file !== 'string' || !file || file.length > 4096 || file.includes('\0') || !path.isAbsolute(file) ||
      typeof sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(sha256) ||
      typeof parentId !== 'string' || !/^[0-9a-f]{64}$/.test(parentId) ||
      typeof pageCount !== 'number' || !Number.isSafeInteger(pageCount) || pageCount < 1 || pageCount > NATIVE_NOTE_MAX_PAGES ||
      typeof sourceIndex !== 'number' || !Number.isSafeInteger(sourceIndex) || sourceIndex < 0 || sourceIndex >= pageCount ||
      typeof rotate !== 'number' || ![0, 90, 180, 270].includes(rotate))
    throw refuse(UNAVAILABLE)
  return { path: file, sha256, pageCount, sourceIndex, rotate, parentId }
}

/** The person's own words, normalized; the PDF engine checks them again. The parent is the grant's, never the draft's. */
function planFor(raw: unknown, grant: ReplyGrant): CommentReplyPlan {
  const { author, contents } = (typeof raw === 'object' && raw ? raw : {}) as Record<string, unknown>
  const parsed = commentReplyPlanSchema.safeParse({
    source_sha256: grant.sha256, page_index: grant.pageIndex, binder_rotate: grant.rotate,
    parent_id: grant.parentId,
    author: typeof author === 'string' ? normalizeNoteAuthor(author) : author,
    contents: typeof contents === 'string' ? normalizeNoteContents(contents) : contents, by: 'user'
  })
  if (!parsed.success) throw refuse('Enter an author and reply text within the limits.')
  return parsed.data
}

const samePlan = (a: CommentReplyPlan, b: CommentReplyPlan): boolean =>
  a.source_sha256 === b.source_sha256 && a.page_index === b.page_index && a.binder_rotate === b.binder_rotate &&
  a.parent_id === b.parent_id && a.author === b.author && a.contents === b.contents && a.by === b.by

const sameBox = (a: readonly number[], b: readonly number[]): boolean =>
  a.length === b.length && a.every((value, index) => value === b[index])

const sameParent = (a: CommentReplyInfo['parent'], b: CommentReplyInfo['parent']): boolean =>
  a.id === b.id && a.kind === b.kind && a.ordinal === b.ordinal && a.reply_count === b.reply_count &&
  a.author === b.author && a.contents === b.contents

function matchesInfo(raw: unknown, request: CommentReplyOpenRequest): CommentReplyInfo {
  const parsed = commentReplyInfoSchema.safeParse(raw)
  if (!parsed.success || !parsed.data.before_png || parsed.data.source_sha256 !== request.sha256 ||
      parsed.data.page_count !== request.pageCount || parsed.data.page_index !== request.sourceIndex ||
      parsed.data.binder_rotation !== request.rotate || parsed.data.parent.id !== request.parentId)
    throw refuse('The comment could not be verified against the PDF. Reload the comments.')
  return parsed.data
}

function matchesPreview(raw: unknown, grant: ReplyGrant, plan: CommentReplyPlan): CommentReplyPreview {
  const parsed = commentReplyPreviewSchema.safeParse(raw)
  const info = grant.info
  if (!parsed.success || !parsed.data.before_png || !parsed.data.after_png ||
      parsed.data.source_sha256 !== grant.sha256 || parsed.data.page_count !== info.page_count ||
      parsed.data.page_index !== grant.pageIndex || parsed.data.binder_rotation !== grant.rotate ||
      parsed.data.rotation !== info.rotation || !sameBox(parsed.data.crop_box, info.crop_box) ||
      !sameBox(parsed.data.display_size, info.display_size) || !sameParent(parsed.data.parent, info.parent) ||
      parsed.data.attribution !== 'user' ||
      parsed.data.author !== visibleNoteAuthor(plan.author, 'user') || parsed.data.contents !== plan.contents)
    throw refuse('The reply preview does not match this comment and reply. Preview again.')
  return parsed.data
}

function matchesApply(raw: unknown, pin: NonNullable<ReplyGrant['preview']>, output: string): string {
  const parsed = commentReplyApplySchema.safeParse(raw)
  const preview = pin.result
  if (!parsed.success || parsed.data.output_path !== output || parsed.data.preview_id !== preview.preview_id ||
      parsed.data.source_sha256 !== preview.source_sha256 || parsed.data.page_index !== preview.page_index ||
      parsed.data.binder_rotation !== preview.binder_rotation || !sameParent(parsed.data.parent, preview.parent) ||
      parsed.data.author !== preview.author || parsed.data.contents !== preview.contents ||
      parsed.data.attribution !== preview.attribution)
    throw refuse('The engine reported a save, but the reply copy could not be verified. Check the destination before trying again.')
  return parsed.data.output_sha256
}

async function picked(chosen: string): Promise<{ canonical: string; dev: bigint; ino: bigint }> {
  const canonical = await realpath(chosen)
  const info = await stat(canonical, { bigint: true })
  if (!info.isFile() || info.size > BigInt(MAX_SOURCE_BYTES) || path.extname(canonical).toLowerCase() !== '.pdf')
    throw new Error('Choose a saved PDF up to 128 MiB.')
  return { canonical, dev: info.dev, ino: info.ino }
}

async function stillPicked(grant: ReplyGrant): Promise<boolean> {
  try {
    const current = await picked(grant.chosen)
    return current.canonical === grant.canonical && current.dev === grant.dev && current.ino === grant.ino
  } catch { return false }
}

async function destination(output: string, grant: ReplyGrant): Promise<string> {
  const selected = path.resolve(output)
  if (path.extname(selected).toLowerCase() !== '.pdf' || selected === grant.chosen || selected === grant.canonical)
    throw refuse('Choose a new PDF filename for the reply copy.')
  try {
    await lstat(selected)
    throw refuse('That destination already exists. Choose a new PDF filename.')
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw safeBoundaryError(error)
  }
  return selected
}

/**
 * Add a plain-text reply to one listed note or highlight in a SEPARATE copy of the
 * PDF it was read from. The renderer's record of the comment is only a claim; the
 * source is the exact file, bytes, physical page and parent identity the person
 * opened, proven again here against the person's own input grant. The engine, not
 * this process, resolves the parent object from the opaque comment id. The original
 * and the open binder are never written; the copy is published only to a new file
 * the person names in a native save dialog, and canceling that dialog writes nothing.
 */
export function registerCommentReplyIpc({ assertTrusted, runEngine, dialog, hiddenDevTest, authorizeOriginal,
  isActiveWorkingCopy, removeStage }: Dependencies): void {
  const grants = new WeakMap<WebContents, ReplyGrant>()
  /** Latest open request per window, so a slow earlier one cannot replace a later one. */
  const choices = new WeakMap<WebContents, number>()
  const watched = new WeakSet<WebContents>()
  const pdfFilter = [{ name: 'PDF document', extensions: ['pdf'] }]

  async function grantFor(event: IpcMainInvokeEvent, id: unknown): Promise<ReplyGrant> {
    assertTrusted(event)
    const grant = grants.get(event.sender)
    if (!grant || grant.id !== id || !await stillPicked(grant)) throw refuse('Open the comment again to reply.')
    return grant
  }

  /** Synchronous, so publication can call it in the same turn as the final link. */
  function currentSync(event: IpcMainInvokeEvent, grant: ReplyGrant, pin?: NonNullable<ReplyGrant['preview']>): void {
    try {
      assertTrusted(event)
      if (event.sender.isDestroyed?.() || grants.get(event.sender) !== grant || (pin && grant.preview !== pin))
        throw refuse('The reply changed. Preview it again.')
      if (!authorizeOriginal || authorizeNativeOriginal(grant.chosen, authorizeOriginal) !== grant.canonical)
        throw refuse('The PDF is no longer one you opened in this session. Reopen the comment.')
      const canonical = realpathSync.native(grant.chosen)
      const info = statSync(canonical, { bigint: true })
      if (canonical !== grant.canonical || !info.isFile() || info.dev !== grant.dev || info.ino !== grant.ino ||
          info.size > BigInt(MAX_SOURCE_BYTES) || sha256FileSync(canonical, MAX_SOURCE_BYTES) !== grant.sha256)
        throw refuse('The PDF changed. Reload the comments before replying.')
    } catch (error) { throw safeBoundaryError(error) }
  }

  async function engine(command: object): Promise<unknown> {
    try {
      const reply = await runEngine(command)
      if (!reply.ok || !reply.result) throw safeEngineError(reply.error)
      return reply.result
    } catch (error) {
      if (error instanceof ReplyUserError) throw error
      throw safeEngineError(undefined)
    }
  }

  ipcMain.handle('commentReply:open', async (event, raw: unknown): Promise<CommentReplySelection> => {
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
    if (grants.get(event.sender)?.saving) throw refuse('Finish saving the current reply copy first.')
    const request = openRequest(raw)
    const choice = (choices.get(event.sender) ?? 0) + 1
    choices.set(event.sender, choice)
    const live = (): void => {
      assertTrusted(event)
      if (choices.get(event.sender) !== choice || grants.get(event.sender)?.saving)
        throw refuse('The comment selection changed. Open the comment again.')
    }
    if (!authorizeOriginal) throw refuse(UNAVAILABLE)
    const chosen = path.resolve(request.path)
    let canonical: string
    try { canonical = authorizeNativeOriginal(chosen, authorizeOriginal) }
    catch { throw refuse('This comment’s PDF was not opened from your computer in this session. Open the PDF itself.') }
    if (path.extname(chosen).toLowerCase() !== '.pdf' || path.extname(canonical).toLowerCase() !== '.pdf')
      throw refuse('This comment does not come from a PDF.')
    if (isActiveWorkingCopy?.(canonical) || [chosen, canonical].some(isEditCopyStagePath))
      throw refuse('This comment is stored in the binder’s own working PDF, not an original. Open the original PDF.')
    let file: { canonical: string; dev: bigint; ino: bigint }
    try { file = await picked(chosen) }
    catch { throw refuse('The PDF is no longer available. Open the PDF itself.') }
    if (file.canonical !== canonical) throw refuse('The PDF moved or was replaced. Open the PDF itself.')
    try {
      if (sha256FileSync(canonical, MAX_SOURCE_BYTES) !== request.sha256) throw new Error('changed')
    } catch { throw refuse('The PDF has changed since it was added to the binder. Open the PDF itself.') }
    live()
    const native = await engine({ cmd: 'comment_reply_info', path: canonical, source_sha256: request.sha256,
      page_index: request.sourceIndex, binder_rotate: request.rotate, parent_id: request.parentId,
      include_images: true })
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
    } catch { throw refuse('The PDF changed while the comment was being read. Open the comment again.') }
    const prior = grants.get(event.sender)
    if (prior) ++prior.generation
    const grant: ReplyGrant = { id: randomUUID(), chosen, canonical, dev: file.dev, ino: file.ino,
      sha256: request.sha256, pageIndex: request.sourceIndex, rotate: request.rotate, parentId: request.parentId,
      info, generation: 0, saving: false }
    grants.set(event.sender, grant)
    return { replyId: grant.id, name: path.basename(chosen), ...info }
  })

  ipcMain.handle('commentReply:close', (event, id: unknown) => {
    assertTrusted(event)
    const grant = grants.get(event.sender)
    if (grant && grant.id === id && !grant.saving) {
      ++grant.generation
      delete grant.preview
      grants.delete(event.sender)
    }
  })

  ipcMain.handle('commentReply:preview', async (event, id: unknown, raw: unknown): Promise<CommentReplyPreview> => {
    const grant = await grantFor(event, id)
    if (grant.saving) throw refuse('Finish saving the current reply copy first.')
    const plan = planFor(raw, grant)
    const generation = ++grant.generation
    delete grant.preview
    const native = await engine({ cmd: 'comment_reply_preview', path: grant.canonical, ...plan, include_images: true })
    if (await grantFor(event, id) !== grant || grant.generation !== generation)
      throw refuse('The reply changed while it was being previewed. Preview again.')
    const result = matchesPreview(native, grant, plan)
    currentSync(event, grant)
    grant.preview = { plan, result }
    return result
  })

  ipcMain.handle('commentReply:save', async (event, id: unknown, raw: unknown, token: unknown): Promise<CommentReplySaved | null> => {
    const grant = await grantFor(event, id)
    if (grant.saving) throw refuse('Finish saving the current reply copy first.')
    const plan = planFor(raw, grant)
    grant.saving = true
    try {
      const pin = grant.preview
      if (!pin || typeof token !== 'string' || token !== pin.result.preview_id || !samePlan(plan, pin.plan))
        throw refuse('Preview this exact reply before saving.')
      const { dir, name } = path.parse(grant.chosen)
      let output: string | null
      try {
        const scripted = hiddenDevTest && process.env.WPT_DEV_REPLY_SAVE
        if (hiddenDevTest && process.env.WPT_DEV_REPLY_SAVE_CANCEL === '1') output = null
        else if (scripted) output = path.resolve(scripted)
        else {
          const options: Electron.SaveDialogOptions = { title: 'Save the PDF with a reply as a new copy',
            defaultPath: path.join(dir, name + ' - reply.pdf'), filters: pdfFilter }
          const parent = BrowserWindow.fromWebContents(event.sender)
          const chosen = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options)
          output = chosen.canceled || !chosen.filePath ? null : path.resolve(chosen.filePath)
        }
      } catch { throw refuse('The save dialog could not open. Try again.') }
      // Canceling leaves the source, the preview and every file exactly as they were.
      if (!output) return null
      if (await grantFor(event, id) !== grant || grant.preview !== pin)
        throw refuse('Preview this reply again before saving.')
      output = await destination(output, grant)
      currentSync(event, grant, pin)
      const stage = createEditCopyStage(output)
      let saved: CommentReplySaved | undefined
      try {
        const native = await engine({ cmd: 'comment_reply_apply', path: grant.canonical, ...pin.plan,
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
      if (/changed|open the comment again|no longer in its pdf/i.test(safe.message)) delete grant.preview
      throw safe
    } finally {
      grant.saving = false
    }
  })
}
