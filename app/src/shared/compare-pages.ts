import { z } from 'zod'

export type CompareSide = 'before' | 'after'

export interface CompareSelection {
  sourceId: string
  name: string
  sha256: string
  pageCount: number
}

/** The renderer supplies only capabilities and zero-based physical pages. */
export interface ComparePageRequest {
  beforeId: string
  afterId: string
  beforePage: number
  afterPage: number
}

export const compareShaSchema = z.string().regex(/^[a-f0-9]{64}$/i)
export const comparePageNumberSchema = z.number().int().min(1).max(1_000_000)
export const COMPARE_RANGE_LIMIT = 8
export interface CompareRangeRequest {
  beforeId: string
  afterId: string
  startPage: number
  limit: number
}
const physicalIndex = z.number().int().min(0).max(999_999)
const pageCount = z.number().int().min(1).max(1_000_000)
const rangeRow = z.discriminatedUnion('kind', [
  z.object({ page: physicalIndex, kind: z.literal('pair'), appearanceChanged: z.boolean(),
    transparencyChanged: z.boolean(), geometryChanged: z.boolean(), textChanged: z.boolean().nullable(),
    textTruncated: z.boolean() }),
  z.object({ page: physicalIndex, kind: z.literal('beforeOnly') }),
  z.object({ page: physicalIndex, kind: z.literal('afterOnly') }),
  z.object({ page: physicalIndex, kind: z.literal('unavailable') })
])
export const compareRangeSchema = z.object({
  beforeSha256: compareShaSchema, afterSha256: compareShaSchema, beforeCount: pageCount, afterCount: pageCount,
  startPage: physicalIndex, rows: z.array(rangeRow).min(1).max(COMPARE_RANGE_LIMIT)
}).refine(range => range.rows.every((row, i) => {
  if (row.page !== range.startPage + i || row.page >= Math.max(range.beforeCount, range.afterCount)) return false
  if (row.page >= range.beforeCount) return row.kind === 'afterOnly'
  if (row.page >= range.afterCount) return row.kind === 'beforeOnly'
  return row.kind === 'pair' || row.kind === 'unavailable'
}))
export type CompareRangeResult = z.infer<typeof compareRangeSchema>
export type CompareRangeRow = CompareRangeResult['rows'][number]

export const compareInfoSchema = z.object({
  sha256: compareShaSchema,
  pageCount: z.number().int().min(1).max(1_000_000)
})

const regionSchema = z.tuple([z.number(), z.number(), z.number(), z.number()])
  .refine(([left, top, right, bottom]) =>
    left >= 0 && top >= 0 && right <= 1 && bottom <= 1 && left < right && top < bottom)

export const comparePagesSchema = z.object({
  beforeSha256: compareShaSchema,
  afterSha256: compareShaSchema,
  beforePage: z.number().int().min(0),
  afterPage: z.number().int().min(0),
  beforeHasNativeText: z.boolean(),
  afterHasNativeText: z.boolean(),
  transparencyChanged: z.boolean(),
  textChanged: z.boolean().nullable(),
  textReordered: z.boolean().nullable(),
  textTruncated: z.boolean(),
  addedLines: z.array(z.string().max(512)).max(100),
  removedLines: z.array(z.string().max(512)).max(100),
  appearanceChanged: z.boolean(),
  geometryChanged: z.boolean(),
  regions: z.array(regionSchema).max(64),
  regionsTruncated: z.boolean()
})

// The renderer receives PNG previews. The agent schema above lists only
// comparison metadata and text, so image bytes never enter a tool result.
const png = z.string().min(8).max(2_000_000).startsWith('iVBORw0K')
export const compareDesktopSchema = comparePagesSchema.extend({
  beforeImage: png, afterImage: png, diffImage: png
})

export type ComparePageResult = z.infer<typeof compareDesktopSchema>

/** Never relay parser, OS, or approval errors verbatim: they can contain paths. */
export function safeCompareError(reason: unknown, audience: 'desktop' | 'mcp', phase: 'info' | 'pages'): string {
  const message = reason instanceof Error ? reason.message : typeof reason === 'string' ? reason : ''
  if (/approved folder|file access is disabled|outside the approved/i.test(message))
    return 'This PDF is outside the approved folders or file access is disabled. Approve its folder and try again.'
  if (/changed|stale|revoked|did not match|mismatch/i.test(message))
    return audience === 'mcp' ? 'A comparison PDF changed or access changed. Run compare_pdf_info again.'
      : 'A selected PDF changed or access changed. Choose it again.'
  if (/encrypt|password/i.test(message))
    return 'Encrypted PDFs require a decrypted saved copy for comparison.'
  if (/128 MiB|too large|exceed|comparison limit|bounded image/i.test(message))
    return 'This PDF or page exceeds the comparison limit. Try a smaller saved PDF.'
  if (/existing .*page|physical page|page number|out of range/i.test(message))
    return 'Choose a physical page within the selected PDF.'
  if (/geometry|cropbox|mediabox|page tree|readers disagree/i.test(message))
    return 'The selected PDF has unsupported page geometry. Try a compatible saved PDF.'
  if (/PDF header|regular PDF|\.pdf extension/i.test(message))
    return 'Choose a readable regular PDF file.'
  return phase === 'info' ? 'Could not inspect the selected PDF. Choose a readable saved copy.'
    : 'Could not compare these pages. Choose readable saved PDFs and try again.'
}

/** Keep otherwise invisible document controls legible in text-only output. */
export function compareLineText(value: string, maxUnits = Infinity): { text: string; truncated: boolean } {
  let text = ''
  for (const char of value) {
    const code = char.codePointAt(0)!
    const hidden = /[\p{Cf}\p{Cc}\u2028\u2029\u{E0000}-\u{E007F}]/u.test(char)
    const hex = code.toString(16).toUpperCase()
    const token = hidden ? (code > 0xffff ? `\\u{${hex}}` : `\\u${hex.padStart(4, '0')}`) : char
    if (text.length + token.length > maxUnits) return { text, truncated: true }
    text += token
  }
  return { text, truncated: false }
}

export function escapeCompareBidi(value: string): string {
  return compareLineText(value).text
}
