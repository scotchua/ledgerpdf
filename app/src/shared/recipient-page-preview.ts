/**
 * Strict boundary for one recipient-page preview from the Python engine.
 *
 * The engine renders one physical page of the real flattened recipient PDF and
 * replies with a PNG. This module has no Electron dependency so the desktop and
 * the MCP server can share one parser. It accepts nothing but the documented
 * fields, checks them against each other and against the PNG header, and maps
 * engine refusals to fixed public text. Engine diagnostics are never forwarded.
 */
import { z } from 'zod'

export const RECIPIENT_PREVIEW_DEFAULT_EDGE = 1200
export const RECIPIENT_PREVIEW_MIN_EDGE = 256
export const RECIPIENT_PREVIEW_MAX_EDGE = 1600
/** Absolute limit on the decoded PNG, shared with the engine. */
export const RECIPIENT_PREVIEW_MAX_PNG_BYTES = 2 * 1024 * 1024
/**
 * Printable-index limits. They bound indexed plans only: an ordinary
 * (unindexed) preview accepts any physical page the outgoing PDF has.
 */
export const RECIPIENT_PREVIEW_MAX_BINDER_PAGES = 5_000
export const RECIPIENT_PREVIEW_MAX_INDEX_PAGES = 64

/** Base64 characters needed for the largest allowed PNG. */
const MAX_BASE64_LENGTH = Math.ceil(RECIPIENT_PREVIEW_MAX_PNG_BYTES / 3) * 4

/** A safe positive whole number: any physical page, indexed or not. */
const physicalPage = z.number().int().min(1).max(Number.MAX_SAFE_INTEGER)

export const recipientPreviewPageSchema = physicalPage
export const recipientPreviewMaxEdgeSchema = z.number().int()
  .min(RECIPIENT_PREVIEW_MIN_EDGE).max(RECIPIENT_PREVIEW_MAX_EDGE)

const edge = z.number().int().min(1).max(RECIPIENT_PREVIEW_MAX_EDGE)
const resultSchema = z.object({
  page: recipientPreviewPageSchema,
  page_count: physicalPage,
  binder_page_count: physicalPage,
  index_page_count: z.number().int().min(0).max(RECIPIENT_PREVIEW_MAX_INDEX_PAGES),
  page_kind: z.enum(['binder', 'index']),
  width_px: edge,
  height_px: edge,
  png_base64: z.string().min(1).max(MAX_BASE64_LENGTH)
}).strict()

export type RecipientPagePreview = z.infer<typeof resultSchema>
export type RecipientPagePreviewMetadata = Omit<RecipientPagePreview, 'png_base64'>

export interface RecipientPreviewExpectation {
  /** 1-based physical page that was requested. */
  page: number
  /** Long-edge limit that was requested. */
  maxEdge: number
  /** Physical pages in the binder plan sent to the engine. */
  binderPageCount: number
  /** True only when a printable-index token was sent. */
  indexRequested: boolean
}

const BASE64 = /^[A-Za-z0-9+/]+={0,2}$/
const PNG_SIGNATURE = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]

/** Decoded byte length of canonical base64 text, without decoding it. */
export function base64DecodedLength(value: string): number {
  if (value.length === 0 || value.length % 4 !== 0 || !BASE64.test(value)) {
    throw new Error('The page image is not valid base64.')
  }
  const padding = value.endsWith('==') ? 2 : value.endsWith('=') ? 1 : 0
  return (value.length / 4) * 3 - padding
}

/** Width and height from the PNG's first chunk, which must be IHDR. */
export function pngDimensions(base64: string): { width: number; height: number } {
  const bytes = base64DecodedLength(base64)
  if (bytes < 33 || bytes > RECIPIENT_PREVIEW_MAX_PNG_BYTES) {
    throw new Error('The page image is outside the allowed size.')
  }
  // 32 base64 characters are exactly the first 24 bytes: signature, IHDR
  // length and type, then width and height.
  const head = atob(base64.slice(0, 32))
  const at = (index: number): number => head.charCodeAt(index)
  const word = (index: number): number =>
    ((at(index) << 24) | (at(index + 1) << 16) | (at(index + 2) << 8) | at(index + 3)) >>> 0
  if (PNG_SIGNATURE.some((value, index) => at(index) !== value) || word(8) !== 13 ||
      head.slice(12, 16) !== 'IHDR') {
    throw new Error('The page image is not a PNG.')
  }
  return { width: word(16), height: word(20) }
}

/**
 * Parse an engine result. `expected` ties it to the request that produced it,
 * so a reply for another page, size or plan cannot be shown as this one.
 */
export function parseRecipientPagePreview(
  raw: unknown,
  expected: RecipientPreviewExpectation
): RecipientPagePreview {
  const parsed = resultSchema.safeParse(raw)
  if (!parsed.success) throw new Error('The recipient page preview was not in the expected form.')
  const result = parsed.data
  const png = pngDimensions(result.png_base64)
  if (result.binder_page_count !== expected.binderPageCount ||
      result.page_count !== result.binder_page_count + result.index_page_count ||
      (expected.indexRequested ? result.index_page_count < 1 : result.index_page_count !== 0) ||
      (expected.indexRequested && result.binder_page_count > RECIPIENT_PREVIEW_MAX_BINDER_PAGES) ||
      result.page !== expected.page || result.page > result.page_count ||
      result.page_kind !== (result.page <= result.binder_page_count ? 'binder' : 'index') ||
      png.width !== result.width_px || png.height !== result.height_px ||
      Math.max(result.width_px, result.height_px) > expected.maxEdge) {
    throw new Error('The recipient page preview does not match the request.')
  }
  return result
}

/** The result without its picture bytes: what a text channel may carry. */
export function recipientPreviewMetadata(result: RecipientPagePreview): RecipientPagePreviewMetadata {
  const { png_base64: _picture, ...metadata } = result
  return metadata
}

export const RECIPIENT_PREVIEW_ERROR_MESSAGES: Readonly<Record<string, string>> = Object.freeze({
  INVALID_REQUEST: 'The preview request is not valid.',
  INVALID_PAGE: 'Choose a physical page as a whole number of 1 or more.',
  INVALID_MAX_EDGE: 'The image size must be a whole number from 256 to 1600.',
  INVALID_BINDER: 'The binder export plan is not valid for a recipient preview.',
  PAGE_OUT_OF_RANGE: 'The page is past the end of the outgoing PDF. Choose an existing physical page.',
  SOURCE_IDENTITY_REQUIRED: "Every source needs its SHA-256 identity. Probe each source and keep its fingerprint in the export plan's source_fingerprints, then preview and export that same plan.",
  SOURCE_CHANGED: 'A source file changed since it was imported. Reload it and preview again.',
  SOURCE_UNAVAILABLE: 'A source file is missing or cannot be read.',
  SOURCE_UNSUPPORTED: 'A source file is damaged, protected or not supported.',
  INDEX_STALE: 'The printable index preview is stale. Preview the current index again.',
  INDEX_INVALID: 'The printable index cannot be prepared for this binder.',
  EXPORT_FAILED: 'The recipient PDF could not be prepared.',
  OUTPUT_INVALID: 'The prepared recipient PDF did not pass validation.',
  TOO_LARGE: 'The prepared recipient PDF or page image exceeds the preview size limit.',
  RENDER_FAILED: 'The selected page could not be rendered reliably.'
})

const GENERIC_ERROR = 'The recipient page preview could not be prepared.'

/**
 * Fixed text for an engine failure. Only a known RECIPIENT_PREVIEW_<CODE>
 * prefix is honoured, and the message comes from this table, never from the
 * engine, so paths and parser output cannot pass through.
 */
export function publicRecipientPreviewError(error: unknown): string {
  const message = typeof error === 'string' ? error : error instanceof Error ? error.message : ''
  const code = /^RECIPIENT_PREVIEW_([A-Z_]+):/.exec(message)?.[1]
  return code && Object.hasOwn(RECIPIENT_PREVIEW_ERROR_MESSAGES, code)
    ? RECIPIENT_PREVIEW_ERROR_MESSAGES[code]
    : GENERIC_ERROR
}
