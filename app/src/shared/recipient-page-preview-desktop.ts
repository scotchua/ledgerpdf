import { z } from 'zod'
import { isPageCrop, type PageCrop } from './page-crop'

/**
 * Desktop boundary for the recipient-page image preview.
 *
 * The engine renders one physical page of the outgoing flattened copy as a PNG.
 * Everything here exists so that nothing but a verified PNG of the page that was
 * asked for ever reaches the screen: the request is closed (no destination, no
 * working session), and the reply is checked field by field, including the real
 * PNG header, before the renderer is allowed to display it.
 *
 * No file paths, engine diagnostics or error text cross back to the renderer.
 * A failure is one of a few stable codes with a fixed message.
 */

export const RECIPIENT_PREVIEW_DEFAULT_EDGE = 1200
export const RECIPIENT_PREVIEW_MIN_EDGE = 256
export const RECIPIENT_PREVIEW_MAX_EDGE = 1600
export const RECIPIENT_PREVIEW_MAX_PNG_BYTES = 2 * 1024 * 1024

const MAX_BINDER_PAGES = 10_000
// The printable index writer has a separate limit on the binder it indexes.
const MAX_INDEXED_BINDER_PAGES = 5_000
const MAX_INDEX_PAGES = 64
const MAX_BASE64_CHARS = Math.ceil(RECIPIENT_PREVIEW_MAX_PNG_BYTES / 3) * 4
const SHA256 = /^[0-9a-f]{64}$/

export type RecipientPreviewFailure =
  | 'invalid-request'
  | 'unauthorized'
  | 'busy'
  | 'unavailable'
  | 'invalid-result'

/** Fixed, user-facing text. Sending without a preview is always still possible. */
export const RECIPIENT_PREVIEW_MESSAGES: Record<RecipientPreviewFailure, string> = {
  'invalid-request': 'This page cannot be previewed for the current binder. You can still send the copy.',
  unauthorized: 'A source file in this binder is not open in this session, so the page cannot be previewed. You can still send the copy.',
  busy: 'Another page preview is still being prepared. Try again in a moment.',
  unavailable: 'The page preview could not be prepared. You can still send the copy.',
  'invalid-result': 'The page preview did not match the binder, so it was not shown. You can still send the copy.'
}

export class RecipientPreviewError extends Error {
  constructor(readonly code: RecipientPreviewFailure) {
    super(RECIPIENT_PREVIEW_MESSAGES[code])
    this.name = 'RecipientPreviewError'
  }
}

export function recipientPreviewFailureMessage(code: unknown): string {
  return typeof code === 'string' && Object.hasOwn(RECIPIENT_PREVIEW_MESSAGES, code)
    ? RECIPIENT_PREVIEW_MESSAGES[code as RecipientPreviewFailure]
    : RECIPIENT_PREVIEW_MESSAGES.unavailable
}

// ------------------------------------------------------------------- request

/**
 * The export spec the real flattened copy would use, minus everything that
 * names a destination or carries the working session. `flatten` is always true.
 */
export interface RecipientPreviewBinder {
  sources: Record<string, string>
  pages: Array<{ id: string; source: string; index: number; rotate: number; crop?: PageCrop; label?: string }>
  bookmarks: unknown[]
  annotations: Array<Record<string, unknown>>
  links?: unknown[]
  graphicAssets?: Record<string, unknown>
  source_fingerprints?: Record<string, unknown>
  bookmark_index_preview_id?: string
  flatten: true
}

export interface RecipientPagePreviewRequest {
  binder: RecipientPreviewBinder
  /** One-based physical page of the outgoing copy. Index pages follow binder pages. */
  page: number
  max_edge?: number
}

const id = z.string().min(1).max(256)
const binderSchema = z.object({
  sources: z.record(id, z.string().min(1).max(4096)),
  pages: z.array(z.object({
    id, source: id, index: z.number().int().min(0).max(1_000_000),
    rotate: z.number().int().refine(value => [0, 90, 180, 270].includes(value)),
    crop: z.custom<PageCrop>(isPageCrop).optional(),
    label: z.string().max(2048).optional()
  }).strict()).min(1).max(MAX_BINDER_PAGES),
  bookmarks: z.array(z.unknown()).max(100_000),
  annotations: z.array(z.record(z.string(), z.unknown())).max(200_000),
  links: z.array(z.unknown()).max(200_000).optional(),
  graphicAssets: z.record(z.string(), z.unknown()).optional(),
  source_fingerprints: z.record(id, z.unknown()).optional(),
  bookmark_index_preview_id: z.string().regex(SHA256).optional(),
  flatten: z.literal(true)
// Strict on purpose: `output`, `session`, `output_guard` and anything else that
// could pick a write location or carry private review data is refused.
}).strict()

const requestSchema = z.object({
  binder: binderSchema,
  page: z.number().int().min(1).max(MAX_BINDER_PAGES + MAX_INDEX_PAGES),
  max_edge: z.number().int().min(RECIPIENT_PREVIEW_MIN_EDGE).max(RECIPIENT_PREVIEW_MAX_EDGE).optional()
}).strict()

/** Validate what the renderer sent. Throws `invalid-request`; never echoes the input. */
export function parseRecipientPagePreviewRequest(raw: unknown): RecipientPagePreviewRequest {
  const parsed = requestSchema.safeParse(raw)
  if (!parsed.success) throw new RecipientPreviewError('invalid-request')
  const { binder, page, max_edge } = parsed.data
  const hasIndex = binder.bookmark_index_preview_id !== undefined
  if ((hasIndex && binder.pages.length > MAX_INDEXED_BINDER_PAGES) ||
      binder.pages.some(entry => !Object.hasOwn(binder.sources, entry.source)) ||
      page > binder.pages.length + (hasIndex ? MAX_INDEX_PAGES : 0)) {
    throw new RecipientPreviewError('invalid-request')
  }
  return { binder: binder as RecipientPreviewBinder, page, ...(max_edge !== undefined ? { max_edge } : {}) }
}

/** The one engine command a valid request becomes. Sources are the authorized absolute paths. */
export function recipientPagePreviewCommand(
  request: RecipientPagePreviewRequest,
  sources: Record<string, string>
): { cmd: 'recipient_page_preview'; binder: RecipientPreviewBinder; page: number; max_edge?: number } {
  return {
    cmd: 'recipient_page_preview',
    binder: { ...request.binder, sources },
    page: request.page,
    ...(request.max_edge !== undefined ? { max_edge: request.max_edge } : {})
  }
}

// -------------------------------------------------------------------- result

export interface RecipientPagePreview {
  page: number
  page_count: number
  binder_page_count: number
  index_page_count: number
  page_kind: 'binder' | 'index'
  width_px: number
  height_px: number
  /** Standard base64 of a PNG. No data: prefix, no whitespace. */
  png_base64: string
}

export type RecipientPagePreviewReply =
  | { ok: true; preview: RecipientPagePreview }
  | { ok: false; code: RecipientPreviewFailure }

const resultSchema = z.object({
  page: z.number().int().min(1).max(MAX_BINDER_PAGES + MAX_INDEX_PAGES),
  page_count: z.number().int().min(1).max(MAX_BINDER_PAGES + MAX_INDEX_PAGES),
  binder_page_count: z.number().int().min(1).max(MAX_BINDER_PAGES),
  index_page_count: z.number().int().min(0).max(MAX_INDEX_PAGES),
  page_kind: z.enum(['binder', 'index']),
  width_px: z.number().int().min(1).max(RECIPIENT_PREVIEW_MAX_EDGE),
  height_px: z.number().int().min(1).max(RECIPIENT_PREVIEW_MAX_EDGE),
  png_base64: z.string().min(1).max(MAX_BASE64_CHARS)
}).strict()

export interface RecipientPageExpectation {
  /** The page that was asked for. */
  page: number
  /** Physical pages in the binder the request described. */
  binderPages: number
  /** Whether a reviewed printable index token was sent. */
  hasIndex: boolean
  /** Exact index page count, when the caller already knows it from the reviewed index. */
  indexPages?: number
  /** Long-edge limit that was asked for. Defaults to the engine default. */
  maxEdge?: number
}

const PNG_SIGNATURE = [137, 80, 78, 71, 13, 10, 26, 10]
const PNG_IEND = '\u0000\u0000\u0000\u0000IEND®B`\u0082'

/** Read the width and height out of the real PNG header, or null if this is not a plain PNG. */
function pngSize(base64: string): { width: number; height: number } | null {
  if (base64.length % 4 !== 0 || !/^[A-Za-z0-9+/]+={0,2}$/.test(base64)) return null
  const padding = base64.endsWith('==') ? 2 : base64.endsWith('=') ? 1 : 0
  const bytes = (base64.length / 4) * 3 - padding
  if (bytes < 8 + 25 + 12 || bytes > RECIPIENT_PREVIEW_MAX_PNG_BYTES) return null
  let binary: string
  try { binary = atob(base64) } catch { return null }
  if (binary.length !== bytes) return null
  if (PNG_SIGNATURE.some((value, index) => binary.charCodeAt(index) !== value)) return null
  const u32 = (at: number): number => ((binary.charCodeAt(at) << 24) | (binary.charCodeAt(at + 1) << 16) |
    (binary.charCodeAt(at + 2) << 8) | binary.charCodeAt(at + 3)) >>> 0
  if (u32(8) !== 13 || binary.slice(12, 16) !== 'IHDR' || !binary.endsWith(PNG_IEND)) return null
  const depth = binary.charCodeAt(24)
  const colorType = binary.charCodeAt(25)
  if (![1, 2, 4, 8, 16].includes(depth) || ![0, 2, 3, 4, 6].includes(colorType)) return null
  return { width: u32(16), height: u32(20) }
}

/**
 * Accept an engine reply only if it is exactly the page that was requested.
 * Throws `invalid-result` otherwise; the offending data is never surfaced.
 */
export function parseRecipientPagePreview(raw: unknown, expected: RecipientPageExpectation): RecipientPagePreview {
  const fail = (): never => { throw new RecipientPreviewError('invalid-result') }
  const parsed = resultSchema.safeParse(raw)
  if (!parsed.success) return fail()
  const result = parsed.data
  const edge = expected.maxEdge ?? RECIPIENT_PREVIEW_DEFAULT_EDGE
  const indexOk = (result.index_page_count > 0) === expected.hasIndex &&
    (!expected.hasIndex || result.binder_page_count <= MAX_INDEXED_BINDER_PAGES) &&
    (expected.indexPages === undefined || result.index_page_count === expected.indexPages)
  if (result.page !== expected.page ||
      result.binder_page_count !== expected.binderPages || !indexOk ||
      result.page_count !== result.binder_page_count + result.index_page_count ||
      result.page > result.page_count ||
      result.page_kind !== (result.page <= result.binder_page_count ? 'binder' : 'index') ||
      Math.max(result.width_px, result.height_px) > edge) return fail()
  const size = pngSize(result.png_base64)
  if (!size || size.width !== result.width_px || size.height !== result.height_px) return fail()
  return result
}
