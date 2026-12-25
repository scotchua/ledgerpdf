/**
 * Native PDF comments (Text notes and Highlights) read from a source file, as the
 * desktop Comments panel and the public `binder_comments` tool both present them.
 *
 * Pure types and geometry only: no Node or Electron imports, so the renderer can
 * share it. The bytes are read by the engine (`source_comments`), the grants and
 * digests are enforced by `main/source-comments.ts`.
 */

import { sourceRectToPage, sourceToPage, visiblePart, type PageCrop } from './page-crop'

export const COMMENTS_DEFAULT_LIMIT = 25
export const COMMENTS_MAX_LIMIT = 100
export const COMMENTS_MAX_PLAN_PAGES = 10_000
export const COMMENTS_MAX_TEXT = 4_096
/** Replies shown under one parent, and across one listing response. The engine enforces the same per-parent bound. */
export const COMMENTS_MAX_REPLIES = 20
export const COMMENTS_MAX_REPLIES_PER_RESPONSE = 400
export const COMMENTS_MAX_REPLY_DEPTH = 3

export type CommentKind = 'Text' | 'Highlight' | 'Underline' | 'StrikeOut'
export const COMMENT_KINDS: readonly CommentKind[] = ['Text', 'Highlight', 'Underline', 'StrikeOut']
/** Text markup kinds: each carries quads over the marked words. */
export const isMarkupKind = (kind: unknown): kind is 'Highlight' | 'Underline' | 'StrikeOut' =>
  kind === 'Highlight' || kind === 'Underline' || kind === 'StrikeOut'

/** One binder page instance. The same source page can appear several times. */
export type CommentPlanPage = {
  pageId: string
  /** 1-based position in the whole binder. */
  binderPage: number
  path: string
  sha256: string
  /** 0-based physical page in the source PDF. */
  index: number
  /** The binder's extra rotation on top of the source page's own /Rotate. */
  rotate: number
  /** The binder's crop, when the page has one. A comment in the hidden part is not listed. */
  crop?: PageCrop
}

export type BinderCommentsRequest = {
  pages: CommentPlanPage[]
  kind?: CommentKind
  /** Restrict the listing to one binder page instance. */
  pageId?: string
  limit: number
  cursor?: string
}

/** A plain-text reply, grouped under the parent its /IRT really names. */
export type BinderReply = {
  /** Distinct per binder page instance, like the parent's id. */
  id: string
  /** Identity of the reply inside its source revision. */
  sourceReplyId: string
  author?: string
  contents: string
  /** 1 for a direct reply to the parent, up to COMMENTS_MAX_REPLY_DEPTH for a reply to a reply. */
  depth: number
  /** Source identity of the parent or reply this one answers. */
  replyTo: string
}

export type BinderComment = {
  /** Distinct per binder page instance and bound to the source digest. */
  id: string
  /** Identity of the annotation inside its source revision; shared by repeated page instances. */
  sourceCommentId: string
  /** 1-based position in the source page's annotation list. Tells apart parents with equal text, author and place. */
  ordinal: number
  kind: CommentKind
  pageId: string
  /** 1-based current binder page. */
  binderPage: number
  /** 1-based physical page in the source PDF. */
  sourcePage: number
  author?: string
  contents?: string
  /** Displayed page, top-left origin, 0..1: [left, top, right, bottom]. */
  rect: [number, number, number, number]
  /** Highlight quads in the same space, 8 numbers (x,y per corner) each, in PDF corner order. */
  quads?: number[][]
  /** Plain-text replies in thread order; absent when the parent has none. */
  replies?: BinderReply[]
}

export type BinderCommentsResult = {
  comments: BinderComment[]
  nextCursor?: string
  /** Binds this listing and its cursor to the pages, source digests and filter it was read from. */
  revision: string
  scannedPages: number
  /** Scanned pages whose source could not be read at the planned revision. */
  unreadablePages: number
  /** Annotations on scanned pages that were not listed (hidden, unsupported, private, unsafe or over a limit). */
  unlisted: number
}

export type SourceReplyRow = {
  id: string
  slot: number
  author?: string
  contents: string
  depth: number
  replyTo: string
}

/** The engine's per-page reply, before binder rotation. */
export type SourceCommentRow = {
  id: string
  slot: number
  kind: CommentKind
  rect: [number, number, number, number]
  author?: string
  contents?: string
  quads?: number[][]
  replies?: SourceReplyRow[]
}

export type SourceCommentPage = {
  index: number
  status: 'ok' | 'missing' | 'unread'
  rows: SourceCommentRow[]
  unlisted: number
}

export type SourceCommentsWire = {
  sha256: string
  pageCount: number
  pages: SourceCommentPage[]
}

const HEX64 = /^[0-9a-f]{64}$/

const unit = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1

function text(value: unknown): value is string {
  return typeof value === 'string' && value.length <= COMMENTS_MAX_TEXT
}

/** The engine reply is data, not authority: check every field the listing relies on. */
export function parseSourceCommentsWire(raw: unknown, expectedSha256: string,
  requested: readonly number[]): SourceCommentsWire {
  const bad = (): never => { throw new Error('invalid source comments response') }
  const value = raw as { sha256?: unknown; page_count?: unknown; pages?: unknown; pending?: unknown } | null
  if (!value || typeof value !== 'object' || typeof value.sha256 !== 'string' ||
      value.sha256.toLowerCase() !== expectedSha256.toLowerCase() ||
      !Number.isSafeInteger(value.page_count) || !Array.isArray(value.pages) ||
      !Array.isArray(value.pending) || value.pages.length + value.pending.length > requested.length ||
      value.pages.length < 1) return bad()
  const asked = new Set(requested)
  const seen = new Set<number>()
  const pages: SourceCommentPage[] = []
  for (const item of value.pages as Array<Record<string, unknown>>) {
    const index = item?.index
    if (typeof index !== 'number' || !asked.has(index) || seen.has(index) ||
        !['ok', 'missing', 'unread'].includes(item.status as string) ||
        !Array.isArray(item.rows) || item.rows.length > 1_000 || !item.omitted ||
        typeof item.omitted !== 'object') return bad()
    seen.add(index)
    const omitted = Object.values(item.omitted as Record<string, unknown>)
    if (omitted.some((count) => !Number.isSafeInteger(count) || (count as number) < 0)) return bad()
    const rows: SourceCommentRow[] = []
    for (const row of item.rows as Array<Record<string, unknown>>) {
      const rect = row?.rect
      if (!row || typeof row.id !== 'string' || !HEX64.test(row.id) ||
          !Number.isSafeInteger(row.slot) || (row.slot as number) < 0 ||
          (row.kind !== 'Text' && !isMarkupKind(row.kind)) ||
          !Array.isArray(rect) || rect.length !== 4 || !rect.every(unit) ||
          rect[0] >= rect[2] || rect[1] >= rect[3] ||
          (row.author !== undefined && !text(row.author)) ||
          (row.contents !== undefined && !text(row.contents)) ||
          (row.kind === 'Text' && typeof row.contents !== 'string')) return bad()
      let quads: number[][] | undefined
      if (row.quads !== undefined) {
        if (!isMarkupKind(row.kind) || !Array.isArray(row.quads) || row.quads.length < 1 ||
            row.quads.length > 32 ||
            !row.quads.every((quad) => Array.isArray(quad) && quad.length === 8 && quad.every(unit))) return bad()
        quads = row.quads as number[][]
      } else if (isMarkupKind(row.kind)) return bad()
      let replies: SourceReplyRow[] | undefined
      if (row.replies !== undefined) {
        if (!Array.isArray(row.replies) || row.replies.length < 1 || row.replies.length > COMMENTS_MAX_REPLIES) return bad()
        // Thread order: a reply may only answer its parent or a reply listed before it.
        const known = new Set<string>([row.id])
        replies = []
        for (const reply of row.replies as Array<Record<string, unknown>>) {
          if (!reply || typeof reply.id !== 'string' || !HEX64.test(reply.id) || known.has(reply.id as string) ||
              !Number.isSafeInteger(reply.slot) || (reply.slot as number) < 0 ||
              typeof reply.contents !== 'string' || !text(reply.contents) ||
              (reply.author !== undefined && !text(reply.author)) ||
              !Number.isSafeInteger(reply.depth) || (reply.depth as number) < 1 ||
              (reply.depth as number) > COMMENTS_MAX_REPLY_DEPTH ||
              typeof reply.replyTo !== 'string' || !known.has(reply.replyTo as string)) return bad()
          known.add(reply.id as string)
          replies.push({ id: reply.id as string, slot: reply.slot as number, contents: reply.contents as string,
            depth: reply.depth as number, replyTo: reply.replyTo as string,
            ...(reply.author !== undefined ? { author: reply.author as string } : {}) })
        }
      }
      rows.push({ id: row.id, slot: row.slot as number, kind: row.kind,
        rect: rect as SourceCommentRow['rect'],
        ...(row.author !== undefined ? { author: row.author as string } : {}),
        ...(row.contents !== undefined ? { contents: row.contents as string } : {}),
        ...(quads ? { quads } : {}),
        ...(replies ? { replies } : {}) })
    }
    pages.push({ index, status: item.status as SourceCommentPage['status'], rows,
      unlisted: omitted.reduce<number>((sum, count) => sum + (count as number), 0) })
  }
  // The first requested page is always processed; a reply without it cannot make progress.
  if (!seen.has(requested[0])) return bad()
  return { sha256: expectedSha256.toLowerCase(), pageCount: value.page_count as number, pages }
}

const round = (value: number): number => Number(Math.min(1, Math.max(0, value)).toFixed(5)) + 0

/** Binder rotation is clockwise, exactly as `rotateFindWord` turns a found word. */
export function turnPoint(x: number, y: number, degrees: number): [number, number] {
  const turn = ((degrees % 360) + 360) % 360
  if (turn === 90) return [round(1 - y), round(x)]
  if (turn === 180) return [round(1 - x), round(1 - y)]
  if (turn === 270) return [round(y), round(1 - x)]
  return [round(x), round(y)]
}

export function turnRect(rect: readonly number[], degrees: number): [number, number, number, number] {
  const corners = [turnPoint(rect[0], rect[1], degrees), turnPoint(rect[2], rect[1], degrees),
    turnPoint(rect[2], rect[3], degrees), turnPoint(rect[0], rect[3], degrees)]
  const xs = corners.map(([x]) => x)
  const ys = corners.map(([, y]) => y)
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]
}

export function turnQuad(quad: readonly number[], degrees: number): number[] {
  const out: number[] = []
  for (let at = 0; at < quad.length; at += 2) out.push(...turnPoint(quad[at], quad[at + 1], degrees))
  return out
}

/** A comment's place on the binder page, or null when it is wholly in the hidden part of a cropped page. */
export function placeCommentRect(
  rect: readonly number[], page: { rotate: number; crop?: PageCrop }
): [number, number, number, number] | null {
  if (!page.crop) return turnRect(rect, page.rotate)
  const shown = visiblePart(sourceRectToPage(rect, page))?.map(round) as [number, number, number, number] | undefined
  return shown && shown[0] < shown[2] && shown[1] < shown[3] ? shown : null
}

/** Marked-word areas on the binder page. Those wholly in the hidden part are left out. */
export function placeCommentQuads(quads: readonly number[][], page: { rotate: number; crop?: PageCrop }): number[][] {
  if (!page.crop) return quads.map((quad) => turnQuad(quad, page.rotate))
  return quads.flatMap((quad) => {
    const points: Array<[number, number]> = []
    for (let at = 0; at < quad.length; at += 2) points.push(sourceToPage(quad[at], quad[at + 1], page))
    const xs = points.map(([x]) => x)
    const ys = points.map(([, y]) => y)
    return visiblePart([Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)])
      ? [points.flatMap(([x, y]) => [round(x), round(y)])] : []
  })
}

/** Reading order inside one displayed page: top to bottom, then left to right. */
export function compareCommentsInPage(
  a: { rect: readonly number[]; slot: number; id: string },
  b: { rect: readonly number[]; slot: number; id: string }
): number {
  return a.rect[1] - b.rect[1] || a.rect[0] - b.rect[0] || a.slot - b.slot ||
    (a.id < b.id ? -1 : a.id > b.id ? 1 : 0)
}

function validReplies(value: unknown): boolean {
  if (!Array.isArray(value) || value.length < 1 || value.length > COMMENTS_MAX_REPLIES) return false
  return value.every((reply: Partial<BinderReply> | null) => !!reply && typeof reply === 'object' &&
    typeof reply.id === 'string' && HEX64.test(reply.id) &&
    typeof reply.sourceReplyId === 'string' && HEX64.test(reply.sourceReplyId) &&
    typeof reply.contents === 'string' && text(reply.contents) &&
    (reply.author === undefined || text(reply.author)) &&
    Number.isSafeInteger(reply.depth) && reply.depth! >= 1 && reply.depth! <= COMMENTS_MAX_REPLY_DEPTH &&
    typeof reply.replyTo === 'string' && HEX64.test(reply.replyTo))
}

/** Check a listing arriving over IPC before the renderer trusts any of it. */
export function validBinderComment(value: unknown, pageIds: ReadonlySet<string>): value is BinderComment {
  if (!value || typeof value !== 'object') return false
  const row = value as Partial<BinderComment>
  return typeof row.id === 'string' && HEX64.test(row.id) &&
    typeof row.sourceCommentId === 'string' && HEX64.test(row.sourceCommentId) &&
    (row.ordinal === undefined || (Number.isSafeInteger(row.ordinal) && row.ordinal >= 1)) &&
    (row.replies === undefined || validReplies(row.replies)) &&
    (row.kind === 'Text' || isMarkupKind(row.kind)) &&
    typeof row.pageId === 'string' && pageIds.has(row.pageId) &&
    Number.isSafeInteger(row.binderPage) && Number.isSafeInteger(row.sourcePage) &&
    (row.author === undefined || text(row.author)) &&
    (row.contents === undefined || text(row.contents)) &&
    Array.isArray(row.rect) && row.rect.length === 4 && row.rect.every(unit) &&
    row.rect[0] < row.rect[2] && row.rect[1] < row.rect[3] &&
    (row.quads === undefined || (Array.isArray(row.quads) && row.quads.length <= 32 &&
      row.quads.every((quad) => Array.isArray(quad) && quad.length === 8 && quad.every(unit))))
}

/**
 * Comment text is document content. Show it literally, but never let a bidi
 * override or control character reorder or hide neighbouring text: each is
 * shown as its code point, like the iPad reader does.
 */
export function displayCommentText(value: string): string {
  return value.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\u{61c}\u{200e}\u{200f}\u{2028}\u{2029}\u{202a}-\u{202e}\u{2066}-\u{2069}]/gu,
    (character) => `[U+${character.charCodeAt(0).toString(16).toUpperCase().padStart(4, '0')}]`)
}
