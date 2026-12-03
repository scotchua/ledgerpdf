export type EditFontStrategy = 'substitute-vera'
export const REPLACEMENT_FONTS = ['Bitstream Vera Sans', 'Bitstream Vera Sans Bold', 'Bitstream Vera Sans Oblique', 'Bitstream Vera Sans Bold Oblique'] as const

export interface EditFontDetails {
  fontStrategy?: EditFontStrategy
  sourceFont?: string
  replacementFont?: (typeof REPLACEMENT_FONTS)[number]
}

export function fontDetailsMatch(details: EditFontDetails, strategy?: EditFontStrategy): boolean {
  if (details.fontStrategy !== strategy) return false
  return strategy === undefined
    ? details.sourceFont === undefined && details.replacementFont === undefined
    : typeof details.sourceFont === 'string' && /^[A-Z]{6}\+[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$/.test(details.sourceFont) &&
      REPLACEMENT_FONTS.some(font => font === details.replacementFont)
}

/** A native PDF text run, positioned in the displayed page coordinate system. */
export interface EditCopyTarget extends EditFontDetails {
  id: string
  text: string
  rect: [number, number, number, number]
  row?: string
}

export interface EditCopyTargets {
  sha256: string
  pageIndex: number
  pageCount: number
  targets: EditCopyTarget[]
  targetCount: number
  capped: boolean
  nextOffset?: number | null
  pageImage?: string
  parentSha256?: string
}

export type EditCopyEdit = {
  expectedSha256: string
  pageIndex: number
  targetId: string
  fontStrategy?: EditFontStrategy
} & ({ operation?: 'replace'; replacement: string } | { operation: 'remove'; replacement?: never })

export interface EditCopyPreview extends EditFontDetails {
  sha256: string
  pageIndex: number
  targetId: string
  before: string
  after: string
  rect: EditCopyTarget['rect']
  previewId: string
  affectedLinks: number
  beforeImage?: string
  afterImage?: string
}

export interface EditCopySaved {
  output: string
  outputSha256: string
}

/** One physical image use on a PDF page, not an image object shared by pages. */
export interface ImageCopyTarget {
  id: string
  rect: [number, number, number, number]
  width: number
  height: number
}

export interface ImageCopyTargets {
  sha256: string
  pageIndex: number
  pageCount: number
  targets: ImageCopyTarget[]
  targetCount: number
  capped: boolean
  nextOffset?: number | null
  pageImage?: string
  parentSha256?: string
}

export interface ImageCopyReplacement {
  replacementId: string
  name: string
  sha256: string
}

export interface ImageCopyEdit {
  expectedSha256: string
  pageIndex: number
  targetId: string
  replacementId: string
  expectedReplacementSha256: string
}

export interface ImageCopyPreview {
  sha256: string
  pageIndex: number
  targetId: string
  rect: ImageCopyTarget['rect']
  before: string
  after: string
  previewId: string
  affectedLinks: number
  replacementSha256: string
  beforeImage?: string
  afterImage?: string
}
