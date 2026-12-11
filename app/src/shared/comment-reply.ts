/**
 * A plain-text reply to a native PDF comment, written to a separate copy of its PDF.
 *
 * One contract for the desktop Comments panel and the public `comment_reply_*` agent
 * tools. The reply is an ordinary visible /Text annotation whose /IRT is the real
 * parent annotation object and whose /RT is /R, listed afterwards under that parent by
 * `binder_comments` and the Comments panel. The parent is named by the opaque comment
 * id the listing returned for one source revision, never by author, text, place or an
 * object number. Pure types, schemas and rules: no Node or Electron imports. The engine
 * (`comment_reply_copy.py`) enforces the same bounds again, and every reply is checked
 * here before anything trusts it.
 */
import { z } from 'zod'
import { COMMENTS_MAX_REPLIES, COMMENTS_MAX_TEXT } from './source-comments'
import { NATIVE_NOTE_AI_SUFFIX, NATIVE_NOTE_AUTHOR_MAX, NATIVE_NOTE_MAX_PAGES,
  validNoteAuthor, validNoteContents } from './native-note'

export const COMMENT_REPLY_SAVED_NOTICE =
  'The reply is an ordinary PDF comment in a new copy. Add the new file to a binder to list it under its note or highlight.'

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

/** The parent exactly as the engine found it on the pinned source revision. */
export const commentReplyParentSchema = z.object({
  id: sha,
  kind: z.enum(['Text', 'Highlight', 'Underline', 'StrikeOut']),
  /** 1-based position in the source page's annotation list; tells apart parents with equal text. */
  ordinal: z.number().int().min(1).max(1_000),
  reply_count: z.number().int().min(0).max(COMMENTS_MAX_REPLIES),
  author: z.string().max(COMMENTS_MAX_TEXT).optional(),
  contents: z.string().max(COMMENTS_MAX_TEXT).optional()
})

const infoShape = {
  source_sha256: sha,
  page_count: z.number().int().min(1).max(NATIVE_NOTE_MAX_PAGES),
  page_index: z.number().int().min(0).max(NATIVE_NOTE_MAX_PAGES - 1),
  rotation: quarter,
  binder_rotation: quarter,
  crop_box: box,
  /** Size of the page as displayed, binder rotation included, in points. */
  display_size: size,
  parent: commentReplyParentSchema,
  existing_annotations: z.number().int().min(1).max(999),
  before_png: png.optional()
}

export const commentReplyInfoSchema = z.object(infoShape).refine(info => info.page_index < info.page_count)

/** What a caller asks the engine to write: the parent id, the author and the reply text. */
export const commentReplyPlanSchema = z.object({
  source_sha256: sha,
  page_index: infoShape.page_index,
  binder_rotate: quarter,
  parent_id: sha,
  author: authorField,
  contents: contentsField,
  by: z.enum(['user', 'agent'])
})

const previewShape = {
  ...infoShape,
  /** The author exactly as a PDF reader shows it, "(AI)" included for an agent. */
  author: z.string().min(1).max(NATIVE_NOTE_AUTHOR_MAX + NATIVE_NOTE_AI_SUFFIX.length),
  contents: contentsField,
  attribution: z.enum(['user', 'agent']),
  preview_id: sha,
  /** Where the reply icon sits on the displayed page. */
  reply_center: z.tuple([unit, unit]),
  after_png: png.optional()
}

function attributed(result: { attribution: string; author: string }): boolean {
  return result.attribution !== 'agent' || result.author === 'AI' || result.author.endsWith(NATIVE_NOTE_AI_SUFFIX)
}

export const commentReplyPreviewSchema = z.object(previewShape)
  .refine(result => result.page_index < result.page_count && attributed(result))

export const commentReplyApplySchema = commentReplyPreviewSchema.safeExtend({
  output_path: z.string().min(1), output_sha256: sha
})

export type CommentReplyInfo = z.infer<typeof commentReplyInfoSchema>
export type CommentReplyPlan = z.infer<typeof commentReplyPlanSchema>
export type CommentReplyPreview = z.infer<typeof commentReplyPreviewSchema>
export type CommentReplyApply = z.infer<typeof commentReplyApplySchema>

/** What the renderer sends to open a reply workflow for one listed parent; main re-verifies every claim. */
export type CommentReplyOpenRequest = {
  path: string
  sha256: string
  pageCount: number
  /** 0-based physical page in the source PDF. */
  sourceIndex: number
  /** The binder's extra clockwise rotation of that page (0, 90, 180 or 270). */
  rotate: number
  /** `sourceCommentId` of the listed parent. */
  parentId: string
}

/** The open reply workflow, as the renderer may show it: no path, no private data. */
export type CommentReplySelection = CommentReplyInfo & { replyId: string; name: string }

/** What the renderer asks main to preview and save: the person's own words. */
export type CommentReplyDraft = { author: string; contents: string }

export type CommentReplySaved = { output: string; outputSha256: string; cleanupIncomplete?: boolean }
