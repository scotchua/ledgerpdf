import { contextBridge, ipcRenderer, webUtils } from 'electron'
import type { OpenDocumentFile, RecognizedFile, ReplaceAnswer, SaveOverOriginalResult } from '../shared/document-edit'
import type { PdfAccessibilitySelection, PdfAccessibilityReport } from '../shared/pdf-accessibility'

import type { DocumentPropertiesSelection, DocumentPropertiesChanges, DocumentPropertiesPreview,
  DocumentPropertiesSaved } from '../shared/document-properties'
import type { StampLibrary } from '../shared/stamp-library'
import type { GraphicAsset } from '../shared/graphic-stamps'
import type { AgentWriteMode, LiveApprovalView } from '../shared/live-approval'
import type { BinderFindBatchRequest, BinderFindBatchResult } from '../shared/binder-find'
import type { BinderCommentsRequest, BinderCommentsResult } from '../shared/source-comments'
import type { NativeNoteDraft, NativeNoteOpenRequest, NativeNotePreview, NativeNoteSaved,
  NativeNoteSelection } from '../shared/native-note'
import type { CommentReplyDraft, CommentReplyOpenRequest, CommentReplyPreview, CommentReplySaved,
  CommentReplySelection } from '../shared/comment-reply'
import type { TextHighlightDraft, TextHighlightOpenRequest, TextHighlightPreview, TextHighlightSaved,
  TextHighlightSelection } from '../shared/text-highlight'
import type { EditFontStrategy, EditCopyTargets, EditCopyEdit, EditCopyPreview, EditCopySaved, EditCopyContinued,
  EditCopyOriginalRequest, EditCopyOriginalSelection, EditCopyRecordedOrigin, ImageCopyEdit, ImageCopyPreview,
  ImageCopyReplacement, ImageCopyTargets } from '../shared/edit-copy'
import type { NativeEditorAccessibilityReport, NativeEditorApplyResult, NativeEditorInspectResult,
  NativeEditorOperation, NativeEditorPreviewReply } from '../shared/native-editor'
import type { FormBatchPlan, FormBatchPreview, FormCalcPreviewResult, FormCopyChange, FormCopyFields,
  FormCopyPreview, FormCopySaved, FormCopySelection } from '../shared/form-copy'
import type { FormAuthorDraftFillRequest, FormAuthorDraftFillResult, FormAuthorInspection, FormAuthorPlan,
  FormAuthorPreview, FormAuthorSaved, FormAuthorSelection } from '../shared/form-author'
import type { ExtractInfo, ExtractPlan, ExtractPreview, ExtractSaved, ExtractSelection } from '../shared/extract-pages'
import type { CropPageInfo, CropPagePlan, CropPagePreview } from '../shared/crop-page'
import type { SearchableCopyBackend, SearchableCopyPreview } from '../shared/searchable-copy'
import type { RedactionBatchArea, RedactionBatchPreview, RedactionCopyInfo, RedactionCopyPreview } from '../shared/redaction-copy'
import type { BookmarkIndexPlan, BookmarkIndexPreview } from '../shared/bookmark-index'
import type { RecipientPagePreviewReply, RecipientPagePreviewRequest } from '../shared/recipient-page-preview-desktop'
import type { ExceptionRegister, RegisterPreview } from '../shared/exception-register'
import type { CompareSide, CompareSelection, ComparePageRequest, ComparePageResult, CompareRangeRequest,
  CompareRangeResult } from '../shared/compare-pages'
import type { PrintBinderResult, PrintExecuteResult, PrintPreflightReport, PrintPrepareResult } from '../shared/print-preflight'
import type { PdfAExportResult } from '../shared/pdfa-export'
import type { TextRedactionApplyResult, TextRedactionMatch, TextRedactionSearchResult } from '../shared/text-redaction'
import type {
  CommentStatuses, CommentStatusParent, CommentStatusResult, ReviewStatusValue, XfdfExportResult, XfdfImportResult
} from '../shared/comment-exchange'
import type { CertificatePickResult, SignatureValidationResult } from '../shared/pdf-signatures'
import type {
  ProductionHandoffItem,
  ProductionHandoffView,
  ProductionPreferences,
  ProductionPreviewToken,
  ProductionResult
} from '../shared/production'
import type {
  SplitApplyResult,
  SplitMode,
  SplitOutputDirSelection,
  SplitPdfHandoffItem,
  SplitPdfHandoffView,
  SplitPdfSelection,
  SplitPreviewDesktopResponse
} from '../shared/split-pdf'

/**
 * The entire surface the renderer gets. Everything is an explicit,
 * named operation — no generic "read any file" or "run any command".
 */
// The window is told what to open as soon as it can paint, which on a slow machine is before the
// page is listening. Hold that one message until it is.
const devOpenWaiting: unknown[] = []
let devOpen: ((arg: never) => void) | null = null
ipcRenderer.on('dev:open', (_e, arg) => devOpen ? devOpen(arg as never) : devOpenWaiting.push(arg))

const api = {
  platform: process.platform,

  ping: () => ipcRenderer.invoke('engine:ping'),

  accessibilityChoose: (): Promise<PdfAccessibilitySelection | null> => ipcRenderer.invoke('accessibility:choose'),
  accessibilityOpenOriginal: (request: EditCopyOriginalRequest): Promise<PdfAccessibilitySelection> =>
    ipcRenderer.invoke('accessibility:openOriginal', request),
  accessibilityRead: (sourceId: string, startPageIndex: number, pageLimit?: number): Promise<PdfAccessibilityReport> =>
    ipcRenderer.invoke('accessibility:read', sourceId, startPageIndex, pageLimit),
  accessibilityClose: (sourceId: string): Promise<void> => ipcRenderer.invoke('accessibility:close', sourceId),

  propertiesChoose: (): Promise<DocumentPropertiesSelection | null> => ipcRenderer.invoke('properties:choose'),
  propertiesOpenOriginal: (request: EditCopyOriginalRequest): Promise<DocumentPropertiesSelection> =>
    ipcRenderer.invoke('properties:openOriginal', request),
  propertiesPreview: (sourceId: string, changes: DocumentPropertiesChanges): Promise<DocumentPropertiesPreview> =>
    ipcRenderer.invoke('properties:preview', sourceId, changes),
  propertiesSave: (sourceId: string, changes: DocumentPropertiesChanges, previewSha256: string): Promise<DocumentPropertiesSaved | null> =>
    ipcRenderer.invoke('properties:save', sourceId, changes, previewSha256),
  propertiesInvalidate: (sourceId: string): Promise<void> => ipcRenderer.invoke('properties:invalidate', sourceId),
  propertiesClose: (sourceId: string): Promise<void> => ipcRenderer.invoke('properties:close', sourceId),

  compareChoose: (side: CompareSide): Promise<CompareSelection | null> => ipcRenderer.invoke('comparePages:choose', side),
  compareOpenOriginal: (side: CompareSide, request: EditCopyOriginalRequest): Promise<CompareSelection & { pageIndex: number }> =>
    ipcRenderer.invoke('comparePages:openOriginal', side, request),
  comparePages: (request: ComparePageRequest): Promise<ComparePageResult> => ipcRenderer.invoke('comparePages:read', request),
  compareRange: (request: CompareRangeRequest): Promise<CompareRangeResult> => ipcRenderer.invoke('comparePages:range', request),
  revisionCancel: (): Promise<{ cancelled: boolean }> => ipcRenderer.invoke('revision:cancel'),
  revisionIndexAlign: (request: {
    beforeId: string
    afterId: string
    overrides?: import('../shared/revision-rollforward').RevisionOverrides
    fastMode?: boolean
    renderVisual?: boolean
  }): Promise<import('../shared/revision-rollforward').RevisionIndexAlignResult> => ipcRenderer.invoke('revision:indexAlign', request),
  revisionDiffPair: (request: {
    beforeId: string
    afterId: string
    beforePage: number
    afterPage: number
    suppressScanNoise?: boolean
    suppressBackground?: boolean
    priorWaivers?: unknown[]
    includeImages?: boolean
  }): Promise<import('../shared/revision-rollforward').RevisionDiffPairDesktopResult> => ipcRenderer.invoke('revision:diffPair', request),
  revisionSessionSave: (request: { session: Record<string, unknown> }): Promise<{ outputPath: string; sha256: string; bytes: number } | null> =>
    ipcRenderer.invoke('revision:sessionSave', request),
  revisionSessionLoad: (request: { beforeId?: string; afterId?: string }): Promise<Record<string, unknown> | null> =>
    ipcRenderer.invoke('revision:sessionLoad', request),
  revisionRollforwardPreview: (request: {
    beforeId: string
    afterId: string
    alignment: Record<string, unknown>
    changedBeforePages?: number[]
    priorSession?: Record<string, unknown>
    choosePriorBinder?: boolean
  }): Promise<import('../shared/revision-rollforward').RevisionRollforwardPreview | null> => ipcRenderer.invoke('revision:rollforwardPreview', request),
  revisionRollforwardApply: (request: {
    beforeId: string
    afterId: string
    preview?: Record<string, unknown>
    selectedItemIds: string[]
    expectedPreviewId: string
  }): Promise<import('../shared/revision-rollforward').RevisionRollforwardApplyResult | null> => ipcRenderer.invoke('revision:rollforwardApply', request),
  revisionReportPreview: (request: {
    alignment: Record<string, unknown>
    financialFindings?: unknown[]
    flaggedYearChecks?: unknown[]
    rollforwardPreviewId?: string
    decisions?: unknown[]
    incompletePairs?: string[]
    comparedPairs?: string[]
  }): Promise<import('../shared/revision-rollforward').RevisionReportPreview> => ipcRenderer.invoke('revision:reportPreview', request),
  revisionReportExport: (request: {
    alignment: Record<string, unknown>
    stem?: string
    financialFindings?: unknown[]
    flaggedYearChecks?: unknown[]
    rollforwardPreviewId?: string
    decisions?: unknown[]
    incompletePairs?: string[]
    comparedPairs?: string[]
  }): Promise<import('../shared/revision-rollforward').RevisionReportExportResult | null> => ipcRenderer.invoke('revision:reportExport', request),

  /** Local Document Intelligence IPC surface (DI-001 / DI-002 / DI-018). */
  docIntelListTools: (): Promise<{ ok: boolean; tools: string[] }> =>
    ipcRenderer.invoke('documentIntelligence:listTools'),
  docIntelChooseFile: (): Promise<{ path: string; name: string } | null> =>
    ipcRenderer.invoke('documentIntelligence:chooseFile'),
  docIntelOpenOriginal: (request: EditCopyOriginalRequest): Promise<{ path: string; name: string; pageIndex: number }> =>
    ipcRenderer.invoke('documentIntelligence:openOriginal', request),
  docIntelChooseSave: (payload: { suggestedName?: string; format?: string; sourcePath?: string }): Promise<{ path: string; name: string; exists: boolean } | null> =>
    ipcRenderer.invoke('documentIntelligence:chooseSave', payload),
  docIntelChooseOutputFolder: (): Promise<{ path: string; name: string } | null> =>
    ipcRenderer.invoke('documentIntelligence:chooseOutputFolder'),
  docIntelRevealFile: (filePath: string): Promise<{ ok: boolean; path?: string; error?: string }> =>
    ipcRenderer.invoke('documentIntelligence:revealFile', filePath),
  docIntelInvoke: (tool: string, args: Record<string, unknown>): Promise<Record<string, unknown>> =>
    ipcRenderer.invoke('documentIntelligence:invoke', { tool, args }),
  docIntelRenderPage: (filePath: string, pageIndex: number, expectedSha256?: string): Promise<Record<string, unknown>> =>
    ipcRenderer.invoke('documentIntelligence:renderPage', { path: filePath, pageIndex, expectedSha256 }),

  /** Professional PDF Production Platform IPC surface (M121-M135). */
  productionChooseFile: (): Promise<{ path: string; name: string; sha256: string } | null> =>
    ipcRenderer.invoke('production:chooseFile'),
  productionOpenOriginal: (request: EditCopyOriginalRequest): Promise<{ path: string; name: string; sha256: string }> =>
    ipcRenderer.invoke('production:openOriginal', request),
  productionChooseFiles: (): Promise<Array<{ path: string; name: string; sha256: string }>> =>
    ipcRenderer.invoke('production:chooseFiles'),
  productionChooseSave: (payload?: { suggestedName?: string; sourcePath?: string }): Promise<{ path: string; name: string; exists: boolean } | null> =>
    ipcRenderer.invoke('production:chooseSave', payload),
  productionChooseDir: (): Promise<{ path: string; name: string } | null> =>
    ipcRenderer.invoke('production:chooseDir'),
  productionInspect: (operation: string, args?: Record<string, unknown>): Promise<ProductionResult> =>
    ipcRenderer.invoke('production:inspect', operation, args),
  productionPreview: (operation: string, args?: Record<string, unknown>, taskId?: string): Promise<ProductionResult<ProductionPreviewToken>> =>
    ipcRenderer.invoke('production:preview', operation, args, taskId),
  productionExecute: (operation: string, args?: Record<string, unknown>, taskId?: string): Promise<ProductionResult> =>
    ipcRenderer.invoke('production:execute', operation, args, taskId),
  productionCancel: (taskId: string): Promise<{ ok: boolean; cancelled: boolean }> =>
    ipcRenderer.invoke('production:cancel', taskId),
  productionPrefsGet: (): Promise<ProductionPreferences> =>
    ipcRenderer.invoke('production:prefsGet'),
  productionPrefsSet: (partial: Partial<ProductionPreferences>): Promise<ProductionPreferences> =>
    ipcRenderer.invoke('production:prefsSet', partial),
  productionHandoffList: (): Promise<ProductionHandoffView[]> =>
    ipcRenderer.invoke('production:handoffList'),
  productionHandoffResolve: (
    id: string,
    decision: 'approved' | 'rejected' | 'dismiss',
    note?: string,
    approvalDigest?: string,
    confirmations?: { confirm_destructive?: boolean }
  ): Promise<{ ok: boolean; item?: ProductionHandoffItem; result?: Record<string, unknown>; error?: string }> =>
    ipcRenderer.invoke('production:handoffResolve', id, decision, note, approvalDigest, confirmations),

  /** Split PDF IPC surface (NAV-05). */
  splitPdfChoosePdf: (): Promise<SplitPdfSelection | null> =>
    ipcRenderer.invoke('splitPdf:choosePdf'),
  splitPdfOpenOriginal: (request: EditCopyOriginalRequest): Promise<SplitPdfSelection> =>
    ipcRenderer.invoke('splitPdf:openOriginal', request),
  splitPdfChooseOutputDir: (): Promise<SplitOutputDirSelection | null> =>
    ipcRenderer.invoke('splitPdf:chooseOutputDir'),
  splitPdfPreview: (payload: {
    grantId: string
    dirGrantId: string
    mode: SplitMode
    pagesPerPart?: number | null
    prefix?: string
  }): Promise<SplitPreviewDesktopResponse> =>
    ipcRenderer.invoke('splitPdf:preview', payload),
  splitPdfApply: (payload: {
    desktopPreviewId: string
    confirmStripSession?: boolean
  }): Promise<SplitApplyResult> =>
    ipcRenderer.invoke('splitPdf:apply', payload),
  splitPdfClose: (grantId: string): Promise<void> =>
    ipcRenderer.invoke('splitPdf:close', grantId),
  splitPdfHandoffList: (): Promise<{ ok: boolean; views: SplitPdfHandoffView[]; error?: string }> =>
    ipcRenderer.invoke('splitPdf:handoffList'),
  splitPdfHandoffResolve: (
    id: string,
    decision: 'approved' | 'rejected' | 'dismiss',
    approvalDigest?: string,
    confirmStripSession?: boolean,
    note?: string
  ): Promise<{ ok: boolean; item?: SplitPdfHandoffItem; result?: SplitApplyResult; error?: string }> =>
    ipcRenderer.invoke('splitPdf:handoffResolve', id, decision, approvalDigest, confirmStripSession, note),

  /** Open dialog; returns chosen paths (also authorizes them). PDFs or images. */
  openPdfs: (): Promise<string[]> => ipcRenderer.invoke('dialog:openPdfs'),

  /** Authorize genuine OS drag-dropped Files without exposing arbitrary paths. */
  registerDroppedFiles: (files: File[]): Promise<string[]> =>
    ipcRenderer.invoke(
      'files:registerDropped',
      files.map((file) => webUtils.getPathForFile(file)).filter(Boolean)
    ),

  /** Raw bytes of a source file — a PDF for PDF.js, or an image for the canvas. */
  readSource: (filePath: string): Promise<Uint8Array> =>
    ipcRenderer.invoke('fs:readSource', filePath),

  probe: (filePath: string): Promise<{ ok: boolean; probe?: unknown; error?: string }> =>
    ipcRenderer.invoke('engine:probe', filePath),
  bookmarkIndexPreview: (plan: BookmarkIndexPlan): Promise<BookmarkIndexPreview> =>
    ipcRenderer.invoke('engine:bookmarkIndexPreview', plan),
  /** One page of the recipient copy as a PNG. Returns data only; nothing is written. */
  recipientPagePreview: (request: RecipientPagePreviewRequest): Promise<RecipientPagePreviewReply> =>
    ipcRenderer.invoke('engine:recipientPagePreview', request),
  exceptionRegisterPreview: (plan: ExceptionRegister): Promise<RegisterPreview> =>
    ipcRenderer.invoke('exceptionRegister:preview', plan),
  exceptionRegisterPrepare: (plan: ExceptionRegister, previewId: string): Promise<{ grantId: string } | null> =>
    ipcRenderer.invoke('exceptionRegister:prepare', plan, previewId),
  exceptionRegisterPublish: (grantId: string, previewId: string): Promise<{ output: string; warning?: string }> =>
    ipcRenderer.invoke('exceptionRegister:publish', grantId, previewId),
  exceptionRegisterDiscard: (grantId: string): Promise<void> =>
    ipcRenderer.invoke('exceptionRegister:discard', grantId),

  /** Positional words on one explicitly opened source page. */
  pageWords: (filePath: string, sourceIndex: number, expectedSha256: string): Promise<{ ok: boolean; text?: unknown; error?: string }> =>
    ipcRenderer.invoke('engine:pageWords', filePath, sourceIndex, expectedSha256),

  /** Search at most 16 pages of one source opened by the person. */
  findBinderBatch: (request: BinderFindBatchRequest): Promise<BinderFindBatchResult> =>
    ipcRenderer.invoke('binder:findBatch', request),

  /** Read-only native PDF comments of sources the person opened, one bounded page of rows. */
  listBinderComments: (request: BinderCommentsRequest): Promise<BinderCommentsResult> =>
    ipcRenderer.invoke('binder:comments', request),
  exportBinderComments: (pages: BinderCommentsRequest['pages'], kind?: BinderCommentsRequest['kind']): Promise<{ output: string; count: number } | null> =>
    ipcRenderer.invoke('binder:commentsExport', kind ? { pages, kind } : { pages }),

  /** An ordinary native sticky note in a separate copy of the page being viewed; main re-verifies the source. */
  nativeNoteOpen: (request: NativeNoteOpenRequest): Promise<NativeNoteSelection> =>
    ipcRenderer.invoke('nativeNote:open', request),
  nativeNotePreview: (noteId: string, draft: NativeNoteDraft): Promise<NativeNotePreview> =>
    ipcRenderer.invoke('nativeNote:preview', noteId, draft),
  nativeNoteSave: (noteId: string, draft: NativeNoteDraft, previewId: string): Promise<NativeNoteSaved | null> =>
    ipcRenderer.invoke('nativeNote:save', noteId, draft, previewId),
  nativeNoteClose: (noteId: string): Promise<void> => ipcRenderer.invoke('nativeNote:close', noteId),

  /** A standard text highlight on chosen printed words in a separate copy of the page being viewed; main re-verifies the source. */
  textHighlightOpen: (request: TextHighlightOpenRequest): Promise<TextHighlightSelection> =>
    ipcRenderer.invoke('textHighlight:open', request),
  textHighlightPreview: (highlightId: string, draft: TextHighlightDraft): Promise<TextHighlightPreview> =>
    ipcRenderer.invoke('textHighlight:preview', highlightId, draft),
  textHighlightSave: (highlightId: string, draft: TextHighlightDraft, previewId: string): Promise<TextHighlightSaved | null> =>
    ipcRenderer.invoke('textHighlight:save', highlightId, draft, previewId),
  textHighlightClose: (highlightId: string): Promise<void> => ipcRenderer.invoke('textHighlight:close', highlightId),

  /** A plain-text reply to one listed comment in a separate copy of its PDF; main re-verifies the source and the parent. */
  commentReplyOpen: (request: CommentReplyOpenRequest): Promise<CommentReplySelection> =>
    ipcRenderer.invoke('commentReply:open', request),
  commentReplyPreview: (replyId: string, draft: CommentReplyDraft): Promise<CommentReplyPreview> =>
    ipcRenderer.invoke('commentReply:preview', replyId, draft),
  commentReplySave: (replyId: string, draft: CommentReplyDraft, previewId: string): Promise<CommentReplySaved | null> =>
    ipcRenderer.invoke('commentReply:save', replyId, draft, previewId),
  commentReplyClose: (replyId: string): Promise<void> => ipcRenderer.invoke('commentReply:close', replyId),

  editCopyOpen: (mode: 'text' | 'image' = 'text'): Promise<{ sourceId: string; name: string } | null> =>
    ipcRenderer.invoke('editCopy:open', mode),
  editCopyOpenOriginal: (request: EditCopyOriginalRequest): Promise<EditCopyOriginalSelection> =>
    ipcRenderer.invoke('editCopy:openOriginal', request),
  editCopyChooseOriginal: (recorded: EditCopyRecordedOrigin): Promise<EditCopyOriginalSelection | null> =>
    ipcRenderer.invoke('editCopy:chooseOriginal', recorded),
  editCopyTargets: (sourceId: string, pageIndex: number, expectedSha256?: string, targetOffset?: number, fontStrategy?: EditFontStrategy): Promise<EditCopyTargets> =>
    ipcRenderer.invoke('editCopy:targets', sourceId, pageIndex, expectedSha256, targetOffset, fontStrategy),
  editCopyPreview: (sourceId: string, request: EditCopyEdit): Promise<EditCopyPreview> =>
    ipcRenderer.invoke('editCopy:preview', sourceId, request),
  editCopySave: (sourceId: string, request: EditCopyEdit, previewId: string): Promise<EditCopySaved | null> =>
    ipcRenderer.invoke('editCopy:save', sourceId, request, previewId),
  editCopyRestore: (sourceId: string, expectedSha256: string): Promise<EditCopySaved | null> =>
    ipcRenderer.invoke('editCopy:restore', sourceId, expectedSha256),
  editCopyContinue: (sourceId: string, continueId: string): Promise<EditCopyContinued> =>
    ipcRenderer.invoke('editCopy:continue', sourceId, continueId),
  imageCopyChoose: (sourceId: string, previewId?: string): Promise<ImageCopyReplacement | null> =>
    ipcRenderer.invoke('imageCopy:choose', sourceId, previewId),
  imageCopyTargets: (sourceId: string, pageIndex: number, expectedSha256?: string, targetOffset?: number): Promise<ImageCopyTargets> =>
    ipcRenderer.invoke('imageCopy:targets', sourceId, pageIndex, expectedSha256, targetOffset),
  imageCopyPreview: (sourceId: string, request: ImageCopyEdit): Promise<ImageCopyPreview> =>
    ipcRenderer.invoke('imageCopy:preview', sourceId, request),
  imageCopySave: (sourceId: string, request: ImageCopyEdit, previewId: string): Promise<EditCopySaved | null> =>
    ipcRenderer.invoke('imageCopy:save', sourceId, request, previewId),

  formCopyOpen: (): Promise<FormCopySelection | null> => ipcRenderer.invoke('formCopy:open'),
  formCopyOpenOriginal: (request: EditCopyOriginalRequest): Promise<FormCopySelection & { pageIndex: number; sha256: string }> =>
    ipcRenderer.invoke('formCopy:openOriginal', request),
  pasteSources: (): Promise<string[]> => ipcRenderer.invoke('clipboard:pasteSources'),
  printBinder: (spec: unknown): Promise<PrintBinderResult> => ipcRenderer.invoke('print:binder', spec),
  printPreflightPrepare: (spec: unknown): Promise<PrintPrepareResult> => ipcRenderer.invoke('print:preflight_prepare', spec),
  printPreflightExecute: (req: {
    spoolId: string
    action: 'cancel' | 'virtual_capture' | 'system_viewer' | 'system_print'
    dpi?: 300 | 600 | 1200
    captureOutput?: string
  }): Promise<PrintExecuteResult> => ipcRenderer.invoke('print:execute', req),
  pdfAPreflight: (req: { path: string }): Promise<{
    path: string
    name: string
    source_sha256: string
    preflight: PrintPreflightReport
  }> => ipcRenderer.invoke('pdfa:preflight', req),
  pdfASave: (req: { path: string; expectedSha256?: string }): Promise<
    { cancelled: true } | { cancelled: false; result: PdfAExportResult }
  > => ipcRenderer.invoke('pdfa:save_copy', req),
  textRedactSearch: (req: {
    path: string
    expected_sha256?: string
    terms?: string[]
    patterns?: string[]
    regexes?: string[]
  }): Promise<TextRedactionSearchResult> => ipcRenderer.invoke('redact:search_text', req),
  textRedactPreview: (req: {
    path: string
    expected_sha256?: string
    terms?: string[]
    patterns?: string[]
    regexes?: string[]
    approved_match_ids?: string[]
  }): Promise<{
    source_sha256: string
    preview_id: string
    matchCount: number
    matches: TextRedactionMatch[]
    nonStreamHits: Record<string, string[]>
  }> => ipcRenderer.invoke('redact:preview_text', req),
  textRedactSave: (req: {
    path: string
    expected_sha256?: string
    preview_id: string
    terms?: string[]
    patterns?: string[]
    regexes?: string[]
    approved_match_ids?: string[]
  }): Promise<{ cancelled: true } | { cancelled: false; result: TextRedactionApplyResult }> =>
    ipcRenderer.invoke('redact:save_copy', req),
  commentsReadStatuses: (req: {
    path: string
    expected_sha256?: string
    includeParents?: boolean
  }): Promise<CommentStatuses & { parentComments?: CommentStatusParent[] }> =>
    ipcRenderer.invoke('comments:read_statuses', req),
  commentsSetStatusSave: (req: {
    path: string
    expected_sha256?: string
    page_index: number
    parent_id?: string
    parent_name?: string
    status: ReviewStatusValue
    author: string
    contents?: string
  }): Promise<{ cancelled: true } | { cancelled: false; result: CommentStatusResult }> =>
    ipcRenderer.invoke('comments:set_status_save', req),
  commentsExportXfdfSave: (req: {
    path: string
    expected_sha256?: string
  }): Promise<{ cancelled: true } | { cancelled: false; result: XfdfExportResult }> =>
    ipcRenderer.invoke('comments:export_xfdf_save', req),
  commentsImportXfdfSave: (req: {
    path: string
    expected_sha256?: string
    xfdf_path?: string
  }): Promise<{ cancelled: true } | { cancelled: false; result: XfdfImportResult }> =>
    ipcRenderer.invoke('comments:import_xfdf_save', req),
  sigChooseCertificate: (): Promise<CertificatePickResult | null> =>
    ipcRenderer.invoke('sig:choose_certificate'),
  sigClearCertificates: (): Promise<void> =>
    ipcRenderer.invoke('sig:clear_certificates'),
  sigValidate: (req: {
    path: string
    expected_sha256?: string
    trust_anchor_pem?: string
  }): Promise<SignatureValidationResult> => ipcRenderer.invoke('sig:validate', req),
  sigSignCopySave: (req: {
    path: string
    expected_sha256?: string
    certificate_id?: string
    certificate_password?: string
    signer_name?: string
    reason: string
    field_name?: string
    docmdp_p?: 1 | 2 | 3
  }): Promise<{
    cancelled: true
  } | {
    cancelled: false
    result: {
      source_sha256: string
      output_path: string
      output_sha256: string
      ephemeralSyntheticIdentity: boolean
      fieldName: string
      signerCommonName: string
      certificateIssuer?: string
      certificateSubject?: string
      trustDisclosure?: string
      docMdpP: number | null
      ephemeralCertPem?: string
      validation: SignatureValidationResult
    }
  }> => ipcRenderer.invoke('sig:sign_copy_save', req),
  pdfToolsRun: (kind: 'sanitize' | 'compress' | 'pages' | 'stamp' | 'table', options?: unknown): Promise<{ kind: string; output: string; result: unknown } | null> =>
    ipcRenderer.invoke('pdfTools:run', kind, options),
  formCopyClose: (sourceId: string): Promise<void> => ipcRenderer.invoke('formCopy:close', sourceId),
  formCopyInvalidate: (sourceId: string): Promise<void> => ipcRenderer.invoke('formCopy:invalidate', sourceId),
  formCopyFields: (sourceId: string, pageIndex: number, expectedSha256?: string): Promise<FormCopyFields> =>
    ipcRenderer.invoke('formCopy:fields', sourceId, pageIndex, expectedSha256),
  formCopyPreview: (sourceId: string, request: FormCopyChange): Promise<FormCopyPreview> =>
    ipcRenderer.invoke('formCopy:preview', sourceId, request),
  formCopySave: (sourceId: string, request: FormCopyChange, previewId: string): Promise<FormCopySaved | null> =>
    ipcRenderer.invoke('formCopy:save', sourceId, request, previewId),
  formCopyBatchPreview: (sourceId: string, plan: FormBatchPlan): Promise<FormBatchPreview> =>
    ipcRenderer.invoke('formCopy:batchPreview', sourceId, plan),
  formCopyBatchSave: (sourceId: string, plan: FormBatchPlan, previewId: string): Promise<FormCopySaved | null> =>
    ipcRenderer.invoke('formCopy:batchSave', sourceId, plan, previewId),
  formCopyCalcPreview: (sourceId: string, plan: FormBatchPlan): Promise<FormCalcPreviewResult> =>
    ipcRenderer.invoke('formCopy:calcPreview', sourceId, plan),

  /** Author a fillable PDF. Main picks the source and the output; the renderer holds opaque handles only. */
  formAuthorChoose: (): Promise<FormAuthorSelection | null> => ipcRenderer.invoke('formAuthor:choose'),
  formAuthorOpenOriginal: (request: EditCopyOriginalRequest): Promise<FormAuthorSelection & { pageIndex: number }> =>
    ipcRenderer.invoke('formAuthor:openOriginal', request),
  /** One-based physical page: bounded raster, displayed size and document digest. */
  formAuthorInspect: (sourceId: string, pageNumber: number): Promise<FormAuthorInspection> =>
    ipcRenderer.invoke('formAuthor:inspect', sourceId, pageNumber),
  formAuthorPreview: (sourceId: string, plan: FormAuthorPlan): Promise<FormAuthorPreview> =>
    ipcRenderer.invoke('formAuthor:preview', sourceId, plan),
  formAuthorDraftFill: (sourceId: string, request: FormAuthorDraftFillRequest): Promise<FormAuthorDraftFillResult> =>
    ipcRenderer.invoke('formAuthor:draftFill', sourceId, request),
  /** Resolves null when the save dialog is cancelled; the preview stays valid. */
  formAuthorApply: (sourceId: string, plan: FormAuthorPlan, previewId: string): Promise<FormAuthorSaved | null> =>
    ipcRenderer.invoke('formAuthor:apply', sourceId, plan, previewId),
  formAuthorClose: (sourceId: string): Promise<void> => ipcRenderer.invoke('formAuthor:close', sourceId),

  extractPagesOpen: (mode?: 'extract' | 'crop' | 'searchable' | 'redact'): Promise<ExtractSelection | null> => ipcRenderer.invoke('extractPages:open', mode),
  extractPagesOpenOriginal: (request: EditCopyOriginalRequest, mode?: 'extract' | 'crop' | 'searchable' | 'redact'): Promise<ExtractSelection & { pageIndex: number }> =>
    ipcRenderer.invoke('extractPages:openOriginal', request, mode),
  extractPagesInfo: (sourceId: string): Promise<ExtractInfo> => ipcRenderer.invoke('extractPages:info', sourceId),
  extractPagesClose: (sourceId: string): Promise<void> => ipcRenderer.invoke('extractPages:close', sourceId),
  extractPagesInvalidate: (sourceId: string): Promise<void> => ipcRenderer.invoke('extractPages:invalidate', sourceId),
  extractPagesPreview: (sourceId: string, plan: ExtractPlan): Promise<ExtractPreview> =>
    ipcRenderer.invoke('extractPages:preview', sourceId, plan),
  extractPagesSave: (sourceId: string, plan: ExtractPlan, previewId: string): Promise<ExtractSaved | null> =>
    ipcRenderer.invoke('extractPages:save', sourceId, plan, previewId),
  cropPageInfo: (sourceId: string, pageIndex: number): Promise<CropPageInfo> =>
    ipcRenderer.invoke('cropPage:info', sourceId, pageIndex),
  cropPagePreview: (sourceId: string, plan: CropPagePlan): Promise<CropPagePreview> =>
    ipcRenderer.invoke('cropPage:preview', sourceId, plan),
  cropPageSave: (sourceId: string, plan: CropPagePlan, previewId: string): Promise<ExtractSaved | null> =>
    ipcRenderer.invoke('cropPage:save', sourceId, plan, previewId),
  searchableCopyPreview: (sourceId: string, pageIndex: number,
    backend?: SearchableCopyBackend): Promise<SearchableCopyPreview> =>
    ipcRenderer.invoke('searchableCopy:preview', sourceId, pageIndex, backend),
  searchableCopySave: (sourceId: string, pageIndex: number, previewId: string): Promise<ExtractSaved | null> =>
    ipcRenderer.invoke('searchableCopy:save', sourceId, pageIndex, previewId),
  redactionPage: (sourceId: string, pageIndex: number): Promise<RedactionCopyInfo> =>
    ipcRenderer.invoke('redactionCopy:page', sourceId, pageIndex),
  redactionPreview: (sourceId: string, pageIndex: number, rect: RedactionCopyPreview['rect']): Promise<RedactionCopyPreview> =>
    ipcRenderer.invoke('redactionCopy:preview', sourceId, pageIndex, rect),
  redactionSave: (sourceId: string, previewId: string): Promise<ExtractSaved | null> =>
    ipcRenderer.invoke('redactionCopy:save', sourceId, previewId),
  redactionBatchPreview: (sourceId: string, areas: RedactionBatchArea[], pageIndex: number): Promise<RedactionBatchPreview> =>
    ipcRenderer.invoke('redactionBatch:preview', sourceId, areas, pageIndex),
  redactionBatchReview: (sourceId: string, batchId: string, pageIndex: number, pagePreviewId: string): Promise<void> =>
    ipcRenderer.invoke('redactionBatch:review', sourceId, batchId, pageIndex, pagePreviewId),
  redactionBatchSave: (sourceId: string, batchId: string): Promise<ExtractSaved | null> =>
    ipcRenderer.invoke('redactionBatch:save', sourceId, batchId),

  /** A `ticket` marks a Save As of the binder itself, not a copy to send. Make a new one each time. */
  chooseBinderOutput: (suggested: string, ticket?: string): Promise<string | null> =>
    ipcRenderer.invoke('dialog:saveBinderAs', suggested, ticket),

  /**
   * The `ticket` of the Save As that picked this name for this very save, if one did.
   * `history` is every file the document or its undo history was made from, so none is replaced.
   */
  exportBinder: (spec: unknown, ticket?: string, history?: { files: string[]; sha256s: string[] }): Promise<{ ok: boolean; result?: unknown; error?: string }> =>
    ipcRenderer.invoke('engine:export', spec, ticket, history),

  /**
   * Open a saved binder, or an older `.wptsession.json` so it can be converted.
   * `kind` says which arrived:
   *   binder — a saved binder, with its recovered session and working copy
   *   plain  — an ordinary PDF with no session inside; import it instead
   *   legacy — the older two-file format
   *   error  — the engine could not read it
   */
  openBinder: (devPath?: string): Promise<
    | {
        kind: 'binder'
        path: string
        workingPath: string
        session: unknown
        payloadIntact: boolean
        geometryMatches: boolean
        pagesReordered?: boolean
        /** Set when pages were replaced: the saved page each page still is, or null. */
        pageIds?: Array<string | null>
        changedEvidencePageIds: string[]
        /** Pages (0-based) the working copy shows whole although the binder crops them. */
        uncroppedPages: number[]
        changedLinkedEvidencePageIds: string[]
        pendingAutosave?: unknown
      }
    | { kind: 'plain'; path: string; reason?: string; flattened?: boolean }
    | {
        kind: 'legacy'
        path: string
        session?: unknown
        recoverySession?: unknown
        recoveredFrom?: string
        error?: string
      }
    | { kind: 'error'; path: string; error: string }
    | null
  > => ipcRenderer.invoke('binder:open', devPath),

  /** Autosave to the invisible sibling. Never rewrites the binder itself. */
  autosaveBinder: (binderPath: string, session: unknown): Promise<string> =>
    ipcRenderer.invoke('binder:autosave', binderPath, session),

  /** Drop the working copy and autosave sibling for a binder being closed. */
  releaseBinder: (binderPath: string): Promise<void> =>
    ipcRenderer.invoke('binder:release', binderPath),

  /** Cancel an open while keeping its crash-recovery sibling for the next try. */
  releaseBinderPreservingAutosave: (binderPath: string): Promise<void> =>
    ipcRenderer.invoke('binder:releasePreservingAutosave', binderPath),

  /** Explicitly discard the recovery sibling after the reviewer chooses saved state. */
  discardBinderAutosave: (binderPath: string): Promise<void> =>
    ipcRenderer.invoke('binder:discardAutosave', binderPath),

  /**
   * Write the tickmark legend to a markdown file and hand back its path, so it
   * can be imported as a normal typeset page.
   *
   * The renderer supplies TEXT ONLY and main chooses where it lands. That is
   * the same rule the rest of this boundary follows: a renderer that could name
   * the destination could write anywhere, and the privilege-boundary work
   * removed exactly that ability.
   */
  writeLegendDoc: (markdown: string): Promise<string> =>
    ipcRenderer.invoke('binder:writeLegendDoc', markdown),

  /** Main opens a person-selected, bounded local stamp library JSON file. */
  openStampLibrary: (): Promise<StampLibrary | null> =>
    ipcRenderer.invoke('stampLibrary:open'),

  /** Main asks the person for a destination and creates a new file only. */
  saveStampLibrary: (library: StampLibrary): Promise<string | null> =>
    ipcRenderer.invoke('stampLibrary:save', library),

  /** Choose one PNG in a native dialog; main returns canonical, bounded artwork. */
  chooseGraphicStamp: (): Promise<{ ok: true; asset: GraphicAsset } | { ok: false; error: string } | null> =>
    ipcRenderer.invoke('graphicStamp:choose'),

  /** A signature drawn in the stamp menu, checked and canonicalized like a chosen PNG. */
  graphicStampFromDrawing: (pngBase64: string): Promise<{ ok: true; asset: GraphicAsset } | { ok: false; error: string }> =>
    ipcRenderer.invoke('graphicStamp:fromDrawing', pngBase64),

  /** Recheck a library asset against decoded pixels before adding it to a binder. */
  verifyGraphicStamp: (asset: GraphicAsset): Promise<GraphicAsset> =>
    ipcRenderer.invoke('graphicStamp:verify', asset),

  confirmDiscard: (): Promise<boolean> => ipcRenderer.invoke('session:confirmDiscard'),

  chooseAutosave: (
    binderPath: string,
    savedAt: string | undefined,
    recoverable: boolean,
    notRestored?: string
  ): Promise<'recover' | 'saved' | 'cancel'> =>
    ipcRenderer.invoke('session:chooseAutosave', binderPath, savedAt, recoverable, notRestored),

  relinkSource: (sourceName: string): Promise<string | null> =>
    ipcRenderer.invoke('dialog:relinkSource', sourceName),

  /** A PDF was opened as a new document. Says what a crash left, if anything. */
  openOriginal: (file: string): Promise<{ sha256: string; pendingAutosave?: unknown }> =>
    ipcRenderer.invoke('document:openOriginal', file),
  /** What a separate copy of this original will not have. `kept` are the original's pages (0-based) still in it. */
  notInCopy: (file: string, kept: number[]): Promise<string[]> => ipcRenderer.invoke('document:notInCopy', file, kept),
  /** The document's name while it has work no save or autosave holds, or null once it has none. */
  noteUnsavedWork: (name: string | null): void => ipcRenderer.send('document:unsavedWork', name),
  /** The private files the open document and its undo history still read. */
  editsInUse: (files: string[]): void => ipcRenderer.send('document:editsInUse', files),
  /** Versions made for the open document that it did not take. */
  editsNotUsed: (files: string[]): void => ipcRenderer.send('document:editsNotUsed', files),
  /** The SHA-256 of the open binder's file as last read or written. */
  binderSha256: (binder: string): Promise<string | undefined> => ipcRenderer.invoke('session:binderSha256', binder),
  /** Another document took over the window. `files` are the ones it reads. */
  documentReplaced: (binder: string | null = null, files: string[] = []): void =>
    ipcRenderer.send('session:documentReplaced', binder, files),
  /** Read the scanned pages of the open document. Each result names the version to swap in. */
  recognizeText: (files: Array<OpenDocumentFile & { pages: number[] }>): Promise<RecognizedFile[]> =>
    ipcRenderer.invoke('document:recognizeText', files),
  /**
   * Ask to save over the file the document was opened from. On yes, export with
   * the same `ticket`, and read the old bytes from `snapshot` from now on.
   * `kept` are the original's pages (0-based) still in the document.
   */
  askReplace: (binder: string, ticket: string): Promise<ReplaceAnswer> => ipcRenderer.invoke('binder:askReplace', binder, ticket),
  saveOverOriginal: (original: string, sha256: string, ticket: string, kept: number[]): Promise<SaveOverOriginalResult> =>
    ipcRenderer.invoke('document:saveOverOriginal', original, sha256, ticket, kept),
  setDirty: (dirty: boolean, workspaceDirty: boolean): void => ipcRenderer.send('session:setDirty', dirty, workspaceDirty),

  reveal: (filePath: string): Promise<void> => ipcRenderer.invoke('shell:reveal', filePath),

  /**
   * Live agent access. The renderer answers pull/push so an agent works on the
   * SAME binder a person is looking at.
   */
  setLive: (on: boolean): Promise<{ on: boolean; socketPath?: string }> =>
    ipcRenderer.invoke('live:set', on),
  /** Pull the authoritative state on every renderer mount; broadcasts can race. */
  getLive: (): Promise<{ on: boolean; socketPath?: string }> => ipcRenderer.invoke('live:get'),
  onLiveRequest: (
    cb: (req: {
      id: number
      kind: 'pull' | 'push'
      payload?: unknown
      focus?: string | null
      expectedRevision?: number
      /** Set on an approved change: it was approved for this binder and no other. */
      expectedDocumentId?: string
      /** After this time main has already reported the request as failed. */
      deadline?: number
    }) => void
  ): void => {
    ipcRenderer.on('live:request', (_e, req) => cb(req))
  },
  /** 'ask' holds each agent change to the open binder until the person decides it. */
  agentWriteMode: (): Promise<AgentWriteMode> => ipcRenderer.invoke('live:write-mode:get'),
  setAgentWriteMode: (mode: AgentWriteMode): Promise<AgentWriteMode> =>
    ipcRenderer.invoke('live:write-mode:set', mode),
  liveApprovals: (): Promise<LiveApprovalView> => ipcRenderer.invoke('live:approvals:get'),
  onLiveApprovals: (cb: (view: LiveApprovalView) => void): void => {
    ipcRenderer.on('live:approvals', (_e, view) => cb(view))
  },
  decideLiveApproval: (id: string, decision: 'approve' | 'reject'): Promise<{ ok: boolean; error?: string }> =>
    ipcRenderer.invoke('live:approvals:decide', id, decision),
  /** The binder moved on, so a change prepared against an earlier state is refused. */
  liveBinderChanged: (revision: number, documentId: string): void =>
    ipcRenderer.send('live:binder-changed', revision, documentId),
  liveReady: (): void => ipcRenderer.send('live:ready'),
  liveReply: (id: number, payload: unknown): void => ipcRenderer.send('live:reply', id, payload),
  /** Main announces changes after the initial authoritative pull. */
  onLiveState: (cb: (state: { on: boolean; socketPath?: string }) => void): void => {
    ipcRenderer.on('live:state', (_e, state) => cb(state))
  },

  /** Binders worked on lately, offered on the empty screen. */
  recentBinders: (): Promise<
    Array<{ path: string; name: string; at: string; pages?: number; present?: boolean }>
  > => ipcRenderer.invoke('recents:list'),
  clearRecentBinders: (): Promise<void> => ipcRenderer.invoke('recents:clear'),
  /**
   * The preparer's own initials, remembered across binders rather than asked
   * for again on each one. Setting returns the value as stored (trimmed,
   * upper-cased, clamped), so the UI shows what was actually kept.
   */
  preparerInitials: (): Promise<string> => ipcRenderer.invoke('prefs:initials:get'),
  setPreparerInitials: (value: string): Promise<string> =>
    ipcRenderer.invoke('prefs:initials:set', value),
  markSizes: (): Promise<Record<string, number>> => ipcRenderer.invoke('prefs:mark-sizes:get'),
  setMarkSize: (key: string, size: number): Promise<{ key: string; size: number } | null> =>
    ipcRenderer.invoke('prefs:mark-size:set', key, size),
  /**
   * Folders a standalone agent may read and write. `addAgentRoot` takes no
   * argument on purpose — the folder is chosen in a dialog owned by main, so a
   * renderer cannot widen agent access by passing a path.
   */
  agentRoots: (): Promise<string[]> => ipcRenderer.invoke('agent:roots:get'),
  addAgentRoot: (): Promise<string[]> => ipcRenderer.invoke('agent:roots:add'),
  removeAgentRoot: (root: string): Promise<string[]> =>
    ipcRenderer.invoke('agent:roots:remove', root),
  agentConnectCommand: (): Promise<{
    command: string
    runner: string
    bundle: string
    needsElectronRunAsNode: boolean
    unstableReason?: string
  }> => ipcRenderer.invoke('agent:connect-command'),
  /** Native OS application menu bar commands routed to the renderer. */
  onMenuAction: (cb: (action: import('../shared/menu-actions').AppMenuAction) => void): (() => void) => {
    const listener = (_e: Electron.IpcRendererEvent, action: import('../shared/menu-actions').AppMenuAction): void => {
      cb(action)
    }
    ipcRenderer.on('menu:action', listener)
    return () => ipcRenderer.removeListener('menu:action', listener)
  },

  /** A binder opened from Finder/Explorer while the app is ALREADY running. */
  onOpenPath: (cb: (target: string) => void): void => {
    ipcRenderer.on('binder:openPath', (_e, target) => cb(target))
  },
  /** A cold-start open, pulled once the renderer is ready — no push race. */
  consumePendingOpen: (): Promise<string | null> =>
    ipcRenderer.invoke('binder:consumePendingOpen'),

  /** Dev seam (WPT_DEV_OPEN) — preload a binder without clicking dialogs. */
  onDevOpen: (
    cb: (arg: {
      paths: string[]
      exportTo?: string
      seedMarks?: boolean
      preflight?: boolean
      reopen?: string
      place?: string
      openRecent?: boolean
    }) => void
  ): void => {
    devOpen = cb
    for (const arg of devOpenWaiting.splice(0)) cb(arg as Parameters<typeof cb>[0])
  },

  /**
   * Dev seam — tell main the binder finished loading (triggers WPT_DEV_SHOT).
   * Carries what actually loaded so the packaged smoke can tell a working
   * binder from an empty window; a failed import still reaches this line.
   */
  devRendered: (loaded: { pages: number; sources: number; exported?: string }): void =>
    ipcRenderer.send('dev:rendered', loaded),

  nativeEditorChoosePdf: (): Promise<{ sourceId: string; name: string } | null> =>
    ipcRenderer.invoke('nativeEditor:choosePdf'),
  /** `inDocument` opens the open document itself, so a change can go back into it. */
  nativeEditorOpenOriginal: (request: EditCopyOriginalRequest, inDocument = false): Promise<{ sourceId: string; name: string; pageIndex: number; sha256: string }> =>
    ipcRenderer.invoke('nativeEditor:openOriginal', request, inDocument),
  nativeEditorChooseImage: (sourceId: string): Promise<{ imageId: string; name: string; sha256: string } | null> =>
    ipcRenderer.invoke('nativeEditor:chooseImage', sourceId),
  nativeEditorInspect: (sourceId: string, pageIndex: number, expectedSha256?: string, scale?: number): Promise<NativeEditorInspectResult> =>
    ipcRenderer.invoke('nativeEditor:inspect', sourceId, pageIndex, expectedSha256, scale),
  nativeEditorInspectFonts: (sourceId: string, pageIndex: number, expectedSha256?: string) =>
    ipcRenderer.invoke('nativeEditor:inspectFonts', sourceId, pageIndex, expectedSha256),
  nativeEditorInspectAccessibility: (sourceId: string, expectedSha256?: string): Promise<NativeEditorAccessibilityReport> =>
    ipcRenderer.invoke('nativeEditor:inspectAccessibility', sourceId, expectedSha256),
  nativeEditorPreview: (sourceId: string, pageIndex: number, expectedSha256: string, operations: NativeEditorOperation[], scale?: number): Promise<NativeEditorPreviewReply> =>
    ipcRenderer.invoke('nativeEditor:preview', sourceId, pageIndex, expectedSha256, operations, scale),
  nativeEditorCancelPreview: (sourceId: string): Promise<{ cancelled: boolean }> =>
    ipcRenderer.invoke('nativeEditor:cancelPreview', sourceId),
  nativeEditorApply: (sourceId: string, pageIndex: number, expectedSha256: string, operations: NativeEditorOperation[], previewId: string, acknowledgeEvidenceImpact?: boolean, toDocument?: boolean): Promise<NativeEditorApplyResult | null> =>
    ipcRenderer.invoke('nativeEditor:apply', sourceId, pageIndex, expectedSha256, operations, previewId, acknowledgeEvidenceImpact, toDocument),
  nativeEditorContinueCopy: (sourceId: string, continueId: string): Promise<{ sourceId: string; name: string; sha256: string }> =>
    ipcRenderer.invoke('nativeEditor:continueCopy', sourceId, continueId),
  nativeEditorClose: (sourceId: string): Promise<void> =>
    ipcRenderer.invoke('nativeEditor:close', sourceId),
  nativeEditorHandoffList: (): Promise<import('../shared/native-editor').NativeEditorHandoffView[]> =>
    ipcRenderer.invoke('nativeEditor:handoffList'),
  nativeEditorHandoffResolve: (
    id: string,
    decision: 'approved' | 'rejected' | 'dismiss',
    note?: string,
    approvalDigest?: string,
    acknowledgeEvidenceImpact?: boolean
  ): Promise<{ ok: boolean; error?: string; output?: string; outputSha256?: string }> =>
    ipcRenderer.invoke('nativeEditor:handoffResolve', id, decision, note, approvalDigest, acknowledgeEvidenceImpact)
}

contextBridge.exposeInMainWorld('wpt', api)

export type WptApi = typeof api
