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

export type PrintExecutionOutcome = 'printed' | 'viewer_handoff' | 'virtual_captured' | 'cancelled' | 'failed'

export interface VirtualSpoolCaptureResult {
  spoolPath: string
  dpi: number
  mode: 'cupsfilter_pdf' | 'vector_pdf_passthrough'
  pages: number
  bytes: number
}

export interface VectorSpoolVerification {
  path?: string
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
