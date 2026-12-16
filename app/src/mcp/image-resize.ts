/**
 * Single-use image resize over the existing image-copy engine commands with a
 * fixed operation:'resize'. A resize scales exactly one occurrence uniformly
 * about its fixed center, keeps image pixels and resource bytes unchanged, and
 * never returns image bytes, provenance or file contents across MCP.
 */
import { z } from 'zod'
import { editCopyIdSchema, sha256Schema } from './edit-copy'

export const IMAGE_RESIZE_MIN_PCT = 10
export const IMAGE_RESIZE_MAX_PCT = 400
const IMAGE_RESIZE_RECT_TOLERANCE = 1e-3

/** Request fields that belong to the move or replacement tools and are refused for a resize. */
export const IMAGE_RESIZE_FOREIGN_FIELDS = ['dxPt', 'dyPt', 'replacementPath', 'replacementId',
  'expectedReplacementSha256'] as const
/** Engine result fields that would show a move or replacement answered a resize request. */
const IMAGE_RESIZE_FOREIGN_RESULT_FIELDS = [...IMAGE_RESIZE_FOREIGN_FIELDS, 'replacementSha256', 'movedRect'] as const

export const imageResizeScaleSchema = z.number().int().min(IMAGE_RESIZE_MIN_PCT).max(IMAGE_RESIZE_MAX_PCT)
export const imageResizeForbiddenSchema = z.unknown().optional()
  .describe('Not accepted for resizes. Use image_move_preview to move or image_copy_preview to replace an image.')
/** Declared on the move and replacement tools so a stray scalePct is refused rather than silently dropped. */
export const imageScaleForbiddenSchema = z.unknown().optional()
  .describe('Not accepted here. Use image_resize_preview and image_resize_apply to resize an image.')

const rectSchema = z.tuple([z.number(), z.number(), z.number(), z.number()])
  .refine(([left, top, right, bottom]) =>
    [left, top, right, bottom].every(Number.isFinite) &&
    left >= 0 && top >= 0 && right <= 1 && bottom <= 1 && left < right && top < bottom)

const imageResizePreviewFields = {
  sha256: sha256Schema,
  pageIndex: z.number().int().min(0),
  targetId: editCopyIdSchema,
  operation: z.literal('resize'),
  scalePct: z.number().int(),
  rect: rectSchema,
  resizedRect: rectSchema,
  before: z.literal('page image'),
  after: z.literal('resized image'),
  previewId: editCopyIdSchema,
  affectedLinks: z.number().int().min(0)
}
export const imageResizePreviewSchema = z.object(imageResizePreviewFields)
export const imageResizeApplySchema = z.object({
  ...imageResizePreviewFields,
  output: z.string(),
  outputSha256: sha256Schema
})
export type ImageResizePreview = z.infer<typeof imageResizePreviewSchema>
export interface ImageResizeRequest { sha256: string; pageIndex: number; targetId: string; scalePct: number }

/** Refuse move or replacement fields and any operation other than resize. */
export function imageResizeRefuseMixedFields(args: Record<string, unknown>): void {
  const mixed = IMAGE_RESIZE_FOREIGN_FIELDS.filter((key) => args[key] !== undefined)
  if (mixed.length) {
    throw new Error(`An image resize takes no move offsets or replacement image. Remove ${mixed.join(', ')}, ` +
      'or use image_move_preview to move or image_copy_preview to replace an image.')
  }
  if (args.operation !== undefined && args.operation !== 'resize') {
    throw new Error('These tools only resize an image. Omit operation or set it to "resize".')
  }
}

/** Refuse scalePct on the move and replacement tools. */
export function imageRefuseScaleField(args: Record<string, unknown>, tool: 'move' | 'replacement'): void {
  if (args.scalePct !== undefined) {
    throw new Error(`An image ${tool} takes no scalePct. Remove scalePct, ` +
      'or use image_resize_preview and image_resize_apply to resize an image.')
  }
}

export function imageResizeScale(value: unknown): number {
  if (typeof value !== 'number' || !Number.isInteger(value)) {
    throw new Error('scalePct must be a whole-number percentage.')
  }
  if (value < IMAGE_RESIZE_MIN_PCT || value > IMAGE_RESIZE_MAX_PCT) {
    throw new Error(`scalePct must be between ${IMAGE_RESIZE_MIN_PCT} and ${IMAGE_RESIZE_MAX_PCT} percent.`)
  }
  if (value === 100) {
    throw new Error('scalePct 100 would not change the size. Choose another percentage between ' +
      `${IMAGE_RESIZE_MIN_PCT} and ${IMAGE_RESIZE_MAX_PCT}.`)
  }
  return value
}

export function imageResizeRawHasForeign(value: unknown): boolean {
  return typeof value === 'object' && value !== null &&
    IMAGE_RESIZE_FOREIGN_RESULT_FIELDS.some((key) => key in value)
}

/**
 * The engine result must echo the exact request and describe a uniform scale
 * about the same center. Normalized axes are linear in physical page points on
 * the upright default-unit pages the engine admits, so a uniform physical scale
 * multiplies both normalized extents by the same factor.
 */
export function imageResizeMatches(prepared: ImageResizePreview, request: ImageResizeRequest): boolean {
  if (prepared.sha256.toLowerCase() !== request.sha256 || prepared.pageIndex !== request.pageIndex ||
      prepared.targetId !== request.targetId || prepared.operation !== 'resize' ||
      prepared.scalePct !== request.scalePct) return false
  const factor = request.scalePct / 100
  const [left, top, right, bottom] = prepared.rect
  const [newLeft, newTop, newRight, newBottom] = prepared.resizedRect
  const width = right - left
  const height = bottom - top
  const newWidth = newRight - newLeft
  const newHeight = newBottom - newTop
  const close = (a: number, b: number): boolean => Math.abs(a - b) <= IMAGE_RESIZE_RECT_TOLERANCE
  const sameCenter = close((left + right) / 2, (newLeft + newRight) / 2) &&
    close((top + bottom) / 2, (newTop + newBottom) / 2)
  const scaled = close(newWidth, width * factor) && close(newHeight, height * factor)
  // The size must actually change in the requested direction on both axes.
  const direction = factor > 1
    ? newWidth > width && newHeight > height
    : newWidth < width && newHeight < height
  return sameCenter && scaled && direction
}

/** Minimal public resize result: explicit fields only, never image payloads. */
export function publicImageResize(prepared: ImageResizePreview, pageNumber: number): Record<string, unknown> {
  return {
    sha256: prepared.sha256,
    pageNumber,
    pageIndex: prepared.pageIndex,
    targetId: prepared.targetId,
    operation: 'resize',
    scalePct: prepared.scalePct,
    rect: prepared.rect,
    resizedRect: prepared.resizedRect,
    before: prepared.before,
    after: prepared.after,
    previewId: prepared.previewId,
    affectedLinks: prepared.affectedLinks
  }
}

export const imageResizeScope = 'Only upright ordinary PDFs with default user units, an image drawn once in a simple isolated ' +
  'q cm Do Q sequence, and a resized placement that stays on the page are supported; the resize may not obscure or ' +
  'expose other page content. Anything else is refused with an explanation.'
