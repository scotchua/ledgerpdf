import { z } from 'zod'
import { compareLineText, compareShaSchema } from './compare-pages'

export const revisionOverridesSchema = z.object({
  pins: z.array(z.tuple([z.number().int().min(0), z.number().int().min(0)])).optional(),
  excludedBefore: z.array(z.number().int().min(0)).optional(),
  excludedAfter: z.array(z.number().int().min(0)).optional(),
  unpairedBefore: z.array(z.number().int().min(0)).optional(),
  unpairedAfter: z.array(z.number().int().min(0)).optional()
})
export type RevisionOverrides = z.infer<typeof revisionOverridesSchema>

export const revisionMappingSchema = z.object({
  beforePage: z.number().int().min(0),
  afterPage: z.number().int().min(0),
  beforeLabel: z.string().optional(),
  afterLabel: z.string().optional(),
  kind: z.string(),
  status: z.string(),
  score: z.number(),
  confidence: z.string(),
  needsReview: z.boolean(),
  rotationDelta: z.number().int().optional(),
  explanation: z.string().optional(),
  candidates: z.array(z.record(z.string(), z.unknown())).optional(),
  source: z.string().optional()
}).passthrough()

export const revisionGroupSchema = z.object({
  groupId: z.string().optional(),
  kind: z.string(),
  beforePages: z.array(z.number().int().min(0)),
  afterPages: z.array(z.number().int().min(0)),
  needsReview: z.boolean().optional(),
  score: z.number().optional(),
  explanation: z.string().optional()
}).passthrough()

export const revisionUnresolvedSchema = z.object({
  side: z.enum(['before', 'after']),
  beforePage: z.number().int().min(0).optional(),
  afterPage: z.number().int().min(0).optional(),
  beforeLabel: z.string().optional(),
  afterLabel: z.string().optional(),
  reason: z.string(),
  explanation: z.string().optional(),
  candidates: z.array(z.record(z.string(), z.unknown())).optional()
}).passthrough()

export const revisionPageEntrySchema = z.object({
  beforePage: z.number().int().min(0).optional(),
  afterPage: z.number().int().min(0).optional(),
  beforeLabel: z.string().optional(),
  afterLabel: z.string().optional(),
  kind: z.string()
}).passthrough()

export const revisionAlignmentSchema = z.object({
  beforeSha256: compareShaSchema,
  afterSha256: compareShaSchema,
  beforePageCount: z.number().int().min(0),
  afterPageCount: z.number().int().min(0),
  candidateCount: z.number().int().min(0),
  alignElapsedMs: z.number().min(0),
  mappings: z.array(revisionMappingSchema),
  groups: z.array(revisionGroupSchema),
  added: z.array(revisionPageEntrySchema),
  removed: z.array(revisionPageEntrySchema),
  unresolved: z.array(revisionUnresolvedSchema),
  summary: z.object({
    matchedCount: z.number().int().min(0),
    groupCount: z.number().int().min(0),
    addedCount: z.number().int().min(0),
    removedCount: z.number().int().min(0),
    unresolvedCount: z.number().int().min(0),
    needsReviewCount: z.number().int().min(0)
  })
})
export type RevisionAlignment = z.infer<typeof revisionAlignmentSchema>

export const revisionIndexAlignResultSchema = z.object({
  beforeName: z.string(),
  afterName: z.string(),
  beforeSettingsHash: z.string(),
  afterSettingsHash: z.string(),
  alignment: revisionAlignmentSchema
})
export type RevisionIndexAlignResult = z.infer<typeof revisionIndexAlignResultSchema>

export const revisionFinancialFindingSchema = z.object({
  kind: z.string(),
  label: z.string().optional(),
  rowKey: z.string().optional(),
  beforeValue: z.record(z.string(), z.unknown()).nullable().optional(),
  afterValue: z.record(z.string(), z.unknown()).nullable().optional(),
  deltaCents: z.number().int().nullable().optional(),
  /** Every digit, for a difference too long for a JavaScript number. */
  deltaCentsExact: z.string().nullable().optional(),
  calculatedDiscrepancy: z.boolean().optional(),
  humanDisposition: z.unknown().nullable().optional(),
  priorWaiver: z.unknown().nullable().optional(),
  waiverStatus: z.string().nullable().optional(),
  pageContext: z.record(z.string(), z.unknown()).nullable().optional()
}).passthrough()

export const revisionFlaggedYearCheckSchema = z.object({
  kind: z.string(),
  severity: z.string().optional(),
  message: z.string(),
  label: z.string().optional(),
  occurrence: z.number().int().min(0).optional(),
  columnIndex: z.number().int().min(0).optional(),
  beforeValue: z.record(z.string(), z.unknown()).nullable().optional(),
  afterValue: z.record(z.string(), z.unknown()).nullable().optional(),
  pageContext: z.record(z.string(), z.unknown()).nullable().optional()
}).passthrough()

export const revisionFinancialSummarySchema = z.object({
  beforePeriods: z.array(z.string()),
  afterPeriods: z.array(z.string()),
  swappedPeriodColumns: z.boolean(),
  beforeRowCount: z.number().int().min(0),
  afterRowCount: z.number().int().min(0),
  linesComparedBefore: z.number().int().min(0).optional(),
  linesComparedAfter: z.number().int().min(0).optional(),
  incomplete: z.boolean().optional(),
  changedCount: z.number().int().min(0),
  oneCentChangeCount: z.number().int().min(0),
  invalidatedWaiverCount: z.number().int().min(0),
  flaggedYearCount: z.number().int().min(0).default(0),
  flaggedYearChecks: z.array(revisionFlaggedYearCheckSchema).default([]),
  findings: z.array(revisionFinancialFindingSchema)
})

export const revisionDiffSchema = z.object({
  beforeSha256: compareShaSchema,
  afterSha256: compareShaSchema,
  beforePage: z.number().int().min(0),
  afterPage: z.number().int().min(0),
  verdict: z.enum(['unchanged', 'changed', 'incomplete']),
  rawAppearanceChanged: z.boolean(),
  filteredAppearanceChanged: z.boolean(),
  backgroundTintDetected: z.boolean(),
  appliedFilters: z.array(z.string()),
  textChanged: z.boolean().nullable(),
  textReordered: z.boolean().nullable(),
  textTruncated: z.boolean(),
  addedLines: z.array(z.string()),
  removedLines: z.array(z.string()),
  geometryChanged: z.boolean(),
  annotationsChanged: z.boolean(),
  formsChanged: z.boolean(),
  imagesChanged: z.boolean(),
  vectorOpsChanged: z.boolean(),
  invisibleTextChanged: z.boolean(),
  embeddedActionsDetected: z.object({
    before: z.array(z.string()),
    after: z.array(z.string())
  }),
  regions: z.array(z.unknown()),
  beforeLines: z.array(z.string()).optional(),
  afterLines: z.array(z.string()).optional()
}).passthrough()

export const revisionDiffPairResultSchema = z.object({
  diff: revisionDiffSchema,
  financial: revisionFinancialSummarySchema
})
export type RevisionDiffPairResult = z.infer<typeof revisionDiffPairResultSchema>

export const revisionDiffPairDesktopResultSchema = revisionDiffPairResultSchema.extend({
  beforeImage: z.string().optional(),
  afterImage: z.string().optional(),
  diffImage: z.string().optional()
})
export type RevisionDiffPairDesktopResult = z.infer<typeof revisionDiffPairDesktopResultSchema>

export const revisionRollforwardItemSchema = z.object({
  itemId: z.string(),
  kind: z.string(),
  status: z.string().optional(),
  label: z.string(),
  beforePage: z.number().int().min(0).nullable(),
  afterPage: z.number().int().min(0).nullable(),
  targetBeforePage: z.number().int().min(0).nullable().optional(),
  targetAfterPage: z.number().int().min(0).nullable().optional(),
  rotationDelta: z.number().int().optional(),
  classification: z.enum(['transferable', 'uncertain', 'obsolete', 'refused_policy', 'unsupported']),
  reason: z.string(),
  beforePoint: z.tuple([z.number(), z.number()]).nullable().optional(),
  afterPoint: z.tuple([z.number(), z.number()]).nullable().optional(),
  beforePoint2: z.tuple([z.number(), z.number()]).nullable().optional(),
  afterPoint2: z.tuple([z.number(), z.number()]).nullable().optional(),
  beforeRect: z.tuple([z.number(), z.number(), z.number(), z.number()]).nullable().optional(),
  afterRect: z.tuple([z.number(), z.number(), z.number(), z.number()]).nullable().optional(),
  droppedDetails: z.array(z.string()).optional(),
  payload: z.unknown().optional()
}).passthrough()

export const revisionRollforwardPreviewSchema = z.object({
  previewId: compareShaSchema,
  beforeSha256: compareShaSchema,
  afterSha256: compareShaSchema,
  pageIndexMap: z.record(z.string(), z.number().int().min(0)).optional(),
  changedBeforePages: z.array(z.number().int().min(0)).optional(),
  droppedNotices: z.array(z.string()).optional(),
  counts: z.record(z.string(), z.number().int().min(0)),
  items: z.array(revisionRollforwardItemSchema)
})
export type RevisionRollforwardPreview = z.infer<typeof revisionRollforwardPreviewSchema>

export const revisionRollforwardApplyResultSchema = z.object({
  outputPath: z.string(),
  outputSha256: compareShaSchema,
  transferredCount: z.number().int().min(0),
  transferredBookmarks: z.number().int().min(0),
  transferredMarks: z.number().int().min(0),
  transferredLinks: z.number().int().min(0),
  transferredTapes: z.number().int().min(0).optional(),
  transferredShapes: z.number().int().min(0).optional(),
  transferredGraphicStamps: z.number().int().min(0).optional(),
  preservedOpenExceptions: z.number().int().min(0),
  agentRun: z.string().nullable().optional(),
  reopenVerified: z.boolean()
})
export type RevisionRollforwardApplyResult = z.infer<typeof revisionRollforwardApplyResultSchema>

export const revisionReportPreviewSchema = z.object({
  beforeSha256: compareShaSchema,
  afterSha256: compareShaSchema,
  counts: z.record(z.string(), z.number().int().min(0)),
  incompletePairs: z.array(z.string()).optional(),
  incompletePairsZeroBased: z.array(z.string()).optional(),
  uncomparedPairs: z.array(z.string()).optional(),
  uncomparedPairsZeroBased: z.array(z.string()).optional(),
  uncomparedPairCount: z.number().int().min(0).optional(),
  sections: z.array(z.string()),
  embedsEditableSession: z.boolean(),
  autoPrintsOrSends: z.boolean()
})
export type RevisionReportPreview = z.infer<typeof revisionReportPreviewSchema>

const reportFileEntrySchema = z.object({
  path: z.string(),
  sha256: compareShaSchema,
  bytes: z.number().int().min(0)
})

export const revisionReportExportResultSchema = z.object({
  counts: z.record(z.string(), z.number().int().min(0)),
  reconciled: z.boolean(),
  json: reportFileEntrySchema,
  pdf: reportFileEntrySchema,
  xlsx: reportFileEntrySchema
})
export type RevisionReportExportResult = z.infer<typeof revisionReportExportResultSchema>

export const revisionSessionSaveResultSchema = z.object({
  outputPath: z.string(),
  sha256: compareShaSchema,
  bytes: z.number().int().min(0)
})

export const revisionDecisionEntrySchema = z.object({
  id: z.string(),
  action: z.string(),
  actorKind: z.enum(['human', 'agent']),
  actorLabel: z.string().optional(),
  reason: z.string().optional(),
  at: z.string(),
  detail: z.record(z.string(), z.unknown()).optional()
}).passthrough()
export type RevisionDecisionEntry = z.infer<typeof revisionDecisionEntrySchema>

export function escapeRevisionText(value: string, maxUnits = 512): { text: string; truncated: boolean } {
  return compareLineText(value, maxUnits)
}

export function canonicalJson(value: unknown): string {
  const sort = (v: unknown): unknown => {
    if (Array.isArray(v)) return v.map(sort)
    if (v && typeof v === 'object') {
      return Object.fromEntries(
        Object.keys(v as Record<string, unknown>)
          .sort()
          .filter((k) => (v as Record<string, unknown>)[k] !== undefined)
          .map((k) => [k, sort((v as Record<string, unknown>)[k])])
      )
    }
    return v
  }
  return JSON.stringify(sort(value))
}

export function safeRevisionError(reason: unknown, audience: 'desktop' | 'mcp'): string {
  const message = reason instanceof Error ? reason.message : typeof reason === 'string' ? reason : ''
  if (/PREVIEW_TAMPERED|digest does not match|altered preview/i.test(message)) {
    return 'The rollforward preview does not match the server-held preview. Run a fresh preview before applying.'
  }
  const cropped = /PRIOR_BINDER_CROPPED: (Page \d{1,6}) /.exec(message)
  if (cropped) {
    return `${cropped[1]} of the prior binder is cropped, so its marks cannot be lined up with the whole page. ` +
      'Remove the crop in the prior binder, save it, and try again.'
  }
  if (/PRIOR_BINDER_MISMATCH|reordered relative|content does not match/i.test(message)) {
    return 'The selected prior binder does not match the compared "before" PDF in page order and content.'
  }
  if (/MISSING_TARGET_PAGE|no valid target page|no valid destination page/i.test(message)) {
    return 'One or more selected items have no valid target page in the revised PDF.'
  }
  if (/ITEM_NOT_ELIGIBLE|cannot be transferred/i.test(message)) {
    return 'One or more selected items are ineligible for automatic rollforward.'
  }
  if (/approved folder|file access is disabled|outside the approved/i.test(message)) {
    return 'This file is outside the approved folders. Approve its folder and try again.'
  }
  if (/already exists|OUTPUT_EXISTS/i.test(message)) {
    return 'The destination already exists. Choose a new file name or directory.'
  }
  if (/stale|changed|mismatch|revoked|PRE_HASH|AFTER_HASH/i.test(message)) {
    return audience === 'mcp'
      ? 'A source file or preview changed. Re-run revision_compare_start and preview again.'
      : 'A selected file or preview changed since it was inspected. Re-run alignment before continuing.'
  }
  if (/refused_policy|POLICY_REFUSED|waiver|signoff|sign-off|approval|closed_exception|signature/i.test(message)) {
    return 'Policy-refused items (waivers, closed exceptions, signatures, or human approvals) cannot transfer automatically.'
  }
  if (/human|impersonat|agent.*sign/i.test(message)) {
    return 'An agent cannot sign off, approve, or waive exceptions on behalf of a human reviewer.'
  }
  if (/encrypt|password/i.test(message)) {
    return 'Encrypted PDFs require a decrypted saved copy for revision comparison.'
  }
  if (/userConfirmed|confirmation/i.test(message)) {
    return 'Explicit confirmation (userConfirmed: true) is required before writing output files.'
  }
  if (/RUN_NOT_FOUND|cancelled|canceled|evicted/i.test(message)) {
    return 'That revision comparison run is no longer active or was cancelled.'
  }
  if (/REOPEN_VERIFY_FAILED/i.test(message)) {
    return 'The exported rollforward binder failed reopen verification.'
  }
  if (/MISSING_EMBEDDED_FONT/i.test(message)) {
    return 'Required open-licensed embedded font assets were not found for the accessible PDF report.'
  }
  if (/NO_EMBEDDED_SESSION/i.test(message)) {
    return 'The selected prior binder PDF does not contain a recoverable LedgerPDF working session.'
  }
  if (/PDF header|regular PDF|INVALID_PDF|corrupt/i.test(message)) {
    return 'Choose a readable, valid PDF file.'
  }
  return audience === 'mcp'
    ? 'The revision operation could not be completed safely. Check inputs and try again.'
    : 'Could not complete the revision operation. Verify the selected files and try again.'
}
