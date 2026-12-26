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
  /** Operators were present in the content stream. This does not show that anything paints. */
  hasTextOps: boolean
  /** Operators were present in the content stream. This does not show that anything paints. */
  hasPathOps: boolean
  clipOpCount: number
  clippingRisks: string[]
  /** Present only in a spool verification report: what the page visibly paints, from rendered evidence. */
  contentClass?: 'vector' | 'raster' | 'hybrid' | 'unknown'
  vectorPainted?: boolean | null
  imagePainted?: boolean | null
  contentClassReason?: string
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

export type PrintExecutionOutcome = 'printed' | 'viewer_handoff' | 'virtual_captured' | 'cancelled' | 'failed'

export interface VirtualSpoolCaptureResult {
  spoolPath: string
  dpi: number
  mode: 'cupsfilter_pdf' | 'vector_pdf_passthrough'
  pages: number
  bytes: number
}

export type PrintPageContentClass = 'vector' | 'raster' | 'hybrid' | 'unknown'

export interface PrintPageClassification {
  pageNumber: number
  classification: PrintPageContentClass
  /** True or false when decided, null when the analysis could not be completed. */
  vectorPainted: boolean | null
  imagePainted: boolean | null
  reason: string
  analysisComplete: boolean
}

export interface VectorSpoolVerification {
  path?: string
  spool_sha256?: string
  /** Pages with visible vector content and no visible image. */
  vectorPages?: unknown[]
  /** Pages that show an image and no vector content (scanned). */
  rasterWrappedPages?: unknown[]
  /** Pages with both visible vector content and images. */
  hybridPages?: unknown[]
  /** Pages where neither was confirmed: blank, hidden or unverifiable content. */
  unknownPages?: unknown[]
  /** True only when every page is in vectorPages. */
  isVectorPreserved?: boolean
  classificationComplete?: boolean
  pageClassifications?: PrintPageClassification[]
  /** Plain-language limits of the check, including that resolution is not measured. */
  limitations?: string[]
  vectorReady?: boolean
  textOps?: number
  pathOps?: number
  imageCount?: number
  pageCount?: number
  [key: string]: unknown
}

export interface PrintPrepareResult {
  spoolId: string
  pages: number
  preflight: PrintPreflightReport
}

export interface PrintExecuteResult {
  outcome: PrintExecutionOutcome
  printed: boolean
  viewerHandoff: boolean
  vectorMode: boolean
  pages: number
  preflight: PrintPreflightReport
  cleanedUp: boolean
  reason?: string
  virtualCapture?: VirtualSpoolCaptureResult
  spoolVerification?: VectorSpoolVerification
}

export interface PrintBinderResult {
  outcome: PrintExecutionOutcome
  printed: boolean
  viewerHandoff: boolean
  vectorMode: boolean
  pages: number
  preflight: PrintPreflightReport
  cleanedUp: boolean
  reason?: string
  virtualCapture?: VirtualSpoolCaptureResult
  spoolVerification?: VectorSpoolVerification
}
