export interface TextRedactionMatch {
  matchId: string
  pageIndex: number
  pageNumber: number
  matcher: string
  maskedText: string
  charRange: [number, number]
  boxesPdfPt: [number, number, number, number][]
}

export interface TextRedactionSearchResult {
  source_sha256: string
  matchCount: number
  matches: TextRedactionMatch[]
  nonStreamHits: Record<string, string[]>
}

export interface TextRedactionApplyResult {
  source_sha256: string
  preview_id: string
  output_path: string
  output_sha256: string
  redactedMatchCount: number
  excisedCharCount: number
  scrubbedMetadataCount: number
  rasterizedPages: number
  verification: {
    verified: boolean
    rawBytesClean: boolean
    extractors: Record<string, { leaks: string[]; clean: boolean }>
    /** Attached files that could not be searched, such as zip, Office or locked files. */
    attachmentsNotChecked?: string[]
  }
}
