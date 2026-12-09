/**
 * Ordinary native sticky note written to a separate copy of one PDF page.
 *
 * One contract for the desktop workspace and the public `native_note_*` agent
 * tools. The note is a plain visible /Text annotation, listed afterwards by
 * `binder_comments`; it is not a workpaper mark (`binder_add_note`), which keeps
 * its own private binder payload. Pure types, schemas and text rules: no Node
 * or Electron imports. The engine (`native_note_copy.py`) enforces the same
 * bounds again, and every reply is checked here before anything trusts it.
 *
 * Coordinates are normalized to the page as displayed (x right, y DOWN, 0..1)
 * after the source page's own /Rotate and CropBox and, for a binder page, the
 * binder's extra clockwise rotation. The selected point is the NOTE CENTER.
 */
import { z } from 'zod'

export const NATIVE_NOTE_AUTHOR_MAX = 120
export const NATIVE_NOTE_CONTENTS_MAX = 2_000
/** Displayed side of the note, in points: the 24 pt rectangle native PDFKit reports. */
export const NATIVE_NOTE_SIZE = 24
export const NATIVE_NOTE_MAX_PAGES = 5_000
export const NATIVE_NOTE_AI_SUFFIX = ' (AI)'

const BIDI = '\\u061c\\u200e\\u200f\\u2028\\u2029\\u202a-\\u202e\\u2066-\\u2069\\ufffd'
const UNSAFE_AUTHOR = new RegExp(`[\\u0000-\\u001f\\u007f-\\u009f${BIDI}]`)
const UNSAFE_CONTENTS = new RegExp(`[\\u0000-\\u0008\\u000b\\u000c\\u000e-\\u001f\\u007f-\\u009f${BIDI}]`)
const LONE_SURROGATE = /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/

export type NativeNoteBy = 'user' | 'agent'

const codePoints = (value: string): number => Array.from(value).length

/** The author as stored: trimmed. */
export const normalizeNoteAuthor = (value: string): string => value.trim()
/** The note text as stored: line endings unified, then trimmed. */
export const normalizeNoteContents = (value: string): string => value.replace(/\r\n?/g, '\n').trim()

export function validNoteAuthor(value: unknown): value is string {
  if (typeof value !== 'string') return false
  const text = normalizeNoteAuthor(value)
  return text.length > 0 && codePoints(text) <= NATIVE_NOTE_AUTHOR_MAX &&
    !UNSAFE_AUTHOR.test(text) && !LONE_SURROGATE.test(text)
}

export function validNoteContents(value: unknown): value is string {
  if (typeof value !== 'string') return false
  const text = normalizeNoteContents(value)
  return text.length > 0 && codePoints(text) <= NATIVE_NOTE_CONTENTS_MAX &&
    !UNSAFE_CONTENTS.test(text) && !LONE_SURROGATE.test(text)
}

/**
 * The author a PDF reader shows. An agent's note is never shown as the
 * reviewer's own work: same "(AI)" qualification the workpaper marks use.
 */
export function visibleNoteAuthor(author: string, by: NativeNoteBy): string {
  const text = normalizeNoteAuthor(author)
  return by === 'agent' ? (text ? `${text}${NATIVE_NOTE_AI_SUFFIX}` : 'AI') : text
}

const sha = z.string().regex(/^[0-9a-f]{64}$/)
const unit = z.number().finite().min(0).max(1)
const point = z.number().finite().min(-1_000_000_000).max(1_000_000_000)
const box = z.tuple([point, point, point, point])
  .refine(([left, bottom, right, top]) => right > left && top > bottom)
const size = z.tuple([z.number().finite().min(1).max(20_000), z.number().finite().min(1).max(20_000)])
const quarter = z.union([z.literal(0), z.literal(90), z.literal(180), z.literal(270)])
const png = z.string().min(12).max(8 * 1024 * 1024)
  .refine(value => value.startsWith('iVBORw0KGgo') && /^[A-Za-z0-9+/]+={0,2}$/.test(value))
const authorField = z.string().refine(validNoteAuthor)
const contentsField = z.string().refine(validNoteContents)

const identity = {
  source_sha256: sha,
  page_count: z.number().int().min(1).max(NATIVE_NOTE_MAX_PAGES),
  page_index: z.number().int().min(0).max(NATIVE_NOTE_MAX_PAGES - 1)
}

const infoShape = {
  ...identity,
  rotation: quarter,
  binder_rotation: quarter,
  crop_box: box,
  /** Size of the page as displayed, binder rotation included, in points. */
  display_size: size,
  note_size: z.literal(NATIVE_NOTE_SIZE),
  existing_annotations: z.number().int().min(0).max(999),
  before_png: png.optional()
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
  return Math.abs(display_size[0] - width) < 0.01 && Math.abs(display_size[1] - height) < 0.01 &&
    width >= NATIVE_NOTE_SIZE && height >= NATIVE_NOTE_SIZE
}

export const nativeNoteInfoSchema = z.object(infoShape)
  .refine(info => info.page_index < info.page_count && matchesDisplay(info))

/** What a caller asks the engine to place. Author and contents are bounded; the point is the note center. */
export const nativeNotePlanSchema = z.object({
  source_sha256: sha,
  page_index: identity.page_index,
  binder_rotate: quarter,
  nx: unit,
  ny: unit,
  author: authorField,
  contents: contentsField,
  by: z.enum(['user', 'agent'])
})

const previewShape = {
  ...infoShape,
  nx: unit,
  ny: unit,
  /** Where the note center really is: the request, or the nearest spot that keeps the note on the page. */
  center_nx: unit,
  center_ny: unit,
  clamped: z.boolean(),
  /** The author exactly as a PDF reader shows it, "(AI)" included for an agent. */
  author: z.string().min(1).max(NATIVE_NOTE_AUTHOR_MAX + NATIVE_NOTE_AI_SUFFIX.length),
  contents: contentsField,
  attribution: z.enum(['user', 'agent']),
  preview_id: sha,
  after_png: png.optional()
}

function matchesPlacement(result: Geometry & {
  nx: number; ny: number; center_nx: number; center_ny: number; clamped: boolean
  author: string; attribution: NativeNoteBy
}): boolean {
  const [width, height] = result.display_size
  const half = NATIVE_NOTE_SIZE / 2
  const x = result.center_nx * width
  const y = result.center_ny * height
  const inside = x >= half - 0.01 && x <= width - half + 0.01 && y >= half - 0.01 && y <= height - half + 0.01
  const exact = Math.abs(result.center_nx - result.nx) < 1e-5 && Math.abs(result.center_ny - result.ny) < 1e-5
  // An agent's note must carry the "(AI)" qualification a reader shows.
  const attributed = result.attribution !== 'agent' ||
    result.author === 'AI' || result.author.endsWith(NATIVE_NOTE_AI_SUFFIX)
  return inside && (result.clamped || exact) && attributed && matchesDisplay(result)
}

export const nativeNotePreviewSchema = z.object(previewShape)
  .refine(result => result.page_index < result.page_count && matchesPlacement(result))

export const nativeNoteApplySchema = nativeNotePreviewSchema.safeExtend({
  output_path: z.string().min(1), output_sha256: sha
})

export type NativeNoteInfo = z.infer<typeof nativeNoteInfoSchema>
export type NativeNotePlan = z.infer<typeof nativeNotePlanSchema>
export type NativeNotePreview = z.infer<typeof nativeNotePreviewSchema>
export type NativeNoteApply = z.infer<typeof nativeNoteApplySchema>

/** What the renderer sends to open a note workflow for the page it is viewing; main re-verifies every claim. */
export type NativeNoteOpenRequest = {
  path: string
  sha256: string
  pageCount: number
  /** 0-based physical page in the source PDF. */
  sourceIndex: number
  /** The binder's extra clockwise rotation of that page (0, 90, 180 or 270). */
  rotate: number
}

/** The open note workflow, as the renderer may show it: no path, no private data. */
export type NativeNoteSelection = NativeNoteInfo & { noteId: string; name: string }

/** What the renderer asks main to preview and save: the person's own words and chosen center. */
export type NativeNoteDraft = { nx: number; ny: number; author: string; contents: string }

export type NativeNoteSaved = { output: string; outputSha256: string; cleanupIncomplete?: boolean }

/** Is a point of the rendered page image a legal, selectable center? Always true inside; the engine clamps the edge. */
export function pointOnPage(x: number, y: number, width: number, height: number): { nx: number; ny: number } | null {
  if (!(width > 0) || !(height > 0) || !Number.isFinite(x) || !Number.isFinite(y)) return null
  if (x < 0 || y < 0 || x > width || y > height) return null
  return { nx: x / width, ny: y / height }
}
