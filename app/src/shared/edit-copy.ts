/** A native PDF text run, positioned in the displayed page coordinate system. */
export interface EditCopyTarget {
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
} & ({ operation?: 'replace'; replacement: string } | { operation: 'remove'; replacement?: never })

export interface EditCopyPreview {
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
