export interface PrintPreflightFont {
  resource: string
  baseFont: string
  subtype: string
  embedded: boolean
  subset: boolean
  hasToUnicode: boolean
  substitutionRisk: 'none' | 'low' | 'medium' | 'high'
  reason: string
}

export interface PrintPreflightPage {
  pageIndex: number
  pageNumber: number
  boxes: {
    mediaBox: [number, number, number, number]
    cropBox: [number, number, number, number]
    trimBox: [number, number, number, number] | null
    bleedBox: [number, number, number, number] | null
    artBox: [number, number, number, number] | null
  }
  rotate: number
  userUnit: number
  displaySizePt: [number, number]
  fonts: PrintPreflightFont[]
  colorSpaces: string[]
  imageCount: number
  hasTransparency: boolean
  hasTextOps: boolean
  hasPathOps: boolean
  clipOpCount: number
  clippingRisks: string[]
}

export interface PrintPreflightFinding {
  severity: 'info' | 'warning' | 'error'
  code: string
  pageNumber: number | null
  message: string
}

export interface PrintPreflightReport {
  source_sha256: string
  pageCount: number
  mixedPageSizes: boolean
  distinctSizesPt: [number, number][]
  colorSpaces: string[]
  outputIntents: { subtype: string; identifier: string; hasDestOutputProfile: boolean }[]
  totalFonts: number
  unembeddedFonts: number
  errorCount: number
  warningCount: number
  vectorReady: boolean
  pages: PrintPreflightPage[]
  findings: PrintPreflightFinding[]
}
