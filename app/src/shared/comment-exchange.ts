export type ReviewStatusValue = 'Accepted' | 'Rejected' | 'Cancelled' | 'Completed'

export type ReviewDecisionOrigin = 'ledgerpdf' | 'imported' | 'unknown'
export type ReviewActorKind = 'person' | 'agent'
export type ReviewImportedBy = ReviewActorKind

export interface CommentStatusEntry {
  pageIndex: number
  slot: number
  parentName: string
  parentId: string
  parentPageIndex: number
  parentSlot: number
  name: string
  stateModel: string
  state: string
  author: string
  date: string
  contents: string
  origin: ReviewDecisionOrigin
  imported: boolean
  importedBy: ReviewImportedBy | null
  recordedBy: ReviewActorKind | null
}

export interface LatestCommentStatusMeta {
  state: string
  origin: ReviewDecisionOrigin
  imported: boolean
  importedBy: ReviewImportedBy | null
  recordedBy: ReviewActorKind | null
  author: string
  date: string
}

export interface CommentStatuses {
  source_sha256: string
  latestStatusByParent: Record<string, string>
  latestStatusMetaByParent: Record<string, LatestCommentStatusMeta>
  historyByParent: Record<string, CommentStatusEntry[]>
}

export interface CommentStatusParent {
  id: string
  pageIndex: number
  slot: number
  author: string
  contents: string
  kind: string
}

export interface CommentStatusResult {
  source_sha256: string
  output_path: string
  output_sha256: string
  pageIndex: number
  parentName: string
  statusAnnotationName: string
  stateModel: 'Review'
  state: ReviewStatusValue
  author: string
  date: string
}

export interface XfdfWarning {
  pageIndex: number
  slot?: number
  name?: string
  subtype?: string
  tag?: string
  reason: string
  unsupportedStyles?: string[]
}

export interface XfdfExportResult {
  source_sha256: string
  exportedCount: number
  unsupportedCount: number
  unsupported: { pageIndex: number; slot: number; subtype: string; name?: string; reason?: string }[]
  warningCount?: number
  warnings?: XfdfWarning[]
  xfdfSha256: string
  output_path: string | null
}

export interface ImportedReviewDecisionSummary {
  pageIndex: number
  name: string
  state: string
  author: string
  date: string
  origin: 'imported'
  imported: true
  importedBy: ReviewImportedBy
}

export interface XfdfImportResult {
  source_sha256: string
  output_path: string
  output_sha256: string
  importedCount: number
  skippedDuplicatesCount: number
  unsupportedCount: number
  unsupported: { tag: string; name: string; page: string; reason?: string }[]
  warningCount?: number
  warnings?: XfdfWarning[]
  importedBy: ReviewImportedBy
  importedReviewDecisionsCount: number
  importedReviewDecisions: ImportedReviewDecisionSummary[]
}
