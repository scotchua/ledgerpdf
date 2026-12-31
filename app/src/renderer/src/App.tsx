import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { BookmarkPanel } from './components/BookmarkPanel'
import { CommentsPanel } from './components/CommentsPanel'
import { applyRepagination, createRepaginationTemplate, parseRepaginationTemplate,
  type RepaginationPreview, type RepaginationTemplate } from './repagination'
import { ReviewCenter, type ReviewTab } from './components/ReviewCenter'
import { ExceptionRegisterWorkspace } from './components/ExceptionRegisterWorkspace'
import { exceptionRegister } from './exception-register'
import { parseRegister, type ExceptionRegister } from '../../shared/exception-register'
import { BinderFindPanel } from './components/BinderFindPanel'
import { EditCopyWorkspace } from './components/EditCopyWorkspace'
import { NativeEditorWorkspace, type DocumentEdit } from './components/NativeEditor/NativeEditorWorkspace'
import { binderPageOriginal, openDocumentPage, reboundPageChoice } from './edit-copy-original'
import {
  appliedRecognitionCounts, documentFileName, firstSaveName, OCR_PROGRAM_MISSING, type SaveOverOriginalResult
} from '../../shared/document-edit'
import type { EditCopyOriginalRequest } from '../../shared/edit-copy'
import { NativeNoteWorkspace } from './components/NativeNoteWorkspace'
import { CommentReplyWorkspace } from './components/CommentReplyWorkspace'
import { commentReplyTarget, type CommentReplyTarget } from './comment-reply-target'
import { TextHighlightWorkspace } from './components/TextHighlightWorkspace'
import { nativeNotePage, type NativeNotePage } from './native-note-page'
import { ComparePagesWorkspace } from './components/ComparePagesWorkspace'
import { DocumentIntelligenceWorkspace } from './components/DocumentIntelligence/DocumentIntelligenceWorkspace'
import { DocumentProductionWorkspace } from './components/DocumentProductionWorkspace'
import { SplitPdfWorkspace } from './components/SplitPdfWorkspace'
import {
  appendCellsToSessionTape,
  createSessionTapeFromTableColumns,
  type ExtractedCellInput
} from './components/DocumentIntelligence/tape-bridge'
import type { DocumentIntelligenceClient } from '../../shared/document-intelligence/types'
import { PdfAccessibilityWorkspace } from './components/PdfAccessibilityWorkspace'
import { DocumentPropertiesWorkspace } from './components/DocumentPropertiesWorkspace'
import { FormCopyWorkspace } from './components/FormCopyWorkspace'
import { FormAuthorWorkspace } from './components/FormAuthorWorkspace'
import { createFormAuthorAdapter } from './form-author-adapter'
import { ExtractPagesWorkspace } from './components/ExtractPagesWorkspace'
import { CropPagesWorkspace } from './components/CropPagesWorkspace'
import { RedactionCopyWorkspace } from './components/RedactionCopyWorkspace'
import { binderFindHitKey, useBinderFind, type BinderFindHit } from './useBinderFind'
import { makeCommentsPlan, type BinderComment } from './useBinderComments'
import { resolveHandoffItem } from './handoff'
import { filingSections, recordReviewerFiling } from './review-filing'
import { SendOutPreflight, accessibleExportMeta } from './components/SendOutPreflight'
import {
  accessibleChoiceWithStructure,
  structureContextFor,
  type AccessibleExportChoice,
  type AccessibleStructureReport
} from './accessible-structure'
import './accessible-structure.css'
import { PrintPreflightWorkspace } from './components/PrintPreflightWorkspace'
import { PdfAExportWorkspace } from './components/PdfAExportWorkspace'
import { TextRedactionWorkspace } from './components/TextRedactionWorkspace'
import { CommentExchangeWorkspace } from './components/CommentExchangeWorkspace'
import { SignatureWorkspace } from './components/SignatureWorkspace'
import type { PrintExecuteResult, PrintPrepareResult } from '../../shared/print-preflight'
import { LocateOriginalDialog } from './components/LocateOriginalDialog'
import StampCopyDialog, { type StampCopyOptions } from './components/StampCopyDialog'
import TableExportDialog from './components/TableExportDialog'
import PdfCopyDialog, { type PdfCopyTool } from './components/PdfCopyDialog'
import { addFileError, plainError } from '../../shared/plain-errors'
import { commitRelocation, locatableSources, locateRefusalFor, locateRefusalMessage, relocateSource,
  settleCommittedRelocation, type LocatableSource, type LocateTicket } from './locate-original'
import type { BookmarkIndexPreview } from '../../shared/bookmark-index'
import type { RecipientPreviewSource } from './recipient-preview'
import { MarkInspector } from './components/MarkInspector'
import { ShapeInspector } from './components/ShapeInspector'
import { Keypad } from './components/Keypad'
import { TapeGrandTotal } from './components/TapeGrandTotal'
import { addCalculatorMemory, clearCalculatorMemory, recallCalculatorMemory,
  subtractCalculatorMemory, type CalculatorMemorySource } from './calculator-memory'
import {
  beginGesture, finishGesture, isLive, stepGesture,
  type HistoryStacks, type HistoryTransition, type TapeGesture
} from './tape-history'
import { evidenceOriginCurrent, resolveOriginFocus, type TapeEvidenceOrigin } from './tape-evidence-origin'
import { placementPercent, placeTapeOnce, type TapePlacementOutcome } from './tape-placement'
import { commitTapePaste, pasteOutcomeMessage, type TapePasteOutcome, type TapePastePreview } from './tape-paste'
import { commitTapeInsert, insertOutcomeMessage, type TapeInsertOutcome, type TapeInsertPreview } from './tape-insert'
import { FIND_TAPE_LINE_LIMIT, sourceWordContext, sourceWordPresent, verifiedFindFigure, type TapeSourceCandidate } from './printed-figures'
import { activeTapeKeyRoute, keypadButtonKeepsNativeKey, printedOperandMatchesOp, sourceHighlightForPage } from './tape-ui-routing'
import { StatusMenu } from './components/StatusMenu'
import { isChangedSourceStatus, isMissingSourceStatus, writeFailureStatus } from './write-status'
import { ColorMenu } from './components/ColorMenu'
import { ExportMenu } from './components/ExportMenu'
import { LegendMenu } from './components/LegendMenu'
import { markLocation, type MarkLocation } from './mark-navigation'
import { StampMenu, type StampLibraryImportPlan } from './components/StampMenu'
import { addGraphicStamp, ensureGraphicAsset, placedGraphic, removeGraphicStamp,
  type GraphicAsset, type GraphicStamp } from '../../shared/graphic-stamps'
import {
  addPaletteStamp, applyVerifiedStampLibraryImport, exportStampLibrary, parseStampLibrary, previewStampLibraryImport,
  type StampLibrary, type StampLibraryDecision
} from '../../shared/stamp-library'
import { ConnectorMenu } from './components/ConnectorMenu'
import { SaveMenu } from './components/SaveMenu'
import { PdfToolsMenu } from './components/PdfToolsMenu'
import { reviewCountDescription } from './review-count'
import { AGENT_ACCESS_TRIGGER_ATTRIBUTE, AgentAccessPanel } from './components/AgentAccessPanel'
import { AGENT_APPROVAL_CARD, AgentApprovalCard } from './components/AgentApprovalCard'
import { LIVE_PUSH_UNCONFIRMED, type AgentWriteMode, type LiveApprovalView } from '../../shared/live-approval'
import { SHORTCUTS_TRIGGER_ATTRIBUTE, ShortcutsDialog } from './components/ShortcutsDialog'
import {
  isBinderModalOpen,
  isPrintShortcut,
  isRedoShortcut,
  isShortcutsHelpKey,
  isUndoShortcut,
  resolvePageNavigationKey
} from './keyboard-shortcuts'
import { DELETE_KEY, MOD, SHIFT } from './key-labels'
import { PageView } from './components/PageView'
import { ThumbnailRail } from './components/ThumbnailRail'
import { previewFindTapeComparison, saveFindTapeComparison, type FindTapeComparisonPreview } from './find-tape-comparison'
import { MovePagesTo } from './components/MovePagesTo'
import { MARK_COLOR } from './components/MarkLayer'
import { forgetDoc } from './pdf'
import { commitHumanFootingDecision, followUpFootingException } from './footing-exceptions'
import { commitHumanSectionSignoff, liveSignoffChange } from './section-signoff'
import {
  MARK_SIZE_DEFAULT,
  addBookmark,
  addMark,
  endRun,
  beginRun,
  addSource,
  addShape,
  assignBookmarkPage,
  clearBookmarkPage,
  addStamp,
  addTape,
  compareTapeToStated,
  pushTapeEntry,
  agentCreatedItems,
  legendMarkdown,
  legendEntries,
  nextConnectorLabel,
  placeConnector,
  resolveConnectorPeer,
  setLegend,
  baseName,
  formatAmount,
  formatTapeAmount,
  tapeTotal,
  deletePages,
  movePages,
  newSession,
  nudgeBookmarkDepth,
  normalizeStamp,
  pageForSourceIndex,
  parseSession,
  parseAmount,
  recoverBinderAutosave,
  lineage,
  type Lineage,
  originalPagesKept,
  recoverOriginalAutosave,
  keepKnownPages,
  rebindToBinder,
  replacedPagesMessage,
  rotationTapeError,
  tapeFitError,
  tapeKeyPress,
  toTapeEntry,
  removeTapeEntry,
  updateTapeEntry,
  bookmarkSection,
  moveBookmarkSection,
  removeBookmark,
  removeMarks,
  clearPageStatus,
  isShapeKind,
  moveShape,
  removeShapes,
  removeStamp,
  record,
  removeTapes,
  revertRun,
  rotatePages,
  setBookmarkTitle,
  setPageStatus,
  statusCounts,
  statusDefs,
  statusOf,
  statusParts,
  numbering,
  formatBinderPageLabel,
  bookmarkIndexPlan,
  toExportSpec,
  toRecipientPreviewBinder,
  updateMark,
  updateShape,
  updateTape,
  isDragMeaningful,
  SHAPE_COLOR_NAMES,
  SHAPE_COLORS,
  SHAPE_WIDTH_DEFAULT,
  TAPE_SIZE_MAX,
  TAPE_SIZE_MIN,
  type Mark,
  type ProbeWire,
  type Shape,
  type ShapeColor,
  type StatusDef,
  type StatusParts,
  type TapeEntry,
  type TapeSource,
  type TapeOp,
  type Session,
  type SourceDoc,
  type ToolKind,
  replaceDocumentFiles,
  replaceSourceFile,
  repointSourceFile,
  sessionsReadFile,
  sourceOf,
  samePrintedOccurrence,
  tapeSourceIdentity,
  tapeSourceAvailable,
  type DocumentFileReplacement
} from './session'
import { footingPageRemoval, reviewSnapshot } from './review'
import {
  clampMarkSize,
  markSizePreferenceKey,
  preferredMarkSize,
  type MarkSizePreferences
} from './mark-preferences'

const REPAGINATION_TEMPLATES_KEY = 'ledgerpdf:repagination-templates:v1'

/**
 * How a legend page is recognised on rebuild. Must match the name main writes
 * in `binder:writeLegendDoc` — the renderer never learns that folder's path, so
 * the file name is the only handle it has.
 */
const LEGEND_DOC_PREFIX = 'Tickmark Legend'

/**
 * Tokens the toolbar already carries as their own button. A preset for one of
 * these defines its meaning; it must not also be added to the stamp list.
 */
const FIXED_TOOL_TOKENS = new Set(['F'])

/** "2h ago", "yesterday" — how long since, not a timestamp to decode. */
function whenShort(iso: string): string {
  const then = new Date(iso).getTime()
  if (Number.isNaN(then)) return ''
  const mins = Math.max(0, Math.round((Date.now() - then) / 60000))
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins}m ago`
  const hours = Math.round(mins / 60)
  if (hours < 24) return `${hours}h ago`
  const days = Math.round(hours / 24)
  if (days === 1) return 'yesterday'
  if (days < 30) return `${days}d ago`
  return new Date(then).toLocaleDateString()
}

function sourceMatches(source: SourceDoc, probe: ProbeWire): boolean {
  if (source.nPages !== probe.n_pages) return false
  const probed =
    probe.kind === 'image'
      ? 'image'
      : probe.kind === 'sheet'
        ? 'sheet'
        : probe.kind === 'document'
          ? 'document'
          : 'pdf'
  if (source.kind !== probed) return false
  if (!source.fingerprint) return true // Legacy session: establish identity on this open.
  return source.fingerprint.sha256 === probe.fingerprint?.sha256
}

/** Work a crash left beside a PDF that was never saved, ready to open. */
interface RecoveredOriginal { path: string; sha256: string; session: Session; notRestored?: string }

export default function App(): React.JSX.Element {
  const [session, setSession] = useState<Session>(newSession)
  const lastSources = useRef(session.sources)
  useLayoutEffect(() => {
    const currentSources = new Map(session.sources.map(source => [source.id, source]))
    for (const previous of lastSources.current) {
      const current = currentSources.get(previous.id)
      if (!current || current.path !== previous.path || current.kind !== previous.kind ||
          current.fingerprint?.sha256 !== previous.fingerprint?.sha256) forgetDoc(previous.id)
    }
    lastSources.current = session.sources
  }, [session.sources])
  /** The binder PDF being edited. The document itself, not a companion file. */
  const [binderPath, setBinderPath] = useState<string | null>(null)
  /** The document whose autosave this window wrote, so only that one is removed. */
  const autosavedBinder = useRef<string | null>(null)
  /**
   * Every file this document was ever made from. The undo history forgets after
   * 50 changes, and a page can be removed, but neither makes an original safe to
   * replace.
   */
  const madeFrom = useRef<Lineage>({})
  const remembering = (entry: Session): Session =>
    ({ ...entry, ...lineage(entry, { ...newSession(), ...madeFrom.current }, ...past.current, ...future.current) })
  /** The PDF this document was opened from, until it is saved over. Only a person's word replaces it. */
  const [openedOriginal, setOpenedOriginal] = useState<{ path: string; sha256: string; recovered?: true } | null>(null)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [currentId, setCurrentId] = useState<string | null>(null)
  const currentIdRef = useRef(currentId)
  currentIdRef.current = currentId
  const [status, setStatus] = useState('Add PDFs or images to start a binder.')
  const [busy, setBusy] = useState(false)
  const [pageCounts, setPageCounts] = useState(true)
  const pageCountsRef = useRef(pageCounts)
  pageCountsRef.current = pageCounts
  const [includeTapeVariance, setIncludeTapeVariance] = useState(true)
  const includeTapeVarianceRef = useRef(includeTapeVariance)
  includeTapeVarianceRef.current = includeTapeVariance
  const [repaginationTemplates, setRepaginationTemplates] = useState<RepaginationTemplate[]>(() => {
    try {
      const raw = JSON.parse(window.localStorage.getItem(REPAGINATION_TEMPLATES_KEY) ?? '[]') as unknown
      return Array.isArray(raw) ? raw.flatMap((item) => {
        const parsed = parseRepaginationTemplate(item)
        return 'template' in parsed ? [parsed.template] : []
      }) : []
    } catch { return [] }
  })
  const [sideW, setSideW] = useState(300)
  const [autoEditKey, setAutoEditKey] = useState<string | null>(null)
  const [armed, setArmed] = useState<{ kind: ToolKind; text?: string;
    graphic?: { stamp: GraphicStamp; asset: GraphicAsset } } | null>(null)
  /**
   * Keep the armed tool armed after each use, instead of disarming.
   *
   * The two tool families want OPPOSITE defaults, which is why this is two
   * pieces of state and not one:
   *
   * - Marks (tick, cross, lettered stamps) stay armed. Ticking down a column is
   *   the whole job; disarming after each one would be unusable.
   * - Shapes disarm after one. A drawn shape is usually adjusted next, and
   *   staying armed made every click meant to GRAB it draw another on top.
   *
   * One button showing only the shape half was the bug: turning "Keep tool" off
   * with the ✗ tool armed did nothing visible, because marks never consulted it.
   * The button now reads and writes whichever family is armed, so it always
   * describes the tool in your hand. The tape is exempt either way — it is a
   * mode you key into, not a stamp you repeat (see the note where it disarms).
   */
  const [keepMark, setKeepMark] = useState(true)
  const [keepDraw, setKeepDraw] = useState(false)
  /**
   * Which family the armed tool belongs to. The Keep tool button reads and
   * writes this one, so what it shows is always about the tool in your hand.
   * Null means nothing is armed, or the tape is — neither can be kept.
   */
  const lockFamily: 'mark' | 'draw' | null = !armed
    ? null
    : isShapeKind(armed.kind)
      ? 'draw'
      : armed.kind === 'tape'
        ? null
        : 'mark'
  const toolLock = lockFamily === 'draw' ? keepDraw : lockFamily === 'mark' ? keepMark : false
  const toggleToolLock = (): void => {
    if (lockFamily === 'draw') setKeepDraw((v) => !v)
    else if (lockFamily === 'mark') setKeepMark((v) => !v)
  }
  /**
   * The dev seam sets the lock BEFORE arming a tool, so it cannot go through
   * the armed family. It sets both, and asserts on both — driving the real
   * state rather than the value the button happens to be showing.
   */
  const setBothLocks = (v: boolean): void => {
    setKeepDraw(v)
    setKeepMark(v)
  }
  const [agentPanelOpen, setAgentPanelOpen] = useState(false)
  const [selectedMarkId, setSelectedMarkId] = useState<string | null>(null)
  const [connectorReturn, setConnectorReturn] = useState<{ document: string; from: string; to: string } | null>(null)
  const [markReveal, setMarkReveal] = useState<{ location: MarkLocation; seq: number } | null>(null)
  const [activeTapeId, setActiveTapeId] = useState<string | null>(null)
  const [tapeBuffer, setTapeBuffer] = useState('')
  const [tapeOp, setTapeOp] = useState<TapeOp>('+')
  const [keypadOpen, setKeypadOpen] = useState(true)
  const [sourceHighlight, setSourceHighlight] = useState<TapeSource | null>(null)
  const [sourceJumpSeq, setSourceJumpSeq] = useState(0)
  const sourceJumpRequest = useRef(0)
  const [backToTapeSeq, setBackToTapeSeq] = useState(0)
  const evidenceOrigin = useRef<TapeEvidenceOrigin | null>(null)
  const pendingOriginFocus = useRef<TapeEvidenceOrigin | null>(null)
  const latestSession = useRef(session)
  latestSession.current = session
  const [findOpen, setFindOpen] = useState(false)
  const [editCopyOpen, setEditCopyOpen] = useState(false)
  const [nativeEditorOpen, setNativeEditorOpen] = useState(false)
  /** The page a sticky-note copy was opened on, fixed at open so a later page change cannot retarget it. */
  const [noteCopyPage, setNoteCopyPage] = useState<NativeNotePage | null>(null)
  const noteCopyOpen = noteCopyPage !== null
  const [highlightCopyPage, setHighlightCopyPage] = useState<NativeNotePage | null>(null)
  const highlightCopyOpen = highlightCopyPage !== null
  /** The exact listed comment a reply copy was opened for, fixed at open so a later list refresh cannot retarget it. */
  const [replyCopyTarget, setReplyCopyTarget] = useState<CommentReplyTarget | null>(null)
  const replyCopyOpen = replyCopyTarget !== null
  const [compareOpen, setCompareOpen] = useState(false)
  const [docIntelOpen, setDocIntelOpen] = useState(false)
  const [productionOpen, setProductionOpen] = useState(false)
  const productionRestoreFocusRef = useRef<HTMLElement | null>(null)
  const [splitPdfOpen, setSplitPdfOpen] = useState(false)
  const splitPdfRestoreFocusRef = useRef<HTMLElement | null>(null)
  const [accessibilityOpen, setAccessibilityOpen] = useState(false)
  const [documentPropertiesOpen, setDocumentPropertiesOpen] = useState(false)
  const [formCopyShown, setFormCopyOpen] = useState(false)
  const [formAuthorShown, setFormAuthorOpen] = useState(false)
  // Both form workspaces share one exclusivity flag, so every existing guard covers the new one.
  const formCopyOpen = formCopyShown || formAuthorShown
  const formAuthorAdapter = useMemo(() => createFormAuthorAdapter(), [])
  const [extractOpen, setExtractOpen] = useState(false)
  const [extractMode, setExtractMode] = useState<'extract' | 'crop' | 'searchable' | 'redact' | 'binder-crop'>('extract')
  /** Pages the crop window was opened for. */
  const [cropIds, setCropIds] = useState<string[]>([])
  const [grandTotalOpen, setGrandTotalOpen] = useState(false)
  const [findQuery, setFindQuery] = useState('')
  const [findOcr, setFindOcr] = useState(false)
  const [findFocusSeq, setFindFocusSeq] = useState(0)
  const [findInvalidated, setFindInvalidated] = useState(false)
  const [findChecking, setFindChecking] = useState(false)
  const [findSelectedKey, setFindSelectedKey] = useState<string | null>(null)
  const [findTapeId, setFindTapeId] = useState('')
  const [findComparison, setFindComparison] = useState<{
    baseline: Session; revision: number; context: string; hitKey: string; tapeId: string
    source: TapeSource; result: FindTapeComparisonPreview
  } | null>(null)
  const [findCheckedTape, setFindCheckedTape] = useState<string | null>(null)
  const [findTapeNotice, setFindTapeNotice] = useState<string | {
    message: string; tape: string; line: number; source: TapeSource
  }>('')
  const [findHighlight, setFindHighlight] = useState<{ hit: BinderFindHit; contextKey: string } | null>(null)
  const [findJumpSeq, setFindJumpSeq] = useState(0)
  /** A native PDF comment chosen in the sidebar Comments panel; read-only and temporary. */
  const [commentHighlight, setCommentHighlight] = useState<{ comment: BinderComment; contextKey: string } | null>(null)
  const [commentJumpSeq, setCommentJumpSeq] = useState(0)
  const findTapeMessage = typeof findTapeNotice === 'string' ? findTapeNotice :
    samePrintedOccurrence(session.tapes?.find(t => t.id === findTapeNotice.tape)?.entries[findTapeNotice.line]?.source,
      findTapeNotice.source, session.pages) ? findTapeNotice.message : 'The tape changed. Select the figure again.'
  const findValidationSeq = useRef(0)
  const findReturnFocus = useRef<HTMLElement | null>(null)
  const cancelFindSelection = useCallback(() => {
    // Navigation is an explicit choice. An older single-page validation must
    // never arrive later and replace its page or selected figure.
    findValidationSeq.current += 1
    setFindComparison(null)
    setFindCheckedTape(null)
    setFindChecking(false)
    setFindSelectedKey(null)
    setFindHighlight(null)
  }, [])
  const showTapeSource = useCallback((target: TapeSource) => {
    // Keep every non-null highlight paired with a fresh navigation request.
    setSourceHighlight(target)
    setSourceJumpSeq((number) => number + 1)
  }, [])
  const displayedSourceHighlight = sourceHighlightForPage(sourceHighlight, currentId)
  const [markSizes, setMarkSizes] = useState<MarkSizePreferences>({})
  const [shapeColor, setShapeColor] = useState<ShapeColor>('red')
  const [selectedShapeId, setSelectedShapeId] = useState<string | null>(null)
  const [reviewOpen, setReviewOpen] = useState(false)
  const [registerSnapshot, setRegisterSnapshot] = useState<{
    plan: ExceptionRegister; key: string; revision: number; documentId: string
  } | null>(null)
  const [registerOpenError, setRegisterOpenError] = useState('')
  const [touchOutlineOpen, setTouchOutlineOpen] = useState(false)
  const [touchPagesOpen, setTouchPagesOpen] = useState(false)
  const [touchToolsOpen, setTouchToolsOpen] = useState(false)
  const [locateChoices, setLocateChoices] = useState<LocatableSource[] | null>(null)
  const [stampCopyOpen, setStampCopyOpen] = useState(false)
  const [tableExportOpen, setTableExportOpen] = useState(false)
  const [pdfCopyTool, setPdfCopyTool] = useState<PdfCopyTool | null>(null)
  const [shortcutsOpen, setShortcutsOpen] = useState(false)
  const locating = useRef(false)
  const [reviewTab, setReviewTab] = useState<ReviewTab>('attention')
  const [sendPreflightOpen, setSendPreflightOpen] = useState(false)
  const [accessibleExport, setAccessibleExport] = useState(false)
  const [accessibleTitle, setAccessibleTitle] = useState('')
  const [accessibleLang, setAccessibleLang] = useState('')
  // Checked headings/tables described in the open preflight. Never persisted; cleared whenever it opens or closes.
  const [accessibleStructure, setAccessibleStructure] = useState<AccessibleStructureReport>(null)
  const [printPreflight, setPrintPreflight] = useState<PrintPrepareResult | null>(null)
  const [printPreflightBusy, setPrintPreflightBusy] = useState(false)
  const [printPreflightResult, setPrintPreflightResult] = useState<PrintExecuteResult | null>(null)
  const [printPreflightError, setPrintPreflightError] = useState<string | null>(null)
  const [pdfAExportOpen, setPdfAExportOpen] = useState(false)
  const [textRedactionOpen, setTextRedactionOpen] = useState(false)
  const [commentExchangeOpen, setCommentExchangeOpen] = useState(false)
  const [signatureOpen, setSignatureOpen] = useState(false)
  const [confirmedSend, setConfirmedSend] = useState<symbol | null>(null)
  const [indexPreview, setIndexPreview] = useState<{ key: string; value: BookmarkIndexPreview } | null>(null)
  const [indexIncluded, setIndexIncluded] = useState(false)
  const [indexPreviewBusy, setIndexPreviewBusy] = useState(false)
  const [indexPreviewError, setIndexPreviewError] = useState<string | null>(null)
  const indexPreviewGeneration = useRef(0)
  const indexPlanState = useMemo(() => {
    if (!sendPreflightOpen) return null
    try {
      const plan = bookmarkIndexPlan(session, { pageCounts })
      return { plan, key: JSON.stringify(plan), error: null as string | null }
    } catch (error) {
      return { plan: null, key: '', error: plainError(error, 'Could not prepare the index plan.') }
    }
  }, [sendPreflightOpen, session, pageCounts])
  const indexPlanKey = indexPlanState?.key ?? ''
  const currentIndexPlanKey = useRef(indexPlanKey)
  currentIndexPlanKey.current = indexPlanKey
  const preflightOpenRef = useRef(sendPreflightOpen)
  preflightOpenRef.current = sendPreflightOpen
  const activeIndexPreview = indexPreview?.key === indexPlanKey ? indexPreview.value : null
  const clearIndexChoice = useCallback(() => {
    ++indexPreviewGeneration.current
    setIndexPreview(null)
    setIndexIncluded(false)
    setIndexPreviewBusy(false)
    setIndexPreviewError(null)
  }, [])
  useEffect(() => { clearIndexChoice() }, [indexPlanKey, clearIndexChoice])
  const previewBookmarkIndex = useCallback(async () => {
    if (!sendPreflightOpen || !indexPlanState?.plan || indexPreviewBusy) {
      if (indexPlanState?.error) setIndexPreviewError(indexPlanState.error)
      return
    }
    const run = ++indexPreviewGeneration.current
    const key = indexPlanState.key
    setIndexPreview(null); setIndexIncluded(false); setIndexPreviewError(null); setIndexPreviewBusy(true)
    try {
      const value = await window.wpt.bookmarkIndexPreview(indexPlanState.plan)
      if (run === indexPreviewGeneration.current && currentIndexPlanKey.current === key && preflightOpenRef.current)
        setIndexPreview({ key, value })
    } catch (error) {
      if (run === indexPreviewGeneration.current && currentIndexPlanKey.current === key && preflightOpenRef.current)
        setIndexPreviewError(plainError(error, 'Could not preview this index.'))
    } finally {
      if (run === indexPreviewGeneration.current) setIndexPreviewBusy(false)
    }
  }, [sendPreflightOpen, indexPlanState, indexPreviewBusy])
  // One frozen choice for the page preview. Any change to the binder, the page
  // count or variance options, or the index decision makes a new object, which
  // discards whatever the preview was showing. Nothing is built until asked.
  const recipientPreviewSource = useMemo<RecipientPreviewSource | null>(() => {
    if (!sendPreflightOpen || session.pages.length === 0) return null
    const reviewedIndex = indexIncluded ? activeIndexPreview : null
    return {
      binderPages: session.pages.length,
      indexPages: reviewedIndex?.index_page_count ?? 0,
      currentPage: () => {
        const live = liveRefs.current
        return live.session.pages.findIndex((page) => page.id === live.currentId) + 1 || 1
      },
      buildBinder: () => toRecipientPreviewBinder(session, {
        pageCounts,
        includeVariance: includeTapeVariance,
        ...(reviewedIndex ? { bookmarkIndexPreviewId: reviewedIndex.preview_id } : {})
      })
    }
  }, [sendPreflightOpen, session, pageCounts, includeTapeVariance, indexIncluded, activeIndexPreview])
  const [liveOn, setLiveOn] = useState(false)
  /** Main owns both: this window shows them and asks, and main decides. */
  const [agentWriteMode, setAgentWriteMode] = useState<AgentWriteMode>('direct')
  const [approvals, setApprovals] = useState<LiveApprovalView>({ current: null, waiting: 0 })
  /**
   * The initials question, open.
   *
   * `mark` is the mark that triggered it, held so it can land attributed the
   * moment the answer arrives — or null when the question was asked on its own,
   * by clicking the initials button in the palette before any mark exists.
   */
  const [initialsPrompt, setInitialsPrompt] = useState<{
    mark: { pageId: string; nx: number; ny: number } | null
  } | null>(null)
  const [initialsDraft, setInitialsDraft] = useState('')
  /**
   * The preparer's initials as stored for this MACHINE, not this binder.
   *
   * The session keeps its own copy so attribution travels inside the file, but
   * the person does not change between binders. Without this, every new binder
   * re-asked and the palette's initials button went back to a dead dash.
   */
  const [preparerInitials, setPreparerInitials] = useState('')
  const initialsInput = useRef<HTMLInputElement | null>(null)
  const [recents, setRecents] = useState<
    Array<{ path: string; name: string; at: string; pages?: number; present?: boolean }>
  >([])
  const shapeArmed = !!armed && isShapeKind(armed.kind)
  const activeTape = useMemo(
    () => (session.tapes ?? []).find((t) => t.id === activeTapeId) ?? null,
    [session.tapes, activeTapeId]
  )
  useEffect(() => {
    if (!sourceHighlight) return
    const holdsHighlight = (source?: TapeSource): boolean => source?.page === sourceHighlight.page &&
      source.text === sourceHighlight.text && samePrintedOccurrence(source, sourceHighlight, session.pages)
    const stillLinked = (session.tapes ?? []).some((tape) =>
      holdsHighlight(tape.footing?.statedSource) || tape.entries.some((entry) => holdsHighlight(entry.source)))
    if (!displayedSourceHighlight || !stillLinked || !tapeSourceAvailable(session, sourceHighlight)) setSourceHighlight(null)
  }, [session, sourceHighlight, displayedSourceHighlight])
  // Explicit Back only: return focus to the exact control that opened the
  // evidence. The card or tape slot may mount a frame later, so retry briefly;
  // a newer jump/back clears the pending origin and ends the retries.
  useEffect(() => {
    const origin = pendingOriginFocus.current
    if (!backToTapeSeq || !origin) return
    let frame = 0
    let tries = 0
    const attempt = (): void => {
      if (pendingOriginFocus.current !== origin) return
      const { stale, control } = resolveOriginFocus(
        latestSession.current.tapes, origin, document.querySelectorAll<HTMLElement>('[data-origin-tape]'))
      if (stale) {
        pendingOriginFocus.current = null
        return
      }
      if (control) {
        pendingOriginFocus.current = null
        if (control.closest('.keypad')) {
          control.focus()
          control.scrollIntoView({ block: 'nearest', inline: 'nearest' })
        } else control.focus({ preventScroll: true })
        return
      }
      if (++tries < 12) frame = requestAnimationFrame(attempt)
      else pendingOriginFocus.current = null
    }
    frame = requestAnimationFrame(attempt)
    return () => cancelAnimationFrame(frame)
  }, [backToTapeSeq])
  // The binder's own attribution wins; the machine's stored initials are the
  // default a fresh session starts from. Falling back here is what keeps the
  // palette's initials button live on a new binder instead of a dead dash.
  const reviewerInitials = (session.reviewer ?? '').trim() || preparerInitials
  const stamps = session.stamps ?? []
  const past = useRef<Session[]>([])
  const future = useRef<Session[]>([])
  /** The open tape caption or drag, if any. Every other commit closes it. */
  const tapeGesture = useRef<TapeGesture | null>(null)
  const lastSaved = useRef(JSON.stringify(newSession()))
  const saving = useRef(false)
  const opening = useRef(false)
  // Save As changes the destination. Pages and Undo still read the original
  // binder's working PDF until the whole document is replaced.
  const workingSourceOwner = useRef<string | null>(null)

  useEffect(() => {
    try { window.localStorage.setItem(REPAGINATION_TEMPLATES_KEY, JSON.stringify(repaginationTemplates)) }
    catch { setStatus('Bookmark template could not be saved on this computer.') }
  }, [repaginationTemplates])

  const pages = session.pages
  /** Annotations an agent placed, so the status bar can say so on open. */
  const aiCount = agentCreatedItems(session)
  const review = useMemo(() => reviewSnapshot(session), [session])
  const openReviewCount = review.active.length + review.handoffPending.length + review.footingExceptions.length
  const serializedSession = useMemo(() => JSON.stringify(session), [session])
  /** Monotonic guard against a stale agent replacing newer user/agent work. */
  const liveRevision = useRef(0)
  /**
   * Identity of the binder in this window, separate from its path. Two fresh
   * binders can both be unsaved, and Save As changes a path without changing
   * the document. A live MCP process uses this boundary to start a new run
   * when the person actually replaces the binder.
   */
  const liveDocumentId = useRef(crypto.randomUUID())
  /**
   * Locate original's commit boundary. `locateTicket` is owned by
   * `locateOriginal`, which sets it before a synchronous commit and clears it
   * after. This layout effect is the only other writer, and the only place that
   * rewrites the undo and redo stacks for a locate: it runs once per committed
   * session, sees the state React really committed, and consumes the ticket
   * only when that state is this ticket's relocation. The queued updater itself
   * stays pure, so a replay or a refusal can never touch history.
   */
  const locateTicket = useRef<LocateTicket | null>(null)
  /** Set by the commit effect when a locate really committed; read by its owner. */
  const locateSettled = useRef<LocateTicket | null>(null)
  const locateCommitted = useRef(session)
  useLayoutEffect(() => {
    const committedBefore = locateCommitted.current
    locateCommitted.current = session
    const ticket = locateTicket.current
    if (!ticket) return
    const settled = settleCommittedRelocation(committedBefore, session, ticket, liveDocumentId.current,
      { past: past.current, future: future.current })
    if (!settled) return
    locateTicket.current = null
    tapeGesture.current = null
    past.current = settled.past
    future.current = settled.future
    locateSettled.current = ticket
  }, [session])
  const { state: findState, searchable: findSearchable, unsearchable: findUnsearchable,
    imageNeedsOcr: findImageNeedsOcr, snapshotKey: findSnapshotKey, stop: stopFind } = useBinderFind(session, binderPath, liveDocumentId.current,
    findOpen && !findInvalidated, findQuery, findOcr)
  const findContextKey = `${findSnapshotKey}\u0000${findQuery.trim()}\u0000${findOcr}\u0000${findOpen}\u0000${findInvalidated}`
  const latestFindContext = useRef(findContextKey)
  latestFindContext.current = findContextKey
  const displayedFindHighlight = findOpen && !findInvalidated && findHighlight?.contextKey === findContextKey &&
    findHighlight.hit.pageId === currentId && findState.hits.some((hit) => binderFindHitKey(hit) === binderFindHitKey(findHighlight.hit))
      ? findHighlight.hit : null
  useEffect(() => {
    findValidationSeq.current += 1
    setFindTapeNotice('')
    setFindChecking(false)
    setFindSelectedKey(null)
    setFindHighlight(null)
  }, [findSnapshotKey, findQuery, findOcr, findOpen, findInvalidated])
  // Native PDF comments: the listing is keyed by the binder's pages, order, rotation and source
  // revisions, so a reorder, rotation or changed source discards any location indicator.
  const commentsPlan = useMemo(() => makeCommentsPlan(session, binderPath, liveDocumentId.current),
    [session.pages, session.sources, binderPath])
  const commentsContextKey = commentsPlan.key
  const displayedCommentHighlight = commentHighlight?.contextKey === commentsContextKey &&
    commentHighlight.comment.pageId === currentId ? commentHighlight.comment : null
  useEffect(() => { setCommentHighlight(null) }, [commentsContextKey])
  useEffect(() => {
    if (commentHighlight && commentHighlight.comment.pageId !== currentId) setCommentHighlight(null)
  }, [commentHighlight, currentId])
  // The indicator is temporary: it also ends on its own.
  useEffect(() => {
    if (!commentHighlight) return
    const timer = window.setTimeout(() => setCommentHighlight(null), 10_000)
    return () => window.clearTimeout(timer)
  }, [commentHighlight])
  const revealComment = useCallback((comment: BinderComment) => {
    // Navigation only: no mark, binder, undo or audit state is touched.
    cancelFindSelection()
    sourceJumpRequest.current += 1
    setSourceHighlight(null)
    setCurrentId(comment.pageId)
    setSelected(new Set([comment.pageId]))
    setCommentHighlight({ comment, contextKey: commentsContextKey })
    setCommentJumpSeq((number) => number + 1)
  }, [cancelFindSelection, commentsContextKey])
  const clearCommentHighlight = useCallback(() => setCommentHighlight(null), [])
  const liveRevisionSession = useRef(serializedSession)
  if (liveRevisionSession.current !== serializedSession) {
    liveRevisionSession.current = serializedSession
    liveRevision.current += 1
  }
  const dirty = serializedSession !== lastSaved.current
  const current = useMemo(
    () => pages.find((p) => p.id === currentId) ?? pages[0] ?? null,
    [pages, currentId]
  )

  /** The binder's own name, so sessions and exports sit together in a folder. */
  const binderStem = useMemo(
    () => (session.sources[0]?.name ?? 'binder').replace(/\.[^.]+$/, ''),
    [session.sources]
  )


  // The main process owns the native close prompt. Keep it informed without
  // exposing any session contents beyond the renderer/main boundary.
  const [unsavedWorkspaces, setUnsavedWorkspaces] = useState<Record<string, boolean>>({})
  const workspaceDirty = Object.values(unsavedWorkspaces).some(Boolean)
  const reportWorkspaceUnsaved = useMemo(() => {
    const report = (workspace: string) => (unsaved: boolean): void => {
      setUnsavedWorkspaces(previous => Boolean(previous[workspace]) === unsaved
        ? previous : { ...previous, [workspace]: unsaved })
    }
    return {
      redaction: report('redaction'), formCopy: report('formCopy'),
      formAuthor: report('formAuthor'), tables: report('tables'), nativeEditor: report('nativeEditor'),
      editCopy: report('editCopy')
    }
  }, [])
  useLayoutEffect(() => {
    window.wpt.setDirty(dirty, workspaceDirty)
  }, [dirty, workspaceDirty])

  /** Every mutation goes through here so undo/redo is never bypassed. */
  const apply = useCallback((next: Session, note?: string) => {
    setSession((prev) => {
      tapeGesture.current = null
      past.current = [...past.current.slice(-49), prev]
      future.current = []
      return next
    })
    if (note) setStatus(note)
  }, [])

  /**
   * Like `apply`, but the mutation runs against the session React holds at
   * commit time instead of this render's closure.
   *
   * Any path that AWAITS between reading `session` and applying is a lost-
   * update window: an agent push landing during the await was silently
   * replaced by a next-state computed from the pre-push world — the agent was
   * told ok, its marks and journal entries vanished, and only ⌘Z knew.
   * The agent side has a revision guard for the mirror-image race; this is
   * the same care in the other direction. Synchronous click handlers can keep
   * using `apply` — React flushes discrete events before a push can land.
   */
  const applyWith = useCallback((mutate: (prev: Session) => Session, note?: string) => {
    setSession((prev) => {
      const next = mutate(prev)
      if (next === prev) return prev
      tapeGesture.current = null
      past.current = [...past.current.slice(-49), prev]
      future.current = []
      return next
    })
    if (note) setStatus(note)
  }, [])

  // Inspector keystrokes are durable immediately but share one undo entry.
  // A different mutation breaks the group, including an intervening agent edit.
  const inspectorHistory = useRef<{ group: symbol; before: Session; after: Session } | null>(null)
  const applyInspector = useCallback((mutate: (prev: Session) => Session, group?: symbol, cancel = false) => {
    setSession((prev) => {
      const prior = inspectorHistory.current
      const continuing = group !== undefined && prior?.group === group && prior.after === prev
      if (cancel && continuing) {
        tapeGesture.current = null
        past.current.pop()
        inspectorHistory.current = null
        return prior.before
      }
      const next = mutate(prev)
      if (next === prev) return prev
      tapeGesture.current = null
      const before = continuing ? prior.before : prev
      if (!continuing) past.current = [...past.current.slice(-49), prev]
      future.current = []
      inspectorHistory.current = group ? { group, before, after: next } : null
      return next
    })
    setStatus('Annotation updated.')
  }, [])

  const undo = useCallback(() => {
    const prev = past.current.pop()
    if (!prev) return setStatus('Nothing to undo.')
    setSession((cur) => {
      tapeGesture.current = null
      future.current = [...future.current, cur]
      return prev
    })
    setStatus('Undo.')
  }, [])

  const redo = useCallback(() => {
    const next = future.current.pop()
    if (!next) return setStatus('Nothing to redo.')
    setSession((cur) => {
      tapeGesture.current = null
      past.current = [...past.current, cur]
      return next
    })
    setStatus('Redo.')
  }, [])

  /**
   * Undo an agent run from the UI. Goes through `apply` like every other
   * mutation, so the revert itself is on the undo stack — a reviewer who
   * removes the AI's work and changes their mind is not stranded.
   */
  const revertAgentRun = useCallback(
    (run: string) => {
      const res = revertRun(session, run)
      const note =
        `Removed ${res.removed} annotation(s) the AI added.` +
        (res.reversed ? ` Reversed ${res.reversed} page move or rotation change(s).` : '') +
        (res.structural.length
          ? ` ${res.structural.length} structural change(s) could not be undone.`
          : '') +
        (res.retired
          ? ` ${res.retired} page move or rotation change(s) left alone after an earlier undo.`
          : '')
      apply(res.session, note)
    },
    [session, apply]
  )

  /**
   * Live agent access. An agent asks for the binder and hands changes back;
   * both go through the same state a person's clicks do.
   *
   * Read through a ref so this subscribes once — resubscribing on every session
   * change would drop requests already in flight.
   */
  const openRef = useRef<(target?: string) => Promise<true | void>>(async () => {})
  const liveRefs = useRef({
    session,
    binderPath,
    apply,
    currentId,
    revision: liveRevision.current,
    documentId: liveDocumentId.current
  })
  liveRefs.current = {
    session,
    binderPath,
    apply,
    currentId,
    revision: liveRevision.current,
    documentId: liveDocumentId.current
  }
  // A change waiting for approval was prepared against the binder as it was.
  // Tell main the moment it moves on, so the person is never asked to approve
  // something that would no longer mean what it says.
  useEffect(() => {
    window.wpt.liveBinderChanged(liveRevision.current, liveDocumentId.current)
  }, [serializedSession, binderPath])
  const decideApproval = useCallback(async (id: string, decision: 'approve' | 'reject') => {
    const result = await window.wpt.decideLiveApproval(id, decision)
    setStatus(
      result.error === LIVE_PUSH_UNCONFIRMED
        ? 'The binder was slow to answer, so the agent change may or may not be in it. Check the page before going on.'
        : !result.ok
        ? `The agent change was not applied. ${plainError(result.error, 'Ask the agent to try again.')}`
        : decision === 'approve'
          ? 'Approved. The agent change is in the binder.'
          : 'Rejected. The binder was not changed.'
    )
  }, [])
  /**
   * Compare-and-set store for a person's footing decision. The decision is computed
   * once from the live session; the updater only swaps `base` for `next` and has no
   * side effects. History is recorded after the write is confirmed to have landed,
   * so a binder that moved in between is reported as refused instead of resolved.
   */
  const footingStore = useMemo(() => ({
    read: () => liveRefs.current.session,
    commit: (base: Session, next: Session): boolean => {
      flushSync(() => setSession((prev) => (prev === base ? next : prev)))
      if (liveRefs.current.session !== next) return false
      tapeGesture.current = null
      past.current = [...past.current.slice(-49), base]
      future.current = []
      return true
    }
  }), [])
  /**
   * When the person last touched the app, for follow-the-agent. A live agent's
   * change carries the page it acted on, and the view follows it there — that
   * is what "watch it work" means on a 53-page binder where the action is
   * otherwise off-screen. But the view is the REVIEWER's: any input (click,
   * scroll, keys) suppresses following long enough that the page can never be
   * yanked out from under someone mid-read. Idle again = watching again.
   */
  const FOLLOW_IDLE_MS = 8000
  const lastUserInput = useRef(0)
  /**
   * The page a follow JUMPED to, until the column gets there.
   *
   * `currentId` has two writers — navigation, and the scroll tracker reporting
   * what the reader is looking at — and they fought. Every fix in PageView so
   * far has been a different way of stopping the tracker from firing during a
   * programmatic scroll, and each one closed a real hole while leaving the
   * shape of the bug intact: a scroll event that slips through outranks the
   * navigation that caused it, and the view snaps back.
   *
   * So state the precedence instead of policing the timing. While a follow is
   * in flight, a scroll-derived page that DISAGREES with it is the tracker
   * reading a column mid-move, and is ignored. Two things clear the pin, and
   * both mean the disagreement is genuine: arriving, and the reader touching
   * the app — the same signal that suppresses following in the first place.
   */
  const navIntent = useRef<string | null>(null)
  useEffect(() => {
    const bump = (): void => {
      lastUserInput.current = Date.now()
    }
    for (const ev of ['pointerdown', 'keydown', 'wheel'] as const) {
      document.addEventListener(ev, bump, true)
    }
    return () => {
      for (const ev of ['pointerdown', 'keydown', 'wheel'] as const) {
        document.removeEventListener(ev, bump, true)
      }
    }
  }, [])
  useEffect(() => {
    // Refreshed whenever the binder is put down, so the list is current the
    // moment it is visible again.
    void window.wpt.recentBinders().then(setRecents)
    void window.wpt.preparerInitials().then(setPreparerInitials)
    void window.wpt.markSizes().then((stored) => setMarkSizes((current) => ({ ...stored, ...current })))
    // Opened from Finder while already running: pushed to this listener.
    window.wpt.onOpenPath((target) => void openRef.current(target))
    // Opened from Finder on a COLD start: the path was waiting before this
    // listener existed, so PULL it now rather than hoping a push arrived after
    // we subscribed. This is the fix for a double-click showing the file picker.
    void window.wpt.consumePendingOpen().then((target) => {
      if (target) void openRef.current(target)
    })
    const applyLiveState = (state: { on: boolean; socketPath?: string }): void => {
      setLiveOn(state.on)
      if (import.meta.env.DEV) console.info(`[live-indicator] ${state.on ? 'on' : 'off'}`)
    }
    // Subscribe first, then pull. The event covers future transitions and the
    // pull covers broadcasts sent before this renderer existed — especially a
    // new macOS window after ⌘W while the live socket stayed open.
    window.wpt.onLiveState(applyLiveState)
    void window.wpt.getLive().then(applyLiveState)
    window.wpt.onLiveApprovals((view) => {
      setApprovals(view)
      if (view.notice) setStatus(view.notice)
    })
    void window.wpt.liveApprovals().then(setApprovals)
    void window.wpt.agentWriteMode().then(setAgentWriteMode)
    window.wpt.onLiveRequest((req) => {
      if (req.kind === 'pull') {
        window.wpt.liveReply(req.id, {
          session: liveRefs.current.session,
          path: liveRefs.current.binderPath,
          documentId: liveRefs.current.documentId,
          // What the person is actually looking at, so "why did you flag this
          // one?" resolves without them reading a page id off the screen.
          currentPage: liveRefs.current.currentId,
          revision: liveRefs.current.revision
        })
        return
      }
      if (
        typeof req.expectedRevision !== 'number' ||
        req.expectedRevision !== liveRefs.current.revision
      ) {
        window.wpt.liveReply(req.id, {
          ok: false,
          error:
            typeof req.expectedRevision !== 'number'
              ? 'This agent connection is outdated. Restart the agent, then retry.'
              : 'The binder changed after the agent read it. Its stale change was refused; retry against the current binder.'
        })
        return
      }
      if (req.deadline && Date.now() > req.deadline) {
        window.wpt.liveReply(req.id, { ok: false, error: 'The binder window was busy too long, so this change was refused. Nothing was applied.' })
        return
      }
      // Approved for one binder. Another opened since is not the one they meant,
      // even in the instant before its own revision moves.
      if (req.expectedDocumentId && req.expectedDocumentId !== liveRefs.current.documentId) {
        window.wpt.liveReply(req.id, {
          ok: false,
          error: 'A different binder is open now, so the approved change was refused. Read this binder before trying again.'
        })
        return
      }
      // `apply`, not setSession: an agent's change lands on the undo stack and
      // autosaves exactly like a click, so a person can take it back with the
      // undo they already know and never sees a change they cannot reverse.
      // endRun strips any run id the server let through: if activeRun survives
      // into this session, stamp() marks the person's own work as the
      // agent's, and reverting the run deletes it.
      // Section sign-offs are a person's signature. An agent update, however
      // current, must carry them through exactly; it can neither add nor erase one.
      const signoffRefusal = liveSignoffChange(liveRefs.current.session, req.payload)
      if (signoffRefusal) {
        window.wpt.liveReply(req.id, { ok: false, error: signoffRefusal })
        return
      }
      const pushed = endRun(req.payload as Session)
      // Close the race before React renders the pushed state. A second agent
      // holding the same prior revision must fail even if its IPC event arrives
      // in this narrow gap.
      liveRevision.current += 1
      liveRefs.current.revision = liveRevision.current
      // Rendered before the reply: an agent that reads again the moment it hears
      // "ok" must get this binder at its settled revision, not the old one at a
      // revision about to move, which would make its next change look stale.
      flushSync(() => liveRefs.current.apply(pushed, 'The agent changed this binder.'))
      // A pin outlives its page if the agent's NEXT change deletes it. Only
      // arrival or real input clears one, and arrival is impossible once the
      // page is gone — so a pin on a deleted page would mute the scroll
      // tracker for the rest of the session, with nothing on screen to explain
      // why the page number stopped moving.
      if (navIntent.current && !pushed.pages.some((p) => p.id === navIntent.current)) {
        navIntent.current = null
      }
      if (
        req.focus &&
        pushed.pages.some((p) => p.id === req.focus) &&
        Date.now() - lastUserInput.current > FOLLOW_IDLE_MS
      ) {
        if (import.meta.env.DEV) console.info(`[live-follow] following ${req.focus}`)
        navIntent.current = req.focus
        cancelFindSelection()
        setCurrentId(req.focus)
      } else if (req.focus) {
        if (import.meta.env.DEV) {
          console.info(
            `[live-follow] suppressed ${req.focus}; present=${pushed.pages.some((p) => p.id === req.focus)} idleMs=${Date.now() - lastUserInput.current}`
          )
        }
      }
      // Before the reply, so main refuses what this change made stale before it
      // can offer the next one for approval.
      window.wpt.liveBinderChanged(liveRevision.current, liveDocumentId.current)
      window.wpt.liveReply(req.id, { ok: true })
    })
    // Register the request listener first. Main queues any request that arrived
    // during mount and sends it only after this signal.
    window.wpt.liveReady()
  }, [])

  /**
   * Follow a link the source PDF already carried.
   *
   * A link's destination is a page in its SOURCE document, which is not a binder
   * page — the binder reorders, drops and interleaves. So the destination is
   * resolved through the session: find the page carrying that source at that
   * index. Jumping to the raw index would land on whatever now sits there, which
   * is worse than not moving, because it looks like it worked.
   *
   * A target that is not in this binder (the page was deleted, or never
   * imported) says so instead of moving. Silence would read as a broken link.
   */
  const followLink = useCallback(
    (sourceId: string, toIndex: number) => {
      const target = pageForSourceIndex(session, sourceId, toIndex)
      if (!target) {
        const name = session.sources.find((s) => s.id === sourceId)?.name ?? 'that document'
        setStatus(
          `That link points at page ${toIndex + 1} of ${name}, which is not in this binder.`
        )
        return
      }
      cancelFindSelection()
      setCurrentId(target.id)
      setSelectedMarkId(null)
      setSelectedShapeId(null)
      setStatus(`Followed a link to binder page ${session.pages.indexOf(target) + 1}.`)
    },
    [session, cancelFindSelection]
  )

  /**
   * The scroll tracker's report, weighed against a follow still in flight.
   * See `navIntent`. Everything else that moves the view is a user action, so
   * `lastUserInput` was just bumped and the pin — if any — clears here at once.
   */
  const onScrolledToPage = useCallback((id: string): boolean => {
    // Same-page panning and zooming do not choose a different Find target.
    if (id === currentIdRef.current) {
      if (navIntent.current === id) navIntent.current = null
      return false
    }
    const pinned = navIntent.current
    if (pinned && id !== pinned && Date.now() - lastUserInput.current > FOLLOW_IDLE_MS) return false
    navIntent.current = null
    cancelFindSelection()
    setCurrentId(id)
    return true
  }, [cancelFindSelection])

  // ------------------------------------------------------------------ import

  /** Offer what a crash left beside a PDF that is being opened. Null means there is nothing to restore. */
  const recoverOriginal = useCallback(async (probe: ProbeWire): Promise<RecoveredOriginal | 'cancel' | null> => {
    const fresh = addSource(newSession(), probe)
    if (fresh.sources[0]?.kind !== 'pdf') return null
    const opened = await window.wpt.openOriginal(probe.path).catch(() => null)
    if (!opened || opened.pendingAutosave === undefined) return null
    const recovery = opened.sha256 === probe.fingerprint?.sha256
      ? recoverOriginalAutosave(opened.pendingAutosave, fresh) : { error: 'the PDF changed after that work was done' }
    const choice = await window.wpt.chooseAutosave(probe.path, 'savedAt' in recovery ? recovery.savedAt : undefined,
      !('error' in recovery), 'error' in recovery ? undefined : recovery.notRestored)
    if (choice === 'cancel') return 'cancel'
    if (choice === 'recover' && !('error' in recovery)) {
      return { path: probe.path, sha256: opened.sha256, session: recovery.session, notRestored: recovery.notRestored }
    }
    await window.wpt.discardBinderAutosave(probe.path).catch(() => {})
    return null
  }, [])
  /** Bring that work back as the open document. It stays unsaved until the person saves it. */
  const recoveredNote = (crash: RecoveredOriginal): string =>
    `Recovered unsaved changes in ${baseName(crash.path)}. Review them, then Save.` +
    (crash.notRestored ? ` Not recovered: ${crash.notRestored}.` : '')
  const keepRecovered = (crash: RecoveredOriginal): void => {
    setOpenedOriginal({ path: crash.path, sha256: crash.sha256, recovered: true })
    autosavedBinder.current = crash.path
    // From here on it is this window's work, so choosing Discard right away discards it.
    void window.wpt.autosaveBinder(crash.path, remembering(crash.session)).catch(() => {})
  }

  const importPaths = useCallback(
    async (paths: string[]): Promise<Session | null> => {
      if (paths.length === 0) return null
      setBusy(true)
      try {
        const probes: ProbeWire[] = []
        const failed: string[] = []
        // What the engine had to guess or truncate. A file that imported but
        // not exactly as written is not a failure and must not be reported as
        // one — but it cannot pass in silence either, which is what happened
        // until now: the engine filled this in and nothing read it.
        const caveats: string[] = []
        for (const p of paths) {
          const res = await window.wpt.probe(p)
          if (res.ok && res.probe) {
            const probe = res.probe as ProbeWire
            probes.push(probe)
            for (const w of probe.warnings ?? []) caveats.push(`${baseName(p)} — ${w}`)
            for (const w of probe.sheet?.warnings ?? []) caveats.push(w)
          } else {
            failed.push(`${baseName(p)}: ${addFileError(res.error)}`)
          }
        }
        let preview: Session | null = null
        if (probes.length) {
          // The probes above took real time — an agent may have pushed while
          // the engine read the files. Fold the imports into whatever session
          // is CURRENT, never the one this closure was rendered with.
          const empty = !binderPath && !liveRefs.current.session.pages.length
          if (empty && probes.length === 1) {
            const documentId = liveDocumentId.current
            const crash = await recoverOriginal(probes[0])
            if (crash === 'cancel') {
              setStatus('Open cancelled. The unsaved recovery file was preserved.')
              return null
            }
            if (crash && documentId === liveDocumentId.current && !liveRefs.current.session.pages.length) {
              adoptSession(crash.session, null, recoveredNote(crash), false)
              keepRecovered(crash)
              return crash.session
            }
          }
          applyWith((prev) => probes.reduce(addSource, prev), `Added ${probes.length} file(s).`)
          // One PDF dropped on an empty window is that PDF being opened.
          const [only] = probes
          const sha256 = only.fingerprint?.sha256
          if (empty && probes.length === 1 && sha256 && addSource(newSession(), only).sources[0]?.kind === 'pdf') {
            setOpenedOriginal({ path: only.path, sha256 })
          }
          // The closure-based preview serves only the return value and the
          // first-page fallback; the committed state above is the truth.
          preview = probes.reduce(addSource, session)
          cancelFindSelection()
          setCurrentId((cur) => cur ?? preview!.pages[0]?.id ?? null)
        }
        // Failures first: not adding a file at all is the bigger news.
        if (failed.length) setStatus(`Could not add — ${failed.join('; ')}`)
        else if (caveats.length) setStatus(caveats.join(' · '))
        return preview
      } finally {
        setBusy(false)
      }
    },
    [session, binderPath, applyWith, cancelFindSelection, recoverOriginal]
  )

  const addViaDialog = useCallback(async () => {
    const paths = await window.wpt.openPdfs()
    await importPaths(paths)
  }, [importPaths])

  /**
   * The tickmark legend, as a real page at the front of the binder.
   *
   * Deliberately a normal typeset page rather than something conjured during
   * export: the export path is the highest-risk code in the project, and a
   * legend has no business touching it. As a page it is also visible, movable
   * and deletable — a reviewer who wants it at the back can drag it there.
   *
   * Rebuilding replaces the previous one instead of stacking a second, and the
   * whole thing lands as ONE undo step.
   */
  const addLegendPage = useCallback(async () => {
    setBusy(true)
    try {
      const target = await window.wpt.writeLegendDoc(legendMarkdown(session))
      const res = await window.wpt.probe(target)
      if (!res.ok || !res.probe) {
        return setStatus(`Could not build the legend page — ${plainError(res.error, 'it could not be drawn. Try again.')}`)
      }
      // Ours by name, and it only ever lives in a folder we write. A file the
      // user named this themselves would be replaced too, which is why the
      // message says what happened rather than doing it silently.
      //
      // Computed inside applyWith against the CURRENT session: writing and
      // probing the legend doc took real time, and folding the page in from
      // this render's closure would silently drop anything an agent pushed
      // meanwhile. The status text reads from the closure — worst case it
      // says "added" for a rebuild, never wrong state.
      const oldLegends = new Set(session.sources.filter((s) => baseName(s.path).startsWith(LEGEND_DOC_PREFIX)).map((s) => s.id))
      const rebuilt = oldLegends.size > 0
      const oldLegendPages = new Set(session.pages.filter((page) => oldLegends.has(page.source)).map((page) => page.id))
      const retained = session.footingExceptions?.some((finding) => !finding.removedPage && oldLegendPages.has(finding.page))
      applyWith(
        (prev) => {
          const stale = new Set(
            prev.sources.filter((s) => baseName(s.path).startsWith(LEGEND_DOC_PREFIX)).map((s) => s.id)
          )
          const stalePages = prev.pages.filter((p) => stale.has(p.source)).map((p) => p.id)
          let next = stalePages.length ? deletePages(prev, stalePages) : prev
          const before = next.pages.length
          next = addSource(next, res.probe as ProbeWire)
          const added = next.pages.slice(before).map((p) => p.id)
          if (added.length) next = movePages(next, added, 0)
          return next
        },
        rebuilt
          ? `Legend page rebuilt at the front — ${legendEntries(session).length} tickmark(s).${retained ? ' Findings on the replaced legend remain open in the Review center.' : ''}`
          : `Legend page added at the front — ${legendEntries(session).length} tickmark(s). Drag it anywhere you like.`
      )
      cancelFindSelection()
      setCurrentId(null)
    } finally {
      setBusy(false)
    }
  }, [session, applyWith, cancelFindSelection])

  // ------------------------------------------------------------- page actions

  const targetIds = useCallback((): string[] => {
    if (selected.size > 0) return pages.filter((p) => selected.has(p.id)).map((p) => p.id)
    return current ? [current.id] : []
  }, [selected, pages, current])

  const rotatePageIds = useCallback(
    (ids: string[], delta: number) => {
      if (!ids.length) return
      const cutOff = rotationTapeError(session, ids, delta)
      if (cutOff) return setStatus(cutOff)
      apply(rotatePages(session, ids, delta), `Rotated ${ids.length} page(s).`)
    },
    [session, apply]
  )

  const rotate = useCallback(
    (delta: number) => {
      rotatePageIds(targetIds(), delta)
    },
    [targetIds, rotatePageIds]
  )

  const deletePageIds = useCallback(
    (ids: string[]) => {
      if (!ids.length) return
      const findings = footingPageRemoval(session, ids)
      if (findings.blocked) return setStatus(findings.notice)
      const next = deletePages(session, ids)
      // Keep a sensible cursor: the page that took the first deleted slot.
      const firstIdx = pages.findIndex((p) => p.id === ids[0])
      apply(next, [`Deleted ${ids.length} page(s).`, findings.notice, `${MOD}Z to undo.`].filter(Boolean).join(' '))
      setSelected(new Set())
      setActiveTapeId(null)
      cancelFindSelection()
      setCurrentId(next.pages[Math.min(firstIdx, next.pages.length - 1)]?.id ?? null)
      for (const s of session.sources) {
        if (!next.sources.some((n) => n.id === s.id)) forgetDoc(s.id)
      }
    },
    [session, pages, apply, cancelFindSelection]
  )

  const remove = useCallback(() => {
    deletePageIds(targetIds())
  }, [targetIds, deletePageIds])

  const nudge = useCallback(
    (dir: -1 | 1) => {
      const ids = targetIds()
      if (!ids.length) return
      const idxs = ids.map((id) => pages.findIndex((p) => p.id === id))
      const before = dir < 0 ? Math.min(...idxs) - 1 : Math.max(...idxs) + 2
      if (before < 0 || before > pages.length) return
      apply(movePages(session, ids, before), 'Moved.')
    },
    [targetIds, pages, session, apply]
  )

  const select = useCallback(
    (id: string, mode: 'single' | 'toggle' | 'range') => {
      cancelFindSelection()
      setCurrentId(id)
      setSelected((prev) => {
        if (mode === 'toggle') {
          const next = new Set(prev)
          next.has(id) ? next.delete(id) : next.add(id)
          return next
        }
        if (mode === 'range' && currentId) {
          const a = pages.findIndex((p) => p.id === currentId)
          const b = pages.findIndex((p) => p.id === id)
          if (a >= 0 && b >= 0) {
            const [lo, hi] = a < b ? [a, b] : [b, a]
            return new Set(pages.slice(lo, hi + 1).map((p) => p.id))
          }
        }
        return new Set([id])
      })
    },
    [currentId, pages, cancelFindSelection]
  )

  const currentIndex = useMemo(
    () => pages.findIndex((p) => p.id === current?.id),
    [pages, current]
  )

  /** Navigate to a binder position (clamped). Distinct from moving a page. */
  const goto = useCallback(
    (index: number) => {
      if (!pages.length) return
      const target = pages[Math.min(pages.length - 1, Math.max(0, index))]
      if (!target) return
      cancelFindSelection()
      setCurrentId(target.id)
      setSourceHighlight(null)
      setSelected(new Set([target.id]))
      setSelectedMarkId(null)
      setSelectedShapeId(null)
      setActiveTapeId(null)
    },
    [pages, cancelFindSelection]
  )

  const anyOtherModalOpen = Boolean(
    initialsPrompt || reviewOpen || sendPreflightOpen || agentPanelOpen || editCopyOpen || nativeEditorOpen ||
    compareOpen || docIntelOpen || productionOpen || accessibilityOpen || documentPropertiesOpen ||
    formCopyOpen || extractOpen || grandTotalOpen || printPreflight || pdfAExportOpen ||
    textRedactionOpen || commentExchangeOpen || signatureOpen
  )

  const openNativeEditor = useCallback(() => {
    if (anyOtherModalOpen) return
    setTouchToolsOpen(false)
    setNativeEditorOpen(true)
  }, [anyOtherModalOpen])

  const openFind = useCallback(() => {
    if (!session.pages.length || initialsPrompt || reviewOpen || sendPreflightOpen || agentPanelOpen || editCopyOpen || nativeEditorOpen || compareOpen || accessibilityOpen || documentPropertiesOpen || formCopyOpen || extractOpen || grandTotalOpen) return
    if (!findOpen) {
      findReturnFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
      setFindTapeId(activeTape && !activeTape.footing ? activeTape.id : '')
      setFindTapeNotice('')
    }
    setReviewOpen(false)
    setTouchToolsOpen(false)
    setTouchOutlineOpen(false)
    setTouchPagesOpen(false)
    setFindOpen(true)
    setFindFocusSeq((number) => number + 1)
  }, [findOpen, session.pages.length, initialsPrompt, reviewOpen, sendPreflightOpen, agentPanelOpen, editCopyOpen, nativeEditorOpen, compareOpen, accessibilityOpen, documentPropertiesOpen, formCopyOpen, extractOpen, grandTotalOpen, activeTape])

  const openEditCopy = useCallback(() => {
    if (editCopyOpen || nativeEditorOpen || compareOpen || accessibilityOpen || documentPropertiesOpen || formCopyOpen || extractOpen || grandTotalOpen || initialsPrompt || reviewOpen || sendPreflightOpen || agentPanelOpen) return
    setEditCopyOpen(true)
  }, [editCopyOpen, nativeEditorOpen, compareOpen, accessibilityOpen, documentPropertiesOpen, formCopyOpen, extractOpen, grandTotalOpen, initialsPrompt, reviewOpen, sendPreflightOpen, agentPanelOpen])

  const openCompare = useCallback(() => {
    if (compareOpen || docIntelOpen || editCopyOpen || accessibilityOpen || documentPropertiesOpen || formCopyOpen || extractOpen || grandTotalOpen || initialsPrompt || reviewOpen || sendPreflightOpen || agentPanelOpen) return
    setTouchToolsOpen(false)
    setCompareOpen(true)
  }, [compareOpen, docIntelOpen, editCopyOpen, accessibilityOpen, documentPropertiesOpen, formCopyOpen, extractOpen, grandTotalOpen, initialsPrompt, reviewOpen, sendPreflightOpen, agentPanelOpen])

  const openDocIntel = useCallback(() => {
    if (docIntelOpen || productionOpen || compareOpen || editCopyOpen || accessibilityOpen || documentPropertiesOpen || formCopyOpen || extractOpen || grandTotalOpen || initialsPrompt || reviewOpen || sendPreflightOpen || agentPanelOpen) return
    setTouchToolsOpen(false)
    setDocIntelOpen(true)
  }, [docIntelOpen, productionOpen, compareOpen, editCopyOpen, accessibilityOpen, documentPropertiesOpen, formCopyOpen, extractOpen, grandTotalOpen, initialsPrompt, reviewOpen, sendPreflightOpen, agentPanelOpen])

  const openProduction = useCallback(() => {
    if (productionOpen || docIntelOpen || compareOpen || editCopyOpen || accessibilityOpen || documentPropertiesOpen || formCopyOpen || extractOpen || grandTotalOpen || initialsPrompt || reviewOpen || sendPreflightOpen || agentPanelOpen) return
    productionRestoreFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setTouchToolsOpen(false)
    setProductionOpen(true)
  }, [productionOpen, docIntelOpen, compareOpen, editCopyOpen, accessibilityOpen, documentPropertiesOpen, formCopyOpen, extractOpen, grandTotalOpen, initialsPrompt, reviewOpen, sendPreflightOpen, agentPanelOpen])

  const closeProduction = useCallback(() => {
    setProductionOpen(false)
    requestAnimationFrame(() => {
      productionRestoreFocusRef.current?.focus()
      productionRestoreFocusRef.current = null
    })
  }, [])

  const openSplitPdf = useCallback(() => {
    if (splitPdfOpen || productionOpen || docIntelOpen || compareOpen || editCopyOpen || accessibilityOpen || documentPropertiesOpen || formCopyOpen || extractOpen || grandTotalOpen || initialsPrompt || reviewOpen || sendPreflightOpen || agentPanelOpen) return
    splitPdfRestoreFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setTouchToolsOpen(false)
    setSplitPdfOpen(true)
  }, [splitPdfOpen, productionOpen, docIntelOpen, compareOpen, editCopyOpen, accessibilityOpen, documentPropertiesOpen, formCopyOpen, extractOpen, grandTotalOpen, initialsPrompt, reviewOpen, sendPreflightOpen, agentPanelOpen])

  const closeSplitPdf = useCallback(() => {
    setSplitPdfOpen(false)
    requestAnimationFrame(() => {
      splitPdfRestoreFocusRef.current?.focus()
      splitPdfRestoreFocusRef.current = null
    })
  }, [])

  const docIntelClient = useMemo<DocumentIntelligenceClient>(
    () => ({
      invokeTool: async (tool, args) => window.wpt.docIntelInvoke(tool, args),
      renderPagePngDataUrl: async (filePath, pageIndex, expectedSha256) => {
        const res = (await window.wpt.docIntelRenderPage(filePath, pageIndex, expectedSha256)) as {
          ok?: boolean
          result?: { pngDataUrl?: string; fileSha256?: string; pageIndex?: number; pageCount?: number }
          pngDataUrl?: string
        }
        if (expectedSha256 !== undefined) {
          if (!res?.ok || res.result?.fileSha256 !== expectedSha256 || res.result.pageIndex !== pageIndex) return ''
          return { png: res.result.pngDataUrl ?? '', pageCount: res.result.pageCount }
        }
        return { png: res?.result?.pngDataUrl ?? res?.pngDataUrl ?? '', pageCount: res?.result?.pageCount }
      },
      chooseFile: () => window.wpt.docIntelChooseFile(),
      openOriginal: (request) => window.wpt.docIntelOpenOriginal(request),
      chooseSave: (opts) => window.wpt.docIntelChooseSave(opts),
      chooseOutputFolder: () => window.wpt.docIntelChooseOutputFolder(),
      revealFile: (filePath) => window.wpt.docIntelRevealFile(filePath)
    }),
    []
  )

  const openAccessibility = useCallback(() => {
    if (accessibilityOpen || documentPropertiesOpen || editCopyOpen || compareOpen || formCopyOpen || extractOpen || grandTotalOpen ||
        initialsPrompt || reviewOpen || sendPreflightOpen || agentPanelOpen) return
    setTouchToolsOpen(false)
    setAccessibilityOpen(true)
  }, [accessibilityOpen, documentPropertiesOpen, editCopyOpen, compareOpen, formCopyOpen, extractOpen, grandTotalOpen,
    initialsPrompt, reviewOpen, sendPreflightOpen, agentPanelOpen])

  const openDocumentProperties = useCallback(() => {
    if (documentPropertiesOpen || accessibilityOpen || editCopyOpen || compareOpen || formCopyOpen || extractOpen || grandTotalOpen ||
        initialsPrompt || reviewOpen || sendPreflightOpen || agentPanelOpen) return
    setTouchToolsOpen(false)
    setDocumentPropertiesOpen(true)
  }, [documentPropertiesOpen, accessibilityOpen, editCopyOpen, compareOpen, formCopyOpen, extractOpen, grandTotalOpen,
    initialsPrompt, reviewOpen, sendPreflightOpen, agentPanelOpen])

  const openFormCopy = useCallback(() => {
    if (formCopyOpen || editCopyOpen || compareOpen || accessibilityOpen || documentPropertiesOpen || extractOpen || grandTotalOpen || initialsPrompt || reviewOpen || sendPreflightOpen || agentPanelOpen) return
    setTouchToolsOpen(false)
    setFormCopyOpen(true)
  }, [formCopyOpen, editCopyOpen, compareOpen, accessibilityOpen, documentPropertiesOpen, extractOpen, grandTotalOpen, initialsPrompt, reviewOpen, sendPreflightOpen, agentPanelOpen])

  const openFormAuthor = useCallback(() => {
    if (formCopyOpen || editCopyOpen || compareOpen || accessibilityOpen || documentPropertiesOpen || extractOpen || grandTotalOpen || initialsPrompt || reviewOpen || sendPreflightOpen || agentPanelOpen) return
    setTouchToolsOpen(false)
    setFormAuthorOpen(true)
  }, [formCopyOpen, editCopyOpen, compareOpen, accessibilityOpen, documentPropertiesOpen, extractOpen, grandTotalOpen, initialsPrompt, reviewOpen, sendPreflightOpen, agentPanelOpen])

  /**
   * Put new versions of the open document's files behind its pages, as one step
   * that can be undone. Refuses when the document is no longer the one the
   * versions were made from. With `skipStale`, stale files are skipped while
   * current ones are applied together.
   */
  const putInDocument = useCallback(async (
    documentId: string,
    files: Array<{ from: { path: string; sha256: string }; to: string; changed: number[] }>,
    options: { skipStale?: boolean } = {}
  ): Promise<{ error: string } | { session: Session; unlinked: number; applied: string[]; skipped: string[] }> => {
    const stale = 'The document changed while this was being prepared, so nothing was changed. Try again.'
    if (documentId !== liveDocumentId.current) return { error: stale }
    const replacements: DocumentFileReplacement[] = []
    const unopened: string[] = []
    for (const file of files) {
      const checked = await window.wpt.probe(file.to)
      if (!checked.ok || !checked.probe) {
        unopened.push(file.to)
        if (options.skipStale && unopened.length < files.length) continue
        return { error: 'The changed version could not be read. Nothing was changed.' }
      }
      replacements.push({ from: file.from, probe: checked.probe as ProbeWire, changed: file.changed })
    }
    if (documentId !== liveDocumentId.current) return { error: stale }
    const base = liveRefs.current.session
    const updated = replaceDocumentFiles(base, replacements, options)
    if ('error' in updated) return { error: plainError(updated.error, stale) }
    const { session: next, applied, skipped } = updated
    const linked = (of: Session): number => (of.tapes ?? [])
      .flatMap((tape) => [...tape.entries.map((entry) => entry.source), tape.footing?.statedSource])
      .filter((source) => source && tapeSourceAvailable(of, source)).length
    if (!footingStore.commit(base, next)) return { error: stale }
    return { session: next, unlinked: linked(base) - linked(next), applied, skipped: [...unopened, ...skipped] }
  }, [footingStore])

  const commitDocumentFiles = useCallback(async (
    documentId: string,
    files: Array<{ from: { path: string; sha256: string }; to: string; changed: number[] }>,
    options: { skipStale?: boolean } = {}
  ): ReturnType<typeof putInDocument> => {
    try {
      return await putInDocument(documentId, files, options)
    } finally {
      // Nothing will read a version the document did not take, so it does not wait for the document to close.
      const read = new Set(liveRefs.current.session.sources.map((source) => source.path))
      const unused = files.map((file) => file.to).filter((file) => !read.has(file))
      if (unused.length) window.wpt.editsNotUsed(unused)
    }
  }, [putInDocument])

  /** Edit PDF: put one changed page into the open document. */
  const applyDocumentEdit = useCallback(async (edit: DocumentEdit): Promise<{ error: string } | { notice: string }> => {
    const result = await commitDocumentFiles(liveDocumentId.current,
      [{ from: edit.from, to: edit.output, changed: [edit.sourceIndex] }])
    if ('error' in result) return result
    const page = result.session.pages.find((candidate) => candidate.index === edit.sourceIndex &&
      result.session.sources.some((source) => source.id === candidate.source && source.path === edit.output))
    if (page) setCurrentId(page.id)
    const relink = result.unlinked
      ? ` ${result.unlinked} tape figure${result.unlinked === 1 ? '' : 's'} linked on this page must be linked again.` : ''
    setStatus(`Page changed. ${MOD}Z to undo.${relink}`)
    return { notice: `The change is in the open document. Save it when you are done.${relink}` }
  }, [commitDocumentFiles])

  const recognizing = useRef(false)
  /** Read the scanned pages of the open document and make their text searchable, in place. */
  const recognizeDocument = useCallback(async () => {
    if (recognizing.current) return setStatus('Scanned pages are already being read.')
    const now = liveRefs.current.session
    const documentId = liveDocumentId.current
    const files = new Map<string, { path: string; sha256: string; pageCount: number; pages: number[] }>()
    let other = 0
    for (const page of now.pages) {
      const source = sourceOf(now, page)
      const sha256 = source?.fingerprint?.sha256
      if (source?.kind !== 'pdf' || !sha256) {
        if (source?.kind === 'image') other++
        continue
      }
      const file = files.get(source.path) ?? { path: source.path, sha256, pageCount: source.nPages, pages: [] }
      if (!file.pages.includes(page.index)) file.pages.push(page.index)
      files.set(source.path, file)
    }
    const pictures = other ? ` ${other} picture page${other === 1 ? ' was' : 's were'} not read.` : ''
    if (!files.size) return setStatus(`There are no PDF pages to read.${pictures}`)
    recognizing.current = true
    setStatus('Reading the scanned pages on this computer. You can keep working.')
    try {
      const results = await window.wpt.recognizeText([...files.values()])
      const made = results.flatMap((result) => result.path
        ? [{ from: { path: result.from, sha256: files.get(result.from)!.sha256 }, to: result.path, changed: [] }] : [])
      // The missing program is the one thing the person can fix, so it is never hidden behind another file's reason.
      const failures = results.flatMap((result) => result.error ?? [])
      const failed = [...new Set(failures)]
        .sort((a, b) => Number(b === OCR_PROGRAM_MISSING) - Number(a === OCR_PROGRAM_MISSING)).join(' ')
      if (!made.length) {
        return setStatus(failed ? `No text was added. ${failed}` : `Every PDF page already has searchable text.${pictures}`)
      }
      const applied = await commitDocumentFiles(documentId, made, { skipStale: true })
      if ('error' in applied) return setStatus(`No text was added. ${applied.error}`)
      const { recognized: read, unread, outOfTime: later } = appliedRecognitionCounts(results, applied.applied)
      const changedMeanwhile = applied.skipped.length
        ? ' Some pages were skipped, most likely because they changed while being read. Run OCR again to read them.' : ''
      setStatus(`Text recognized on ${read} page${read === 1 ? '' : 's'}. It is an estimate, so check figures against the page.` +
        (unread ? ` ${unread} page${unread === 1 ? '' : 's'} could not be read.` : '') +
        (later ? ` Time ran out before ${later} more page${later === 1 ? '' : 's'}. Run it again to read ${later === 1 ? 'it' : 'them'}.` : '') +
        changedMeanwhile +
        (failed ? ` ${failures.length === 1 ? 'One file was' : `${failures.length} files were`} skipped. ${failed}` : '') + pictures + ` ${MOD}Z to undo.`)
    } catch (error) {
      setStatus(`No text was added. ${plainError(error, 'The scanned pages could not be read.')}`)
    } finally {
      recognizing.current = false
    }
  }, [commitDocumentFiles])

  const runPdfTool = useCallback(async (kind: 'sanitize' | 'compress' | 'pages' | 'stamp' | 'table',
    options?: (StampCopyOptions & { original?: EditCopyOriginalRequest }) | { page: number; original?: EditCopyOriginalRequest } | { original: EditCopyOriginalRequest }) => {
    try {
      const res = await window.wpt.pdfToolsRun(kind, options)
      if (!res) return
      const { output } = res
      if (kind === 'sanitize') setStatus(`Saved a safe copy to ${baseName(output)}.`)
      else if (kind === 'stamp') setStatus(`Saved a stamped copy to ${baseName(output)}.`)
      else if (kind === 'table') {
        const r = res.result as { rows?: unknown; columns?: unknown }
        const shape = typeof r?.rows === 'number' && typeof r?.columns === 'number' ? ` (${r.rows} rows, ${r.columns} columns)` : ''
        setStatus(`Saved the table to ${baseName(output)}${shape}. Check it against the page.`)
      }
      else if (kind === 'compress') setStatus(`Saved a smaller copy to ${baseName(output)}.`)
      else setStatus(`Saved page images to the folder ${baseName(output)}.`)
    } catch (e) {
      setStatus(`Nothing was saved. ${plainError(e, 'This PDF could not be processed.')}`)
    }
  }, [])

  const openExtract = useCallback((mode: 'extract' | 'crop' | 'searchable' | 'redact' | 'binder-crop' = 'extract') => {
    if (extractOpen || grandTotalOpen || formCopyOpen || editCopyOpen || compareOpen || accessibilityOpen || documentPropertiesOpen || initialsPrompt || reviewOpen || sendPreflightOpen || agentPanelOpen) return
    setTouchToolsOpen(false)
    setExtractMode(mode)
    setExtractOpen(true)
  }, [extractOpen, grandTotalOpen, formCopyOpen, editCopyOpen, compareOpen, accessibilityOpen, documentPropertiesOpen, initialsPrompt, reviewOpen, sendPreflightOpen, agentPanelOpen])

  /** Crop these pages of the open binder, or the selected ones. */
  const openCrop = useCallback((ids: string[] = targetIds()) => {
    if (!ids.length) return
    setCropIds(ids)
    openExtract('binder-crop')
  }, [targetIds, openExtract])

  const openGrandTotal = useCallback(() => {
    if (extractOpen || grandTotalOpen || formCopyOpen || editCopyOpen || compareOpen || accessibilityOpen || documentPropertiesOpen || initialsPrompt || reviewOpen || sendPreflightOpen || agentPanelOpen) return
    setTouchToolsOpen(false)
    setGrandTotalOpen(true)
  }, [extractOpen, grandTotalOpen, formCopyOpen, editCopyOpen, compareOpen, accessibilityOpen, documentPropertiesOpen, initialsPrompt, reviewOpen, sendPreflightOpen, agentPanelOpen])

  const closeFind = useCallback(() => {
    findValidationSeq.current += 1
    setFindComparison(null)
    setFindCheckedTape(null)
    setFindOpen(false)
    setFindHighlight(null)
    setFindSelectedKey(null)
    setFindChecking(false)
    setFindInvalidated(false)
    const restore = findReturnFocus.current
    requestAnimationFrame(() => {
      // A newer command may already own focus, including a newly opened dialog.
      const active = document.activeElement
      if (active && active !== document.body && active.isConnected &&
        !active.closest('.binder-find-panel')) return
      if (restore?.isConnected && restore !== document.body) restore.focus()
      else document.querySelector<HTMLInputElement>('.pagenum')?.focus()
    })
  }, [])

  const changeFindQuery = useCallback((value: string) => {
    findValidationSeq.current += 1
    setFindComparison(null)
    setFindCheckedTape(null)
    setFindChecking(false)
    setFindTapeNotice('')
    setFindQuery(value)
    setFindInvalidated(false)
    setFindHighlight(null)
    setFindSelectedKey(null)
  }, [])

  const changeFindOcr = useCallback((value: boolean) => {
    findValidationSeq.current += 1
    setFindComparison(null)
    setFindCheckedTape(null)
    setFindChecking(false)
    setFindTapeNotice('')
    setFindOcr(value)
    setFindInvalidated(false)
    setFindHighlight(null)
    setFindSelectedKey(null)
  }, [])

  const activateFindHit = useCallback(async (hit: BinderFindHit) => {
    const key = binderFindHitKey(hit)
    if (!findOpen || findInvalidated || !findState.hits.some((item) => binderFindHitKey(item) === key)) return
    const page = session.pages.find((item) => item.id === hit.pageId)
    const source = page ? sourceOf(session, page) : undefined
    const request = ++findValidationSeq.current
    const context = findContextKey
    setFindTapeNotice('')
    setFindComparison(null)
    setFindCheckedTape(null)
    setFindSelectedKey(null)
    setFindHighlight(null)
    setFindChecking(true)
    try {
      if (!page || !source?.fingerprint?.sha256 || !source.path || (source.kind === 'image' && !findOcr))
        throw new Error('Source unavailable')
      const reply = await window.wpt.findBinderBatch({
        path: source.path, sha256: source.fingerprint.sha256,
        pages: [{ pageId: page.id, index: page.index, rotate: page.rotate, ...(page.crop ? { crop: page.crop } : {}) }],
        query: findQuery.trim(), ocr: findOcr, limit: 200
      })
      if (request !== findValidationSeq.current || latestFindContext.current !== context) return
      if (!reply.hits.some((item) => binderFindHitKey(item) === key)) throw new Error('Match changed')
      sourceJumpRequest.current += 1
      setSourceHighlight(null)
      setCurrentId(page.id)
      setSelected(new Set([page.id]))
      setSelectedMarkId(null)
      setSelectedShapeId(null)
      setActiveTapeId(null)
      setFindSelectedKey(key)
      setFindHighlight({ hit, contextKey: context })
      setFindJumpSeq((number) => number + 1)
    } catch {
      if (request !== findValidationSeq.current || latestFindContext.current !== context) return
      setFindInvalidated(true)
      setFindHighlight(null)
      setFindSelectedKey(null)
    } finally {
      if (request === findValidationSeq.current && latestFindContext.current === context) setFindChecking(false)
    }
  }, [findOpen, findInvalidated, findState.hits, session, findContextKey, findQuery, findOcr])

  const addFindFigure = async (): Promise<void> => {
    const hit = displayedFindHighlight
    const page = hit && session.pages.find((item) => item.id === hit.pageId)
    const source = page && sourceOf(session, page)
    const tape = session.tapes?.find((item) => item.id === findTapeId)
    if (!hit || hit.source !== 'native' || !page || !source?.fingerprint?.sha256 || source.kind !== 'pdf' ||
        !tape || tape.footing || findChecking) return
    if (tape.entries.length >= FIND_TAPE_LINE_LIMIT) {
      setFindTapeNotice('This tape has reached the 1,000-row limit.')
      return
    }
    const origin = tapeSourceIdentity(session, page)
    if (!origin.fingerprint) {
      setFindTapeNotice('This page has no verified source revision.')
      return
    }
    const request = ++findValidationSeq.current
    const revision = liveRevision.current
    const context = findContextKey
    const current = (): boolean => request === findValidationSeq.current && latestFindContext.current === context
    setFindChecking(true)
    setFindTapeNotice('')
    try {
      const read = await window.wpt.pageWords(source.path, page.index, source.fingerprint.sha256)
      if (!current()) return
      if (revision !== liveRevision.current) throw new Error('The binder changed. Select the figure again.')
      const data = read.text as { pages?: Array<{ words?: unknown[]; words_truncated?: boolean; source?: string }> } | undefined
      const extracted = data?.pages?.[0]
      if (!read.ok || extracted?.source !== 'pdf' || extracted.words_truncated || !Array.isArray(extracted.words))
        throw new Error('This figure could not be verified against the current PDF.')
      const figure = verifiedFindFigure(extracted.words, page, origin.fingerprint, origin.sourceIndex, hit)
      if (!figure) throw new Error('Choose one unambiguous PDF-native amount and inspect it on the page.')
      if (tape.entries.some((entry) => samePrintedOccurrence(entry.source, figure.source, session.pages))) {
        setFindTapeNotice('This printed figure is already on the selected tape.')
        return
      }
      const entry: TapeEntry = { value: figure.value, op: figure.negative ? '-' : '+',
        source: { ...figure.source, context: figure.context } }
      const fitError = tapeFitError({ ...tape, entries: [...tape.entries, entry] },
        session.pages.find(page => page.id === tape.page))
      if (fitError) { setFindTapeNotice(fitError); return }
      // React may already have queued a live agent update. Never replace it
      // with the session captured before verification.
      applyWith((previous) => previous === session ? pushTapeEntry(previous, tape.id, entry) : previous)
      setFindTapeNotice({ message: `Added ${figure.source.text} to ${tape.title || tape.id}.`,
        tape: tape.id, line: tape.entries.length, source: figure.source })
    } catch (error) {
      if (current()) setFindTapeNotice(plainError(error, 'The selected figure could not be verified.'))
    } finally {
      if (current()) setFindChecking(false)
    }
  }

  const currentComparison = findComparison && displayedFindHighlight &&
    findComparison.baseline === session && findComparison.revision === liveRevision.current &&
    findComparison.tapeId === findTapeId && findComparison.context === findContextKey &&
    findComparison.hitKey === binderFindHitKey(displayedFindHighlight) ? findComparison : null

  const compareFindFigure = async (save: boolean): Promise<void> => {
    const hit = displayedFindHighlight
    const page = hit && session.pages.find(item => item.id === hit.pageId)
    const tape = session.tapes?.find(item => item.id === findTapeId)
    if (findChecking || !hit || hit.source !== 'native' || !page || !tape?.entries.length || tape.footing ||
        (save && !currentComparison)) return
    const origin = tapeSourceIdentity(session, page)
    if (!origin.fingerprint) return
    const source: TapeSource = currentComparison?.source ?? { page: page.id, fingerprint: origin.fingerprint,
      sourceIndex: origin.sourceIndex, text: hit.text, rect: hit.rect, context: hit.row }
    const request = ++findValidationSeq.current
    const revision = liveRevision.current
    const doc = liveDocumentId.current
    const current = (): boolean => findValidationSeq.current === request && latestFindContext.current === findContextKey &&
      liveDocumentId.current === doc && liveRevision.current === revision && liveRefs.current.session === session
    const deps = { pageWords: window.wpt.pageWords, isCurrent: current }
    let saved = false
    setFindChecking(true)
    setFindTapeNotice('')
    setFindCheckedTape(null)
    try {
      if (!save) {
        const checked = await previewFindTapeComparison(session, tape.id, source, deps)
        if (!current()) return
        if ('error' in checked) throw new Error(checked.error)
        setFindComparison({ baseline: session, revision, context: findContextKey, hitKey: binderFindHitKey(hit),
          tapeId: tape.id, source, result: checked.preview })
        return
      }
      const checked = await saveFindTapeComparison(session, tape.id, source, deps)
      if (!current()) return
      if ('error' in checked) throw new Error(checked.error)
      if (JSON.stringify(checked.preview) !== JSON.stringify(currentComparison!.result))
        throw new Error('The figures changed. Preview the comparison again.')
      flushSync(() => applyWith(previous => previous === session && current() ? checked.session : previous))
      if (liveRefs.current.session !== checked.session) throw new Error('The binder changed before the comparison was saved.')
      saved = true
      setFindComparison(null)
      setFindCheckedTape(tape.id)
      setFindTapeNotice(checked.preview.varianceCents === 0 ? 'Comparison saved. The figures match.' :
        'Comparison saved. The difference is open in the Review Center.')
    } catch (error) {
      if (request === findValidationSeq.current) {
        setFindComparison(null)
        setFindTapeNotice(plainError(error, 'The printed figures could not be checked.'))
      }
    } finally {
      if (request === findValidationSeq.current) {
        setFindChecking(false)
        if (!saved && !current()) {
          setFindComparison(null)
          setFindTapeNotice('The binder changed. Preview the comparison again.')
        }
      }
    }
  }

  const stepFindHit = useCallback((direction: -1 | 1) => {
    const hits = findState.hits
    if (!hits.length) return
    const current = hits.findIndex((hit) => binderFindHitKey(hit) === findSelectedKey)
    const next = current < 0 ? (direction === 1 ? 0 : hits.length - 1)
      : (current + direction + hits.length) % hits.length
    void activateFindHit(hits[next])
  }, [findState.hits, findSelectedKey, activateFindHit])

  const step = useCallback(
    (dir: -1 | 1) => {
      if (!pages.length) return
      const i = Math.max(0, pages.findIndex((p) => p.id === current?.id))
      const next = pages[Math.min(pages.length - 1, Math.max(0, i + dir))]
      if (next) {
        cancelFindSelection()
        setCurrentId(next.id)
        setSourceHighlight(null)
        setSelected(new Set([next.id]))
      }
    },
    [pages, current, cancelFindSelection]
  )

  /** Add a bookmark on the current page and drop straight into renaming it. */
  const addBookmarkHere = useCallback(() => {
    if (!current) return
    const { session: next, key } = addBookmark(session, current.id)
    apply(next, 'Bookmark added — type a name.')
    setAutoEditKey(key)
  }, [current, session, apply])

  // -------------------------------------------------------------------- marks

  const placeTool = useCallback(
    (pageId: string, nx: number, ny: number, base?: Session) => {
      if (!armed) return
      // The initials question is open and owns the screen. Without this guard a
      // click that lands on the page BEHIND it silently re-registers the pending
      // mark at the new spot: the preparer clicked beside a figure, the prompt
      // appeared, a stray click moved the mark into white space, and the tick
      // came to rest somewhere they never pointed at. A tick in the wrong place
      // is worse than the blank author this prompt exists to prevent — it looks
      // like a figure was verified when it was not. The backdrop stops the click
      // reaching here at all; this is the second lock on the same door.
      //
      // `base` is the tell. Only commitInitials passes it, and that call IS the
      // answer being applied — it must go through even though the prompt has not
      // finished closing. React has not re-rendered yet when it lands, so
      // `initialsPrompt` is still set in this closure; without the `!base` the
      // guard would swallow the one placement it exists to protect.
      if (!base && initialsPrompt) return
      const target = pages.find((p) => p.id === pageId)
      if (!target) return
      // A mark is evidence that SOMEONE checked something. Recorded with a
      // blank author it is evidence of nothing, and until now that happened
      // silently: only the initials-stamp button was gated, so a fresh install
      // could mark up a whole binder and every tick exported with no author —
      // which is what the first Windows install test hit. Ask once, at the only
      // moment the answer matters, rather than refusing the tool or writing a
      // blank. `base` lets the answer be applied and the mark placed in one go.
      const base0 = base ?? session
      // Seed from the machine's stored initials before asking. The question is
      // worth asking once per person, not once per binder.
      const who = (base0.reviewer ?? '').trim() || preparerInitials
      if (!who) {
        setInitialsDraft('')
        setInitialsPrompt({ mark: { pageId, nx, ny } })
        return
      }
      // Write the answer into the SAME session the mark is added to, so the mark
      // that seeded it is not the one mark recording a blank author.
      const from = (base0.reviewer ?? '').trim() === who ? base0 : { ...base0, reviewer: who }
      if (armed.kind === 'tape') {
        const onPage = (from.tapes ?? []).filter((t) => t.page === pageId).length
        const { session: next, id } = addTape(from, {
          page: pageId,
          nx,
          ny,
          entries: [],
          section: onPage + 1
        })
        setKeypadOpen(true)
        setTapeBuffer('')
        apply(next, 'Tape placed — key a number, Enter after each. Esc when done.')
        setActiveTapeId(id)
        setSelectedMarkId(null)
        // A tape is a mode you enter and key into, not a stamp you repeat —
        // staying armed would drop a second empty tape on the next click.
        setArmed(null)
        return
      }
      // Shapes are dragged out, not clicked into place — drawShape handles them.
      if (isShapeKind(armed.kind)) return
      if (armed.kind === 'graphic') {
        const captured = armed.graphic
        if (!captured) {
          setStatus('Graphic stamp artwork is unavailable. Choose a stamp again.')
          setArmed(null)
          return
        }
        try {
          const withArtwork = ensureGraphicAsset(from, captured.asset)
          const { session: next, id } = addMark(withArtwork, {
            page: pageId, nx, ny, size: preferredMarkSize(markSizes, armed),
            ...placedGraphic(captured.stamp)
          })
          apply(next, keepMark
            ? `Graphic stamp “${captured.stamp.label}” placed — tool kept. Esc to stop.`
            : `Graphic stamp “${captured.stamp.label}” placed.`)
          setSelectedMarkId(id)
          if (!keepMark) setArmed(null)
        } catch (error) {
          setStatus(`Could not place the stamp: ${plainError(error, 'its picture could not be used.')}`)
          setArmed(null)
        }
        return
      }
      if (armed.kind === 'conn') {
        const label = (armed.text ?? '').trim() || '1'
        const size = preferredMarkSize(markSizes, armed)
        const res = placeConnector(from, { page: pageId, nx, ny, size, label }, who)
        apply(
          res.session,
          res.paired
            ? res.sameSide
              ? `${label} placed — both ends are on this page, so there is no page reference to print.`
              : `${label} tied to its other end. It is clickable in the exported PDF, and prints the page number.`
            : `${label} placed — put ${label} on the page it ties to and they become a reference.`
        )
        setSelectedMarkId(res.id)
        // Advance only when the tool is being kept; otherwise the next arming
        // recomputes it anyway. Read from the NEW session, or the label just
        // placed would be handed out twice.
        if (!keepMark) setArmed(null)
        else
          setArmed({
            kind: 'conn',
            text: nextConnectorLabel(res.session, /^\d+$/.test(label) ? 'number' : 'letter')
          })
        return
      }
      const { session: next, id } = addMark(from, {
        page: pageId,
        kind: armed.kind,
        nx,
        ny,
        size: preferredMarkSize(markSizes, armed),
        ...(armed.text ? { text: armed.text } : {})
      })
      // `|| armed.kind` because a lettered mark with no letters is possible —
      // the status line read "undefined placed" in a screenshot, which is the
      // kind of thing that only ever shows up by looking at the window.
      const placedName = (armed.kind === 'text' ? armed.text : '') || armed.kind
      apply(
        next,
        keepMark
          ? `${placedName} placed — tool kept, click to place another. Esc to stop.`
          : `${placedName} placed.`
      )
      setSelectedMarkId(id)
      // Marks stay armed by default — ticking down a column is the job. Keep
      // tool off is the reviewer asking for one and done.
      if (!keepMark) setArmed(null)
    },
    [pages, armed, session, markSizes, apply, initialsPrompt, preparerInitials, keepMark]
  )

  /**
   * Record the preparer's initials everywhere they need to be, in one place.
   *
   * Two homes, on purpose. The session copy is attribution and has to travel
   * inside the binder. The stored copy is the default the NEXT binder starts
   * from, so the question is asked once on a machine rather than once per file.
   */
  const rememberInitials = useCallback((value: string): string => {
    const initials = value.trim().toUpperCase().slice(0, 4)
    setPreparerInitials(initials)
    // Fire-and-forget: failing to persist a preference must never block a mark.
    // The worst case is being asked again on the next binder.
    void window.wpt.setPreparerInitials(initials).then(setPreparerInitials)
    setSession((prev) => ({ ...prev, reviewer: initials }))
    return initials
  }, [])

  /**
   * Answer the initials question, and land the mark that asked it if there was
   * one — the question can also be asked on its own, from the palette button.
   *
   * The reviewer is passed into placeTool on the SAME session the mark is added
   * to, rather than set and left for the next render: `setSession` above does
   * not take effect until React re-renders, so the mark that triggered the
   * prompt would otherwise be the one mark still recording a blank author.
   */
  const commitInitials = useCallback(() => {
    const pending = initialsPrompt
    if (!pending) return
    const value = rememberInitials(initialsDraft)
    if (!value) return
    setInitialsPrompt(null)
    if (pending.mark) {
      placeTool(pending.mark.pageId, pending.mark.nx, pending.mark.ny, {
        ...session,
        reviewer: value
      })
    }
  }, [initialsDraft, initialsPrompt, placeTool, session, rememberInitials])

  /**
   * Close the question without answering it. Says so in the status bar: the
   * click that opened this was an attempt to place a mark, and a tool that
   * quietly does nothing reads as broken.
   */
  /**
   * Put the caret in the initials field when the question opens.
   *
   * `autoFocus` alone does not survive here: the click that opens the question
   * is a click on the page, and the page view takes focus back for its own
   * keyboard handling after React has mounted the dialog. The visible symptom
   * was that typing "ABC" went to the global shortcuts instead of the field —
   * "C" armed the calculator tape — and the preparer was left staring at an
   * empty box that had apparently ignored them. Focusing in an effect runs
   * after that, and it is the modal's job to own the keyboard anyway.
   */
  useEffect(() => {
    if (!initialsPrompt) return
    const put = (): void => {
      const el = initialsInput.current
      if (!el) return
      el.focus()
      el.select()
    }
    put()
    // Again on the next frame: the page view can take focus back after this
    // effect has run, and losing that race leaves the caret nowhere.
    const frame = requestAnimationFrame(put)
    return () => cancelAnimationFrame(frame)
  }, [initialsPrompt])

  const cancelInitials = useCallback(() => {
    const asking = initialsPrompt
    setInitialsPrompt(null)
    if (asking?.mark) setStatus('Mark not placed — it needs initials to be evidence of anything.')
  }, [initialsPrompt])

  const moveMark = useCallback(
    (id: string, nx: number, ny: number) => {
      // Dragging fires continuously; collapse the whole gesture into the undo
      // entry created when it started rather than one per pointer event.
      setSession((prev) => updateMark(prev, id, { nx, ny }))
    },
    []
  )

  const resizeMark = useCallback(
    (delta: number) => {
      if (!selectedMarkId) return
      const cur = (session.marks ?? []).find((m) => m.id === selectedMarkId)
      if (!cur) return
      apply(updateMark(session, selectedMarkId, { size: cur.size + delta }), 'Mark resized.')
    },
    [selectedMarkId, session, apply]
  )

  const deleteMark = useCallback(() => {
    if (!selectedMarkId) return
    apply(removeMarks(session, [selectedMarkId]), `Mark deleted. ${MOD}Z to undo.`)
    setSelectedMarkId(null)
  }, [selectedMarkId, session, apply])

  const selectedMark = useMemo<Mark | null>(
    () => (session.marks ?? []).find((m) => m.id === selectedMarkId) ?? null,
    [session.marks, selectedMarkId]
  )
  const navigateMark = useCallback((location: MarkLocation) => {
    // Navigation changes view state only. It must not call apply(), record(), or arm a tool.
    cancelFindSelection()
    setCurrentId(location.pageId)
    setSourceHighlight(null)
    setSelectedMarkId(location.id)
    setSelectedShapeId(null)
    setMarkReveal((previous) => ({ location, seq: (previous?.seq ?? 0) + 1 }))
  }, [cancelFindSelection])

  const selectedConnector = selectedMark?.kind === 'conn' ? selectedMark : null
  const counterpart = useMemo(() => selectedConnector ? resolveConnectorPeer(session, selectedConnector) : null,
    [session, selectedConnector])
  const referencedPage = counterpart?.page ?? (selectedConnector && !selectedConnector.peerMarkId ? selectedConnector.refTarget : undefined)
  const referencedPageNumber = referencedPage ? pages.findIndex(page => page.id === referencedPage) + 1 : 0
  const returningToConnector = !!connectorReturn && connectorReturn.document === liveDocumentId.current &&
    connectorReturn.to === selectedConnector?.id && connectorReturn.from === counterpart?.id

  function followConnector(): void {
    if (!selectedConnector || !referencedPageNumber || !referencedPage) return
    setTouchOutlineOpen(false)
    setTouchPagesOpen(false)
    if (counterpart) {
      const target = markLocation(session, counterpart, pages[referencedPageNumber - 1], referencedPageNumber)
      setConnectorReturn(returningToConnector ? null : {
        document: liveDocumentId.current, from: selectedConnector.id, to: counterpart.id
      })
      navigateMark(target)
      setStatus(`Connector ${selectedConnector.text} · page ${target.pageNumber}.`)
    } else {
      cancelFindSelection()
      setSourceHighlight(null)
      setSelectedShapeId(null)
      setSelectedMarkId(null)
      setConnectorReturn(null)
      setMarkReveal(null)
      setCurrentId(referencedPage)
      setStatus(`Opened the page recorded for connector ${selectedConnector.text}.`)
    }
  }

  const rememberMarkSize = useCallback((mark: Pick<Mark, 'kind' | 'text'>, value: number) => {
    const key = markSizePreferenceKey(mark)
    if (!key) return
    const size = clampMarkSize(value)
    setMarkSizes((current) => ({ ...current, [key]: size }))
    // A preference write must not block editing. Main serializes preference
    // updates so a near-simultaneous initials write cannot overwrite this one.
    void window.wpt.setMarkSize(key, size).then((stored) => {
      // A slow acknowledgement of 16pt must not replace a newer local choice
      // of 12pt while the reviewer is already placing the next mark.
      if (stored) setMarkSizes((current) =>
        current[key] === size ? { ...current, [stored.key]: stored.size } : current
      )
    })
  }, [])

  /** Inspector edits target the selected object's identity against current state. */
  const editMark = useCallback(
    (patch: Partial<Mark>, group?: symbol, cancel = false) => {
      if (!selectedMarkId) return
      if (typeof patch.size === 'number' && selectedMark) rememberMarkSize(selectedMark, patch.size)
      applyInspector((prev) => {
        const mark = prev.marks?.find((candidate) => candidate.id === selectedMarkId)
        if (!mark || Object.entries(patch).every(([key, value]) =>
          mark[key as keyof Mark] === value || (value === '' && mark[key as keyof Mark] === undefined))) return prev
        return updateMark(prev, selectedMarkId, patch)
      }, group, cancel)
    },
    [selectedMarkId, selectedMark, applyInspector, rememberMarkSize]
  )

  // ---------------------------------------------------------- calculator tape

  const calculatorMemoryAction = useCallback((action: 'add' | 'subtract' | 'recall' | 'clear'): string => {
    if (action === 'recall') {
      const tape = (session.tapes ?? []).find((item) => item.id === activeTapeId)
      const recalled = recallCalculatorMemory(session)
      const message = !tape || tape.footing ? 'Recall is available on an editable tape.'
        : recalled === null ? 'Calculator memory is empty.'
        : 'error' in recalled ? recalled.error : `Recalled ${recalled.decimal} to the input. Press = to add a line.`
      if (tape && !tape.footing && recalled !== null && 'decimal' in recalled) setTapeBuffer(recalled.decimal)
      setStatus(message)
      return message
    }

    let message = 'Calculator memory is unavailable.'
    // A functional session mutation reads the latest binder, including an
    // agent update that arrived between the prior render and this click.
    // flushSync lets the keypad announce the actual result of that mutation.
    flushSync(() => applyWith((current) => {
      if (action === 'clear') {
        const cleared = clearCalculatorMemory(current)
        message = cleared === current ? 'Calculator memory is already empty.' : 'Calculator memory cleared.'
        return cleared
      }
      const tape = (current.tapes ?? []).find((item) => item.id === activeTapeId)
      if (!tape) { message = 'Choose a tape before using calculator memory.'; return current }
      const source: CalculatorMemorySource = tape.footing || !tapeBuffer ? { tape } : { tape, buffer: tapeBuffer }
      const result = action === 'add' ? addCalculatorMemory(current, source)
        : subtractCalculatorMemory(current, source)
      if ('error' in result) { message = result.error; return current }
      message = `${action === 'add' ? 'M+' : 'M−'} updated calculator memory.`
      return result.session
    }))
    setStatus(message)
    return message
  }, [activeTapeId, tapeBuffer, session, applyWith])

  /**
   * One key router for the tape, used by BOTH the keyboard and the on-screen
   * keypad — so a button and a keystroke can never drift apart.
   *
   * The transition itself lives in the model (`tapeKeyPress`) so it is verified
   * headlessly; this only owns what needs React: the buffer, the undo entry,
   * and the status line.
   */
  const tapeKey = useCallback(
    (key: string) => {
      const id = activeTapeId
      if (!id) return
      const tape = (session.tapes ?? []).find((t) => t.id === id)
      if (!tape) return

      if (key === 'Escape') {
        // An untouched tape shouldn't linger as an empty card on the workpaper.
        if (tape.entries.length === 0 && !tapeBuffer && !tape.title) {
          apply(removeTapes(session, [id]), 'Tape discarded.')
        }
        setTapeBuffer('')
        setTapeOp('+')
        setActiveTapeId(null)
        return
      }
      if (tape.footing) {
        setStatus('This tape has a recorded footing comparison. Start a new tape for changes.')
        return
      }

      const before = { entries: tape.entries, buffer: tapeBuffer, op: tapeOp }
      const after = tapeKeyPress(before, key)
      if (after === before) {
        // The one refusal worth explaining rather than ignoring.
        if (tapeOp === '÷' && parseAmount(tapeBuffer) === 0) {
          setStatus('Cannot divide by zero.')
        }
        return
      }

      if (after.entries.length > before.entries.length) {
        const error = tapeFitError({ ...tape, entries: after.entries }, session.pages.find(page => page.id === tape.page))
        if (error) { setStatus(error); return }
      }
      setTapeBuffer(after.buffer)
      setTapeOp(after.op)
      if (after.entries !== before.entries) {
        const total = formatAmount(tapeTotal(after.entries))
        const note =
          after.entries.length < before.entries.length
            ? `Line removed — total ${total}`
            : `${after.entries[after.entries.length - 1].op} ${formatTapeAmount(
                after.entries[after.entries.length - 1], after.entries.length === 1
              )} — total ${total}`
        apply(updateTape(session, id, { entries: after.entries }), note)
      }
    },
    [activeTapeId, tapeBuffer, tapeOp, session, apply]
  )

  const editTapeEntry = useCallback(
    (index: number, patch: Partial<TapeEntry>) => {
      if (!activeTapeId) return
      const tape = (session.tapes ?? []).find((item) => item.id === activeTapeId)
      const previous = tape?.entries[index]
      if (patch.value !== undefined && previous && patch.value === previous.value) return
      if (tape?.footing && (patch.value !== undefined || patch.op !== undefined)) {
        setStatus('This tape has a recorded footing comparison. Start a new tape for changes.')
        return
      }
      apply(updateTapeEntry(session, activeTapeId, index,
        patch.value !== undefined && previous?.source ? { ...patch, source: undefined } : patch), 'Tape line updated.')
    },
    [activeTapeId, session, apply]
  )

  const removeTapeLine = useCallback(
    (index: number) => {
      if (!activeTapeId) return
      if ((session.tapes ?? []).find((item) => item.id === activeTapeId)?.footing) {
        setStatus('This tape has a recorded footing comparison. Start a new tape for changes.')
        return
      }
      apply(removeTapeEntry(session, activeTapeId, index), 'Tape line removed.')
    },
    [activeTapeId, session, apply]
  )

  const pickTapeSource = useCallback((index: number | null, candidate: TapeSourceCandidate) => {
    if (!activeTapeId || !tapeSourceAvailable(session, candidate.source)) {
      setStatus('Printed figure is unavailable or its source has changed.')
      return
    }
    const tape = (session.tapes ?? []).find((item) => item.id === activeTapeId)
    if (!tape) return
    if (index !== null) {
      const op = tape.entries[index]?.op
      if (!op || !printedOperandMatchesOp(op, candidate.negative)) {
        setStatus('The printed sign does not match this line. Choose a matching figure or start a new line.')
        return
      }
    }
    if (tape.footing && (index === null || !tape.entries[index] ||
        Math.round(tape.entries[index].value * 100) !== Math.round(candidate.value * 100))) {
      setStatus('A checked tape can only relink the same line amount. Start a new tape for new figures.')
      return
    }
    const entry: TapeEntry = {
      value: candidate.value,
      op: index === null ? (candidate.negative ? '-' : '+') : (tape.entries[index]?.op ?? '+'),
      source: candidate.source,
      ...(index === null ? { note: '' } : {})
    }
    if (index === null) {
      const error = tapeFitError({ ...tape, entries: [...tape.entries, entry] },
        session.pages.find(page => page.id === tape.page))
      if (error) { setStatus(error); return }
    }
    const next = index === null
      ? pushTapeEntry(session, activeTapeId, entry)
      : updateTapeEntry(session, activeTapeId, index, { value: entry.value, source: entry.source })
    apply(next, `Linked ${formatAmount(candidate.value)} to a printed figure.`)
  }, [activeTapeId, session, apply])

  const jumpTapeSource = useCallback(async (target: TapeSource, origin?: TapeEvidenceOrigin) => {
    cancelFindSelection()
    const request = ++sourceJumpRequest.current
    // Remember the exact control (tape + line), or forget any earlier one.
    evidenceOrigin.current = origin ?? null
    pendingOriginFocus.current = null
    const page = session.pages.find((item) => item.id === target.page)
    const container = page ? sourceOf(session, page) : undefined
    if (!page || !container?.fingerprint?.sha256 || !tapeSourceAvailable(session, target)) {
      setSourceHighlight(null)
      setStatus('Source page is unavailable or has changed. Relink this line.')
      return
    }
    try {
      const startedAt = liveRevision.current
      const result = await window.wpt.pageWords(container.path, page.index, container.fingerprint.sha256)
      if (sourceJumpRequest.current !== request) return
      if (liveRevision.current !== startedAt || !result.ok) throw new Error('Source changed while opening it')
      const data = result.text as { pages?: Array<{ words?: unknown[]; source?: string; words_truncated?: boolean }> } | undefined
      const extracted = data?.pages?.[0]
      if (!extracted || extracted.source !== 'pdf' || extracted.words_truncated ||
          !sourceWordPresent(extracted.words ?? [], page, target)) throw new Error('Printed figure could not be verified')
      setCurrentId(page.id)
      setSelected(new Set([page.id]))
      showTapeSource({ ...target, context: sourceWordContext(extracted.words ?? [], page, target) ?? target.context })
      setStatus(`Showing printed figure ${target.text} on page ${session.pages.indexOf(page) + 1}.`)
    } catch {
      if (sourceJumpRequest.current !== request) return
      setSourceHighlight(null)
      setStatus('Printed figure could not be verified. Relink this line to a current source.')
    }
  }, [session, showTapeSource, cancelFindSelection])

  const compareStatedTotal = useCallback(async (raw: string, choice: TapeSourceCandidate | undefined,
    chosenRevision: number | undefined, signal: AbortSignal) => {
    if (!activeTapeId) return
    let verifiedSource: TapeSource | undefined
    if (choice) {
      if (chosenRevision !== liveRevision.current) {
        setStatus('The binder changed. Choose the stated figure again.')
        return
      }
      const target = choice.source
      const page = session.pages.find((item) => item.id === target.page)
      const src = page && sourceOf(session, page)
      if (!page || !src?.fingerprint?.sha256 || !tapeSourceAvailable(session, target)) {
        setStatus('The stated figure is unavailable. Choose it again.')
        return
      }
      const revision = liveRevision.current
      try {
        const read = await window.wpt.pageWords(src.path, page.index, src.fingerprint.sha256)
        if (signal.aborted) return
        if (revision !== liveRevision.current) throw new Error()
        const data = read.text as { pages?: Array<{ words?: unknown[]; words_truncated?: boolean; source?: string }> } | undefined
        const extracted = data?.pages?.[0]
        const figure = read.ok && extracted?.source === 'pdf' && !extracted.words_truncated && Array.isArray(extracted.words)
          ? verifiedFindFigure(extracted.words, page, target.fingerprint, target.sourceIndex,
            { text: target.text, rect: target.rect, source: 'native' }) : null
        if (!figure || figure.value !== choice.value || figure.negative !== choice.negative) throw new Error()
        verifiedSource = { ...figure.source, context: figure.context }
      } catch {
        if (!signal.aborted) setStatus('The stated figure could not be verified. Choose it again.')
        return
      }
    }
    const result = compareTapeToStated(session, activeTapeId, raw, verifiedSource)
    if ('error' in result) return setStatus(result.error)
    flushSync(() => applyWith((current) => current === session && !signal.aborted ? result.session : current))
    if (signal.aborted) return
    if (liveRefs.current.session !== result.session) {
      setStatus('The binder changed before footing. Check the figures again.')
      return
    }
    const tape = result.session.tapes?.find((item) => item.id === activeTapeId)
    setStatus(tape && Math.round(tapeTotal(tape.entries) * 100) === tape.footing?.expectedCents
      ? 'Tape matches the stated total.' : 'Tape does not foot. A review exception was recorded.')
  }, [activeTapeId, session, applyWith])

  // Dragging and captioning change the binder live but share one undo step per
  // gesture (see tape-history.ts). Each step runs inside the session updater so
  // it is ordered with every other commit and reads the session React holds.
  const runTapeGesture = useCallback((
    step: (gesture: TapeGesture | null, stacks: HistoryStacks, cur: Session) => HistoryTransition
  ) => {
    setSession((cur) => {
      const result = step(tapeGesture.current, { past: past.current, future: future.current }, cur)
      tapeGesture.current = result.gesture
      past.current = result.stacks.past
      future.current = result.stacks.future
      return result.session
    })
  }, [])

  const beginTapeMove = useCallback((id: string): symbol => {
    const token = Symbol('tape-move')
    runTapeGesture((_gesture, stacks, cur) =>
      ({ session: cur, stacks, gesture: beginGesture(token, 'move', id, cur) }))
    return token
  }, [runTapeGesture])

  const moveTape = useCallback((token: symbol, nx: number, ny: number) => {
    runTapeGesture((gesture, stacks, cur) => stepGesture(gesture, stacks, cur, token, { kind: 'move', nx, ny }))
  }, [runTapeGesture])

  const endTapeMove = useCallback((token: symbol, cancel: boolean) => {
    runTapeGesture((gesture, stacks, cur) => finishGesture(gesture, stacks, cur, token, cancel))
  }, [runTapeGesture])

  const beginTapeTitle = useCallback((id: string) => {
    runTapeGesture((_gesture, stacks, cur) =>
      ({ session: cur, stacks, gesture: beginGesture(Symbol('tape-title'), 'title', id, cur) }))
  }, [runTapeGesture])

  const titleTape = useCallback((id: string, title: string) => {
    runTapeGesture((gesture, stacks, cur) => {
      // Typing after an undo, or after anything else changed the binder, is a
      // new edit even though the field never lost focus.
      const open = gesture?.kind === 'title' && gesture.id === id && isLive(gesture, cur)
        ? gesture
        : beginGesture(Symbol('tape-title'), 'title', id, cur)
      return stepGesture(open, stacks, cur, open.token, { kind: 'title', title })
    })
  }, [runTapeGesture])

  const endTapeTitle = useCallback((id: string) => {
    runTapeGesture((gesture, stacks, cur) => gesture?.kind === 'title' && gesture.id === id
      ? finishGesture(gesture, stacks, cur, gesture.token, false)
      : { session: cur, stacks, gesture })
  }, [runTapeGesture])

  /**
   * Typed placement from the keypad: both axes are one undoable move. Bound to
   * the selected tape and the coordinates the entry was opened on; if either has
   * changed since, nothing is applied. The check runs on the session React holds
   * at commit time, so an agent push or a drag in between cannot slip past it.
   */
  const placeActiveTape = useCallback((
    expected: { tapeId: string; nx: number; ny: number },
    target: { nx: number; ny: number }
  ): TapePlacementOutcome => {
    if (expected.tapeId !== activeTapeId) {
      setStatus('The selected tape changed. Position was not applied.')
      return 'stale'
    }
    let outcome = 'stale' as TapePlacementOutcome
    flushSync(() => setSession((cur) => {
      const result = placeTapeOnce({ past: past.current, future: future.current }, cur, expected, target)
      outcome = result.outcome
      if (result.outcome !== 'moved') return cur
      tapeGesture.current = null
      past.current = result.stacks.past
      future.current = result.stacks.future
      return result.session
    }))
    setStatus(outcome === 'moved'
      ? `Tape moved to ${placementPercent(target.nx)}% across, ${placementPercent(target.ny)}% down. ${MOD}Z to undo.`
      : outcome === 'unchanged' ? 'Tape position unchanged.'
      : 'The tape moved or changed. Position was not applied.')
    return outcome
  }, [activeTapeId])

  /**
   * Reviewed paste from the keypad: the whole preview is one undoable append.
   * Like placement, the check runs on the session React holds at commit time, so
   * an agent push or edit between preview and confirm cannot slip past it. The
   * keypad buffer and operator are read, never changed.
   */
  const appendPastedAmounts = useCallback((preview: TapePastePreview): TapePasteOutcome => {
    if (preview.tapeId !== activeTapeId) {
      setStatus('The selected tape changed. Nothing was added.')
      return 'stale'
    }
    let outcome = 'stale' as TapePasteOutcome
    flushSync(() => setSession((cur) => {
      const result = commitTapePaste({ past: past.current, future: future.current }, cur, preview,
        { buffer: tapeBuffer, op: tapeOp })
      outcome = result.outcome
      if (result.outcome !== 'appended') return cur
      tapeGesture.current = null
      past.current = result.stacks.past
      future.current = result.stacks.future
      return result.session
    }))
    const count = preview.rows.length
    setStatus(outcome === 'appended'
      ? `Added ${count} pasted amount${count === 1 ? '' : 's'}. Total ${preview.totalText}. ${MOD}Z undoes them all.`
      : pasteOutcomeMessage(outcome))
    return outcome
  }, [activeTapeId, tapeBuffer, tapeOp])

  /** Insert one reviewed manual operand before a chosen row as one undoable step. */
  const insertTapeAmount = useCallback((preview: TapeInsertPreview): TapeInsertOutcome => {
    if (preview.tapeId !== activeTapeId) {
      setStatus('The selected tape changed. Nothing was added.')
      return 'stale'
    }
    let outcome = 'stale' as TapeInsertOutcome
    flushSync(() => setSession((cur) => {
      // Compare with live state, not the rendered props: the updater may be handed a
      // newer session than the one the draft's revision was rendered from.
      const result = commitTapeInsert({ past: past.current, future: future.current }, cur, preview,
        { revision: liveRevision.current, session: liveRefs.current.session })
      outcome = result.outcome
      if (result.outcome !== 'inserted') return cur
      tapeGesture.current = null
      past.current = result.stacks.past
      future.current = result.stacks.future
      return result.session
    }))
    setStatus(outcome === 'inserted'
      ? `Inserted ${preview.text.trim()} before line ${preview.index + 1}. Total ${preview.totalText}. ${MOD}Z undoes it.`
      : insertOutcomeMessage(outcome))
    return outcome
  }, [activeTapeId])

  const deleteTape = useCallback(
    (id: string) => {
      apply(removeTapes(session, [id]), `Tape deleted. ${MOD}Z to undo.`)
      setActiveTapeId(null)
      setTapeBuffer('')
    },
    [session, apply]
  )

  /** Clicking a tape puts you back in it — and brings the keypad back with it.
   *  Without this, closing the keypad left every tape a dead card. */
  const activateTape = useCallback((id: string | null) => {
    setActiveTapeId(id)
    if (id) {
      setKeypadOpen(true)
      setTapeBuffer('')
      setSelectedMarkId(null)
      setSelectedShapeId(null)
    }
  }, [])

  // -------------------------------------------------------------------- shapes

  /** Commit a drag as a shape. A stray click is not a shape. */
  const drawShape = useCallback(
    (pageId: string, nx: number, ny: number, nx2: number, ny2: number) => {
      if (!armed || !isShapeKind(armed.kind)) return
      if (!pages.some((p) => p.id === pageId)) return
      let [x2, y2] = [nx2, ny2]
      if (!isDragMeaningful(nx, ny, x2, y2)) {
        // A text note is PLACED, not sized — a plain click should give a box
        // to type in. Every other shape genuinely needs a drag.
        if (armed.kind !== 'textbox') return
        x2 = Math.min(1, nx + 0.3)
        y2 = Math.min(1, ny + 0.07)
      }
      const { session: next, id } = addShape(session, {
        page: pageId,
        kind: armed.kind,
        nx,
        ny,
        nx2: x2,
        ny2: y2,
        color: shapeColor,
        width: SHAPE_WIDTH_DEFAULT,
        ...(armed.kind === 'textbox' ? { text: '' } : {})
      })
      const kind = armed.kind
      const KEY: Record<string, string> = {
        rect: 'R',
        ellipse: 'O',
        line: 'L',
        arrow: 'A',
        highlight: 'H',
        textbox: 'N'
      }
      apply(
        next,
        toolLock
          ? `${kind} drawn — tool locked, drag out another. Esc or Keep tool to stop.`
          : `${kind} drawn — drag it to move, corners to resize. ${KEY[kind]} to draw another.`
      )
      // Don't select the shape we just drew while the tool is locked. Selecting
      // it puts resize handles under the cursor, and the very next drag is meant
      // to be a NEW shape — so the handles would silently resize the last one
      // instead of drawing.
      setSelectedShapeId(toolLock ? null : id)
      setSelectedMarkId(null)
      // Disarm after ONE shape, unlike the mark tools. A shape is drawn and
      // then adjusted; staying armed meant every click meant to grab it drew
      // another one on top instead. `toolLock` is the reviewer opting out of
      // that, for a run of boxes or circles down a page.
      if (!toolLock) setArmed(null)
    },
    [pages, armed, session, shapeColor, apply, toolLock]
  )

  const selectedShape = useMemo<Shape | null>(
    () => (session.shapes ?? []).find((x) => x.id === selectedShapeId) ?? null,
    [session.shapes, selectedShapeId]
  )

  const editShape = useCallback(
    (patch: Partial<Shape>, group?: symbol, cancel = false) => {
      if (!selectedShapeId) return
      applyInspector((prev) => {
        const shape = prev.shapes?.find((candidate) => candidate.id === selectedShapeId)
        if (!shape || Object.entries(patch).every(([key, value]) =>
          shape[key as keyof Shape] === value || (value === '' && shape[key as keyof Shape] === undefined))) return prev
        return updateShape(prev, selectedShapeId, patch)
      }, group, cancel)
    },
    [selectedShapeId, applyInspector]
  )

  // Dragging fires continuously; fold the gesture into one undo entry.
  const nudgeShape = useCallback((id: string, dx: number, dy: number) => {
    setSession((prev) => moveShape(prev, id, dx, dy))
  }, [])

  const deleteShape = useCallback(() => {
    if (!selectedShapeId) return
    apply(removeShapes(session, [selectedShapeId]), `Shape deleted. ${MOD}Z to undo.`)
    setSelectedShapeId(null)
  }, [selectedShapeId, session, apply])

  // -------------------------------------------------------------- page status

  const defs = useMemo(() => statusDefs(session), [session.statusDefs])
  const parts = useMemo(() => statusParts(session), [session.statusParts])
  const numberCfg = useMemo(() => numbering(session), [session.numbering])
  const counts = useMemo(() => statusCounts(session), [session.statuses, session.pages, session.statusDefs])
  const currentStatus = current ? statusOf(session, current.id) : null

  const applyStatus = useCallback(
    (statusId: string) => {
      const ids = targetIds()
      if (!ids.length) return
      const def = defs.find((d) => d.id === statusId)
      apply(
        setPageStatus(session, ids, statusId, session.reviewer ?? ''),
        `${ids.length} page(s) marked "${def?.label ?? statusId}".`
      )
    },
    [targetIds, session, apply, defs]
  )

  const clearStatus = useCallback(() => {
    const ids = targetIds()
    if (!ids.length) return
    apply(clearPageStatus(session, ids), `Status cleared on ${ids.length} page(s).`)
  }, [targetIds, session, apply])

  const addStatusDef = useCallback(
    (label: string) => {
      const id = `st_${session.seq + 1}`
      const used = new Set(defs.map((d) => d.color))
      const color =
        (SHAPE_COLOR_NAMES.find((c) => !used.has(c)) as StatusDef['color']) ?? 'blue'
      apply(
        { ...session, seq: session.seq + 1, statusDefs: [...defs, { id, label, color }] },
        `Status "${label}" added to the legend.`
      )
    },
    [session, defs, apply]
  )

  const editStatusDef = useCallback(
    (id: string, patch: Partial<StatusDef>) => {
      apply(
        { ...session, statusDefs: defs.map((d) => (d.id === id ? { ...d, ...patch } : d)) },
        'Legend updated.'
      )
    },
    [session, defs, apply]
  )

  const removeStatusDef = useCallback(
    (id: string) => {
      // Pages holding a status that no longer exists would render nothing and
      // silently lose their marking, so clear them with it.
      const held = Object.entries(session.statuses ?? {})
        .filter(([, v]) => v.status === id)
        .map(([k]) => k)
      const next = clearPageStatus(
        { ...session, statusDefs: defs.filter((d) => d.id !== id) },
        held
      )
      apply(next, held.length ? `Status removed — cleared from ${held.length} page(s).` : 'Status removed.')
    },
    [session, defs, apply]
  )

  const setParts = useCallback(
    (patch: Partial<StatusParts>) => {
      apply({ ...session, statusParts: { ...parts, ...patch } }, 'Status options updated.')
    },
    [session, parts, apply]
  )

  // ----------------------------------------------------------- custom stamps

  /** Save letters as a reusable stamp, and arm it immediately. */
  const addStampNamed = useCallback(
    (raw: string, meaning: string) => {
      const text = normalizeStamp(raw)
      if (!text) return
      try {
        const next = addPaletteStamp(session, text, meaning)
        if (next !== session) apply(next, `Stamp "${text}" saved to the palette.`)
        setArmed({ kind: 'text', text })
      } catch (error) {
        setStatus(`Could not add "${text}": ${(error as Error).message}. Review the existing meaning in Legend.`)
      }
    },
    [session, apply]
  )

  const dropStamp = useCallback(
    (text: string) => {
      apply(removeStamp(session, text), `Stamp "${text}" removed from the palette.`)
      setArmed((cur) => (cur?.kind === 'text' && cur.text === text ? null : cur))
    },
    [session, apply]
  )

  const addGraphicNamed = useCallback((definition: GraphicStamp, asset: GraphicAsset,
    decision?: 'keep-existing' | 'use-imported') => {
    const next = addGraphicStamp(session, definition, asset, decision)
    if (next !== session) apply(next, `Graphic stamp “${definition.label}” saved to the palette.`)
    const selected = next.graphicStamps?.find((stamp) => stamp.label === definition.label)
    const selectedAsset = selected && next.graphicAssets?.[selected.assetId]
    if (selected && selectedAsset) setArmed({ kind: 'graphic', text: selected.label,
      graphic: { stamp: { ...selected }, asset: { ...selectedAsset } } })
  }, [session, apply])

  const armGraphic = useCallback((label: string) => {
    const selected = session.graphicStamps?.find((stamp) => stamp.label === label)
    const asset = selected && session.graphicAssets?.[selected.assetId]
    if (!selected || !asset) {
      setStatus('Graphic stamp artwork is unavailable. Choose a stamp again.')
      return
    }
    setArmed({ kind: 'graphic', text: label,
      graphic: { stamp: { ...selected }, asset: { ...asset } } })
  }, [session])

  const dropGraphic = useCallback((label: string) => {
    apply(removeGraphicStamp(session, label), `Graphic stamp “${label}” removed from the palette. Placed marks keep their artwork and meaning.`)
    setArmed((cur) => cur?.kind === 'graphic' && cur.text === label ? null : cur)
  }, [session, apply])

  // --------------------------------------------------------------- persistence

  /**
   * Autosave, to the invisible sibling — never to the binder.
   *
   * Writing the binder means rebuilding the whole PDF, which is not something
   * to do on a timer. Edits land in a small JSON file beside it and are only
   * folded into the binder when the user saves; the sibling is deleted on a
   * clean close, so its presence at open time means the app did not close
   * cleanly. This is the invisible scratch file, not a second document.
   */
  // Until the first Save, a PDF that was opened keeps its autosave under its own name.
  const autosaveHome = binderPath ?? openedOriginal?.path ?? null
  const editsShown = useRef('')
  useLayoutEffect(() => {
    madeFrom.current = lineage({ ...newSession(), ...madeFrom.current }, session)
    // A redo that was given up, or a step older than the undo history, no longer needs its private file.
    // The history can be updated just after the document (`footingStore.commit`), so it is read once that is done.
    const timer = window.setTimeout(() => {
      const edits = [...new Set([liveRefs.current.session, ...past.current, ...future.current]
        .flatMap((entry) => entry.sources.map((source) => source.path)).filter((file) => file.endsWith('.wpt-working.pdf')))].sort()
      const shown = edits.join('\n')
      if (shown === editsShown.current) return
      editsShown.current = shown
      window.wpt.editsInUse(edits)
    }, 0)
    return () => window.clearTimeout(timer)
  }, [session])
  /** The document exactly as it was opened: there is no work in it to keep. */
  const untouched = useRef<string | null>(null)
  const autosaveFailed = useRef(false)
  useLayoutEffect(() => {
    untouched.current = openedOriginal && !openedOriginal.recovered ? serializedSession : null
    // Only the moment of opening counts, not the edits after it.
  }, [openedOriginal]) // eslint-disable-line react-hooks/exhaustive-deps
  useLayoutEffect(() => {
    const before = autosavedBinder.current
    if (before && before !== autosaveHome) {
      // The document was saved under another name, or another one took over.
      autosavedBinder.current = null
      void window.wpt.discardBinderAutosave(before).catch(() => {})
    }
    const working = dirty && (!!binderPath || serializedSession !== untouched.current)
    // Until something on disk holds this work, a crash is reported at the next start.
    window.wpt.noteUnsavedWork(working ? autosaveHome ?? session.sources[0]?.name ?? 'an unsaved binder' : null)
    if (!autosaveHome) return
    if (!working) {
      // Undo went back to the saved version, or a save just finished. A leftover
      // autosave would offer the undone work again after a crash. Only one this
      // window wrote is removed; main runs it after any write already started.
      if (autosavedBinder.current !== autosaveHome) return
      autosavedBinder.current = null
      void window.wpt.discardBinderAutosave(autosaveHome).catch(() => {})
      return
    }
    const timer = window.setTimeout(() => {
      autosavedBinder.current = autosaveHome
      void window.wpt.autosaveBinder(autosaveHome, remembering(session)).then(() => {
        autosaveFailed.current = false
        if (liveRefs.current.session === session) window.wpt.noteUnsavedWork(null)
      }, () => {
        // An autosave that cannot be written must not interrupt editing, but it
        // must not pass in silence either. Say so once, not after every change.
        if (autosaveFailed.current) return
        autosaveFailed.current = true
        setStatus('LedgerPDF could not keep a recovery copy of your latest changes. Save soon.')
      })
    }, 1500)
    return () => window.clearTimeout(timer)
  }, [session, serializedSession, binderPath, autosaveHome, dirty])

  /**
   * Core write. Takes the session explicitly — never reads render-time state.
   *
   * `flatten` and `embedSession` are opposites, and that is the whole model:
   * a working save carries the editable session and marks you can still move,
   * the copy that leaves the firm carries neither.
   */
  const writeBinder = useCallback(
    async (
      target: Session,
      out: string,
      opts: {
        flatten?: boolean
        reveal?: boolean
        ticket?: string
        bookmarkIndexPreviewId?: string
        accessible?: boolean
        accessibleMeta?: AccessibleExportChoice
      } = {}
    ) => {
      const { flatten = false, reveal = false, ticket, bookmarkIndexPreviewId, accessible, accessibleMeta } = opts
      setBusy(true)
      setStatus(flatten ? 'Preparing copy…' : 'Saving…')
      try {
        // Saved under another name, the binder that was open is one more file this document was made from.
        const from = flatten ? null : liveRefs.current.binderPath
        const documentId = liveDocumentId.current
        const sha256 = from && from !== out ? await window.wpt.binderSha256(from).catch(() => undefined) : undefined
        const before: Lineage = from && from !== out ? { originalPaths: [from], ...(sha256 ? { originals: [sha256] } : {}) } : {}
        const kept = { ...remembering(target), ...lineage(remembering(target), { ...newSession(), ...before }) }
        const res = await window.wpt.exportBinder(
          toExportSpec(kept, out, { pageCounts, flatten, embedSession: !flatten,
            includeVariance: includeTapeVariance,
            ...(flatten && bookmarkIndexPreviewId ? { bookmarkIndexPreviewId } : {}),
            ...(accessible ? { accessible: true, ...(accessibleMeta ? { accessibleMeta } : {}) } : {}) }),
          ticket,
          {
            files: kept.originalPaths ?? [],
            sha256s: kept.originals ?? []
          }
        )
        if (res.ok) {
          if (documentId === liveDocumentId.current) madeFrom.current = lineage({ ...newSession(), ...madeFrom.current }, { ...newSession(), ...before })
          const r = res.result as {
            pages: number
            marks: number
            check_problems: string[]
            session_bytes?: number
            accessible?: unknown
          }
          const clean = r.check_problems.length === 0
          setStatus(
            flatten
              ? `Copy for sending saved to ${baseName(out)} — ${r.pages} page${r.pages === 1 ? '' : 's'}, ${r.marks} mark(s) printed on permanently${
                  r.accessible ? ' · PDF/UA tags written (conformance pending independent veraPDF validation)' : ''
                }`
              : `Saved ${baseName(out)} — ${r.pages} page${r.pages === 1 ? '' : 's'}${
                  clean ? '' : ` · ${r.check_problems.length} validation warning(s)`
                }`
          )
          if (reveal) await window.wpt.reveal(out)
        } else {
          setStatus(writeFailureStatus(flatten, res.error, {
            destination: out,
            sources: locatableSources(target).flatMap((entry) => {
              const held = target.sources.find((candidate) => candidate.id === entry.id)
              return held ? [{ path: held.path, canLocate: entry.canLocate }] : []
            })
          }))
        }
        return res
      } finally {
        setBusy(false)
      }
    },
    [pageCounts, includeTapeVariance]
  )

  /**
   * Save the binder. One file, one action.
   *
   * The first save of an opened PDF makes a separate edited copy beside it.
   * `over` replaces the original instead, after main asks. Nothing else does:
   * main refuses the original's name when it is picked in the Save As window.
   * Every later save asks too: replace the file, or make a separate copy.
   */
  const saveBinder = useCallback(
    async (forceDialog = false, over = false) => {
      if (!pages.length) return setStatus('Nothing to save yet — add some pages.')
      if (saving.current || opening.current) return setStatus('Wait for the current open or save to finish, then try again.')
      saving.current = true
      try {
        if (over && !openedOriginal) {
          return setStatus(binderPath ? 'There is no separate original. Use Save, which asks before it replaces this file.'
            : 'There is no original to save over. Use Save.')
        }
        let target = session
        let out = over ? openedOriginal!.path : forceDialog ? null : binderPath
        const revision = liveRevision.current
        const documentId = liveDocumentId.current
        const changedMeanwhile = (): boolean =>
          revision !== liveRevision.current || documentId !== liveDocumentId.current ||
          session !== liveRefs.current.session || binderPath !== liveRefs.current.binderPath ||
          pageCounts !== pageCountsRef.current || includeTapeVariance !== includeTapeVarianceRef.current
        const ticket = crypto.randomUUID()
        if (out && !over) {
          const answer = await window.wpt.askReplace(out, ticket)
          if (answer === 'cancel') return setStatus(`Nothing was saved. ${baseName(out)} was not changed.`)
          if (changedMeanwhile()) return setStatus('The binder changed while you were answering. Review it and save again.')
          if (answer === 'copy') out = null
        }
        if (!out) {
          const name = binderPath ? `${baseName(binderPath).replace(/\.pdf$/i, '')} (editable copy).pdf`
            : firstSaveName(binderStem, [...(openedOriginal ? [openedOriginal.path] : []),
              ...session.sources.flatMap((source) => [source.path, source.name])])
          // Beside the PDF that was opened, which is where a person looks for the edited one.
          const folder = !binderPath && openedOriginal
            ? openedOriginal.path.slice(0, openedOriginal.path.length - baseName(openedOriginal.path).length) : ''
          out = await window.wpt.chooseBinderOutput(folder + name, ticket)
          if (!out) return
          if (changedMeanwhile()) {
            return setStatus('The binder changed while choosing a destination. Review it and save again.')
          }
          if (out === workingSourceOwner.current && out !== binderPath) {
            return setStatus('This file is still the source of the active binder. Choose a different name.')
          }
        }
        // Picking the original in a Save window is not asking for this. Main refuses that name.
        const replaced = over ? openedOriginal : null
        if (replaced) {
          const { sha256 } = replaced
          const answer = await window.wpt.saveOverOriginal(out, sha256, ticket, originalPagesKept(session, sha256))
            .catch((): SaveOverOriginalResult => ({ ok: false,
              error: 'LedgerPDF could not prepare the save. Check the free space on this computer. Your work is still open.' }))
          if (!answer.ok) {
            return setStatus(answer.cancelled ? 'Nothing was saved. The original was not changed.' : `Nothing was saved. ${answer.error}`)
          }
          try {
            // The document and its undo history read the old bytes from the private copy from now on.
            const move = (entry: Session): Session => repointSourceFile(entry, replaced.path, sha256, answer.snapshot)
            target = move(session)
            if (liveRefs.current.session !== session) {
              return setStatus('The binder changed while you were answering. Review it and save again.')
            }
            flushSync(() => setSession((prev) => (prev === session ? target : prev)))
            if (liveRefs.current.session !== target) {
              return setStatus('The binder changed while you were answering. Review it and save again.')
            }
            past.current = past.current.map(move)
            future.current = future.current.map(move)
          } finally {
            if (!sessionsReadFile(answer.snapshot, liveRefs.current.session, ...past.current, ...future.current)) {
              window.wpt.editsNotUsed([answer.snapshot])
            }
          }
        }
        const res = await writeBinder(target, out, { ticket })
        if (!res.ok) return
        if (replaced) setOpenedOriginal(null)
        // Only now is the file on disk the thing on screen.
        lastSaved.current = JSON.stringify(target)
        // Cancel any pending old-path autosave timer before discarding the
        // old recovery file. Main serializes writes that already started.
        flushSync(() => setBinderPath(out))
        if (binderPath && binderPath !== out) {
          if (binderPath === workingSourceOwner.current) {
            await window.wpt.discardBinderAutosave(binderPath).catch(() => {
              setStatus(`Saved ${baseName(out)}. The previous binder’s recovery file could not be removed.`)
            })
          } else {
            await window.wpt.releaseBinder(binderPath)
          }
        }
        if (!replaced && openedOriginal && !binderPath) {
          // The first separate copy. Say what stayed behind, because the copy is what people send and file.
          const missing = await window.wpt.notInCopy(openedOriginal.path, originalPagesKept(target, openedOriginal.sha256)).catch(() => [])
          if (missing.length) {
            setStatus(`Saved ${baseName(out)}. This copy does not have the original’s ${missing.map((one) => one.replace(/^a /, '')).join(' or ')}. The original still does.`)
          }
        }
      } finally {
        saving.current = false
      }
    },
    [session, pages.length, binderPath, openedOriginal, binderStem, writeBinder, pageCounts, includeTapeVariance]
  )

  /**
   * The copy that leaves the firm: marks printed permanently onto the page,
   * no editable session inside. Deliberately a separate destination — it must
   * never overwrite the working binder.
   */
  // The first click approves only the displayed revision and export options.
  // Returning to the same values after an edit must still require a new click.
  const sendRevision = liveRevision.current
  const sendDocument = liveDocumentId.current
  const sendToken = useMemo(() => Symbol(), [
    session, sendRevision, sendDocument, binderPath, pageCounts, includeTapeVariance, indexIncluded, activeIndexPreview,
    accessibleExport, accessibleTitle, accessibleLang, accessibleStructure
  ])
  // Page numbers typed into the preflight mean this order of these sources in this open binder.
  const structureContext = useMemo(
    () => structureContextFor(session, sendDocument, (index) => formatBinderPageLabel(session, index)),
    [session, sendDocument]
  )
  const sendAnywayArmed = confirmedSend === sendToken
  const chooseAndWriteRecipient = useCallback(async (
    indexChoice?: { key: string; previewId: string },
    accessibleChoice?: AccessibleExportChoice
  ) => {
    if (!liveRefs.current.session.pages.length) return setStatus('Nothing to send yet — add some pages.')
    const stillReviewed = () => sendRevision === liveRevision.current && sendDocument === liveDocumentId.current &&
      liveRefs.current.session === session && liveRefs.current.binderPath === binderPath &&
      pageCountsRef.current === pageCounts && includeTapeVarianceRef.current === includeTapeVariance
    if (!stillReviewed()) return setStatus('The binder changed. Review it again before sending.')
    const indexStillCurrent = (): boolean => {
      if (!indexChoice) return true
      try { return JSON.stringify(bookmarkIndexPlan(liveRefs.current.session, { pageCounts: pageCountsRef.current })) === indexChoice.key }
      catch { return false }
    }
    if (!indexStillCurrent()) return setStatus('The binder changed after the index preview. Review its index again before saving.')
    const out = await window.wpt.chooseBinderOutput(`${binderStem} (copy to send).pdf`)
    if (!out) return
    if (!stillReviewed() || !indexStillCurrent()) {
      setStatus(indexChoice
        ? 'The binder changed while choosing a destination. Review its index again before saving.'
        : 'The binder changed while choosing a destination. Review it again before saving.')
      return
    }
    const target = session
    // A refusal, not a warning. Writing a flattened copy over the binder you
    // have open destroys the editable session inside it — the marks stop being
    // marks and become ink, and there is no saving again to undo it. That is
    // the only irreversible thing this app can do to a file, so it is the one
    // place a message you can click past is not enough.
    if (liveRefs.current.binderPath && out === liveRefs.current.binderPath) {
      return setStatus(
        'Refused — that is the binder you are working in. A flattened copy cannot be edited again, ' +
          'and writing it here would take the editable session with it. Choose a different name.'
      )
    }
    if (openedOriginal?.path === out) {
      return setStatus('Nothing was saved. That is the original PDF you opened. Choose a different name for the copy.')
    }
    try {
      await writeBinder(target, out, {
        flatten: true,
        reveal: true,
        bookmarkIndexPreviewId: indexChoice?.previewId,
        ...(accessibleChoice ? { accessible: true, accessibleMeta: accessibleChoice } : {})
      })
    } catch {
      setStatus('Copy failed. The working binder and any earlier recipient copy are unchanged.')
    }
  }, [binderStem, writeBinder, sendRevision, sendDocument, session, binderPath, openedOriginal, pageCounts, includeTapeVariance])

  const writeCopyToSendOut = useCallback(async (
    choice?: { key: string; previewId: string },
    accessibleChoice?: AccessibleExportChoice
  ) => {
    if (saving.current || opening.current) return setStatus('Wait for the current open or save to finish, then try again.')
    saving.current = true
    try {
      await chooseAndWriteRecipient(choice, accessibleChoice)
    } catch {
      setStatus('Could not prepare the copy. Check the destination and try again.')
    } finally {
      saving.current = false
    }
  }, [chooseAndWriteRecipient])

  /** Show what the binder itself can prove before making the permanent copy. */
  const saveCopyToSendOut = useCallback(() => {
    if (saving.current || opening.current) return setStatus('Wait for the current open or save to finish, then try again.')
    if (!pages.length) return setStatus('Nothing to send yet — add some pages.')
    clearIndexChoice()
    setConfirmedSend(null)
    setAccessibleExport(false)
    setAccessibleTitle('')
    setAccessibleLang('')
    setAccessibleStructure(null)
    setSendPreflightOpen(true)
  }, [pages.length, clearIndexChoice])

  /** Load a session into the editor, replacing whatever is open. */
  const adoptSession = useCallback(
    (next: Session, path: string | null, note: string, clean: boolean) => {
      cancelFindSelection()
      const sourceIds = new Set([...liveRefs.current.session.sources, ...next.sources].map(source => source.id))
      for (const id of sourceIds) forgetDoc(id)
      liveDocumentId.current = crypto.randomUUID()
      window.wpt.documentReplaced(path, next.sources.map((source) => source.path))
      liveRefs.current.documentId = liveDocumentId.current
      past.current = []
      future.current = []
      madeFrom.current = {}
      editsShown.current = ''
      lastSaved.current = clean ? JSON.stringify(next) : `${JSON.stringify(next)} `
      workingSourceOwner.current = path
      setSession(next)
      setArmed(null)
      setLocateChoices(null)
      setBinderPath(path)
      setOpenedOriginal(null)
      setSelected(new Set())
      setCurrentId(next.pages[0]?.id ?? null)
      setStatus(note)
    },
    [cancelFindSelection]
  )

  /**
   * Locate original: a person points a reviewed source at the file that was
   * moved or renamed.
   *
   * Reachable from a control that is always on screen, never from a Save error,
   * because a missing source can make Save throw before the engine returns any
   * message to hang a button on. It reuses the relink chooser (which grants read
   * access to exactly the file the person picks) and the engine probe, then lets
   * locate-original.ts decide. A refusal of any kind (cancel, unreadable file,
   * wrong document, a binder that changed meanwhile) leaves the session, the undo
   * stack and the redo stack untouched. The change itself is committed with a
   * synchronous flush of a pure updater that revalidates against the newest state,
   * and success is announced only after the commit effect confirms it. Success
   * changes one source path, is not written to disk, and adds no undo entry of its
   * own; earlier undo and redo snapshots are carried onto the new path instead.
   */
  const locateOriginal = useCallback(async (sourceId: string) => {
    if (locating.current) return
    locating.current = true
    try {
      const documentId = liveDocumentId.current
      const started = liveRefs.current.session
      const before = started.sources.find((source) => source.id === sourceId)
      const early = locateRefusalFor(started, sourceId)
      if (!before || early) {
        return setStatus(locateRefusalMessage(early ?? 'unknown-source', before?.name ?? 'This source'))
      }
      const chosen = await window.wpt.relinkSource(before.name)
      if (!chosen) return setStatus('Locate cancelled. The binder was not changed.')
      const checked = await window.wpt.probe(chosen)
      const probe = checked.ok && checked.probe ? (checked.probe as ProbeWire) : null
      const stale = 'The binder changed while you were choosing a file. Nothing was changed. Choose Locate original again.'
      // Early, friendly refusal against what is on screen. It is only a fast
      // path: the commit below decides again against the newest state.
      const live = liveRefs.current.session
      if (liveDocumentId.current !== documentId) return setStatus(stale)
      const precheck = relocateSource(live, sourceId, probe)
      if (!precheck.ok) return setStatus(locateRefusalMessage(precheck.reason, before.name))
      if (!probe) return setStatus(locateRefusalMessage('unreadable-candidate', before.name))
      // Commit synchronously so the result is known before anything is said.
      // The updater is pure and revalidates generation, source identity and
      // original path, eligibility and the exact candidate against the state
      // React holds right now. The commit effect rewrites undo and redo only if
      // this very relocation committed. Otherwise the ticket stays unconsumed.
      const ticket: LocateTicket = { documentId, sourceId, before, probe }
      locateTicket.current = ticket
      locateSettled.current = null
      try {
        flushSync(() => setSession((prev) => commitRelocation(prev, ticket, liveDocumentId.current)))
      } finally {
        locateTicket.current = null
      }
      const committed = locateSettled.current === ticket
      locateSettled.current = null
      if (!committed) return setStatus(stale)
      setStatus(`Located the original ${before.name}. Nothing is saved yet. Save to keep the new location.`)
    } catch {
      setStatus('Locate original could not finish. The binder was not changed.')
    } finally {
      locating.current = false
    }
  }, [])

  /** One source goes straight to the chooser; several ask which one was moved. */
  const startLocateOriginal = useCallback(() => {
    const choices = locatableSources(liveRefs.current.session)
    if (choices.length === 0) return setStatus(locateRefusalMessage('working-copy', ''))
    if (choices.length === 1) return void locateOriginal(choices[0].id)
    setLocateChoices(choices)
  }, [locateOriginal])

  /**
   * `fromDevSeam` skips the unsaved-changes question, and ONLY the dev seam may.
   *
   * The guard used to be `!devPath`, on the reasoning that a path could only
   * come from a scripted run. That stopped being true the moment Finder's
   * double-click started working: opening a second binder from the Finder would
   * have replaced an edited one with no question asked, which is silent data
   * loss on a workpaper. A path from the OS is a person choosing a file, and a
   * person gets asked.
   */
  const loadBinder = useCallback(async (target?: string, fromDevSeam = false) => {
    const revision = liveRevision.current
    const documentId = liveDocumentId.current
    const unchanged = () => revision === liveRevision.current && documentId === liveDocumentId.current &&
      binderPath === liveRefs.current.binderPath
    const changedMessage = 'Open cancelled — the current binder changed. Review your changes and open the file again.'
    if (!fromDevSeam && dirty && !(await window.wpt.confirmDiscard())) return
    if (!unchanged()) return setStatus(changedMessage)

    const previousBinder = binderPath
    const sourceOwner = workingSourceOwner.current
    const releasePrevious = async (next: string | null): Promise<void> => {
      if (previousBinder && previousBinder !== next) await window.wpt.releaseBinder(previousBinder)
      if (sourceOwner && sourceOwner !== previousBinder && sourceOwner !== next) {
        await window.wpt.releaseBinder(sourceOwner)
      }
    }
    const releaseFailedNext = async (next: string): Promise<void> => {
      if (previousBinder !== next && sourceOwner !== next) await window.wpt.releaseBinderPreservingAutosave(next)
    }

    const cancelChanged = async (next: string | null) => {
      if (next) await releaseFailedNext(next)
      setStatus(changedMessage)
    }
    const commitOpen = async (next: Session, path: string | null, note: string, clean: boolean): Promise<true | void> => {
      if (!unchanged()) return cancelChanged(path)
      // No await between checking the outgoing revision and publishing the new
      // live target. Releasing the old files first would leave a lost-edit gap.
      flushSync(() => adoptSession(next, path, note, clean))
      await releasePrevious(path)
      return true
    }

    const res = await window.wpt.openBinder(target)
    if (!res) return
    if (!unchanged()) return cancelChanged(res.kind === 'binder' ? res.path : null)

    if (res.kind === 'error') {
      return setStatus(`Cannot open ${baseName(res.path)} — ${plainError(res.error, 'the file could not be read. It may be damaged.')}`)
    }

    // An ordinary PDF with nothing of ours inside. When someone tells the OS or
    // the Open button to open a PDF in LedgerPDF, they want to SEE it — so start
    // a binder from it and show it, rather than an empty screen and a status line
    // that says "use Add files". That message read as "open is broken": it sent
    // a maintainer hunting a bug that was not there, because the plain original and
    // the -LedgerPDF binder look alike in Finder and only the latter carries a
    // session. Importing is exactly what the comment in openBinderAt already
    // intended ("hand it back for import, not an error"); it just was not done.
    if (res.kind === 'plain') {
      const probed = await window.wpt.probe(res.path)
      if (!probed.ok || !probed.probe) {
        return setStatus(`Cannot open ${baseName(res.path)} — ${plainError(probed.error, 'the file could not be read. It may be damaged.')}`)
      }
      // A fresh binder, not appended to whatever was open: "Open" replaces, and
      // the unsaved-changes guard at the top of this function already protected
      // anything the person had not saved.
      const plainProbe = probed.probe as ProbeWire
      const crash = await recoverOriginal(plainProbe)
      if (!unchanged()) return cancelChanged(null)
      if (crash === 'cancel') return setStatus('Open cancelled. The unsaved recovery file was preserved.')
      if (crash) {
        const opened = await commitOpen(crash.session, null, recoveredNote(crash), false)
        if (opened) keepRecovered(crash)
        return opened
      }
      const fresh = addSource(newSession(), plainProbe)
      // Import caveats (for example bookmarks that could not be kept exactly)
      // must not vanish just because the file was opened rather than added.
      const caveats = [...(plainProbe.warnings ?? []), ...(plainProbe.sheet?.warnings ?? [])]
      const sha256 = plainProbe.fingerprint?.sha256
      const opened = await commitOpen(
        fresh,
        null,
        (res.flattened
          ? `Opened flattened copy as a new binder — its existing marks are permanent ink and cannot be clicked. New marks you add will be editable.`
          : `Opened ${baseName(res.path)} — a new binder from this PDF. Add more, mark it up, then Save.`) +
          (caveats.length ? ` ${caveats.join(' · ')}` : ''),
        true
      )
      if (opened && sha256 && fresh.sources[0]?.kind === 'pdf') setOpenedOriginal({ path: plainProbe.path, sha256 })
      return opened
    }

    // ---- a saved binder
    if (res.kind === 'binder') {
      const parsed = parseSession(res.session)
      if ('error' in parsed) {
        await releaseFailedNext(res.path)
        return setStatus(`Cannot open ${baseName(res.path)} — ${parsed.error}`)
      }
      if (!res.payloadIntact) {
        await releaseFailedNext(res.path)
        return setStatus(
          `Cannot open ${baseName(res.path)} — the saved marks inside it are damaged.`
        )
      }
      const probed = await window.wpt.probe(res.workingPath)
      if (!probed.ok || !probed.probe) {
        await releaseFailedNext(res.path)
        return setStatus(`Cannot read ${baseName(res.path)} — ${plainError(probed.error, 'the file could not be read. It may be damaged.')}`)
      }
      const known = keepKnownPages(parsed.session, res.pageIds)
      const rebound = rebindToBinder(
        known.session,
        probed.probe as ProbeWire,
        res.workingPath,
        baseName(res.path),
        res.changedEvidencePageIds,
        res.uncroppedPages
      )
      if (rebound.error) {
        await releaseFailedNext(res.path)
        return setStatus(`Cannot open ${baseName(res.path)} — ${rebound.error}`)
      }

      let nextSession = rebound.session
      let recoveredAutosave = false
      let notRestored = ''

      if (res.pendingAutosave !== undefined) {
        if (!unchanged()) return cancelChanged(res.path)
        const recovery = recoverBinderAutosave(
          res.pendingAutosave,
          known.session,
          rebound.session,
          probed.probe as ProbeWire,
          res.workingPath,
          baseName(res.path),
          res.changedEvidencePageIds,
          res.uncroppedPages
        )
        const choice = await window.wpt.chooseAutosave(
          res.path,
          recovery.savedAt,
          !('error' in recovery),
          'error' in recovery ? undefined : recovery.notRestored
        )
        if (!unchanged()) return cancelChanged(res.path)
        if (choice === 'cancel') {
          await releaseFailedNext(res.path)
          return setStatus(
            'error' in recovery
              ? `Open cancelled — the recovery file was preserved because ${recovery.error}.`
              : 'Open cancelled — the unsaved recovery file was preserved.'
          )
        }
        if (choice === 'saved') {
          try {
            await window.wpt.discardBinderAutosave(res.path)
          } catch {
            await releaseFailedNext(res.path)
            return setStatus(
              `Open cancelled — LedgerPDF could not discard the recovery file, so it was preserved.`
            )
          }
        } else if (!('error' in recovery)) {
          nextSession = recovery.session
          recoveredAutosave = true
          if (recovery.notRestored) notRestored = ` Not recovered: ${recovery.notRestored}.`
        }
      }

      // The pages moved since this session was written. The marks will load and
      // will look fine, and some of them will be in the wrong place. Say that
      // plainly rather than opening quietly.
      const moved = !res.geometryMatches
      // Only tape-linked pages disable source jumps. A changed signed page shows
      // as a changed sign-off in Review instead.
      const changedEvidenceCount = res.changedLinkedEvidencePageIds.length
      const lost = known.replaced ? replacedPagesMessage(known.replaced) : ''

      return commitOpen(
        nextSession,
        res.path,
        moved
          ? `${recoveredAutosave ? 'Recovered unsaved changes in' : 'Opened'} ${baseName(res.path)} — WARNING: ${lost || `another program changed the pages since this was saved, so marks may no longer line up. Check before relying on them${recoveredAutosave ? ', then Save.' : '.'}`}${changedEvidenceCount ? ` ${changedEvidenceCount} affected source jump(s) are disabled until relinked; footing exceptions remain open.` : ''}`
          : recoveredAutosave
            ? `Recovered unsaved changes in ${baseName(res.path)} — review them, then Save to make them permanent.${notRestored}${changedEvidenceCount ? ` ${changedEvidenceCount} affected source jump(s) are disabled until relinked; footing exceptions remain open.` : ''}`
            : `Opened ${baseName(res.path)} — ${nextSession.pages.length} pages.${res.pagesReordered ? ' Another program changed the page order. Marks and tapes followed their pages.' : ''}${changedEvidenceCount ? ` ${changedEvidenceCount} affected source jump(s) are disabled until relinked; footing exceptions remain open.` : ''}`,
        !moved && !recoveredAutosave
      )
    }

    // ---- the older two-file format, opened once so it can be converted
    if (res.session === undefined) {
      return setStatus(`Cannot open session — ${plainError(res.error, 'the file could not be read. It may be damaged.')}`)
    }
    let parsed = parseSession(res.session)
    let recovered = !!res.recoveredFrom
    if ('error' in parsed && res.recoverySession !== undefined) {
      const fallback = parseSession(res.recoverySession)
      if (!('error' in fallback)) {
        parsed = fallback
        recovered = true
      }
    }
    if ('error' in parsed) return setStatus(`Cannot open session — ${parsed.error}`)
    const resolvedSources: SourceDoc[] = []

    for (const source of parsed.session.sources) {
      let candidate: string | null = source.path
      let probe: ProbeWire | null = null

      if (candidate) {
        const checked = await window.wpt.probe(candidate)
        if (checked.ok && checked.probe) {
          probe = checked.probe as ProbeWire
        }
      }

      if (!candidate || !probe || !sourceMatches(source, probe)) {
        const replacement = await window.wpt.relinkSource(source.name)
        if (!replacement) {
          return setStatus(
            `Open cancelled — locate the original ${source.name} to preserve mark/page integrity.`
          )
        }
        const checked = await window.wpt.probe(replacement)
        if (!checked.ok || !checked.probe) {
          return setStatus(`Cannot use ${baseName(replacement)} — ${plainError(checked.error, 'the file could not be read. It may be damaged.')}`)
        }
        candidate = replacement
        probe = checked.probe as ProbeWire
        if (!sourceMatches(source, probe)) {
          return setStatus(
            `Cannot use ${baseName(replacement)} — it is not the same source that was originally reviewed.`
          )
        }
      }

      resolvedSources.push({
        ...source,
        path: candidate,
        ...(probe.fingerprint ? { fingerprint: probe.fingerprint } : {})
      })
    }

    const openedSession = { ...parsed.session, sources: resolvedSources }
    // Converting: the old file stays exactly where it is and is never written
    // to again. There is no binder yet, so the next Save asks where to put one.
    return commitOpen(
      openedSession,
      null,
      recovered
        ? `Recovered ${baseName(res.path)} from its previous complete save. This is the older two-file format — Save will convert it to a single binder.`
        : `Opened ${baseName(res.path)} — ${openedSession.pages.length} pages, source identity verified. This is the older two-file format — Save will convert it to a single binder.`,
      false
    )
  }, [dirty, binderPath, adoptSession, recoverOriginal])
  const openBinder = useCallback(async (target?: string, fromDevSeam = false) => {
    if (saving.current || opening.current) return setStatus('Wait for the current open or save to finish, then try again.')
    opening.current = true
    try {
      return await loadBinder(target, fromDevSeam)
    } finally {
      opening.current = false
    }
  }, [loadBinder])
  openRef.current = openBinder

  // Dev seam (WPT_DEV_OPEN / WPT_DEV_EXPORT): drive the whole Phase 1 flow —
  // import, then optionally a real export through IPC + engine — with no
  // dialogs, so it can be smoke-tested automatically. Handlers are read through
  // refs so this subscribes exactly once.
  const setLegendMeaning = useCallback(
    (token: string, meaning: string) => apply(setLegend(session, token, meaning), 'Legend updated.'),
    [session, apply]
  )
  const devRefs = useRef({ importPaths, writeBinder, openBinderAt: openBinder, setLegendMeaning })
  devRefs.current = { importPaths, writeBinder, openBinderAt: openBinder, setLegendMeaning }
  /**
   * The placement path, held by ref so a scripted dev run always calls the
   * CURRENT closures. placeTool and commitInitials capture session state; a
   * script that grabbed them once would replay against a stale binder and
   * assert nothing useful.
   */
  const devPlay = useRef({
    placeTool,
    commitInitials,
    setArmed,
    setInitialsDraft,
    session,
    initialsPrompt,
    initialsDraft,
    armed,
    drawShape,
    setToolLock: setBothLocks,
    keepDraw,
    keepMark,
    setAgentPanelOpen,
    agentPanelOpen,
    binderPath
  })
  devPlay.current = {
    placeTool,
    commitInitials,
    setArmed,
    setInitialsDraft,
    session,
    initialsPrompt,
    initialsDraft,
    armed,
    drawShape,
    setToolLock: setBothLocks,
    keepDraw,
    keepMark,
    setAgentPanelOpen,
    agentPanelOpen,
    binderPath
  }
  useEffect(() => {
    window.wpt.onDevOpen(async ({ paths, exportTo, seedMarks, preflight, reopen, place, openRecent }) => {
      let imported = await devRefs.current.importPaths(paths)
      // importPaths returns a preview before React publishes the new revision.
      // A scripted Open must start from the rendered binder, just like a click.
      if (imported && (reopen || openRecent)) {
        const count = imported.pages.length
        for (let i = 0; i < 200 && devPlay.current.session.pages.length < count; i++) {
          await new Promise((r) => requestAnimationFrame(() => setTimeout(r, 5)))
        }
        if (devPlay.current.session.pages.length < count) throw new Error('Import did not settle before Open')
      }
      // A scripted run through the REAL placement path. `seedMarks` above calls
      // addMark directly, which is exactly why placeTool went uncovered and
      // collected three defects in two days. Steps are replayed one render
      // apart, because placeTool and commitInitials are useCallbacks over
      // state: fired in a single tick they would all see the session as it was
      // before the first of them, and the test would pass while proving nothing.
      if (imported && place) {
        const pageId = imported.pages[0].id
        // Wait for OBSERVED state, never for a duration. placeTool's guard reads
        // `initialsPrompt` from its closure, and that closure is only replaced
        // on render — so a fixed delay makes this a race, and the first version
        // of this runner duly lost it about half the time. A flaky test is worse
        // than none: it fails on correct code often enough that people learn to
        // re-run it, which is how a real failure gets waved through.
        const until = async (what: string, ok: () => boolean): Promise<void> => {
          for (let i = 0; i < 200; i++) {
            if (ok()) return
            await new Promise((r) => requestAnimationFrame(() => setTimeout(r, 5)))
          }
          throw new Error(`dev place script: timed out waiting for ${what}`)
        }
        // importPaths resolves after scheduling the session update. Wait until
        // the scripted view has rendered that session before a DOM-only step
        // (such as opening Legend) can hand the old empty session back to export.
        await until(
          'the scripted view to see the imported pages',
          () => devPlay.current.session.pages.length >= (imported?.pages.length ?? 0)
        )
        // Background CI windows may not emit focus events from focus()/blur().
        // Deliver the same DOM event to React if the OS did not do so.
        let focusedField: HTMLElement | null = null
        const fieldFocus = (field: HTMLElement, focus: boolean): void => {
          focusedField = focus ? field : null
          const event = focus ? 'focusin' : 'focusout'
          let delivered = false
          const observe = (): void => { delivered = true }
          field.addEventListener(event, observe)
          if (focus) field.focus()
          else field.blur()
          field.removeEventListener(event, observe)
          if (!delivered) field.dispatchEvent(new FocusEvent(event, { bubbles: true }))
        }
        let currentStep = ''
        try {
        for (const raw of place.split(';').map((x) => x.trim()).filter(Boolean)) {
          currentStep = raw
          const answer = raw.match(/^answer:(.*)$/i)
          if (answer) {
            const value = answer[1].trim().toUpperCase().slice(0, 4)
            devPlay.current.setInitialsDraft(value)
            // commitInitials reads the draft from ITS closure, so the wait is
            // for that closure to exist — not merely for setState to be called.
            await until(
              'the answer to reach the field',
              () => devPlay.current.initialsDraft === value
            )
            devPlay.current.commitInitials()
            await until('the question to close', () => !devPlay.current.initialsPrompt)
            continue
          }
          // Exercise real inspector fields and selection changes, not model setters.
          const inspectorSelect = raw.match(/^inspect:(mark|shape):(\d+)$/)
          if (inspectorSelect) {
            const kind = inspectorSelect[1]
            const item = (kind === 'mark' ? devPlay.current.session.marks : devPlay.current.session.shapes)?.[Number(inspectorSelect[2])]
            if (!item) throw new Error(`dev inspector: missing ${kind}`)
            setSelectedMarkId(kind === 'mark' ? item.id : null)
            setSelectedShapeId(kind === 'shape' ? item.id : null)
            await until('inspector selection', () => document.querySelector('.mi-row-note textarea')?.getAttribute('data-inspector-id') === item.id)
            continue
          }
          if (raw === 'note:escape-clean') {
            const field = document.querySelector<HTMLTextAreaElement>('.mi-row-note textarea')
            if (!field) throw new Error('dev inspector: no note field')
            const before = devPlay.current.session
            field.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
            await new Promise((r) => requestAnimationFrame(() => setTimeout(r, 5)))
            if (devPlay.current.session !== before) throw new Error('Escape changed an untouched note')
            continue
          }
          if (raw === 'note:escape' || raw === 'note:blur') {
            const field = document.querySelector<HTMLTextAreaElement>('.mi-row-note textarea')
            if (!field) throw new Error('dev inspector: no note field')
            if (raw.endsWith('escape')) field.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
            else fieldFocus(field, false)
            await new Promise((r) => requestAnimationFrame(r))
            continue
          }
          const inspectorType = raw.match(/^note:(.*)$/)
          if (inspectorType) {
            const field = document.querySelector<HTMLTextAreaElement>('.mi-row-note textarea')
            if (!field) throw new Error('dev inspector: no note field')
            if (focusedField !== field) fieldFocus(field, true)
            const before = devPlay.current.session
            Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(field, inspectorType[1])
            field.dispatchEvent(new Event('input', { bubbles: true }))
            await until('typed note to reach the session', () => devPlay.current.session !== before)
            continue
          }
          const inputStep = raw.match(/^input:(letters|author):(.*)$/)
          if (inputStep) {
            const field = document.querySelector<HTMLInputElement>(`[data-inspector-field="${inputStep[1]}"]`)
            if (!field) throw new Error('dev inspector: missing input')
            if (focusedField !== field) fieldFocus(field, true)
            const action = inputStep[2]
            if (action === 'blur') fieldFocus(field, false)
            else if (action === 'escape') field.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
            else {
              Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(field, action)
              field.dispatchEvent(new Event('input', { bubbles: true }))
            }
            await new Promise((r) => requestAnimationFrame(() => setTimeout(r, 5)))
            continue
          }
          const inputValue = raw.match(/^assertinput:(letters|author)=(.*)$/)
          if (inputValue) {
            const field = document.querySelector<HTMLInputElement>(`[data-inspector-field="${inputValue[1]}"]`)
            if (field?.value !== inputValue[2]) throw new Error('Inspector input differs from expected value')
            continue
          }
          const externalNote = raw.match(/^externalnote:(mark|shape):(\d+)=(.*)$/)
          if (externalNote) {
            const before = devPlay.current.session
            const kind = externalNote[1]
            const item = (kind === 'mark' ? before.marks : before.shapes)?.[Number(externalNote[2])]
            if (!item) throw new Error('dev inspector: missing external target')
            applyWith((prev) => kind === 'mark'
              ? updateMark(prev, item.id, { note: externalNote[3] })
              : updateShape(prev, item.id, { note: externalNote[3] }))
            await until('external note update', () => devPlay.current.session !== before)
            continue
          }
          const fieldValue = raw.match(/^fieldnote:(.*)$/)
          if (fieldValue) {
            const actual = document.querySelector<HTMLTextAreaElement>('.mi-row-note textarea')?.value
            if (actual !== fieldValue[1]) throw new Error('Inspector field differs from expected note')
            continue
          }
          if (raw === 'inspector:save') {
            if (!exportTo) throw new Error('dev inspector: save requires an output')
            // Seed a destination through the real writer, then exercise Ctrl+S
            // while the note owns focus. No file-dialog bypass in production.
            const saved = await devRefs.current.writeBinder(devPlay.current.session, exportTo)
            if (!saved.ok) throw new Error('dev inspector: initial save failed')
            setBinderPath(exportTo)
            await until('save destination', () => devPlay.current.binderPath === exportTo)
            const field = document.querySelector<HTMLTextAreaElement>('.mi-row-note textarea')
            if (!field) throw new Error('dev inspector: no note field to save')
            if (focusedField !== field) fieldFocus(field, true)
            const before = devPlay.current.session
            Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(field, 'Saved with keyboard focus')
            field.dispatchEvent(new Event('input', { bubbles: true }))
            await until('last typed note', () => devPlay.current.session !== before)
            field.dispatchEvent(new KeyboardEvent('keydown', { key: 's', ctrlKey: true, bubbles: true }))
            if (!saving.current) throw new Error('Save shortcut did not run from note field')
            await until('keyboard save', () => !saving.current)
            // Reopen the actual saved file before the enclosing dev export can
            // rewrite it; this catches a stale snapshot in saveBinder itself.
            await devRefs.current.openBinderAt(exportTo, true)
            await until('saved note reopened', () => devPlay.current.session.shapes?.[1]?.note === 'Saved with keyboard focus')
            continue
          }
          const inspectorAssert = raw.match(/^assertnote:(mark|shape):(\d+)=(.*)$/)
          if (inspectorAssert) {
            const items = inspectorAssert[1] === 'mark' ? devPlay.current.session.marks : devPlay.current.session.shapes
            const actual = items?.[Number(inspectorAssert[2])]?.note ?? ''
            if (actual !== inspectorAssert[3]) throw new Error(`inspector note: expected ${JSON.stringify(inspectorAssert[3])}, got ${JSON.stringify(actual)}`)
            continue
          }
          if (raw === 'inspector:undo' || raw === 'inspector:redo') {
            const field = document.querySelector<HTMLTextAreaElement>('.mi-row-note textarea')
            if (field && focusedField === field) fieldFocus(field, false)
            await new Promise((r) => requestAnimationFrame(r))
            window.dispatchEvent(new KeyboardEvent('keydown', { key: 'z', ctrlKey: true, shiftKey: raw.endsWith('redo'), bubbles: true }))
            await new Promise((r) => requestAnimationFrame(r))
            continue
          }
          // lock:on / lock:off — the Keep tool toggle, driven for real rather
          // than asserted from the outside.
          const lock = raw.match(/^lock:(on|off)$/i)
          if (lock) {
            const want = lock[1].toLowerCase() === 'on'
            devPlay.current.setToolLock(want)
            await until(
              `the tool lock to read ${want}`,
              () => devPlay.current.keepDraw === want && devPlay.current.keepMark === want
            )
            continue
          }
          // menu:legend — open the legend panel by clicking its REAL button,
          // rather than lifting its open state into App just to be testable.
          // The panel owns that state the same way every other menu here does.
          if (/^menu:legend$/i.test(raw)) {
            const btn = document.querySelector<HTMLButtonElement>('.legendmenu > button')
            if (!btn) throw new Error('dev place script: no legend button in the toolbar')
            btn.click()
            await until('the legend panel to open', () => !!document.querySelector('.legend-panel'))
            continue
          }
          // legend:<token>=<meaning> — define a meaning, then build the page by
          // clicking the real button. Driving the button rather than calling
          // addLegendPage keeps the check on the path a person uses.
          const legendDef = raw.match(/^legend:([^=]+)=(.*)$/i)
          if (legendDef) {
            devRefs.current.setLegendMeaning(legendDef[1].trim(), legendDef[2].trim())
            await until(
              `the legend to record ${legendDef[1]}`,
              () => !!devPlay.current.session.legend?.[legendDef[1].trim()]
            )
            continue
          }
          if (/^legend:addpage$/i.test(raw)) {
            const btn = document.querySelector<HTMLButtonElement>('.legend-addpage')
            if (!btn) throw new Error('dev place script: the legend panel is not open')
            if (btn.disabled) throw new Error('dev place script: Add legend page is disabled')
            const before = devPlay.current.session.pages.length
            btn.click()
            await until(
              'the legend page to land at the front',
              () => devPlay.current.session.pages.length > before
            )
            continue
          }
          // preset:<n> — click the first n rows of the legend's preset list, the
          // way a firm adopting the standard set does. This is what filled the
          // ribbon edge to edge before the stamps were grouped, so it is the
          // gesture the density check has to reproduce.
          // `preset:all` takes up every one offered, which is what "a firm
          // adopting the standard set" means and does not go stale when the set
          // changes. A fixed count broke the moment seeded marks put one of the
          // presets in the palette already, and failed as a toolbar-wrap.
          const preset = raw.match(/^preset:(\d+|all)$/i)
          if (preset) {
            const want = preset[1].toLowerCase() === 'all' ? Infinity : Number(preset[1])
            for (let i = 0; i < want; i++) {
              const btn = document.querySelector<HTMLButtonElement>('.legend-preset')
              if (!btn) {
                if (want === Infinity) break
                throw new Error(`dev place script: only ${i} preset(s) available`)
              }
              // Wait on the LIST shrinking, not on the stamp count. A preset
              // whose token already has its own toolbar button (F) records a
              // meaning without adding a second copy of itself, so counting
              // stamps hangs on exactly the case worth covering.
              const before = document.querySelectorAll('.legend-preset').length
              btn.click()
              await until(
                `preset ${i + 1} to be taken up`,
                () => document.querySelectorAll('.legend-preset').length < before
              )
            }
            continue
          }
          // onerow — verify BOTH supported toolbar layouts. At the 1440px
          // design window it must be one row with enough spare width for small
          // font/rendering differences. At the 1100px minimum window it may
          // wrap, but only to two complete, unclipped rows. This is measured at
          // fixed content widths because hosted runners clamp BrowserWindow to
          // their virtual display.
          if (/^onerow$/i.test(raw)) {
            const row = document.querySelector<HTMLElement>('.toolbar-row')
            if (!row) throw new Error('dev place script: no toolbar row')
            await document.fonts.ready
            const priorWidth = row.style.width
            const priorAlignSelf = row.style.alignSelf
            row.style.alignSelf = 'flex-start'
            const DESIGN_WIDTH = 1400
            const COMPACT_WIDTH = 1060
            const MIN_DESIGN_SLACK = 32
            const settleAt = async (width: number): Promise<void> => {
              row.style.width = `${width}px`
              await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()))
            }
            // Compare centres, not offsetTop. The row is align-items:center, so
            // its short dividers have a different top on the SAME line.
            const lineCount = (): number => {
              const centres = ([...row.children] as HTMLElement[])
                .map((kid) => kid.offsetTop + kid.offsetHeight / 2)
                .sort((a, b) => a - b)
              const lines: number[] = []
              for (const centre of centres) {
                if (!lines.some((line) => Math.abs(line - centre) <= 4)) lines.push(centre)
              }
              return lines.length
            }
            try {
              await settleAt(DESIGN_WIDTH)
              if (lineCount() !== 1) {
                throw new Error(
                  'dev place script: the toolbar wrapped at the 1440px design window. ' +
                    'Something added to the ribbon needs a menu instead.'
                )
              }

              // Find the smallest integer width that still holds one row. The
              // difference is real headroom, rather than a binary pass with an
              // unknown one-pixel margin.
              let low = 1
              let high = DESIGN_WIDTH
              while (low < high) {
                const mid = Math.floor((low + high) / 2)
                await settleAt(mid)
                if (lineCount() === 1) high = mid
                else low = mid + 1
              }
              const designSlack = DESIGN_WIDTH - low
              if (designSlack < MIN_DESIGN_SLACK) {
                throw new Error(
                  `dev place script: the toolbar has only ${designSlack}px spare at the ` +
                    `${DESIGN_WIDTH}px design width; require ${MIN_DESIGN_SLACK}px.`
                )
              }

              await settleAt(COMPACT_WIDTH)
              const compactLines = lineCount()
              const bounds = row.getBoundingClientRect()
              const clipped = ([...row.children] as HTMLElement[]).filter((kid) => {
                const rect = kid.getBoundingClientRect()
                return rect.left < bounds.left - 1 || rect.right > bounds.right + 1
              })
              if (compactLines > 2 || clipped.length) {
                throw new Error(
                  `dev place script: the toolbar needs ${compactLines} rows at the ` +
                    `${COMPACT_WIDTH}px minimum-window width` +
                    (clipped.length
                      ? ` and clips "${clipped[0]?.textContent?.trim().slice(0, 24)}".`
                      : '; only two rows are supported.')
                )
              }
              console.log(
                `[dev] toolbar contract: ${designSlack}px design slack; ` +
                  `${compactLines} compact row(s); no clipped controls`
              )
            } finally {
              row.style.width = priorWidth
              row.style.alignSelf = priorAlignSelf
            }
            continue
          }
          // panel:agent — open the agent-access panel, so its copy can be read
          // in a screenshot during review rather than only by running the app.
          if (/^panel:agent$/i.test(raw)) {
            devPlay.current.setAgentPanelOpen(true)
            await until('the agent panel to open', () => devPlay.current.agentPanelOpen)
            continue
          }
          // stamp:<letters> — arm a real lettered stamp. Keeping the text in
          // the tool identity is what lets the size preference distinguish F
          // from GL, so a generic arm:text step cannot cover this path.
          const stamp = raw.match(/^stamp:(.*)$/i)
          if (stamp) {
            const text = stamp[1].trim()
            if (!text) throw new Error('dev place script: stamp needs letters')
            devPlay.current.setArmed({ kind: 'text', text })
            await until(
              `the ${text} stamp to arm`,
              () =>
                devPlay.current.armed?.kind === 'text' &&
                devPlay.current.armed.text === text
            )
            continue
          }
          // size:<points> — drive the selected mark's REAL inspector buttons.
          // This is deliberately DOM-facing: calling updateMark here would
          // prove the model and skip the inspector -> preference -> next
          // placement wiring that a preparer actually uses.
          const preferredSize = raw.match(/^size:(\d+)$/i)
          if (preferredSize) {
            const want = Number(preferredSize[1])
            const value = (): number =>
              Number(document.querySelector<HTMLElement>('.mi-size-val')?.textContent ?? NaN)
            for (let i = 0; i < 20 && value() !== want; i++) {
              const buttons = document.querySelectorAll<HTMLButtonElement>('.mi-size button')
              const button = want < value() ? buttons[0] : buttons[1]
              if (!button || button.disabled) {
                throw new Error(`dev place script: cannot resize selected mark to ${want}pt`)
              }
              const before = value()
              button.click()
              await until(
                `the selected mark size to change from ${before}`,
                () => value() !== before
              )
            }
            if (value() !== want) {
              throw new Error(
                `dev place script: selected mark reached ${value()}pt, expected ${want}pt`
              )
            }
            continue
          }
          // arm:<kind> — select a tool without using it. Explicit, so a drag can
          // demand the tool already be armed and thereby TEST the lock.
          const arm = raw.match(/^arm:([a-z]+)$/i)
          if (arm) {
            const kind = arm[1] as ToolKind
            devPlay.current.setArmed({ kind })
            await until(`the ${kind} tool to arm`, () => devPlay.current.armed?.kind === kind)
            continue
          }
          // armed:<kind> / armed:none — assert what is in hand. This is how the
          // RELEASE half of Keep tool gets tested: with the lock off, a mark
          // must leave the tool unarmed, and nothing about the placed mark
          // itself shows that. Throws, so a wrong answer fails the run.
          const wantArmed = raw.match(/^armed:([a-z]+|none)$/i)
          if (wantArmed) {
            const want = wantArmed[1].toLowerCase()
            const now = devPlay.current.armed?.kind ?? 'none'
            if (now !== want) {
              throw new Error(
                `dev place script: expected the armed tool to be ${want}, but it is ${now}. ` +
                  `With Keep tool off a mark must release the tool; with it on the tool must hold.`
              )
            }
            continue
          }
          // keep:<kind>@x,y — place a MARK without arming first, mirroring the
          // drag steps below. The plain kind@x,y form re-arms every time, which
          // makes it useless for testing whether the tool stayed armed.
          const kept = raw.match(/^keep:([a-z]+)@([\d.]+),([\d.]+)$/i)
          if (kept) {
            const kind = kept[1] as ToolKind
            if (devPlay.current.armed?.kind !== kind) {
              throw new Error(
                `dev place script: ${kind} is not armed. Keep tool should have held it from the ` +
                  `previous step. Armed now: ${devPlay.current.armed?.kind ?? 'nothing'}`
              )
            }
            const before = (devPlay.current.session.marks ?? []).length
            devPlay.current.placeTool(pageId, Number(kept[2]), Number(kept[3]))
            await until(
              'the mark to land or the question to open',
              () =>
                (devPlay.current.session.marks ?? []).length > before ||
                !!devPlay.current.initialsPrompt
            )
            continue
          }
          // A SHAPE is dragged, so it needs two corners: rect@0.1,0.1>0.3,0.2.
          // Written before the mark pattern below, because that one would match
          // the first half of this and silently place a mark instead.
          const drag = raw.match(/^([a-z]+)@([\d.]+),([\d.]+)>([\d.]+),([\d.]+)$/i)
          if (drag) {
            const kind = drag[1] as ToolKind
            const before = (devPlay.current.session.shapes ?? []).length
            // NEVER arm here. Arming is an explicit `arm:<kind>` step, because a
            // runner that quietly re-armed would draw all three shapes whether or
            // not the lock held — the check would pass against a completely
            // broken lock. The first version of this did exactly that. Requiring
            // the tool to be armed ALREADY is what gives the check teeth: with
            // the lock off, the second drag throws here and the run fails.
            if (devPlay.current.armed?.kind !== kind) {
              throw new Error(
                `dev place script: ${kind} is not armed. The previous step should have left it ` +
                  `armed (tool lock), or the script needs an explicit arm:${kind}. ` +
                  `Armed now: ${devPlay.current.armed?.kind ?? 'nothing'}`
              )
            }
            devPlay.current.drawShape(
              pageId,
              Number(drag[2]),
              Number(drag[3]),
              Number(drag[4]),
              Number(drag[5])
            )
            await until(
              `the ${kind} to land`,
              () => (devPlay.current.session.shapes ?? []).length > before
            )
            continue
          }
          const m = raw.match(/^([a-z]+)@([\d.]+),([\d.]+)$/i)
          if (!m) continue
          const kind = m[1] as ToolKind
          const before = (devPlay.current.session.marks ?? []).length
          devPlay.current.setArmed({ kind })
          await until(`the ${kind} tool to arm`, () => devPlay.current.armed?.kind === kind)
          devPlay.current.placeTool(pageId, Number(m[2]), Number(m[3]))
          // Either the mark lands, or the question opens. Both are settled
          // states; waiting for "one of them" is what makes this deterministic.
          await until(
            'the mark to land or the question to open',
            () =>
              (devPlay.current.session.marks ?? []).length > before ||
              !!devPlay.current.initialsPrompt
          )
        }
        } catch (error) {
          console.error(
            `[dev-script] step "${currentStep}" failed: ${(error as Error)?.message ?? String(error)}`
          )
          throw error
        }
        // Hand the scripted session back to the rest of this flow, which still
        // owns exporting and the snapshot.
        imported = devPlay.current.session
      }
      if (imported && seedMarks) {
        // Exercise the same model the palette uses, so the smoke test covers
        // place -> render -> export without simulating pointer events.
        // A neutral placeholder, not anyone's real initials. This is shipped
        // source: a maintainer's initials sitting in it read as the app being
        // personalised to them, and this value ends up as the author on every
        // mark the smoke test exports.
        imported = { ...imported, reviewer: 'RV' }
        imported = addMark(imported, {
          page: imported.pages[0].id,
          kind: 'tick',
          nx: 0.72,
          ny: 0.3,
          size: 24
        }).session
        const lettered = addMark(imported, {
          page: imported.pages[0].id,
          kind: 'text',
          nx: 0.4,
          ny: 0.45,
          size: 24,
          text: 'F'
        })
        imported = lettered.session
        // A custom stamp, on its own page so the page-0 color checks stay
        // unambiguous — covers the firm-legend path end to end.
        imported = addStamp(imported, 'TB')
        imported = addMark(imported, {
          page: imported.pages[1].id,
          kind: 'text',
          nx: 0.55,
          ny: 0.25,
          size: 24,
          text: 'TB'
        }).session
        // One finding placed as an agent would place it, so the smoke covers the
        // attribution path end to end: stamped in the model, shown in the UI,
        // and exported as "(AI)" rather than under the reviewer's initials.
        // It is a note rather than another agreed tick so the window snapshot
        // also exercises the Review Center's real exception path and wrapping.
        {
          const run = beginRun(imported)
          // Journal it as the MCP server does, so the smoke exercises the
          // stamp AND the action log rather than only the stamp.
          const logged = record(run.session, {
            action: 'place_mark',
            what: 'Flagged the wages figure for reviewer follow-up on page 2'
          })
          const agent = addMark(logged, {
            page: imported.pages[1].id,
            kind: 'note',
            nx: 0.28,
            ny: 0.62,
            size: 24,
            note: 'Confirm the wages figure agrees to the final W-2 summary before sign-off.'
          })
          imported = endRun(agent.session)
        }
        // A tape with lines already on it, so the smoke test exercises the
        // grid and the export rather than an empty card.
        const tape = addTape(imported, {
          page: imported.pages[0].id,
          nx: 0.68,
          ny: 0.55,
          entries: [1200, 340, -50].map(toTapeEntry),
          title: 'Repairs'
        })
        imported = tape.session
        setSession(imported)
        // Leave the lettered mark selected so the window snapshot captures the
        // inspector rather than an empty side panel.
        setSelectedMarkId(lettered.id)
      }
      let exported: string | undefined
      // Report what loaded, not merely that we got here — an import that threw
      // lands on this line too, with `imported` still undefined.
      if (seedMarks) {
        if (preflight) setSendPreflightOpen(true)
        else {
          setReviewTab('attention')
          setReviewOpen(true)
        }
      }
      // Dev seam: reopen what was just written. The single-file reopen path is
      // the primary flow now and had no headless coverage, which is how a
      // refused readSource reached a person before a check did.
      if (reopen) {
        const opened = await devRefs.current.openBinderAt(reopen, true)
        // openBinder resolves after scheduling React state. Wait for the path
        // itself, not merely a non-empty session: some checks import one binder
        // and then reopen another, so pages>0 can describe the old document.
        // Only when it adopted one: a cancelled recovery prompt never sets the
        // path, and waiting for it burned the whole budget (rAF is slow headless).
        for (let i = 0; opened && i < 200 && devPlay.current.binderPath !== reopen; i++) {
          await new Promise((r) => requestAnimationFrame(() => setTimeout(r, 5)))
        }
        if (devPlay.current.binderPath === reopen) imported = devPlay.current.session
      }
      // Packaged seam: click the top of "Pick up where you left off". Goes
      // through the SAME openBinder the row does, so what is covered is the
      // path a person takes, not a private shortcut beside it.
      if (openRecent) {
        const list = await window.wpt.recentBinders()
        const first = list.find((r) => r.present !== false)
        if (!first) {
          window.wpt.devRendered({ pages: 0, sources: 0, exported: 'no recent binder to open' })
          return
        }
        await devRefs.current.openBinderAt(first.path, true)
        // Wait for OBSERVED state, never assume the render happened. openBinder
        // resolves when the session has been SET, not when React has re-rendered
        // — so reading the page count on the next line reports zero on a binder
        // that opened perfectly. That is what this reported the first time, and
        // the window screenshot beside it clearly said "Opened … — 3 pages".
        for (let i = 0; i < 200 && devPlay.current.session.pages.length === 0; i++) {
          await new Promise((r) => requestAnimationFrame(() => setTimeout(r, 5)))
        }
      }
      // An export that fails sets a status and returns; it never throws. Carry
      // the reason out rather than leaving the smoke to infer it from a
      // missing file. This runs after reopen so recovery checks export the
      // session that actually won the prompt, not the empty pre-open state.
      if (exportTo && imported) {
        const res = await devRefs.current.writeBinder(imported, exportTo)
        exported = res?.ok ? 'ok' : `failed: ${res?.error ?? 'no result'}`
      }
      window.wpt.devRendered({
        pages: openRecent
          ? (devPlay.current.session.pages.length ?? 0)
          : (imported?.pages.length ?? 0),
        sources: openRecent
          ? (devPlay.current.session.sources.length ?? 0)
          : (imported?.sources.length ?? 0),
        exported
      })
    })
  }, [])

  // ------------------------------------------------------------------ keyboard

  const printBinder = useCallback(async () => {
    if (!session.pages.length) return setStatus('Add pages before printing.')
    setBusy(true)
    setStatus('Preparing print preflight report…')
    setPrintPreflightResult(null)
    setPrintPreflightError(null)
    try {
      const spec = toExportSpec(session, 'print.pdf', { pageCounts, flatten: true, embedSession: false,
        includeVariance: includeTapeVariance })
      const prepared = await window.wpt.printPreflightPrepare(spec)
      setPrintPreflight(prepared)
      setStatus(`Print preflight ready for ${prepared.pages} page(s). Review before confirming; no print job submitted.`)
    } catch (e) {
      setStatus(`Print check stopped: ${plainError(e, 'This binder could not be prepared for printing.')}`)
    } finally {
      setBusy(false)
    }
  }, [session, pageCounts, includeTapeVariance])

  const executePrintAction = useCallback(async (action: 'cancel' | 'virtual_capture' | 'system_viewer', dpi?: 300 | 600) => {
    if (!printPreflight) return
    setPrintPreflightBusy(true)
    setPrintPreflightError(null)
    try {
      const res = await window.wpt.printPreflightExecute({
        spoolId: printPreflight.spoolId,
        action,
        ...(dpi ? { dpi } : {})
      })
      if (action === 'cancel' && !res.cleanedUp) {
        // Never hide an incomplete cleanup behind a cancel: show the outcome and the warning.
        setPrintPreflightResult(res)
        setStatus(res.reason ?? 'Print cancelled; a temporary print file could not be removed yet.')
        return
      }
      if (action === 'cancel') {
        setPrintPreflight(null)
        setPrintPreflightResult(null)
        setStatus('Print cancelled before opening the print dialog or saving a PDF copy.')
        return
      }
      setPrintPreflightResult(res)
      if (res.outcome === 'virtual_captured' && res.virtualCapture) {
        // The DPI is only what was requested, never a measured resolution. Report only what the check observed:
        // some vector text or paths on each page, which does not rule out images.
        setStatus(
          res.vectorMode
            ? `Saved a PDF copy (${res.virtualCapture.dpi} DPI requested, not measured) to ${res.virtualCapture.spoolPath}. The check detected vector text or paths on each page and no image-only page; images may still be present. No physical print job was submitted.`
            : `${res.reason ?? `Saved a PDF copy without confirmed vector text or paths on every page (${res.virtualCapture.dpi} DPI requested, not measured).`} Saved to ${res.virtualCapture.spoolPath}.`
        )
      } else if (res.outcome === 'printed') {
        setStatus(
          `Print dialog submitted ${res.pages} page(s) from the verified PDF${res.vectorMode ? ' (no image-only pages found; images may still be present)' : ''} to the system print queue (not proof of physical paper output).`
        )
      } else if (res.outcome === 'cancelled') {
        setStatus(res.reason ?? 'Print cancelled; no print job was submitted.')
      } else {
        setStatus(`Print stopped: ${res.reason ?? 'Unable to complete print action.'}`)
      }
    } catch (e) {
      const why = plainError(e, 'The print job could not be started.')
      setPrintPreflightError(why)
      setStatus(`Print stopped: ${why}`)
    } finally {
      setPrintPreflightBusy(false)
    }
  }, [printPreflight])

  const activeDeliverySource = useMemo(() => {
    const src = session.sources.find((s) => s.id === current?.source) ?? session.sources[0]
    return src ? { path: src.path, name: documentFileName(src.path) } : null
  }, [session.sources, current?.source])

  const openDeliveryTool = useCallback((tool: 'pdfa' | 'redact' | 'comments' | 'signatures') => {
    if (!activeDeliverySource) {
      setStatus('Open a PDF first before using this delivery tool.')
      return
    }
    if (tool === 'pdfa') setPdfAExportOpen(true)
    else if (tool === 'redact') setTextRedactionOpen(true)
    else if (tool === 'comments') setCommentExchangeOpen(true)
    else if (tool === 'signatures') setSignatureOpen(true)
  }, [activeDeliverySource])

  const jumpToPage = useCallback(
    (index: number) => {
      if (!pages.length) return
      const target = pages[Math.min(pages.length - 1, Math.max(0, index))]
      if (!target) return
      cancelFindSelection()
      setCurrentId(target.id)
      setSourceHighlight(null)
      setSelected(new Set([target.id]))
    },
    [pages, cancelFindSelection]
  )

  const modalState = useMemo(
    () => ({
      registerSnapshot: Boolean(registerSnapshot),
      editCopyOpen,
      nativeEditorOpen,
      noteCopyOpen,
      highlightCopyOpen,
      replyCopyOpen,
      compareOpen,
      docIntelOpen,
      productionOpen,
      splitPdfOpen,
      accessibilityOpen,
      documentPropertiesOpen,
      formCopyOpen,
      formAuthorOpen: formAuthorShown,
      extractOpen,
      grandTotalOpen,
      sendPreflightOpen,
      initialsPrompt: Boolean(initialsPrompt),
      reviewOpen,
      agentPanelOpen,
      stampCopyOpen,
      tableExportOpen,
      pdfCopyOpen: Boolean(pdfCopyTool),
      locateChoices: Boolean(locateChoices),
      shortcutsOpen,
      printPreflightOpen: Boolean(printPreflight),
      pdfAExportOpen,
      textRedactionOpen,
      commentExchangeOpen,
      signatureOpen
    }),
    [
      registerSnapshot,
      editCopyOpen,
      nativeEditorOpen,
      noteCopyOpen,
      highlightCopyOpen,
      replyCopyOpen,
      compareOpen,
      docIntelOpen,
      productionOpen,
      splitPdfOpen,
      accessibilityOpen,
      documentPropertiesOpen,
      formCopyOpen,
      formAuthorShown,
      extractOpen,
      grandTotalOpen,
      sendPreflightOpen,
      initialsPrompt,
      reviewOpen,
      agentPanelOpen,
      stampCopyOpen,
      tableExportOpen,
      pdfCopyTool,
      locateChoices,
      shortcutsOpen,
      printPreflight,
      pdfAExportOpen,
      textRedactionOpen,
      commentExchangeOpen,
      signatureOpen
    ]
  )

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      const shortcut = e.metaKey || e.ctrlKey
      if (e.defaultPrevented || e.isComposing) return
      if (e.key === 'Escape' && !shortcut && reviewOpen &&
        !isBinderModalOpen({ ...modalState, reviewOpen: false })) {
        e.preventDefault()
        setReviewOpen(false)
        return
      }
      // Any modal dialog, workspace or review drawer owns the keyboard:
      // Backspace/Delete, [ ], tool letters and undo must never act behind it.
      if (isBinderModalOpen(modalState)) return
      if (shortcut && e.repeat && ['p', 's'].includes(e.key.toLowerCase())) {
        e.preventDefault()
        return
      }
      if (shortcut && e.shiftKey && e.key.toLowerCase() === 'a') {
        const waiting = document.querySelector<HTMLElement>('[data-agent-approval-heading]')
        if (waiting) {
          e.preventDefault()
          waiting.focus({ preventScroll: true })
          return
        }
      }
      if (shortcut && e.shiftKey && e.key.toLowerCase() === 'm') {
        e.preventDefault()
        openProduction()
        return
      }
      if (shortcut && e.shiftKey && e.key.toLowerCase() === 'u') {
        e.preventDefault()
        openFormCopy()
        return
      }
      if (shortcut && e.shiftKey && e.key.toLowerCase() === 'e') {
        e.preventDefault()
        openEditCopy()
        return
      }
      if (shortcut && e.key.toLowerCase() === 'f') {
        e.preventDefault()
        openFind()
        return
      }
      // While the cursor is in a text field, the field owns the keyboard.
      // Without this, typing reviewer initials armed the F stamp on "F" and
      // — much worse — deleted a binder page on Backspace. The bookmark rename
      // input guards itself with stopPropagation; this covers every field.
      const el = e.target instanceof Element ? e.target as HTMLElement : null
      const saveKey = (e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's'
      if (el && (el.isContentEditable || /^(input|textarea|select)$/i.test(el.tagName))) {
        // Inspector fields already update the session while typing. Other
        // dialogs/fields keep their own drafts and still own every shortcut.
        if (!(saveKey && el.hasAttribute('data-inspector-id'))) return
      }
      if (el?.closest('.binder-find-panel')) return
      // Enter and Space decide a waiting agent change; a live tape must not take them.
      if (!shortcut && el?.closest(`.${AGENT_APPROVAL_CARD}`)) return
      // Native buttons in the keypad's source picker and footing form need
      // Enter/Space to activate themselves. A live tape must not steal them.
      if (el?.tagName === 'BUTTON' && el.closest('.keypad') &&
          keypadButtonKeepsNativeKey(e.key, el.classList.contains('kp-key'))) return

      if (findOpen && e.key === 'Escape') {
        e.preventDefault()
        closeFind()
        return
      }
      if (findOpen && shortcut && e.key.toLowerCase() === 'g') {
        e.preventDefault()
        stepFindHit(e.shiftKey ? -1 : 1)
        return
      }

      const mod = e.metaKey || e.ctrlKey
      if (isRedoShortcut(e)) {
        e.preventDefault()
        return redo()
      }
      if (isUndoShortcut(e)) {
        e.preventDefault()
        return undo()
      }
      if (saveKey) {
        e.preventDefault()
        void saveBinder(e.shiftKey)
        return
      }
      if (isPrintShortcut(e)) {
        e.preventDefault()
        void printBinder()
        return
      }
      if (isShortcutsHelpKey(e) && !activeTape) {
        e.preventDefault()
        setShortcutsOpen(true)
        return
      }
      if (mod && e.key.toLowerCase() === 'o') {
        e.preventDefault()
        void openBinder()
        return
      }
      if (mod && e.key.toLowerCase() === 'i') {
        e.preventDefault()
        void addViaDialog()
        return
      }
      if (mod && e.key.toLowerCase() === 'b') {
        e.preventDefault()
        addBookmarkHere()
        return
      }
      if (mod && e.key.toLowerCase() === 'e') {
        e.preventDefault()
        void saveCopyToSendOut()
        return
      }
      // A live tape owns the keyboard — digits, operators, Enter, ⌫, Esc —
      // routed here at the WINDOW rather than on the tape card, because the
      // moment you touch a keypad button focus leaves the card and typing
      // would otherwise go dead. That is exactly the bug this fixes.
      // Gate on the DERIVED tape, not the id: after an undo, a revert or an
      // agent push removes the tape, the id lingers and every plain key
      // (Esc, Delete, arrows, tool letters) was swallowed by a tape that no
      // longer existed.
      // Tab and Shift-Tab are left alone (no preventDefault) so focus can leave
      // the card for the keypad and its Position control.
      if (activeTape && activeTapeKeyRoute(e) === 'native') return
      if (activeTape && !mod) {
        e.preventDefault()
        return tapeKey(e.key)
      }

      // Mark tools. Plain keys, so they stay out of the way of the browser's
      // and OS's modifier shortcuts.
      if (!mod && !e.repeat) {
        if (e.key === 'Escape') {
          setArmed(null)
          setSelectedMarkId(null)
          setSelectedShapeId(null)
          setActiveTapeId(null)
          return
        }
        if (e.key === 'v' || e.key === 'V') {
          setArmed(null)
          return
        }
        if (e.key === 't' || e.key === 'T') return setArmed({ kind: 'tick' })
        if (e.key === 'x' || e.key === 'X') return setArmed({ kind: 'cross' })
        if (e.key === 'f' || e.key === 'F') return setArmed({ kind: 'text', text: 'F' })
        if (e.key === 'c' || e.key === 'C') return setArmed({ kind: 'tape' })
        if (e.key === 'r' || e.key === 'R') return setArmed({ kind: 'rect' })
        if (e.key === 'o' || e.key === 'O') return setArmed({ kind: 'ellipse' })
        if (e.key === 'l' || e.key === 'L') return setArmed({ kind: 'line' })
        if (e.key === 'a' || e.key === 'A') return setArmed({ kind: 'arrow' })
        if (e.key === 'h' || e.key === 'H') return setArmed({ kind: 'highlight' })
        if (e.key === 'n' || e.key === 'N') return setArmed({ kind: 'textbox' })
        if (e.key === '+' || e.key === '=') return resizeMark(4)
        if (e.key === '_' || e.key === '-') return resizeMark(-4)
      }
      // Held keys must not cascade: auto-repeat on Delete removed page after
      // page, and on [ ] spun the page.
      if (e.repeat) return
      if (!mod && !e.altKey && (e.key === '[' || e.key === ']')) {
        e.preventDefault()
        return rotate(e.key === '[' ? -90 : 90)
      }
      if (e.key === 'Backspace' || e.key === 'Delete') {
        e.preventDefault()
        // The most specific selection wins; fall through to pages.
        if (selectedMarkId) return deleteMark()
        if (selectedShapeId) return deleteShape()
        return remove()
      }
      const pageNav = resolvePageNavigationKey(e)
      if (pageNav) {
        e.preventDefault()
        if (pageNav === 'first') return jumpToPage(0)
        if (pageNav === 'last') return jumpToPage(pages.length - 1)
        return step(pageNav === 'next' ? 1 : -1)
      }
      if (e.key === 'ArrowDown' || e.key === 'ArrowRight') {
        e.preventDefault()
        return mod ? nudge(1) : step(1)
      }
      if (e.key === 'ArrowUp' || e.key === 'ArrowLeft') {
        e.preventDefault()
        return mod ? nudge(-1) : step(-1)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [
    modalState,
    reviewOpen,
    undo,
    redo,
    rotate,
    remove,
    step,
    jumpToPage,
    pages.length,
    nudge,
    saveBinder,
    printBinder,
    openBinder,
    addViaDialog,
    saveCopyToSendOut,
    addBookmarkHere,
    resizeMark,
    deleteMark,
    activeTape,
    tapeKey,
    deleteShape,
    selectedMarkId,
    selectedShapeId,
    openEditCopy,
    openFormCopy,
    findOpen,
    openFind,
    closeFind,
    stepFindHit
  ])

  useEffect(() => {
    if (typeof window.wpt.onMenuAction !== 'function') return
    return window.wpt.onMenuAction((action) => {
      const focused = document.activeElement
      if ((action === 'undo' || action === 'redo') && focused instanceof HTMLElement &&
        (focused.isContentEditable || focused.matches('input, textarea, select'))) {
        // Use Chromium's field history, even when a dialog owns the keyboard.
        document.execCommand(action)
        return
      }
      if (action === 'shortcuts') {
        if (!isBinderModalOpen(modalState) || shortcutsOpen) setShortcutsOpen((open) => !open)
        return
      }
      if (isBinderModalOpen(modalState)) return
      if (action === 'open') void openBinder()
      else if (action === 'add-files') void addViaDialog()
      else if (action === 'save' || action === 'save-as') void saveBinder(action === 'save-as')
      else if (action === 'save-over') void saveBinder(false, true)
      else if (action === 'send-out') void saveCopyToSendOut()
      else if (action === 'print') void printBinder()
      else if (action === 'find') openFind()
      else if (action === 'undo') undo()
      else if (action === 'redo') redo()
      else if (action === 'rotate-left') rotate(-90)
      else if (action === 'rotate-right') rotate(90)
      else if (action === 'crop-pages') openCrop()
      else if (action === 'review') {
        setReviewTab('attention')
        setReviewOpen(true)
      }
      else if (action === 'document-intelligence') openDocIntel()
      else if (action === 'document-production') openProduction()
    })
  }, [
    modalState,
    shortcutsOpen,
    openBinder,
    addViaDialog,
    saveBinder,
    saveCopyToSendOut,
    printBinder,
    openFind,
    openDocIntel,
    openProduction,
    undo,
    redo,
    rotate,
    openCrop
  ])

  /** Drag the divider to widen the bookmark panel — real titles are long.
   *  The panel is on the LEFT, so dragging right widens it. */
  const startResize = useCallback((e: React.PointerEvent) => {
    e.preventDefault()
    const startX = e.clientX
    const startW = sideW
    const onMove = (ev: PointerEvent): void =>
      setSideW(Math.max(200, Math.min(720, startW + (ev.clientX - startX))))
    const onUp = (): void => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
  }, [sideW])

  // ---------------------------------------------------------------- drag-drop

  const pasteAsPage = useCallback(async () => {
    try {
      const allowed = await window.wpt.pasteSources()
      if (allowed.length) await importPaths(allowed)
    } catch (e) {
      setStatus(`Paste stopped: ${plainError(e, 'The clipboard could not be added.')}`)
    }
  }, [importPaths])

  const onDrop = useCallback(
    async (e: React.DragEvent) => {
      e.preventDefault()
      // Hand everything to the main process — it owns the list of what may
      // enter a binder and returns only what it authorized.
      const files = [...e.dataTransfer.files]
      if (!files.length) return
      const allowed = await window.wpt.registerDroppedFiles(files)
      if (!allowed.length) return setStatus('Nothing added — drop PDFs or images.')
      await importPaths(allowed)
    },
    [importPaths]
  )

  const count = selected.size || (current ? 1 : 0)
  // Boundaries for the move buttons, so they disable instead of silently
  // no-opping at the ends of the binder.
  const activeIdxs = (selected.size ? [...selected] : current ? [current.id] : []).map((id) =>
    pages.findIndex((p) => p.id === id)
  )
  const minSelectedIndex = activeIdxs.length ? Math.min(...activeIdxs) : -1
  const maxSelectedIndex = activeIdxs.length ? Math.max(...activeIdxs) : -1

  return <>
    <div
      className="app"
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes('Files')) e.preventDefault()
      }}
      onDrop={onDrop}
    >
      <header className={`toolbar${touchToolsOpen ? ' touch-tools-open' : ''}`}>
        <div className="toolbar-row">
        {/* Options leads the row. It sat at the far right beside Save because
            page numbering is a decision about the OUTPUT — but that put a
            settings menu inside the run of file verbs, where the eye is looking
            for Save. Settings belong at the edge, before the work. */}
        <ExportMenu
          numbering={numberCfg}
          includeTapeVariance={includeTapeVariance}
          onIncludeTapeVariance={setIncludeTapeVariance}
          onNumbering={(patch) =>
            apply({ ...session, numbering: { ...numberCfg, ...patch } }, 'Binder options updated.')
          }
          pageCount={pages.length}
        />
        <LegendMenu
          session={session}
          busy={busy}
          selectedMarkId={selectedMarkId}
          onNavigateMark={navigateMark}
          onMeaning={(token, meaning) =>
            apply(setLegend(session, token, meaning), 'Legend updated.')
          }
          onAddStamp={(token, meaning) =>
            // A token the toolbar already has a dedicated button for needs its
            // MEANING, not a second copy of itself in the stamp list. Adding it
            // would give a reviewer two Fs that behave identically.
            apply(
              FIXED_TOOL_TOKENS.has(token)
                ? setLegend(session, token, meaning)
                : setLegend(addStamp(session, token), token, meaning),
              FIXED_TOOL_TOKENS.has(token)
                ? `${token} already has a button — recorded what it means: ${meaning}`
                : `"${token}" added to your stamps — ${meaning}`
            )
          }
          onAddPage={() => void addLegendPage()}
        />
        <span className="sep" />
        <button onClick={() => rotate(-90)} disabled={!count} title="Rotate left  [">
          ⟲
        </button>
        <button onClick={() => rotate(90)} disabled={!count} title="Rotate right  ]">
          ⟳
        </button>
        <button
          className="move"
          onClick={() => nudge(-1)}
          disabled={!count || minSelectedIndex <= 0}
          aria-label="Move selected pages earlier"
          title={`Move the selected page(s) earlier in the binder  ${MOD}↑`}
        >
          ↑
        </button>
        <button
          className="move"
          onClick={() => nudge(1)}
          disabled={!count || maxSelectedIndex >= pages.length - 1}
          aria-label="Move selected pages later"
          title={`Move the selected page(s) later in the binder  ${MOD}↓`}
        >
          ↓
        </button>
        <button onClick={remove} disabled={!count} title={`Delete (undoable)  ${DELETE_KEY}`}>
          Delete
        </button>
        <StatusMenu
          defs={defs}
          counts={counts}
          parts={parts}
          currentStatusId={currentStatus?.id ?? null}
          targetCount={count}
          onApply={applyStatus}
          onClear={clearStatus}
          onAddDef={addStatusDef}
          onEditDef={editStatusDef}
          onRemoveDef={removeStatusDef}
          onParts={setParts}
          reviewer={reviewerInitials}
          onReviewer={rememberInitials}
        />
        <span className="sep" />
        <span className="palette" title="Review marks — click a tool, then click the page">
          <button
            className={!armed ? 'on' : ''}
            onClick={() => setArmed(null)}
            title="Select — click a mark or shape to move it  (V or Esc)"
          >
            ↖
          </button>
          <button
            className={armed?.kind === 'tick' ? 'on' : ''}
            style={{ color: MARK_COLOR.tick }}
            onClick={() => setArmed({ kind: 'tick' })}
            title="Tick — agreed  (T). Click the page to place."
          >
            ✓
          </button>
          <button
            className={armed?.kind === 'cross' ? 'on' : ''}
            style={{ color: MARK_COLOR.cross }}
            onClick={() => setArmed({ kind: 'cross' })}
            title="Cross — does not agree  (X). Click the page to place."
          >
            ✕
          </button>
          <button
            className={armed?.kind === 'text' && armed.text === 'F' ? 'on' : ''}
            style={{ color: MARK_COLOR.text }}
            onClick={() => setArmed({ kind: 'text', text: 'F' })}
            title="F — footed  (F). Click the page to place."
          >
            F
          </button>
          {/* Not disabled when there are no initials yet. A greyed-out control
              carrying a bare dash is unreadable — it looks like a divider or a
              rendering fault, not a setting, and clicking it to find out taught
              nothing because nothing happened. It now asks the question it is
              waiting on. */}
          <button
            className={armed?.kind === 'text' && armed.text === reviewerInitials ? 'on' : ''}
            style={{ color: MARK_COLOR.text }}
            onClick={() => {
              if (reviewerInitials) return setArmed({ kind: 'text', text: reviewerInitials })
              setInitialsDraft('')
              setInitialsPrompt({ mark: null })
            }}
            title={
              reviewerInitials
                ? `Stamp your initials (${reviewerInitials})`
                : 'Stamp your initials — click to set them'
            }
          >
            {reviewerInitials || '··'}
          </button>
          <button
            className={armed?.kind === 'date' ? 'on' : ''}
            style={{ color: MARK_COLOR.date }}
            onClick={() => setArmed({ kind: 'date' })}
            title="Date stamp — uses today's local calendar date. Click the page to place."
          >
            Date
          </button>
          <button
            className={armed?.kind === 'tape' ? 'on' : ''}
            onClick={() => setArmed({ kind: 'tape' })}
            title="Calculator tape — click the page, then key numbers like a 10-key  (C)"
          >
            <span className="glyph-tape">Tape</span>
          </button>
          {/* Connectors and stamps are each ONE control. Loose in the ribbon
              they filled it edge to edge — see each component's header. */}
          <ConnectorMenu
            session={session}
            armedLabel={armed?.kind === 'conn' ? (armed.text ?? null) : null}
            onArm={(label) => setArmed({ kind: 'conn', text: label })}
          />
          {/* The firm's own tickmarks, behind ONE control. Loose in the ribbon
              they filled it edge to edge the moment the legend's presets made
              eleven of them a click away — see StampMenu's header. */}
          <StampMenu
            stamps={stamps}
            legend={session.legend ?? {}}
            graphicStamps={session.graphicStamps ?? []}
            graphicAssets={session.graphicAssets ?? {}}
            armedText={armed?.kind === 'text' ? (armed.text ?? null) : null}
            armedGraphic={armed?.kind === 'graphic' ? (armed.graphic ?? null) : null}
            onArm={(text) => setArmed({ kind: 'text', text })}
            onArmGraphic={armGraphic}
            onAdd={addStampNamed}
            onRemove={dropStamp}
            onChooseGraphic={async () => {
              const result = await window.wpt.chooseGraphicStamp()
              if (!result) return null
              if (!result.ok) throw new Error(result.error)
              return result.asset
            }}
            onDrawnGraphic={async (pngBase64) => {
              const result = await window.wpt.graphicStampFromDrawing(pngBase64)
              if (!result.ok) throw new Error(result.error)
              return result.asset
            }}
            onAddGraphic={addGraphicNamed}
            onRemoveGraphic={dropGraphic}
            onExportLibrary={async () => {
              const saved = await window.wpt.saveStampLibrary(exportStampLibrary(session))
              if (saved) setStatus(`Stamp library exported to ${baseName(saved)}.`)
              return saved
            }}
            onLoadLibrary={async () => {
              const baseSession = session
              const baseRevision = liveRefs.current.revision
              const raw = await window.wpt.openStampLibrary()
              if (raw === null) return null
              if (liveRefs.current.session !== baseSession || liveRefs.current.revision !== baseRevision) {
                throw new Error('Binder changed while opening the library. Preview the import again.')
              }
              const library = parseStampLibrary(raw)
              return { library, preview: previewStampLibraryImport(baseSession, library), baseSession, baseRevision }
            }}
            onApplyLibrary={async (plan: StampLibraryImportPlan, decisions: Record<string, StampLibraryDecision>,
              isActive: () => boolean) => {
              const { baseSession, baseRevision } = plan
              if (liveRefs.current.session !== baseSession || liveRefs.current.revision !== baseRevision) {
                throw new Error('Binder changed since the import preview. Preview the import again.')
              }
              const next = await applyVerifiedStampLibraryImport(baseSession, plan.library, decisions,
                (asset) => window.wpt.verifyGraphicStamp(asset))
              if (!isActive()) return
              if (liveRefs.current.session !== baseSession || liveRefs.current.revision !== baseRevision) {
                throw new Error('Binder changed during verification. Preview the import again.')
              }
              if (next !== baseSession) apply(next, 'Stamp library imported. Graphic marks already placed keep their pinned artwork and meaning.')
            }}
          />
          <span className="sep-thin" />
          {(
            [
              ['rect', '▭', 'Rectangle', 'R'],
              ['ellipse', '◯', 'Ellipse — circle a figure', 'O'],
              ['line', '╱', 'Line', 'L'],
              ['arrow', '➔', 'Arrow', 'A'],
              ['highlight', '▬', 'Highlighter', 'H'],
              ['textbox', 'T', 'Text note', 'N']
            ] as const
          ).map(([kind, glyph, label, key]) => (
            <button
              key={kind}
              className={armed?.kind === kind ? 'on' : ''}
              style={{ color: kind === 'highlight' ? '#c9a800' : SHAPE_COLORS[shapeColor] }}
              onClick={() => setArmed({ kind })}
              title={`${label} — drag to draw  (${key})${
                kind === 'rect' || kind === 'ellipse' ? `. Hold ${SHIFT.replace('+', '')} for a square/circle.` : ''
              }`}
            >
              {kind === 'textbox' ? <span className="glyph-note">{glyph}</span> : glyph}
            </button>
          ))}
          <ColorMenu
            color={shapeColor}
            appliesToSelection={!!selectedShapeId}
            onPick={(c) => {
              setShapeColor(c)
              if (selectedShapeId) editShape({ color: c })
            }}
          />
          {/* Named, not drawn. A padlock glyph here would be one more icon to
              ask about, and this one needs no explaining if it says what it is. */}
          <button
            className={`toollock${toolLock ? ' on' : ''}`}
            aria-pressed={toolLock}
            disabled={!lockFamily}
            onClick={toggleToolLock}
            title={
              !lockFamily
                ? armed
                  ? 'Keep tool — the tape is always one at a time, so there is nothing to keep.'
                  : 'Keep tool — pick a mark or a drawing tool first, then this keeps it selected between uses.'
                : toolLock
                  ? `Keep tool: ON — the ${lockFamily === 'draw' ? 'drawing tool stays selected, so you can box or circle' : 'mark stays selected, so you can tick or stamp'} several in a row. Click to turn off, or press Esc to drop the tool.`
                  : `Keep tool: OFF — the ${lockFamily === 'draw' ? 'drawing tool deselects after one shape, so the next click selects what you drew' : 'mark deselects after one, so the next click selects what you placed'}. Turn on to ${lockFamily === 'draw' ? 'draw' : 'place'} several in a row.`
            }
          >
            Keep tool
          </button>
        </span>
        <span className="sep" />
        <button onClick={undo} title={`Undo  ${MOD}Z`}>
          ↶
        </button>
        <button onClick={redo} title={`Redo  ${MOD}${SHIFT}Z`}>
          ↷
        </button>
        {/* Add, Open and Save are the file verbs. They wrap as one group, so a
            narrow window never leaves one of them alone on a second row. */}
        <span className="toolbar-file">
        <button
          onClick={addViaDialog}
          disabled={busy}
          title={`Add PDFs, spreadsheets, memos or images  ${MOD}I`}
        >
          Add
        </button>
        <button onClick={() => void openBinder()} title={`Open a binder  ${MOD}O`}>
          Open
        </button>
        {/* Save asks before it replaces the open file. The menu separates editable and permanent copies. */}
        <SaveMenu
          onSave={() => void saveBinder(false)}
          onSaveAs={() => void saveBinder(true)}
          onSaveOver={openedOriginal ? () => void saveBinder(false, true) : undefined}
          originalName={openedOriginal ? baseName(openedOriginal.path) : undefined}
          onSendOut={() => void saveCopyToSendOut()}
          disabled={busy || !pages.length}
          saveHint={`Save this binder  ${MOD}S    (${MOD}${SHIFT}S to save it under a new name)`}
          sendHint={`Save a copy for a client or a file room. Marks are printed on permanently and it cannot be reopened for editing.  ${MOD}E`}
        />
        </span>
        </div>
        <button type="button" className="touch-compare-menu" onClick={openCompare}>Compare pages…</button>
        <button type="button" className="touch-doc-intel-menu" onClick={openDocIntel}>Document Intelligence…</button>
        <button type="button" className="touch-pdf-accessibility-menu" onClick={openAccessibility}>Inspect PDF accessibility…</button>
        <button type="button" className="touch-document-properties-menu" onClick={openDocumentProperties}>Edit PDF title/language…</button>
        <button type="button" className="touch-form-copy-menu" onClick={openFormCopy}>Fill a PDF form…</button>
        <button type="button" className="touch-form-author-menu" onClick={openFormAuthor}>Create a fillable PDF…</button>
        <button type="button" className="touch-crop-pages-menu" onClick={() => openCrop()} disabled={!count}>Crop page…</button>
        <button type="button" className="touch-extract-pages-menu" onClick={() => openExtract('extract')}>Extract pages…</button>
        <button type="button" className="touch-searchable-copy-menu" onClick={() => openExtract('searchable')}>Make searchable copy…</button>
        <button type="button" className="touch-recognize-menu" onClick={() => void recognizeDocument()}>Recognize text in scans (OCR)</button>
        <button type="button" className="touch-redact-menu" onClick={() => openExtract('redact')}>Redact a copy…</button>
        <button type="button" className="touch-grand-total-menu" onClick={openGrandTotal}
          disabled={!session.tapes?.length}>Grand total…</button>
        <button type="button" className="touch-locate-original-menu" data-locate-original-trigger=""
          onClick={startLocateOriginal}>Locate original…</button>
      </header>

      {pages.length > 0 && (
        <div className="binder-review-bar">
          <button className="binder-find-trigger" type="button" onClick={openFind}
            title={`Find in binder  ${MOD}F`}>Find</button>
          <button type="button" className="native-editor-trigger" onClick={openNativeEditor}
            title="Change text, pictures and shapes on this page of the open document">Edit PDF</button>
          <PdfToolsMenu
            triggerAttributes={{ 'data-locate-original-trigger': '' }}
            items={[
              {
                className: 'pdf-ocr-batch-trigger',
                label: 'Recognize text in scans (OCR)',
                title: 'Read every scanned page of the open document on this computer, so its text can be searched and copied',
                onSelect: () => void recognizeDocument()
              },
              {
                className: 'edit-copy-trigger',
                label: 'Edit a separate copy…',
                title: `Make quick edits in a separate PDF copy  ${MOD}${SHIFT}E`,
                shortcut: `${MOD}${SHIFT}E`,
                keyShortcuts: 'Control+Shift+E Meta+Shift+E',
                onSelect: openEditCopy
              },
              { className: 'compare-trigger', label: 'Compare pages…', onSelect: openCompare },
              { className: 'pdf-accessibility-trigger', label: 'Inspect PDF…', onSelect: openAccessibility },
              { className: 'doc-intel-trigger', label: 'Document Intelligence…', title: 'Local OCR, financial tables, Excel/Word/PPTX export, tax forms & native tapes', onSelect: openDocIntel },
              { className: 'document-properties-trigger', label: 'PDF title/language…', onSelect: openDocumentProperties },
              {
                className: 'form-copy-trigger',
                label: 'Fill a form…',
                title: `Fill a native PDF form in a new copy  ${MOD}${SHIFT}U`,
                shortcut: `${MOD}${SHIFT}U`,
                keyShortcuts: 'Control+Shift+U Meta+Shift+U',
                onSelect: openFormCopy
              },
              {
                className: 'form-author-trigger',
                label: 'Create a fillable PDF…',
                title: 'Add fillable fields to a saved PDF in a separate copy',
                onSelect: openFormAuthor
              },
              {
                className: 'pdf-sanitize-trigger',
                label: 'Save a safe copy…',
                title: 'Remove metadata, scripts, attachments and hidden content in a new copy',
                onSelect: () => setPdfCopyTool('sanitize')
              },
              {
                className: 'pdf-compress-trigger',
                label: 'Save a smaller copy…',
                title: 'Downsample large images in a new copy',
                onSelect: () => setPdfCopyTool('compress')
              },
              {
                className: 'pdf-pages-trigger',
                label: 'Export pages as images…',
                title: 'Save every page of a PDF as a PNG image',
                onSelect: () => setPdfCopyTool('pages')
              },
              {
                className: 'paste-page-trigger',
                label: 'Paste as a new page',
                title: 'Add the copied PDF, image or picture to the binder',
                onSelect: () => void pasteAsPage()
              },
              {
                className: 'print-binder-trigger',
                label: 'Print…',
                title: `Print the binder as the copy for sending, marks included  ${MOD}P`,
                shortcut: `${MOD}P`,
                keyShortcuts: 'Control+P Meta+P',
                onSelect: () => void printBinder()
              },
              {
                className: 'stamp-copy-trigger',
                label: 'Header, footer and watermark…',
                title: 'Add page numbers, Bates numbers, a header or a DRAFT watermark to a new copy of a PDF',
                onSelect: () => setStampCopyOpen(true)
              },
              {
                className: 'table-export-trigger',
                label: 'Table to Excel…',
                title: 'Turn the table on one PDF page into a new Excel workbook',
                onSelect: () => setTableExportOpen(true)
              },
              {
                className: 'crop-pages-trigger',
                label: 'Crop page…',
                title: 'Hide the edges of the current or selected pages in this binder. Undo brings them back',
                onSelect: () => openCrop()
              },
              {
                className: 'extract-pages-trigger',
                label: 'Extract pages…',
                title: 'Copy pages of a PDF into a new PDF',
                onSelect: () => openExtract('extract')
              },
              {
                className: 'searchable-copy-trigger',
                label: 'OCR one page in a copy…',
                title: 'Make one scanned PDF page searchable in a new copy',
                onSelect: () => openExtract('searchable')
              },
              { className: 'redaction-copy-trigger', label: 'Redact a copy…', onSelect: () => openExtract('redact') },
              {
                className: 'locate-original-trigger',
                label: 'Locate original…',
                title: 'Point a moved or renamed source at its file, after checking it is the same document',
                attributes: { 'data-locate-original-trigger': '' },
                onSelect: startLocateOriginal
              },
              {
                className: 'pdfa-export-trigger',
                label: 'Export PDF/A-2b…',
                title: 'Inspect and save a separate PDF/A-2b archival copy (veraPDF validation pending when absent)',
                onSelect: () => openDeliveryTool('pdfa')
              },
              {
                className: 'text-redaction-trigger',
                label: 'Vector text redaction…',
                title: 'Search, preview and permanently excise sensitive text into a separate vector PDF',
                onSelect: () => openDeliveryTool('redact')
              },
              {
                className: 'comment-exchange-trigger',
                label: 'Comments & XFDF…',
                title: 'Save native review status replies and offline XFDF comment exchange copies',
                onSelect: () => openDeliveryTool('comments')
              },
              {
                className: 'pdf-signatures-trigger',
                label: 'Digital signatures…',
                title: 'Validate integrity and trust separately or sign a copy with an ephemeral synthetic identity',
                onSelect: () => openDeliveryTool('signatures')
              },
              {
                className: 'split-pdf-trigger',
                label: 'Split PDF…',
                title: 'Split a PDF by top-level bookmarks or every N pages into new verified files',
                onSelect: openSplitPdf
              }
            ]}
          />
          <span className="review-binder-group">
            <button
              type="button"
              className={`review-binder-button${openReviewCount ? ' has-open' : ''}`}
              aria-haspopup="dialog"
              aria-describedby="review-binder-count-description"
              title={reviewCountDescription(openReviewCount)}
              onClick={() => {
                setReviewTab('attention')
                setReviewOpen(true)
              }}
            >
              Review binder
              {/* The number is inside the button, so no wrap can separate it
                  from its label. Its meaning is the description below. */}
              <span className="review-binder-count" aria-hidden="true">{openReviewCount}</span>
            </button>
            <span id="review-binder-count-description" className="sr-only">
              {reviewCountDescription(openReviewCount)}
            </span>
          </span>
        </div>
      )}

      {pages.length > 0 && <nav className="touch-review-nav" aria-label="Touch review navigation">
        <button type="button" data-send-out-trigger="" aria-expanded={touchToolsOpen} onClick={() => setTouchToolsOpen((open) => !open)}>Tools</button>
        <button type="button" aria-expanded={touchOutlineOpen} aria-controls="binder-outline"
          onClick={() => { setTouchPagesOpen(false); setTouchOutlineOpen((open) => !open) }}>Outline</button>
        <button type="button" aria-expanded={touchPagesOpen} onClick={() => {
          setTouchOutlineOpen(false)
          setTouchPagesOpen((open) => !open)
        }}>Pages</button>
        <button type="button" className="touch-find-trigger" onClick={openFind}>Find</button>
        <button type="button" className="touch-native-editor-trigger" onClick={openNativeEditor}>Edit PDF</button>
        <button type="button" className="touch-edit-copy-trigger" onClick={openEditCopy}>Edit copy</button>
        <button type="button" aria-haspopup="dialog" onClick={() => {
          setTouchOutlineOpen(false)
          setTouchPagesOpen(false)
          setReviewTab('attention')
          setReviewOpen(true)
        }}>Review{openReviewCount ? ` · ${openReviewCount} open` : ''}</button>
        <span className="touch-review-location">Page {currentIndex + 1} of {pages.length}</span>
      </nav>}
      {selectedConnector && <nav className="connector-navigation" aria-label="Selected connector">
        {referencedPageNumber > 0
          ? <button type="button" onClick={followConnector}>{counterpart
              ? `${returningToConnector ? 'Back to' : 'Follow'} connector ${selectedConnector.text} on page ${referencedPageNumber}`
              : `Open referenced page ${referencedPageNumber}`}</button>
          : <span>Connector {selectedConnector.text} has no verified counterpart.</span>}
      </nav>}
      <div className={`body${touchPagesOpen ? ' touch-pages-open' : ''}`} style={{ ['--side-w' as string]: `${sideW}px` }}>
        {pages.length === 0 ? (
          <div className="dropzone">
            <div className="dropzone-inner">
              <p className="dz-title">Drop PDFs, spreadsheets, memos or images here</p>
              <p className="dz-sub">
                or <button className="link" onClick={addViaDialog}>choose files</button> · nothing
                leaves this machine
              </p>
              <p className="dz-sub">Already have a saved PDF? <button className="link edit-copy-empty-trigger"
                onClick={openEditCopy}>Edit a copy…</button> · <button className="link redaction-copy-empty-trigger"
                onClick={() => openExtract('redact')}>Redact a copy…</button></p>
              <p className="dz-sub">Have two PDFs? <button className="link compare-empty-trigger" onClick={openCompare}>
                Compare pages…</button></p>
              <p className="dz-sub">Extract financial tables, OCR, or export Office workbooks locally? <button className="link doc-intel-empty-trigger" onClick={openDocIntel}>
                Document Intelligence…</button></p>
              <p className="dz-sub">Optimize, crop, Bates stamp, clean scans, assemble, or run batch PDF workflows? <button className="link doc-production-empty-trigger" onClick={openProduction}>
                Document Production…</button></p>
              <p className="dz-sub">Check a saved PDF? <button className="link pdf-accessibility-empty-trigger" onClick={openAccessibility}>
                Inspect accessibility signals…</button></p>
              <p className="dz-sub">Correct a saved PDF's title or language? <button className="link document-properties-empty-trigger"
                onClick={openDocumentProperties}>PDF title/language…</button></p>
              <p className="dz-sub">Have a saved PDF form? <button className="link form-copy-empty-trigger" onClick={openFormCopy}>
                Fill a copy…</button></p>
              <p className="dz-sub">Need a fillable form? <button className="link form-author-empty-trigger" onClick={openFormAuthor}>
                Create a fillable PDF…</button></p>
              <p className="dz-sub">Working with saved PDF pages? <button className="link extract-pages-empty-trigger" onClick={() => openExtract('extract')}>
                Extract or crop pages…</button></p>
              <p className="dz-sub">Have a scanned PDF page? <button className="link searchable-copy-empty-trigger" onClick={() => openExtract('searchable')}>
                Make a searchable copy…</button></p>
              {recents.length > 0 && (
                <div className="recents">
                  <div className="recents-head">
                    <span>Pick up where you left off</span>
                    <button
                      className="link"
                      title="Forget this list. It holds engagement file paths, which carry client names."
                      onClick={async () => {
                        await window.wpt.clearRecentBinders()
                        setRecents([])
                      }}
                    >
                      Clear
                    </button>
                  </div>
                  {recents.map((r) => (
                    <button
                      key={r.path}
                      className={r.present === false ? 'recent is-missing' : 'recent'}
                      // A binder that moved is still worth showing — a file
                      // that vanished off a shared drive is something to
                      // notice, not something to quietly forget.
                      disabled={r.present === false}
                      title={r.present === false ? `${r.path} — no longer there` : r.path}
                      onClick={() => void openBinder(r.path)}
                    >
                      <span className="recent-name">{r.name}</span>
                      <span className="recent-when">
                        {r.present === false ? 'missing' : whenShort(r.at)}
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        ) : (
          <>
            <aside id="binder-outline" className={`side${touchOutlineOpen ? ' touch-outline-open' : ''}`}>
              <div className="touch-outline-head"><strong>Outline</strong><button type="button" onClick={() => setTouchOutlineOpen(false)} aria-label="Close outline">Close</button></div>
              <BookmarkPanel
                session={session}
                templates={repaginationTemplates}
                onCreateTemplate={(name, keys) => {
                  const result = createRepaginationTemplate(session, name, keys)
                  if ('error' in result) { setStatus(result.error); return result }
                  setRepaginationTemplates((current) => [...current, result.template])
                  setStatus(`Bookmark template “${result.template.name}” saved on this computer.`)
                  return { id: result.template.id }
                }}
                onDeleteTemplate={(id) => {
                  setRepaginationTemplates((current) => current.filter((template) => template.id !== id))
                  setStatus('Bookmark template deleted from this computer.')
                }}
                onApplyRepagination={(preview: RepaginationPreview) => {
                  const result = applyRepagination(session, preview)
                  if ('error' in result) { setStatus(result.error); return result.error }
                  if (result.session.pages.every((page, index) => page.id === session.pages[index]?.id)) {
                    setStatus('Pages already match this template.')
                    return null
                  }
                  apply(result.session, `Repaginated ${result.session.pages.length} pages from “${preview.template.name}”. ${preview.unfiledPageIds.length} unfiled page(s) moved to the end in their original order. ${MOD}Z to undo.`)
                  return null
                }}
                pageCounts={pageCounts}
                onTogglePageCounts={(enabled) => { pageCountsRef.current = enabled; setPageCounts(enabled) }}
                onRename={(key, title) =>
                  apply(
                    setBookmarkTitle(session, key, title),
                    title ? 'Bookmark renamed.' : 'Bookmark title reverted.'
                  )
                }
                onAdd={addBookmarkHere}
                onRemove={(key) => apply(removeBookmark(session, key), 'Bookmark removed.')}
                currentPageId={current?.id ?? null}
                onAssign={(key, pageId) =>
                  apply(
                    assignBookmarkPage(session, key, pageId),
                    `Bookmark moved to page ${pages.findIndex((p) => p.id === pageId) + 1}.`
                  )
                }
                onClearAssign={(key) =>
                  apply(clearBookmarkPage(session, key), 'Bookmark sent back to its imported page.')
                }
                onIndent={(key, delta) =>
                  apply(nudgeBookmarkDepth(session, key, delta), 'Bookmark nesting changed.')
                }
                onMoveSection={(key, beforeKey) => {
                  const moving = bookmarkSection(session, key).length
                  const next = moveBookmarkSection(session, key, beforeKey)
                  if (next === session) return setStatus('Nothing to move there.')
                  apply(next, `Moved ${moving} page${moving === 1 ? '' : 's'} with the bookmark.`)
                }}
                canAdd={!!current}
                autoEditKey={autoEditKey}
                onAutoEditDone={() => setAutoEditKey(null)}
                onJump={(id) => {
                  cancelFindSelection()
                  setCurrentId(id)
                  setSelected(new Set([id]))
                  setTouchOutlineOpen(false)
                }}
              />
              <CommentsPanel session={session} plan={commentsPlan} currentId={currentId}
                activeId={displayedCommentHighlight?.id ?? null}
                onReveal={(comment) => { revealComment(comment); setTouchOutlineOpen(false) }}
                onClear={clearCommentHighlight}
                notePage={nativeNotePage(session, current?.id)}
                onAddNote={() => {
                  if (noteCopyOpen || highlightCopyOpen || replyCopyOpen || editCopyOpen || compareOpen || accessibilityOpen ||
                      documentPropertiesOpen || formCopyOpen || extractOpen || grandTotalOpen || initialsPrompt ||
                      reviewOpen || sendPreflightOpen || agentPanelOpen) return
                  const target = nativeNotePage(session, current?.id)
                  if (target) setNoteCopyPage(target)
                }}
                onAddHighlight={() => {
                  if (noteCopyOpen || highlightCopyOpen || replyCopyOpen || editCopyOpen || compareOpen || accessibilityOpen ||
                      documentPropertiesOpen || formCopyOpen || extractOpen || grandTotalOpen || initialsPrompt ||
                      reviewOpen || sendPreflightOpen || agentPanelOpen) return
                  const target = nativeNotePage(session, current?.id)
                  if (target) setHighlightCopyPage(target)
                }}
                onReply={(comment) => {
                  if (noteCopyOpen || highlightCopyOpen || replyCopyOpen || editCopyOpen || compareOpen || accessibilityOpen ||
                      documentPropertiesOpen || formCopyOpen || extractOpen || grandTotalOpen || initialsPrompt ||
                      reviewOpen || sendPreflightOpen || agentPanelOpen) return
                  const target = commentReplyTarget(session, comment)
                  if (target) setReplyCopyTarget(target)
                }} />
              {selectedMark && (
                <MarkInspector key={selectedMark.id} mark={selectedMark}
                  asset={selectedMark.assetId ? session.graphicAssets?.[selectedMark.assetId] : undefined}
                  onChange={editMark} onDelete={deleteMark} />
              )}
              {selectedShape && (
                <ShapeInspector key={selectedShape.id} shape={selectedShape} onChange={editShape} onDelete={deleteShape} />
              )}
            </aside>
            <div
              className="splitter"
              onPointerDown={startResize}
              title="Drag to resize"
              role="separator"
            />
            <PageView
              pageMoveAction={<MovePagesTo key={liveDocumentId.current} pages={pages} count={count} selectedIds={targetIds}
                move={(ids, before) => apply(movePages(session, ids, before), 'Moved selected pages.')} />}
              session={session}
              documentId={liveDocumentId.current}
              markReveal={markReveal}
              sourceHighlight={displayedSourceHighlight}
              sourceJumpSeq={sourceJumpSeq}
              findHighlight={displayedFindHighlight}
              findJumpSeq={findJumpSeq}
              commentHighlight={displayedCommentHighlight}
              commentJumpSeq={commentJumpSeq}
              backToTapeSeq={backToTapeSeq}
              page={current}
              pageIndex={currentIndex}
              pageCount={pages.length}
              onGoto={goto}
              armed={armed}
              selectedMarkId={selectedMarkId}
              onCurrentPage={onScrolledToPage}
              onPlaceMark={placeTool}
              onSelectMark={id => { setConnectorReturn(null); setSelectedMarkId(id) }}
              onMoveMark={moveMark}
              activeTapeId={activeTapeId}
              onActivateTape={activateTape}
              tapeBuffer={tapeBuffer}
              tapeOp={tapeOp}
              onTapeKey={tapeKey}
              onBeginMoveTape={beginTapeMove}
              onMoveTape={moveTape}
              onEndMoveTape={endTapeMove}
              onBeginTitleTape={beginTapeTitle}
              onTitleTape={titleTape}
              onEndTitleTape={endTapeTitle}
              onDeleteTape={deleteTape}
              onJumpTapeSource={jumpTapeSource}
              shapeColor={shapeColor}
              selectedShapeId={selectedShapeId}
              onDrawShape={drawShape}
              onFollowLink={followLink}
              onSelectShape={setSelectedShapeId}
              onMoveShape={nudgeShape}
              onResizeShape={(id, patch) => setSession((prev) => updateShape(prev, id, patch))}
              onTextShape={(id, text) => setSession((prev) => updateShape(prev, id, { text }))}
            />
            <ThumbnailRail
              key={liveDocumentId.current}
              session={session}
              selected={selected}
              currentId={current?.id ?? null}
              onSelect={(id, mode) => { select(id, mode); setTouchPagesOpen(false) }}
              onReorder={(ids, before) => apply(movePages(session, ids, before), 'Reordered.')}
              onRotate={rotatePageIds}
              onCrop={openCrop}
              onDelete={deletePageIds}
            />
          </>
        )}

      {findOpen && <BinderFindPanel session={session} query={findQuery} ocr={findOcr}
        state={findState} searchable={findSearchable} unsearchable={findUnsearchable} imageNeedsOcr={findImageNeedsOcr}
        activeKey={findSelectedKey} checking={findChecking} invalidated={findInvalidated}
        selectedFigure={displayedFindHighlight}
        focusSeq={findFocusSeq} onQuery={changeFindQuery} onOcr={changeFindOcr}
        tapeId={findTapeId} tapeNotice={findTapeMessage}
        comparison={currentComparison?.result ?? null} comparisonStale={!!findComparison && !currentComparison}
        checkedTape={findCheckedTape && session.tapes?.some(t => t.id === findCheckedTape && t.footing) ? findCheckedTape : null}
        onCompare={(save) => { void compareFindFigure(save) }}
        onCancelComparison={() => { findValidationSeq.current++; setFindComparison(null); setFindChecking(false) }}
        onOpenCheckedTape={(id) => {
          const tape = session.tapes?.find(item => item.id === id)
          if (tape) { closeFind(); setCurrentId(tape.page); setSelected(new Set([tape.page])); activateTape(id) }
        }}
        onTape={(id) => { findValidationSeq.current++; setFindComparison(null); setFindCheckedTape(null)
          setFindChecking(false); setFindTapeId(id); setFindTapeNotice('') }}
        onAddFigure={() => void addFindFigure()}
        onSelect={(hit) => void activateFindHit(hit)} onStep={stepFindHit} onStop={stopFind} onClose={closeFind} />}
      </div>

      {compareOpen && <ComparePagesWorkspace binderPage={binderPageOriginal(session, current?.id)} onClose={() => setCompareOpen(false)} />}
      {docIntelOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="LedgerPDF Document Intelligence"
          style={{ position: 'fixed', inset: 0, zIndex: 1200, overflow: 'auto', background: '#0f172a' }}
        >
          <DocumentIntelligenceWorkspace
            onUnsavedChange={reportWorkspaceUnsaved.tables}
            client={docIntelClient}
            binderPage={binderPageOriginal(session, current?.id)}
            activeBinderPageId={current?.id ?? pages[0]?.id ?? null}
            nativeTapes={(session.tapes ?? []).map((t) => ({
              id: t.id,
              title: t.title || t.id,
              pageId: t.page,
              entryCount: t.entries.length,
              footingExpectedCents: t.footing?.expectedCents,
              openExceptionCount: (session.footingExceptions ?? []).filter(
                (fe) => fe.tapeId === t.id && !fe.disposition
              ).length
            }))}
            onCreateNativeTape={({ title, cells, selectedCols, labelCol }) => {
              const targetPageId = current?.id ?? pages[0]?.id
              if (!targetPageId) {
                return { ok: false, message: 'Open a binder page first to attach a native calculator tape.' }
              }
              try {
                const res = createSessionTapeFromTableColumns(session, {
                  pageId: targetPageId,
                  title,
                  cells: cells as readonly ExtractedCellInput[],
                  selectedCols,
                  labelCol,
                  author: reviewerInitials
                })
                apply(res.session, `Add Document Intelligence tape (${res.addedEntries} entries)`)
                activateTape(res.tapeId)
                return {
                  ok: true,
                  tapeId: res.tapeId,
                  addedEntries: res.addedEntries,
                  message: res.footingError
                    ? `Created native tape ${res.tapeId} (${res.addedEntries} entries); footing note: ${res.footingError}`
                    : `Created native binder tape ${res.tapeId} (${res.addedEntries} entries).`
                }
              } catch (err) {
                return { ok: false, message: plainError(err, 'The tape could not be created.') }
              }
            }}
            onAppendNativeTape={({ tapeId, cells }) => {
              const targetPageId = current?.id ?? pages[0]?.id
              if (!targetPageId) {
                return { ok: false, message: 'Open a binder page first to append to a native tape.' }
              }
              const res = appendCellsToSessionTape(session, tapeId, targetPageId, cells)
              if (res.addedEntries === 0) {
                return { ok: false, message: res.error || 'No numeric figures found to append.' }
              }
              apply(res.session, `Append ${res.addedEntries} Document Intelligence entries to tape`)
              return { ok: true, addedEntries: res.addedEntries, message: `Appended ${res.addedEntries} entries to native tape ${tapeId}.` }
            }}
            onJumpToNativeTape={(tapeId) => {
              const tape = (session.tapes ?? []).find((t) => t.id === tapeId)
              if (tape) {
                setDocIntelOpen(false)
                setCurrentId(tape.page)
                setSelected(new Set([tape.page]))
                activateTape(tape.id)
              }
            }}
            onClose={() => setDocIntelOpen(false)}
          />
        </div>
      )}
      {accessibilityOpen && <PdfAccessibilityWorkspace binderPage={binderPageOriginal(session, current?.id)} onClose={() => setAccessibilityOpen(false)} />}
      {productionOpen && <DocumentProductionWorkspace binderPage={binderPageOriginal(session, current?.id)} onClose={closeProduction} />}
      {splitPdfOpen && <SplitPdfWorkspace binderPage={binderPageOriginal(session, current?.id)} onClose={closeSplitPdf} />}
      {documentPropertiesOpen && <DocumentPropertiesWorkspace binderPage={binderPageOriginal(session, current?.id)} onClose={() => setDocumentPropertiesOpen(false)} />}

      {reviewOpen && (
        <ReviewCenter
          snapshot={review}
          tab={reviewTab}
          onTab={setReviewTab}
          onClose={() => setReviewOpen(false)}
          onJump={(pageId) => {
            cancelFindSelection()
            setCurrentId(pageId)
            setSelected(new Set([pageId]))
            setReviewOpen(false)
          }}
          onResolve={(pageId, nextStatus) => {
            const label = defs.find((definition) => definition.id === nextStatus)?.label ?? nextStatus
            apply(
              setPageStatus(session, [pageId], nextStatus, reviewerInitials),
              `Page ${pages.findIndex((page) => page.id === pageId) + 1} marked "${label}".`
            )
          }}
          onRevert={revertAgentRun}
          onFollowUpFooting={(id, reason, by) => {
            const result = followUpFootingException(session, id, reason, by)
            if ('error' in result) return setStatus(result.error)
            apply(result.session, 'Footing exception follow-up saved; the finding remains open.')
          }}
          onDispositionFooting={(id, decision, reason, by, seenFollowUps, seenProposals) => {
            // Success and the panel closing follow only a committed decision (undefined).
            const outcome = commitHumanFootingDecision(footingStore, id,
              { decision, reason, by, seenFollowUps, seenProposals })
            setStatus(outcome.ok ? outcome.message : outcome.error)
            return outcome.ok ? undefined : outcome.error
          }}
          onResolveHandoff={(id) => apply(resolveHandoffItem(session, id, reviewerInitials), 'Compilation item resolved by reviewer.')}
          filingSections={filingSections(session)}
          reviewerInitials={reviewerInitials}
          registerError={registerOpenError}
          onOpenRegister={() => {
            try {
              const current = liveRefs.current
              const plan = parseRegister(exceptionRegister(current.session))
              setRegisterOpenError('')
              setRegisterSnapshot({ plan, key: JSON.stringify(plan),
                revision: current.revision, documentId: current.documentId })
              setReviewOpen(false)
            } catch (error) {
              const reason = plainError(error, 'Could not prepare the internal register.')
              setRegisterOpenError(reason)
              setStatus(reason)
            }
          }}
          onRecordFiling={(inputIndex, sectionId, reason, by) => {
            const result = recordReviewerFiling(session, inputIndex, sectionId, reason, by)
            if ('error' in result) return setStatus(result.error)
            apply(result.session, 'Filing decision recorded. The document-quality issue remains open; review the cover before saving.')
          }}
          onSignSection={(input) => {
            // Decided once against the live session, written by compare-and-set.
            const outcome = commitHumanSectionSignoff(footingStore, input)
            setStatus(outcome.ok ? outcome.message : outcome.error)
            return outcome.ok ? undefined : outcome.error
          }}
        />
      )}

      {registerSnapshot && (
        <ExceptionRegisterWorkspace
          plan={registerSnapshot.plan}
          isCurrent={() => {
            const current = liveRefs.current
            if (current.documentId !== registerSnapshot.documentId ||
                current.revision !== registerSnapshot.revision) return false
            try { return JSON.stringify(exceptionRegister(current.session)) === registerSnapshot.key }
            catch { return false }
          }}
          onClose={() => {
            const sameDocument = liveRefs.current.documentId === registerSnapshot.documentId
            setRegisterSnapshot(null)
            if (sameDocument) setReviewOpen(true)
          }}
          onSaved={(output, warning) => {
            setStatus(`Internal exception workbook saved to ${output}.${warning ? ` ${warning}` : ''}`)
            setRegisterSnapshot(null)
            if (liveRefs.current.documentId === registerSnapshot.documentId) setReviewOpen(true)
          }}
        />
      )}

      {sendPreflightOpen && (
        <SendOutPreflight
          snapshot={review}
          confirmAnyway={sendAnywayArmed}
          indexPreview={activeIndexPreview}
          indexBusy={indexPreviewBusy}
          indexError={indexPlanState?.error ?? indexPreviewError}
          includeIndex={indexIncluded && !!activeIndexPreview}
          recipientPreview={recipientPreviewSource}
          includeAccessible={accessibleExport}
          onIncludeAccessible={setAccessibleExport}
          accessibleTitle={accessibleTitle}
          onAccessibleTitleChange={setAccessibleTitle}
          accessibleLang={accessibleLang}
          onAccessibleLangChange={setAccessibleLang}
          structureContext={structureContext}
          onAccessibleStructureChange={setAccessibleStructure}
          onPreviewIndex={() => { void previewBookmarkIndex() }}
          onIncludeIndex={(included) => setIndexIncluded(included && !!activeIndexPreview)}
          onArmAnyway={() => {
            if (!sendAnywayArmed) return setConfirmedSend(sendToken)
            const choice = indexIncluded && activeIndexPreview
              ? { key: indexPlanKey, previewId: activeIndexPreview.preview_id } : undefined
            const described = accessibleExport
              ? accessibleChoiceWithStructure(accessibleExportMeta(accessibleTitle, accessibleLang),
                  accessibleStructure, structureContext.key)
              : undefined
            if (described && !described.ok) { setConfirmedSend(null); return setStatus(described.message) }
            const aChoice = described?.choice
            setSendPreflightOpen(false)
            setConfirmedSend(null)
            setAccessibleExport(false)
            setAccessibleStructure(null)
            clearIndexChoice()
            void writeCopyToSendOut(choice, aChoice)
          }}
          onReview={() => {
            setSendPreflightOpen(false)
            setConfirmedSend(null)
            setAccessibleExport(false)
            setAccessibleStructure(null)
            clearIndexChoice()
            setReviewTab('attention')
            setReviewOpen(true)
          }}
          onContinue={() => {
            const choice = indexIncluded && activeIndexPreview
              ? { key: indexPlanKey, previewId: activeIndexPreview.preview_id } : undefined
            const described = accessibleExport
              ? accessibleChoiceWithStructure(accessibleExportMeta(accessibleTitle, accessibleLang),
                  accessibleStructure, structureContext.key)
              : undefined
            if (described && !described.ok) return setStatus(described.message)
            const aChoice = described?.choice
            setSendPreflightOpen(false)
            setAccessibleExport(false)
            setAccessibleStructure(null)
            clearIndexChoice()
            void writeCopyToSendOut(choice, aChoice)
          }}
          onClose={() => {
            setSendPreflightOpen(false)
            setConfirmedSend(null)
            setAccessibleExport(false)
            setAccessibleStructure(null)
            clearIndexChoice()
          }}
        />
      )}

      {/* The backdrop is not decoration. Without it the page stays live behind
          the question, and a click meant for the dialog lands on the binder and
          moves the very mark being asked about. It swallows the click instead,
          and closes on a click outside the way a dialog is expected to. */}
      {initialsPrompt && (
        <div className="initials-backdrop" onMouseDown={cancelInitials}>
          <div
            className="initials-ask"
            role="dialog"
            aria-modal="true"
            aria-label="Set your initials"
            onMouseDown={(e) => e.stopPropagation()}
          >
            <p className="ia-q">Your initials?</p>
            <p className="ia-why">
              Marks record who made them — a tick with no author is not evidence of anything.
              They are remembered for the next binder too.
            </p>
            <div className="ia-row">
              <input
                className="ia-input"
                ref={initialsInput}
                autoFocus
                value={initialsDraft}
                maxLength={4}
                placeholder="e.g. ABC"
                onChange={(e) => setInitialsDraft(e.target.value.toUpperCase().slice(0, 4))}
                onKeyDown={(e) => {
                  e.stopPropagation()
                  if (e.key === 'Enter') commitInitials()
                  if (e.key === 'Escape') cancelInitials()
                }}
              />
              <button className="ia-go" onClick={commitInitials} disabled={!initialsDraft.trim()}>
                {initialsPrompt.mark ? 'Place mark' : 'Save'}
              </button>
              <button className="ia-cancel" onClick={cancelInitials}>
                Cancel
              </button>
            </div>
            <p className="ia-later">Change them later in Status ▸ Options.</p>
          </div>
        </div>
      )}

      {agentPanelOpen && (
        <AgentAccessPanel
          liveOn={liveOn}
          writeMode={agentWriteMode}
          onWriteMode={async (mode) => {
            try {
              setAgentWriteMode(await window.wpt.setAgentWriteMode(mode))
            } catch (error) {
              setAgentWriteMode(await window.wpt.agentWriteMode())
              setStatus(`That choice was not saved. ${plainError(error, 'Try again.')}`)
            }
          }}
          onToggleLive={async () => {
            const res = await window.wpt.setLive(!liveOn)
            setStatus(
              res.on
                ? 'Live access to this binder ON — an agent can now read and change it.'
                : 'Live access to this binder off.'
            )
          }}
          onClose={() => setAgentPanelOpen(false)}
        />
      )}

      {activeTape && keypadOpen && (
        <Keypad
          key={liveDocumentId.current + '/' + activeTape.id}
          revision={liveRevision.current}
          tape={activeTape}
          session={session}
          buffer={tapeBuffer}
          pendingOp={tapeOp}
          onKey={tapeKey}
          onMemory={calculatorMemoryAction}
          onGrandTotal={openGrandTotal}
          onEditEntry={editTapeEntry}
          onRemoveEntry={removeTapeLine}
          onPickSource={pickTapeSource}
          onJumpSource={jumpTapeSource}
          sourceShowing={!!displayedSourceHighlight}
          onBackToTape={() => {
            // A second verification request can still be in flight after a
            // quick tap. Back wins over every earlier source jump.
            cancelFindSelection()
            sourceJumpRequest.current += 1
            // Only a still-identical line gets its control back; otherwise the
            // existing tape fallback stands.
            pendingOriginFocus.current = evidenceOriginCurrent(activeTape, evidenceOrigin.current)
              ? evidenceOrigin.current : null
            setSourceHighlight(null)
            setCurrentId(activeTape.page)
            setSelected(new Set([activeTape.page]))
            setBackToTapeSeq((number) => number + 1)
            setStatus(`Returned to tape on page ${session.pages.findIndex((page) => page.id === activeTape.page) + 1}.`)
          }}
          onCompareStated={compareStatedTotal}
          onClose={() => {
            setKeypadOpen(false)
            setActiveTapeId(null)
            setTapeBuffer('')
          }}
          onSize={(size) =>
            apply(
              updateTape(session, activeTape.id, {
                size: Math.max(TAPE_SIZE_MIN, Math.min(TAPE_SIZE_MAX, size))
              }),
              `Tape size ${size}.`
            )
          }
          onNewTape={() => setArmed({ kind: 'tape' })}
          onPlace={placeActiveTape}
          onPasteAmounts={appendPastedAmounts}
          onInsertAmount={insertTapeAmount}
        />
      )}

      <AgentApprovalCard
        view={approvals}
        shortcut={`${MOD}${SHIFT}A`}
        pageNumber={(id) => {
          const at = pages.findIndex((page) => page.id === id)
          return at < 0 ? null : at + 1
        }}
        onDecide={decideApproval}
        onGoToPage={(id) => jumpToPage(pages.findIndex((page) => page.id === id))}
      />

      <footer className="statusbar">
        <span
          className={`status-text${busy ? ' working' : ''}${!busy && (isChangedSourceStatus(status) || isMissingSourceStatus(status)) ? ' status-recovery' : ''}`}
        >{busy ? 'Working…' : status}</span>
        {/* Counts are readouts, not controls — the status bar is where a reader
            looks for them, and it keeps the side pane to bookmarks. */}
        <span className="counts">
          <b>{pages.length}</b> page{pages.length === 1 ? '' : 's'} ·{' '}
          <b>{session.sources.length}</b> source{session.sources.length === 1 ? '' : 's'} ·{' '}
          <b>{selected.size}</b> selected
          {session.marks?.length ? (
            <>
              {' '}· <b>{session.marks.length}</b> mark{session.marks.length === 1 ? '' : 's'}
            </>
          ) : null}
          {session.tapes?.length ? (
            <>
              {' '}· <b>{session.tapes.length}</b> tape{session.tapes.length === 1 ? '' : 's'}
            </>
          ) : null}
          {session.shapes?.length ? (
            <>
              {' '}· <b>{session.shapes.length}</b> shape{session.shapes.length === 1 ? '' : 's'}
            </>
          ) : null}
          {pages.length ? (
            <>
              {' '}·{' '}
              <button
                className={`review-count link${openReviewCount ? ' has-open' : ''}`}
                onClick={() => {
                  setReviewTab('attention')
                  setReviewOpen(true)
                }}
                title="Open the Review Center: exceptions, coverage, and agent work"
              >
                Review · {openReviewCount} open
              </button>
            </>
          ) : null}
          {/* Opening a binder an agent worked on should say so without being
              asked. A reviewer signing this file needs to know before they
              scroll, not after. */}
          {aiCount ? (
            <>
              {' '}·{' '}
              <button
                className="ai-count link"
                onClick={() => {
                  setReviewTab('ai')
                  setReviewOpen(true)
                }}
                title={`${aiCount} AI-created page item${aiCount === 1 ? '' : 's'}: marks, tapes and shapes. Click to see logged actions or undo a run.`}
              >
                {aiCount} AI-created item{aiCount === 1 ? '' : 's'}
              </button>
            </>
          ) : null}
        </span>
        <button
          className={liveOn ? 'live-toggle is-on' : 'live-toggle'}
          onClick={async () => {
            const res = await window.wpt.setLive(!liveOn)
            setStatus(
              res.on
                ? 'Live access to this binder ON — an agent can now read and change it.'
                : 'Live access to this binder off.'
            )
          }}
          title={
            liveOn
              ? 'An agent can read and change this open binder right now. Click to stop.'
              : 'Let an agent work on the binder currently on screen. Off by default.'
          }
        >
          {liveOn ? 'Open binder access: ON' : 'Open binder access: off'}
        </button>
        {/* Beside the toggle rather than replacing it. One click to let an agent
            in stays right; what an agent may READ is a separate, longer-lived
            decision and needs somewhere to live. */}
        <button
          className="live-settings"
          {...{ [AGENT_ACCESS_TRIGGER_ATTRIBUTE]: '' }}
          onClick={() => setAgentPanelOpen(true)}
          title="Approve folders an agent may read, and how to connect one"
        >
          Agent access…
        </button>
        <button
          type="button"
          className="live-settings shortcuts-trigger"
          {...{ [SHORTCUTS_TRIGGER_ATTRIBUTE]: '' }}
          onClick={() => setShortcutsOpen(true)}
          title={`Keyboard shortcuts  ? or ${MOD}/`}
        >
          Shortcuts (?)
        </button>
        <span className="muted">
          {binderPath ? baseName(binderPath) : 'unsaved binder'}
          {dirty ? ' · unsaved changes' : binderPath ? ' · saved' : ''}
          <span className="key-hints">
            {` · drag to reorder · [ ] to rotate · ${DELETE_KEY} to remove · ${MOD}Z to undo`}
          </span>
        </span>
      </footer>
      {shortcutsOpen && <ShortcutsDialog isMac={window.wpt.platform === 'darwin'}
        onClose={() => setShortcutsOpen(false)} />}
      {stampCopyOpen && <StampCopyDialog binderPage={binderPageOriginal(session, current?.id)} onClose={() => setStampCopyOpen(false)}
        onRun={(options: StampCopyOptions, original?: EditCopyOriginalRequest) => {
          setStampCopyOpen(false)
          void runPdfTool('stamp', original ? { ...options, original } : options)
        }} />}
      {tableExportOpen && <TableExportDialog binderPage={binderPageOriginal(session, current?.id)} onClose={() => setTableExportOpen(false)}
        onRun={(page: number, original?: EditCopyOriginalRequest) => {
          setTableExportOpen(false)
          void runPdfTool('table', original ? { page, original } : { page })
        }} />}
      {pdfCopyTool && <PdfCopyDialog tool={pdfCopyTool} binderPage={binderPageOriginal(session, current?.id)}
        onClose={() => setPdfCopyTool(null)}
        onRun={(original?: EditCopyOriginalRequest) => {
          setPdfCopyTool(null)
          void runPdfTool(pdfCopyTool, original && { original })
        }} />}
      {locateChoices && <LocateOriginalDialog sources={locateChoices}
        onChoose={(id) => { setLocateChoices(null); void locateOriginal(id) }}
        onClose={() => setLocateChoices(null)} />}
      {editCopyOpen && <EditCopyWorkspace onUnsavedChange={reportWorkspaceUnsaved.editCopy} onClose={() => setEditCopyOpen(false)}
        binderPage={binderPageOriginal(session, current?.id)}
        reboundPage={reboundPageChoice(session, current?.id)} />}
      {noteCopyPage && <NativeNoteWorkspace page={noteCopyPage} onClose={() => setNoteCopyPage(null)} />}
      {highlightCopyPage && <TextHighlightWorkspace page={highlightCopyPage} onClose={() => setHighlightCopyPage(null)} />}
      {replyCopyTarget && <CommentReplyWorkspace target={replyCopyTarget} onClose={() => setReplyCopyTarget(null)} />}
      {formCopyShown && <FormCopyWorkspace onUnsavedChange={reportWorkspaceUnsaved.formCopy} binderPage={binderPageOriginal(session, current?.id)} onClose={() => setFormCopyOpen(false)} />}
      {formAuthorShown && <FormAuthorWorkspace onUnsavedChange={reportWorkspaceUnsaved.formAuthor} adapter={formAuthorAdapter} binderPage={binderPageOriginal(session, current?.id)} onClose={() => setFormAuthorOpen(false)} />}
      {extractOpen && (extractMode === 'redact'
        ? <RedactionCopyWorkspace onUnsavedChange={reportWorkspaceUnsaved.redaction} binderPage={binderPageOriginal(session, current?.id)} onClose={() => setExtractOpen(false)} />
        : extractMode === 'binder-crop'
        ? <CropPagesWorkspace session={session} ids={cropIds} currentId={current?.id ?? null}
            onApply={apply} onSaveCopy={() => setExtractMode('crop')} onClose={() => setExtractOpen(false)} />
        : <ExtractPagesWorkspace initialMode={extractMode} binderPage={binderPageOriginal(session, current?.id)} onClose={() => setExtractOpen(false)} />)}
      {grandTotalOpen && <TapeGrandTotal session={session} unplacedBuffer={activeTape ? tapeBuffer : ''}
        onClose={() => setGrandTotalOpen(false)} />}
      {printPreflight && (
        <PrintPreflightWorkspace
          report={printPreflight.preflight}
          spoolId={printPreflightResult ? null : printPreflight.spoolId}
          busy={printPreflightBusy}
          result={printPreflightResult}
          error={printPreflightError}
          onExecute={(action, dpi) => executePrintAction(action, dpi)}
          onClose={() => {
            if (!printPreflightResult) {
              void executePrintAction('cancel')
            } else {
              setPrintPreflight(null)
              setPrintPreflightResult(null)
              setPrintPreflightError(null)
            }
          }}
        />
      )}
      {pdfAExportOpen && activeDeliverySource && (
        <PdfAExportWorkspace
          sourcePath={activeDeliverySource.path}
          sourceName={activeDeliverySource.name}
          onStatus={setStatus}
          onClose={() => setPdfAExportOpen(false)}
        />
      )}
      {textRedactionOpen && activeDeliverySource && (
        <TextRedactionWorkspace
          sourcePath={activeDeliverySource.path}
          sourceName={activeDeliverySource.name}
          onStatus={setStatus}
          onClose={() => setTextRedactionOpen(false)}
        />
      )}
      {commentExchangeOpen && activeDeliverySource && (
        <CommentExchangeWorkspace
          sourcePath={activeDeliverySource.path}
          sourceName={activeDeliverySource.name}
          onStatus={setStatus}
          onClose={() => setCommentExchangeOpen(false)}
        />
      )}
      {signatureOpen && activeDeliverySource && (
        <SignatureWorkspace
          sourcePath={activeDeliverySource.path}
          sourceName={activeDeliverySource.name}
          onStatus={setStatus}
          onClose={() => setSignatureOpen(false)}
        />
      )}
    </div>
    {nativeEditorOpen && <NativeEditorWorkspace onUnsavedChange={reportWorkspaceUnsaved.nativeEditor}
      binderPage={openDocumentPage(session, current?.id)} onApplyToDocument={applyDocumentEdit} onClose={() => setNativeEditorOpen(false)} />}
  </>
}
