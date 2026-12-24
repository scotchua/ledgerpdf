import { z } from 'zod'

export const splitSha256Schema = z.string().regex(/^[0-9a-fA-F]{64}$/)
export const splitModeSchema = z.enum(['bookmarks', 'every_n'])

export const splitBookmarkSchema = z.object({
  title: z.string(),
  page: z.number().int().positive().nullable(),
  reason: z.string().nullable().optional()
})

export const splitInfoSchema = z.object({
  source_sha256: splitSha256Schema,
  page_count: z.number().int().positive(),
  labels: z.array(z.string()),
  top_level_bookmarks: z.array(splitBookmarkSchema),
  has_binder_session: z.boolean(),
  has_structure_tags: z.boolean().optional(),
  has_attachments: z.boolean().optional(),
  warnings: z.array(z.string())
})

export const splitPartSchema = z.object({
  part_index: z.number().int().nonnegative(),
  filename: z.string(),
  title: z.string(),
  merged_titles: z.array(z.string()),
  page_indices: z.array(z.number().int().nonnegative()),
  page_range_display: z.string(),
  labels: z.array(z.string()),
  page_count: z.number().int().positive(),
  sha256: splitSha256Schema,
  kept_links: z.number().int().nonnegative(),
  omitted_links: z.number().int().nonnegative(),
  kept_bookmarks: z.number().int().nonnegative(),
  omitted_bookmarks: z.number().int().nonnegative()
})

export const splitOutputSchema = z.object({
  filename: z.string(),
  path: z.string(),
  sha256: splitSha256Schema
})

export const splitPreviewResultSchema = z.object({
  source_sha256: splitSha256Schema,
  page_count: z.number().int().positive(),
  mode: splitModeSchema,
  pages_per_part: z.number().int().positive().nullable().optional(),
  prefix: z.string(),
  preview_id: z.string().min(1),
  parts: z.array(splitPartSchema),
  skipped_bookmarks: z.array(z.object({ title: z.string(), reason: z.string() })),
  warnings: z.array(z.string()),
  has_binder_session: z.boolean(),
  will_strip_binder_session: z.boolean(),
  has_structure_tags: z.boolean().optional(),
  has_attachments: z.boolean().optional(),
  kept_links: z.number().int().nonnegative(),
  omitted_links: z.number().int().nonnegative(),
  kept_bookmarks: z.number().int().nonnegative(),
  omitted_bookmarks: z.number().int().nonnegative()
})

export const splitApplyResultSchema = splitPreviewResultSchema.extend({
  output_dir: z.string(),
  outputs: z.array(splitOutputSchema)
})

export type SplitMode = z.infer<typeof splitModeSchema>
export type SplitInfo = z.infer<typeof splitInfoSchema>
export type SplitPart = z.infer<typeof splitPartSchema>
export type SplitPreviewResult = z.infer<typeof splitPreviewResultSchema>
export type SplitApplyResult = z.infer<typeof splitApplyResultSchema>

export interface SplitPdfSelection {
  grantId: string
  name: string
  info: SplitInfo
}

export interface SplitOutputDirSelection {
  dirGrantId: string
  name: string
}

export interface SplitPreviewDesktopResponse extends SplitPreviewResult {
  desktopPreviewId: string
  outputDirName: string
}

export interface SplitPdfHandoffParams {
  path: string
  output_dir: string
  mode: SplitMode
  pages_per_part?: number | null
  prefix?: string
  expected_sha256: string
}

export interface SplitPdfHandoffItem {
  id: string
  status: 'pending' | 'running' | 'approved' | 'rejected' | 'dismissed' | 'failed' | 'interrupted'
  params: SplitPdfHandoffParams
  reason: string
  proposedAt: string
  resolvedAt?: string
  resolutionNote?: string
  claimedByPid?: number
  claimedByPidStartTime?: string
  approvalDigest?: string
  outputCount?: number
}

export interface SplitPdfHandoffView {
  item: SplitPdfHandoffItem
  sourceName?: string
  sourcePath?: string
  outputDirName?: string
  outputDirPath?: string
  freshPreview?: SplitPreviewResult
  freshDigest?: string
  freshError?: string
  expired: boolean
}

export function safeSplitErrorMessage(raw: unknown): string {
  const text = raw instanceof Error ? raw.message : String(raw ?? '')
  const code = /\b(SPLIT_[A-Z_]+|BINDER_APPROVAL_REQUIRED|PREVIEW_NOT_FOUND|PREVIEW_EXPIRED|SOURCE_CHANGED|PATH_OUTSIDE_ROOT|RELATIVE_PATH|NO_APPROVED_ROOTS|SYMLINK_REFUSED|DANGLING_SYMLINK|MISSING_SOURCE|INVALID_SOURCE|INVALID_OUTPUT|PROPOSAL_TAMPERED|PROPOSAL_NOT_PENDING|PROPOSAL_EXPIRED|HANDOFF_QUEUE_CORRUPT|HANDOFF_LOCK_TIMEOUT)\b/.exec(text)?.[1]
  switch (code) {
    case 'SPLIT_SIGNED_PDF':
      return 'Signed PDFs cannot be split without invalidating digital signatures.'
    case 'SPLIT_ENCRYPTED_PDF':
      return 'Encrypted PDFs cannot be split. Decrypt a copy first.'
    case 'SPLIT_SOURCE_CHANGED':
    case 'SOURCE_CHANGED':
      return 'The source PDF changed after preview. Preview again before splitting.'
    case 'SPLIT_OUTPUT_EXISTS':
      return 'A target file already exists in that folder. Choose a different folder or prefix; nothing was overwritten.'
    case 'SPLIT_NO_BOOKMARKS':
      return 'This PDF has no usable top-level bookmarks to split by. Try splitting every N pages.'
    case 'SPLIT_INVALID_OPTIONS':
      return 'Check the split mode and pages per part, then preview again.'
    case 'SPLIT_INVALID_OUTPUT':
    case 'INVALID_OUTPUT':
      return 'Choose an existing output folder that is not a symlink.'
    case 'SPLIT_CONFIRMATION_REQUIRED':
      return 'Confirm stripping the editable LedgerPDF binder session before splitting.'
    case 'SPLIT_VERIFY_FAILED':
      return 'Split output verification failed; no files were written.'
    case 'SPLIT_UNSUPPORTED_PDF':
      return 'This PDF cannot be split safely. Choose an ordinary unencrypted PDF (1–500 pages).'
    case 'SPLIT_UNSUPPORTED_FORM':
      return 'This PDF contains interactive form fields. Splitting a fillable form is not supported because shared fields can carry data across pages; flatten a copy first.'
    case 'BINDER_APPROVAL_REQUIRED':
      return 'Splitting a LedgerPDF binder strips its editable session. Submit a handoff proposal for human approval in the desktop app.'
    case 'PREVIEW_NOT_FOUND':
    case 'PREVIEW_EXPIRED':
      return 'Preview expired or was already used. Run a fresh preview before splitting.'
    case 'PATH_OUTSIDE_ROOT':
      return 'That file or folder is outside the approved folders.'
    case 'RELATIVE_PATH':
      return 'Use absolute file and folder paths.'
    case 'NO_APPROVED_ROOTS':
      return 'No approved agent folders are configured in LedgerPDF.'
    case 'SYMLINK_REFUSED':
    case 'DANGLING_SYMLINK':
      return 'Symlinks and dangling links cannot be used as split targets.'
    case 'PROPOSAL_TAMPERED':
      return 'The stored handoff proposal changed after preview. Refresh and review again.'
    case 'PROPOSAL_NOT_PENDING':
      return 'This handoff proposal has already been handled.'
    case 'PROPOSAL_EXPIRED':
      return 'This handoff proposal expired. Ask the agent to submit a fresh proposal.'
    case 'HANDOFF_QUEUE_CORRUPT':
      return 'The handoff queue file is corrupted and was left unchanged.'
    case 'HANDOFF_LOCK_TIMEOUT':
      return 'The handoff queue is busy. Try again.'
    default:
      return text ? text.slice(0, 280) : 'Split PDF could not be completed safely.'
  }
}
