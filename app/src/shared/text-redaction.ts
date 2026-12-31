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
  /** Pages whose words were read from a scan, so some may have been missed. */
  scannedPages?: number[]
  /** Scanned pages with no text. Nothing on them was searched. */
  pagesNotSearched?: number[]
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
  /** Pages replaced with one new picture because the match was part of a picture. */
  redrawnPages?: number[]
  scannedPages?: number[]
  verification: {
    verified: boolean
    rawBytesClean: boolean
    extractors: Record<string, { leaks: string[]; clean: boolean }>
    /** Attached files that could not be searched, such as zip, Office or locked files. */
    attachmentsNotChecked?: string[]
    /** Redrawn pages that could not be read again to check them. */
    pictureNotRead?: number[]
    /** Redrawn pages where reading them again found another match. */
    pictureMoreFound?: number[]
    /** Pages with a stamp or mark that holds a picture, which is not searched, or another match. */
    stampsNotChecked?: number[]
    /** Other pages that also use a picture from under a removed match. */
    pictureReused?: number[]
    pagesNotSearched?: number[]
  }
}
