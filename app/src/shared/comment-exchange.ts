export type ReviewStatusValue = 'Accepted' | 'Rejected' | 'Cancelled' | 'Completed'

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

export interface XfdfExportResult {
  source_sha256: string
  exportedCount: number
  unsupportedCount: number
  unsupported: { pageIndex: number; slot: number; subtype: string }[]
  xfdfSha256: string
  output_path: string | null
}

export interface XfdfImportResult {
  source_sha256: string
  output_path: string
  output_sha256: string
  importedCount: number
  skippedDuplicatesCount: number
  unsupportedCount: number
  unsupported: { tag: string; name: string; page: string }[]
}
