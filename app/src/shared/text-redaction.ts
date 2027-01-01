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
  /** Pages with a long number that the search did not list, because it is not clear what it is. */
  numbersToCheck?: number[]
}

export interface TextRedactionApplyResult {
  source_sha256: string
  preview_id: string
  output_path: string
  output_sha256: string
  redactedMatchCount: number
  excisedCharCount: number
  /** Every page of the copy: each one is a new picture, with words read from that picture for searching. */
  rasterizedPages: number
  smallPicturesNotSearched?: number[]
  scannedPages?: number[]
  numbersToCheck?: number[]
  /** Files attached to the source. None of them go into the copy. */
  attachmentsRemoved?: number
  /** Comments and marks in the source. The copy does not have them as comments. */
  commentsRemoved?: number
  verification: {
    verified: boolean
    /** Pages of the copy that could not be fully checked. */
    pictureNotRead?: number[]
    /** Pages of the copy where reading them again found another match. */
    pictureMoreFound?: number[]
    /** Pages with a stamp or mark that holds a picture, which is not searched, or another match. */
    stampsNotChecked?: number[]
    pagesNotSearched?: number[]
    /** Pages of the copy that were not read, so a search does not find their words. */
    notSearchable?: number[]
    /** Pages of the copy that were read and have no words to search, such as blank ones. */
    noWords?: number[]
    /** Pages of the copy with words that could not be made searchable. */
    wordsLeftOut?: number[]
  }
}
