export interface TextRedactionMatch {
  matchId: string
  pageIndex: number
  pageNumber: number
  matcher: string
  maskedText: string
  charRange: [number, number]
  boxesPdfPt: [number, number, number, number][]
}

/** The last four digits of each long number on a page that was not listed, to find it by, and how many more there are. */
export interface NumberEndings {
  pageNumber: number
  endings: string[]
  more: number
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
  numberEndings?: NumberEndings[]
}

export interface TextRedactionApplyResult {
  source_sha256: string
  preview_id: string
  output_path: string
  output_sha256: string
  redactedMatchCount: number
  /** Of those, the ones that stood only in a comment, so nothing was blacked out for them. */
  onlyInComments?: number
  excisedCharCount: number
  /** Every page of the copy: each one is a new picture, with words read from that picture for searching. */
  rasterizedPages: number
  smallPicturesNotSearched?: number[]
  scannedPages?: number[]
  numbersToCheck?: number[]
  numberEndings?: NumberEndings[]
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
    /** Matches that only turned up when the copy was read. They were blacked out too. */
    foundInCopy?: { pageNumber: number; count: number }[]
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
