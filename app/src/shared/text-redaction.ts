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
  /** Pages with only small pictures beside their text. The pictures were not searched. */
  smallPicturesNotSearched?: number[]
  /** Pages with a picture whose words were not read, so it was not searched. */
  pagesNotSearched?: number[]
  /** Pages with a stamp or form box that is a picture. It was not searched. */
  stampsNotSearched?: number[]
  /** Pages with a long number that an account search did not list, because nothing calls it an account number. */
  numbersToCheck?: number[]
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
  /** The whole copy was built as new page pictures, because a match was part of a picture. */
  rebuilt?: boolean
  smallPicturesNotSearched?: number[]
  scannedPages?: number[]
  numbersToCheck?: number[]
  /** Files attached to the source. None of them go into the copy. */
  attachmentsRemoved?: number
  /** Comments and marks in the source that a rebuilt copy does not have as comments. */
  commentsRemoved?: number
  verification: {
    verified: boolean
    rawBytesClean: boolean
    extractors: Record<string, { leaks: string[]; clean: boolean }>
    /** Pages of a rebuilt copy that could not be fully checked. */
    pictureNotRead?: number[]
    /** Pages of a rebuilt copy where reading them again found another match. */
    pictureMoreFound?: number[]
    /** Pages with a stamp or mark that holds a picture, which is not searched, or another match. */
    stampsNotChecked?: number[]
    pagesNotSearched?: number[]
    /** Pages that keep their real text and were not read once more the way a person sees them. */
    secondLookSkipped?: number[]
  }
}
