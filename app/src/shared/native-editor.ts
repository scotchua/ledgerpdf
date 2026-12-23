/**
 * Shared types, zoom-aware geometry helpers, and undo/redo history for the desktop Edit PDF workspace.
 */

export type NativeEditorToolMode =
  | 'select'
  | 'paragraph'
  | 'textbox'
  | 'image'
  | 'rectangle'
  | 'circle'
  | 'line'

export type NativeEditorViewMode = 'edit' | 'before' | 'after' | 'diff'

export type NativeEditorFontCapabilityTier =
  | 'exact-preservation'
  | 'verified-subset-extension'
  | 'substitution-required'
  | 'approved-substitution'
  | 'refused'
  | 'inspect-only'

export interface NativeEditorFontCapability {
  resourceName: string
  subtype: string
  baseFont: string
  family: string
  isSubset: boolean
  subsetTag: string | null
  encodingName: string | null
  hasToUnicode: boolean
  embeddedFormat: string | null
  isBold: boolean
  isItalic: boolean
  isCid: boolean
  licenseStatus: string
  capability: NativeEditorFontCapabilityTier
  referenceMatch: string | null
  glyphCount: number
  notes: string[]
}

export interface NativeEditorTextRun {
  id: string
  kind: 'text-run'
  text: string
  fontResource: string
  fontBase: string
  fontSizePt: number
  colorRgb: [number, number, number]
  alpha: number
  bbox: [number, number, number, number]
  rectNorm: [number, number, number, number]
  baselineY: number
  angleDeg: number
  streamIndex: number
  inFormXObject: boolean
  mcid: number | null
  mcidTag: string | null
  clipped: boolean
  editableObjectId: string | null
}

export interface NativeEditorParagraph {
  id: string
  kind: 'paragraph'
  text: string
  flowText?: string
  lineCount: number
  lineIds: string[]
  runIds: string[]
  bbox: [number, number, number, number]
  rectNorm: [number, number, number, number]
  columnId: string
  columnBbox: [number, number, number, number]
  alignment: 'left' | 'center' | 'right' | 'justify'
  leadingPt: number
  fontSizePt: number
  fontResource: string
  fontBase: string
  firstLineIndentPt: number
  leftIndentPt: number
  rightIndentPt: number
  colorRgb: [number, number, number]
  alpha: number
  editable: boolean
  refusalReason: string | null
  mcids: number[]
  editableObjectId: string | null
}

export interface NativeEditorImage {
  id: string
  kind: 'image'
  resourceName: string
  pixelWidth: number
  pixelHeight: number
  colorSpace: string
  hasAlpha: boolean
  bbox: [number, number, number, number]
  rectNorm: [number, number, number, number]
  sharedCount: number
  mcid: number | null
  altText: string | null
  editableObjectId: string | null
  clipped: boolean
}

export interface NativeEditorVector {
  id: string
  kind: 'vector'
  paintOp: string
  shapeHint: string
  bbox: [number, number, number, number]
  rectNorm: [number, number, number, number]
  strokeRgb: [number, number, number] | null
  fillRgb: [number, number, number] | null
  lineWidth: number
  alpha: number
  mcid: number | null
  editableObjectId: string | null
}

export interface NativeEditorTextBox {
  id: string
  kind: 'textbox'
  text: string
  bbox: [number, number, number, number]
  rectNorm: [number, number, number, number]
  fontFamily: string
  fontSizePt: number
  bold: boolean
  italic: boolean
  underline: boolean
  strikethrough: boolean
  colorRgb: [number, number, number]
  alpha: number
  alignment: 'left' | 'center' | 'right' | 'justify'
  lineSpacing: number
  paragraphSpacingPt: number
  listStyle: 'none' | 'bullet' | 'numbered'
  indentPt: number
  tabStopsPt: number[]
  rotationDeg: number
  mcid: number | null
}

export interface NativeEditorPageModel {
  schemaVersion: number
  pageIndex: number
  displayWidthPt: number
  displayHeightPt: number
  rotation: number
  streamsCount: number
  tagged: boolean
  runs: NativeEditorTextRun[]
  paragraphs: NativeEditorParagraph[]
  images: NativeEditorImage[]
  vectors: NativeEditorVector[]
  textBoxes: NativeEditorTextBox[]
  fontCapabilities: NativeEditorFontCapability[]
  warnings: string[]
}

export interface NativeEditorInspectResult {
  sourceId: string
  name: string
  sha256: string
  parentSha256: string | null
  pageCount: number
  pageIndex: number
  tagged: boolean
  page: NativeEditorPageModel
  pageImage?: { pngDataUrl: string; width: number; height: number }
  retainedHistoryNotice: string
}

export interface NativeEditorAccessibilityNode {
  nodeId: string
  role: string
  mappedRole: string
  pageIndex: number | null
  mcids: number[]
  altText: string | null
  text: string
}

export interface NativeEditorAccessibilityReport {
  sha256: string
  tagged: boolean
  validation: {
    valid: boolean
    issues: string[]
    warnings: string[]
    pdfUaClaimed: boolean
    scope: string
    readingOrder?: NativeEditorAccessibilityNode[]
  }
}

export type NativeEditorOperation =
  | {
      kind: 'replace_paragraph'
      paragraphId: string
      text: string
      alignment?: 'left' | 'center' | 'right' | 'justify'
      leadingPt?: number
      approvedSubstitution?: string
      allowExpandIntoClearSpace?: boolean
    }
  | {
      kind: 'split_paragraph'
      paragraphId: string
      charOffset: number
      approvedSubstitution?: string
    }
  | {
      kind: 'join_paragraphs'
      firstParagraphId: string
      secondParagraphId: string
      approvedSubstitution?: string
    }
  | {
      kind: 'insert_textbox'
      spec: {
        text: string
        bbox: [number, number, number, number]
        fontFamily: 'Liberation Sans' | 'Bitstream Vera Sans'
        fontSizePt: number
        bold?: boolean
        italic?: boolean
        underline?: boolean
        strikethrough?: boolean
        colorRgb?: [number, number, number]
        alpha?: number
        alignment?: 'left' | 'center' | 'right' | 'justify'
        lineSpacing?: number
        listStyle?: 'none' | 'bullet' | 'numbered'
        rotationDeg?: number
      }
      refuseOverlap?: boolean
    }
  | {
      kind: 'update_textbox'
      objectId: string
      patch: Record<string, unknown>
      refuseOverlap?: boolean
    }
  | { kind: 'delete_textbox'; objectId: string }
  | { kind: 'duplicate_textbox'; objectId: string; dxPt?: number; dyPt?: number; refuseOverlap?: boolean }
  | {
      kind: 'insert_image'
      imageId: string
      spec: {
        bbox: [number, number, number, number]
        keepAspectRatio?: boolean
        rotationDeg?: number
        flipH?: boolean
        flipV?: boolean
        alpha?: number
        altText?: string
      }
      refuseOverlap?: boolean
    }
  | {
      kind: 'transform_image'
      objectId: string
      patch: Record<string, unknown>
      refuseOverlap?: boolean
    }
  | {
      kind: 'insert_vector'
      spec: {
        shape: 'rectangle' | 'rounded_rectangle' | 'circle' | 'ellipse' | 'line' | 'polygon'
        bbox?: [number, number, number, number]
        x1Pt?: number
        y1Pt?: number
        x2Pt?: number
        y2Pt?: number
        strokeRgb?: [number, number, number]
        fillRgb?: [number, number, number]
        lineWidth?: number
        alpha?: number
        rotationDeg?: number
      }
      refuseOverlap?: boolean
    }
  | { kind: 'delete_object'; objectId: string }
  | { kind: 'duplicate_object'; objectId: string; dxPt?: number; dyPt?: number; refuseOverlap?: boolean }
  | { kind: 'align_objects'; objectIds: string[]; alignment: 'left' | 'center' | 'right' | 'top' | 'middle' | 'bottom' }
  | { kind: 'distribute_objects'; objectIds: string[]; axis: 'horizontal' | 'vertical' }
  | { kind: 'reorder_object'; objectId: string; action: 'bring_forward' | 'send_backward' | 'bring_to_front' | 'send_to_back' }

export interface NativeEditorEvidenceImpact {
  hasBinderSession: boolean
  pageId?: string
  pageLinkedCount: number
  invalidatedLinks: Array<{ kind: string; tapeId?: string; rowIndex?: number; text?: string }>
  affectedEvidenceLinks?: number
  waiversPreserved: boolean
}

export interface NativeEditorPreviewResult {
  sha256: string
  pageIndex: number
  previewId: string
  tagged: boolean
  results: Array<Record<string, unknown>>
  evidenceImpact: NativeEditorEvidenceImpact
  beforePngDataUrl: string
  afterPngDataUrl: string
  diffPngDataUrl: string
  width: number
  height: number
  retainedHistoryNotice: string
}

export interface NativeEditorApplyResult {
  sha256: string
  output: string
  outputName: string
  outputSha256: string
  continueId: string
  pageIndex: number
  previewId: string
  tagged: boolean
  results: Array<Record<string, unknown>>
  evidenceImpact: NativeEditorEvidenceImpact
  retainedHistoryNotice: string
}

export interface NativeEditorSelectedObject {
  id: string
  kind: 'paragraph' | 'textbox' | 'image' | 'vector'
  bbox: [number, number, number, number]
}

/** Convert PDF visual points to screen CSS pixels at a given zoom factor (1.0 = 100% = 1px/pt). */
export function visualPtToScreenPx(pt: number, zoom: number): number {
  return pt * zoom
}

/** Convert screen CSS pixels back to PDF visual points at a given zoom factor. */
export function screenPxToVisualPt(px: number, zoom: number): number {
  if (!Number.isFinite(zoom) || zoom <= 0) {
    throw new RangeError(`Zoom factor must be a positive finite number, received ${String(zoom)}`)
  }
  return px / zoom
}

/** Generic multi-level undo/redo stack for queued native PDF operations. */
export class NativeEditorUndoStack<T> {
  private undoItems: T[] = []
  private redoItems: T[] = []

  constructor(initial: T[] = []) {
    this.undoItems = [...initial]
  }

  get items(): T[] {
    return [...this.undoItems]
  }

  get canUndo(): boolean {
    return this.undoItems.length > 0
  }

  get canRedo(): boolean {
    return this.redoItems.length > 0
  }

  push(item: T): void {
    this.undoItems.push(item)
    this.redoItems = []
  }

  undo(): T | undefined {
    const item = this.undoItems.pop()
    if (item !== undefined) this.redoItems.push(item)
    return item
  }

  redo(): T | undefined {
    const item = this.redoItems.pop()
    if (item !== undefined) this.undoItems.push(item)
    return item
  }

  clear(): void {
    this.undoItems = []
    this.redoItems = []
  }
}

export type NativeEditorHandoffStatus =
  | 'pending'
  | 'running'
  | 'completed'
  | 'rejected'
  | 'failed'
  | 'expired'
  | 'interrupted'
  | 'dismissed'

export interface NativeEditorHandoffItem {
  id: string
  sourcePath: string
  sourceSha256: string
  pageIndex: number
  outputPath: string
  imagePaths: Record<string, string>
  operations: Array<Record<string, unknown>>
  inputHashes: Record<string, string>
  willChange: string[]
  potentialLosses: string[]
  warnings: string[]
  requiredConfirmations: string[]
  reason: string
  proposedAt: string
  status: NativeEditorHandoffStatus
  claimedByPid?: number
  claimedByPidStartTime?: string
  resolvedAt?: string
  resolutionNote?: string
  outputSha256?: string
}

export interface NativeEditorHandoffView extends NativeEditorHandoffItem {
  sourceName?: string
  outputName?: string
  operationSummaries?: string[]
  approvalDigest?: string
  expired?: boolean
  previewError?: string
  invalidatedLinkCount?: number
  invalidatedLinks?: Array<Record<string, unknown>>
  beforePngDataUrl?: string
  afterPngDataUrl?: string
}
