/**
 * Standard PDF text highlight on selected printed words, written to a separate copy of one page.
 *
 * One contract for the desktop workspace and the public `text_highlight_*` agent tools. The result
 * is an ordinary /Highlight annotation (QuadPoints, one quadrilateral per selected line), listed
 * afterwards by `binder_comments`; it is not the binder's drawn highlighter (`binder_draw`), which
 * keeps exporting its own Square. Pure types, schemas and selection rules: no Node or Electron
 * imports. The engine (`text_highlight_copy.py`) enforces the same bounds again and derives every
 * quadrilateral itself from the verified source text, so nothing here carries client geometry
 * into a saved file: a request names a physical page, a CONTIGUOUS word range of that page and the
 * text it expects the range to read.
 *
 * Boxes in replies are normalized to the page as the binder displays it (x right, y DOWN, 0..1),
 * after the source page's own /Rotate and CropBox and the binder's extra clockwise rotation.
 */
import { z } from 'zod'
import { NATIVE_NOTE_MAX_PAGES, validNoteAuthor, validNoteContents, visibleNoteAuthor,
  NATIVE_NOTE_AI_SUFFIX, NATIVE_NOTE_AUTHOR_MAX, type NativeNoteOpenRequest } from './native-note'

export const TEXT_HIGHLIGHT_COLORS = ['yellow', 'green', 'blue', 'pink'] as const
export type TextHighlightColor = (typeof TEXT_HIGHLIGHT_COLORS)[number]
export const TEXT_HIGHLIGHT_MAX_WORDS = 400
export const TEXT_HIGHLIGHT_MAX_PAGE_WORDS = 4_000
export const TEXT_HIGHLIGHT_MAX_MATCHES = 25
export const TEXT_HIGHLIGHT_QUERY_MAX = 200
/** The comment reader lists at most 32 quadrilaterals per highlight, so a longer one is refused. */
export const TEXT_HIGHLIGHT_MAX_LINES = 32
export const TEXT_HIGHLIGHT_MAX_CHARS = 4_000

const sha = z.string().regex(/^[0-9a-f]{64}$/)
const unit = z.number().finite().min(0).max(1)
const unitBox = z.tuple([unit, unit, unit, unit]).refine(([left, top, right, bottom]) => right >= left && bottom >= top)
const coordinate = z.number().finite().min(-1_000_000_000).max(1_000_000_000)
const cropBox = z.tuple([coordinate, coordinate, coordinate, coordinate])
  .refine(([left, bottom, right, top]) => right > left && top > bottom)
const size = z.tuple([z.number().finite().min(1).max(20_000), z.number().finite().min(1).max(20_000)])
const quarter = z.union([z.literal(0), z.literal(90), z.literal(180), z.literal(270)])
const png = z.string().min(12).max(8 * 1024 * 1024)
  .refine(value => value.startsWith('iVBORw0KGgo') && /^[A-Za-z0-9+/]+={0,2}$/.test(value))
const color = z.enum(TEXT_HIGHLIGHT_COLORS)
const wordText = z.string().min(1).max(TEXT_HIGHLIGHT_MAX_CHARS)
const contextText = z.string().max(200)

const identity = {
  source_sha256: sha,
  page_count: z.number().int().min(1).max(NATIVE_NOTE_MAX_PAGES),
  page_index: z.number().int().min(0).max(NATIVE_NOTE_MAX_PAGES - 1)
}

const geometryShape = {
  rotation: quarter,
  binder_rotation: quarter,
  crop_box: cropBox,
  /** Size of the page as displayed, binder rotation included, in points. */
  display_size: size,
  existing_annotations: z.number().int().min(0).max(999)
}

type Geometry = {
  crop_box: [number, number, number, number]
  display_size: [number, number]
  rotation: 0 | 90 | 180 | 270
  binder_rotation: 0 | 90 | 180 | 270
}

/** The displayed size must follow from the crop box and both rotations. */
function matchesDisplay({ crop_box: [x0, y0, x1, y1], display_size, rotation, binder_rotation }: Geometry): boolean {
  const swapped = ((rotation + binder_rotation) % 360) % 180 !== 0
  const width = swapped ? y1 - y0 : x1 - x0
  const height = swapped ? x1 - x0 : y1 - y0
  return Math.abs(display_size[0] - width) < 0.01 && Math.abs(display_size[1] - height) < 0.01
}

const word = z.object({
  /** Position in the page's word sequence: the identity of one occurrence. */
  i: z.number().int().min(0).max(TEXT_HIGHLIGHT_MAX_PAGE_WORDS - 1),
  t: z.string().min(1).max(200),
  box: unitBox,
  /** 1-based line of the page, in word order. */
  line: z.number().int().min(1).max(TEXT_HIGHLIGHT_MAX_PAGE_WORDS),
  /** False for hidden, covered, rotated, overlaid or off-page text. */
  ok: z.boolean()
})

export const textHighlightInfoSchema = z.object({
  ...identity,
  ...geometryShape,
  word_count: z.number().int().min(0).max(TEXT_HIGHLIGHT_MAX_PAGE_WORDS),
  selectable_words: z.number().int().min(0).max(TEXT_HIGHLIGHT_MAX_PAGE_WORDS),
  words: z.array(word).max(TEXT_HIGHLIGHT_MAX_PAGE_WORDS),
  before_png: png.optional()
}).refine(info => info.page_index < info.page_count && matchesDisplay(info) &&
  info.words.length === info.word_count && info.words.every((entry, at) => entry.i === at) &&
  info.words.filter(entry => entry.ok).length === info.selectable_words)

const match = z.object({
  /** 0-based position among every match of the query on the page. */
  match: z.number().int().min(0),
  /** 1-based: "occurrence 2 of 3". */
  occurrence: z.number().int().min(1),
  occurrences: z.number().int().min(1),
  start_word: z.number().int().min(0).max(TEXT_HIGHLIGHT_MAX_PAGE_WORDS - 1),
  end_word: z.number().int().min(0).max(TEXT_HIGHLIGHT_MAX_PAGE_WORDS - 1),
  text: wordText,
  line: z.number().int().min(1),
  lines: z.number().int().min(1).max(TEXT_HIGHLIGHT_MAX_LINES * 100),
  rect: unitBox,
  context_before: contextText,
  context_after: contextText,
  selectable: z.boolean(),
  reason: z.string().max(200).optional()
}).refine(item => item.end_word >= item.start_word && item.occurrence <= item.occurrences &&
  item.selectable === (item.reason === undefined))

export const textHighlightFindSchema = z.object({
  ...identity,
  ...geometryShape,
  query: z.string().min(1).max(TEXT_HIGHLIGHT_QUERY_MAX),
  total: z.number().int().min(0),
  offset: z.number().int().min(0),
  matches: z.array(match).max(TEXT_HIGHLIGHT_MAX_MATCHES),
  truncated: z.boolean(),
  word_count: z.number().int().min(0).max(TEXT_HIGHLIGHT_MAX_PAGE_WORDS)
}).refine(found => found.page_index < found.page_count && matchesDisplay(found))

/** What a caller asks the engine to highlight. Geometry is never part of it. */
export const textHighlightPlanSchema = z.object({
  source_sha256: sha,
  page_index: identity.page_index,
  binder_rotate: quarter,
  start_word: z.number().int().min(0).max(TEXT_HIGHLIGHT_MAX_PAGE_WORDS - 1),
  end_word: z.number().int().min(0).max(TEXT_HIGHLIGHT_MAX_PAGE_WORDS - 1),
  expected_text: wordText,
  author: z.string().refine(validNoteAuthor),
  contents: z.string().refine(validNoteContents).optional(),
  color,
  /** Left out for a plain highlight, so its request is unchanged. */
  style: z.enum(['underline', 'strikeout']).optional(),
  by: z.enum(['user', 'agent'])
}).refine(plan => plan.end_word >= plan.start_word && plan.end_word - plan.start_word < TEXT_HIGHLIGHT_MAX_WORDS)

const previewShape = {
  ...identity,
  ...geometryShape,
  before_png: png.optional(),
  start_word: z.number().int().min(0).max(TEXT_HIGHLIGHT_MAX_PAGE_WORDS - 1),
  end_word: z.number().int().min(0).max(TEXT_HIGHLIGHT_MAX_PAGE_WORDS - 1),
  /** The words as the page prints them, joined by single spaces. */
  text: wordText,
  /** 1-based line of the first word. */
  line: z.number().int().min(1),
  line_count: z.number().int().min(1).max(TEXT_HIGHLIGHT_MAX_LINES),
  /** One displayed rectangle per selected line: exactly the quadrilaterals the copy will hold. */
  rects: z.array(unitBox).min(1).max(TEXT_HIGHLIGHT_MAX_LINES),
  context_before: contextText,
  context_after: contextText,
  occurrence: z.number().int().min(1),
  occurrences: z.number().int().min(1),
  color,
  /** Highlight fill, underline or strike-through; an older engine omits it for a highlight. */
  style: z.enum(['highlight', 'underline', 'strikeout']).default('highlight'),
  /** The author exactly as a PDF reader shows it, "(AI)" included for an agent. */
  author: z.string().min(1).max(NATIVE_NOTE_AUTHOR_MAX + NATIVE_NOTE_AI_SUFFIX.length),
  contents: z.string().refine(validNoteContents).optional(),
  attribution: z.enum(['user', 'agent']),
  preview_id: sha,
  after_png: png.optional()
}

export const textHighlightPreviewSchema = z.object(previewShape)
  .refine(result => result.page_index < result.page_count && matchesDisplay(result) &&
    result.end_word >= result.start_word && result.rects.length === result.line_count &&
    result.occurrence <= result.occurrences &&
    (result.attribution !== 'agent' || result.author === 'AI' || result.author.endsWith(NATIVE_NOTE_AI_SUFFIX)))

export const textHighlightApplySchema = z.object({ ...previewShape, output_path: z.string().min(1), output_sha256: sha })
  .refine(result => result.page_index < result.page_count && matchesDisplay(result) &&
    result.end_word >= result.start_word && result.rects.length === result.line_count &&
    result.occurrence <= result.occurrences &&
    (result.attribution !== 'agent' || result.author === 'AI' || result.author.endsWith(NATIVE_NOTE_AI_SUFFIX)))

export type TextHighlightWord = z.infer<typeof word>
export type TextHighlightInfo = z.infer<typeof textHighlightInfoSchema>
export type TextHighlightFind = z.infer<typeof textHighlightFindSchema>
export type TextHighlightMatch = z.infer<typeof match>
export type TextHighlightPlan = z.infer<typeof textHighlightPlanSchema>
export type TextHighlightPreview = z.infer<typeof textHighlightPreviewSchema>
export type TextHighlightApply = z.infer<typeof textHighlightApplySchema>

/** What the renderer sends to open the workflow for the page it is viewing; main re-verifies every claim. */
export type TextHighlightOpenRequest = NativeNoteOpenRequest

/** The open workflow, as the renderer may show it: no path, no private data. */
export type TextHighlightSelection = TextHighlightInfo & { highlightId: string; name: string }

/** What the renderer asks main to preview and save: word endpoints and the person's own words, never geometry. */
export type TextHighlightDraft = {
  startWord: number
  endWord: number
  /** The text the person saw for that range. */
  text: string
  author: string
  contents: string
  color: TextHighlightColor
  style: TextHighlightStyle
}

export const TEXT_HIGHLIGHT_STYLES = ['highlight', 'underline', 'strikeout'] as const
export type TextHighlightStyle = typeof TEXT_HIGHLIGHT_STYLES[number]
export const TEXT_HIGHLIGHT_STYLE_NAMES: Record<TextHighlightStyle, string> =
  { highlight: 'Highlight', underline: 'Underline', strikeout: 'Strikethrough' }

export type TextHighlightSaved = { output: string; outputSha256: string; cleanupIncomplete?: boolean }

export { visibleNoteAuthor as visibleHighlightAuthor }

/** The ordered range between two chosen words, whichever was chosen first. */
export function wordRange(a: number, b: number): { start: number; end: number } {
  return { start: Math.min(a, b), end: Math.max(a, b) }
}

/** The text of a range exactly as the engine joins it. */
export function rangeText(words: readonly { t: string }[], start: number, end: number): string {
  return words.slice(start, end + 1).map(entry => entry.t).join(' ')
}

/** Why a range cannot be highlighted, or null when every word in it can. */
export function rangeProblem(words: readonly { ok: boolean }[], start: number, end: number): string | null {
  if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end < start || end >= words.length)
    return 'Choose consecutive words on the page.'
  if (end - start + 1 > TEXT_HIGHLIGHT_MAX_WORDS) return `Choose at most ${TEXT_HIGHLIGHT_MAX_WORDS} words.`
  if (words.slice(start, end + 1).some(entry => !entry.ok))
    return 'The range includes text that cannot be highlighted (hidden, covered, rotated or overlapping).'
  return null
}

/** The distinct lines a range touches, for the status line. */
export function rangeLines(words: readonly { line: number }[], start: number, end: number): number {
  return new Set(words.slice(start, end + 1).map(entry => entry.line)).size
}
