import { createHash } from 'node:crypto'
import { createReadStream } from 'node:fs'
import { isPageCrop } from '../shared/page-crop'
import {
  COMMENTS_MAX_LIMIT, COMMENTS_MAX_PLAN_PAGES, COMMENTS_MAX_REPLIES_PER_RESPONSE, COMMENT_KINDS,
  compareCommentsInPage, parseSourceCommentsWire, placeCommentQuads, placeCommentRect,
  type BinderComment, type BinderCommentsRequest, type BinderCommentsResult,
  type CommentPlanPage, type SourceCommentPage
} from '../shared/source-comments'

/** Work bounds for one listing call; a longer binder continues through the cursor. */
const MAX_PAGES_PER_ENGINE_CALL = 256
const MAX_ENGINE_CALLS = 8
const MAX_SCANNED_PAGES = 512

type EngineReply = { ok: boolean; error?: unknown; result?: unknown }
export type SourceCommentsDependencies = {
  /**
   * Returns the canonical source file, or throws. Desktop passes the same
   * admitted-source gate Find uses (person-opened or live-granted files);
   * MCP passes its approved-folders check. It is asked again after every read.
   */
  authorizePath: (path: string) => string
  runEngine: (command: unknown) => Promise<EngineReply>
  sha256File?: (path: string) => Promise<string>
}

export function sha256CommentSource(file: string): Promise<string> {
  return new Promise((resolve, reject) => {
    const hash = createHash('sha256')
    const stream = createReadStream(file)
    stream.on('data', (part) => hash.update(part))
    stream.on('error', reject)
    stream.on('end', () => resolve(hash.digest('hex')))
  })
}

export function validCommentsRequest(raw: unknown): BinderCommentsRequest {
  const refuse = (): never => { throw new Error('refused: invalid comments request') }
  if (!raw || typeof raw !== 'object') return refuse()
  const input = raw as Partial<BinderCommentsRequest>
  if (!Array.isArray(input.pages) || input.pages.length < 1 || input.pages.length > COMMENTS_MAX_PLAN_PAGES ||
      !Number.isSafeInteger(input.limit) || input.limit! < 1 || input.limit! > COMMENTS_MAX_LIMIT ||
      (input.kind !== undefined && !COMMENT_KINDS.includes(input.kind)) ||
      (input.pageId !== undefined && (typeof input.pageId !== 'string' || input.pageId.length < 1 || input.pageId.length > 200)) ||
      (input.cursor !== undefined && (typeof input.cursor !== 'string' || input.cursor.length > 512))) return refuse()
  const seen = new Set<string>()
  for (const page of input.pages as Array<Partial<CommentPlanPage>>) {
    if (!page || typeof page !== 'object' || typeof page.pageId !== 'string' ||
        page.pageId.length < 1 || page.pageId.length > 200 || seen.has(page.pageId) ||
        !Number.isSafeInteger(page.binderPage) || page.binderPage! < 1 ||
        typeof page.path !== 'string' || page.path.length < 1 || page.path.length > 4096 ||
        !/\.pdf$/i.test(page.path) ||
        typeof page.sha256 !== 'string' || !/^[0-9a-f]{64}$/i.test(page.sha256) ||
        !Number.isSafeInteger(page.index) || page.index! < 0 || page.index! > 1_000_000 ||
        !Number.isInteger(page.rotate) || ![0, 90, 180, 270].includes(((page.rotate! % 360) + 360) % 360) ||
        (page.crop !== undefined && !isPageCrop(page.crop))) {
      return refuse()
    }
    seen.add(page.pageId)
  }
  return input as BinderCommentsRequest
}

type Cursor = { v: 1; d: string; p: number; s: number }

const encodeCursor = (cursor: Cursor): string => Buffer.from(JSON.stringify(cursor)).toString('base64url')

function decodeCursor(value: string, revision: string, pages: number): Cursor {
  let parsed: Partial<Cursor>
  try { parsed = JSON.parse(Buffer.from(value, 'base64url').toString('utf8')) as Partial<Cursor> }
  catch { throw new Error('refused: comments cursor is not valid') }
  if (!parsed || parsed.v !== 1 || !Number.isSafeInteger(parsed.p) || !Number.isSafeInteger(parsed.s) ||
      parsed.p! < 0 || parsed.p! > pages || parsed.s! < 0 || parsed.s! > 1_000) {
    throw new Error('refused: comments cursor is not valid')
  }
  // The binder order, a rotation, a different source revision or another filter
  // makes a saved position meaningless. Never resume it against different pages.
  if (parsed.d !== revision) throw new Error('refused: comments cursor is stale; list comments again')
  return parsed as Cursor
}

/** Only fixed, path-free text may leave over IPC or MCP; parser and grant errors can name files. */
export function safeCommentsError(error: unknown): string {
  const message = error instanceof Error ? error.message : ''
  if (message.startsWith('refused: ') && !/[\\/]/.test(message)) return message
  if (message === 'comments work bound exceeded') return message
  if (message.startsWith('MCP file access is disabled')) {
    return 'refused: MCP file access is disabled; approve the engagement folder in LedgerPDF first'
  }
  if (message.includes('approved folders') || message.includes('not user-authorized') ||
      message.includes('not admitted')) return 'refused: source is outside the folders and files approved for this binder'
  if (message.startsWith('no such file')) return 'refused: source file is missing; reopen or re-import it'
  return 'refused: source comments could not be read'
}

function publicEngineError(reply: EngineReply): Error {
  const code = typeof reply.error === 'string' ? reply.error : ''
  return new Error(code.startsWith('COMMENTS_SOURCE_CHANGED')
    ? 'refused: source file has changed; reopen or re-import it before reading comments'
    : 'refused: source comments could not be read')
}

/**
 * One shared, read-only, source-based listing for the desktop Comments panel and
 * the public `binder_comments` tool.
 *
 * Reads only the PDF bytes of the planned source revisions, in binder order, a
 * bounded window at a time. It never writes a source, a binder, an audit entry
 * or an undo step, and it returns no path, no action payload and nothing the
 * engine did not accept as a visible plain-text Text or Highlight comment.
 */
export async function listBinderComments(raw: unknown, deps: SourceCommentsDependencies): Promise<BinderCommentsResult> {
  const request = validCommentsRequest(raw)
  const hash = deps.sha256File ?? sha256CommentSource
  const scope = request.pageId ? request.pages.filter((page) => page.pageId === request.pageId) : request.pages
  if (!scope.length) throw new Error('refused: unknown binder page')
  const revision = createHash('sha256').update(JSON.stringify([
    'wpt-comments-v1', request.kind ?? null,
    scope.map((page) => [page.pageId, page.binderPage, page.sha256.toLowerCase(), page.index,
      ((page.rotate % 360) + 360) % 360, ...(page.crop ? [page.crop] : [])])
  ])).digest('hex')
  const resume = request.cursor ? decodeCursor(request.cursor, revision, scope.length) : { p: 0, s: 0 }

  const sourceKey = (page: CommentPlanPage): string => `${page.path}\u0000${page.sha256.toLowerCase()}`
  const cache = new Map<string, Map<number, SourceCommentPage>>()
  let calls = 0

  async function read(at: number): Promise<SourceCommentPage> {
    const first = scope[at]
    const key = sourceKey(first)
    const known = cache.get(key)?.get(first.index)
    if (known) return known
    if (++calls > MAX_ENGINE_CALLS) throw new Error('comments work bound exceeded')
    const indices: number[] = []
    for (let next = at; next < scope.length && next < at + MAX_PAGES_PER_ENGINE_CALL * 4 &&
        indices.length < MAX_PAGES_PER_ENGINE_CALL; next++) {
      const candidate = scope[next]
      if (sourceKey(candidate) !== key || cache.get(key)?.has(candidate.index) || indices.includes(candidate.index)) continue
      indices.push(candidate.index)
    }
    const file = deps.authorizePath(first.path)
    const reply = await deps.runEngine({ cmd: 'source_comments', path: file,
      expected_sha256: first.sha256.toLowerCase(), pages: indices }).catch(() => ({ ok: false } as EngineReply))
    if (!reply.ok) throw publicEngineError(reply)
    const wire = parseSourceCommentsWire(reply.result, first.sha256, indices)
    // The revision the person reviewed must still be the revision on disk, and
    // the grant that allowed this read must still hold.
    if ((await hash(file)).toLowerCase() !== first.sha256.toLowerCase()) {
      throw new Error('refused: source file changed during comment reading')
    }
    if (deps.authorizePath(first.path) !== file) throw new Error('refused: source authorization changed during comment reading')
    const store = cache.get(key) ?? new Map<number, SourceCommentPage>()
    for (const page of wire.pages) store.set(page.index, page)
    cache.set(key, store)
    return store.get(first.index)!
  }

  const bindingId = (sourceId: string, pageId: string): string =>
    createHash('sha256').update(JSON.stringify(['wpt-binder-comment-v1', sourceId, pageId])).digest('hex')
  const comments: BinderComment[] = []
  let replyTotal = 0
  let position = resume.p
  let skip = resume.s
  let scanned = 0
  let unlisted = 0
  let unreadable = 0
  let next: Cursor | undefined
  const cursorAt = (p: number, s: number): Cursor => ({ v: 1, d: revision, p, s })
  while (position < scope.length) {
    if (comments.length >= request.limit || scanned >= MAX_SCANNED_PAGES || calls >= MAX_ENGINE_CALLS &&
        !cache.get(sourceKey(scope[position]))?.has(scope[position].index)) {
      next = cursorAt(position, skip)
      break
    }
    const page = scope[position]
    const result = await read(position)
    scanned += 1
    if (skip === 0) unlisted += result.unlisted
    if (result.status !== 'ok') {
      unreadable += 1
      position += 1
      skip = 0
      continue
    }
    const wanted = result.rows
      .filter((row) => !request.kind || row.kind === request.kind)
    const rows = wanted
      .flatMap((row) => {
        const rect = placeCommentRect(row.rect, page)
        return rect ? [{ ...row, rect }] : []
      })
      .sort(compareCommentsInPage)
    // A comment in the part a crop hides is counted, not shown.
    const cropped = wanted.length - rows.length
    if (skip === 0) unlisted += cropped
    let index = skip
    for (; index < rows.length; index++) {
      if (comments.length >= request.limit) break
      const row = rows[index]
      const replies = row.replies ?? []
      // A response stays bounded: parents that would push it past the reply budget wait for the next call.
      if (comments.length > 0 && replyTotal + replies.length > COMMENTS_MAX_REPLIES_PER_RESPONSE) break
      replyTotal += replies.length
      comments.push({
        id: bindingId(row.id, page.pageId),
        sourceCommentId: row.id, ordinal: row.slot + 1, kind: row.kind, pageId: page.pageId,
        binderPage: page.binderPage, sourcePage: page.index + 1,
        ...(row.author !== undefined ? { author: row.author } : {}),
        ...(row.contents !== undefined ? { contents: row.contents } : {}),
        rect: row.rect,
        ...(row.quads ? { quads: placeCommentQuads(row.quads, page) } : {}),
        ...(replies.length ? { replies: replies.map((reply) => ({
          id: bindingId(reply.id, page.pageId), sourceReplyId: reply.id,
          ...(reply.author !== undefined ? { author: reply.author } : {}),
          contents: reply.contents, depth: reply.depth, replyTo: reply.replyTo
        })) } : {})
      })
    }
    if (index < rows.length) {
      // Nothing of this page was listed by this call: it is read again, and counted once, by the next.
      if (index === skip) {
        scanned -= 1
        if (skip === 0) unlisted -= result.unlisted + cropped
      }
      next = cursorAt(position, index)
      break
    }
    position += 1
    skip = 0
  }
  return {
    comments, revision, scannedPages: scanned, unreadablePages: unreadable, unlisted,
    ...(next ? { nextCursor: encodeCursor(next) } : {})
  }
}
