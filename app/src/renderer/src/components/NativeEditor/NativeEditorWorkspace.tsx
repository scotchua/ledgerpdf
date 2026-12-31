import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { plainError } from '../../../../shared/plain-errors'
import {
  NativeEditorUndoStack,
  nativeEditorFontQuestionText,
  screenPxToVisualPt,
  visualPtToScreenPx,
  type NativeEditorAccessibilityReport,
  type NativeEditorApplyResult,
  type NativeEditorFontQuestion,
  type NativeEditorInspectResult,
  type NativeEditorOperation,
  type NativeEditorParagraph,
  type NativeEditorPreviewResult,
  type NativeEditorToolMode,
  type NativeEditorViewMode
} from '../../../../shared/native-editor'

const UNFINISHED_TEXTBOX = 'Add or cancel the new text box before you preview or save.'

function paragraphEditableText(p: NativeEditorParagraph): string {
  return p.flowText ?? p.text.replace(/\n+/g, ' ')
}
import { dialogKeyHandler } from '../../dialog-focus'
import type { BinderPageOriginal } from '../../edit-copy-original'
import { NativeEditorInspector } from './NativeEditorInspector'
import { NativeEditorToolbar } from './NativeEditorToolbar'

function hexToRgbNorm(hex: string): [number, number, number] {
  const clean = hex.replace('#', '')
  if (clean.length !== 6) return [0, 0, 0]
  return [
    Number.parseInt(clean.slice(0, 2), 16) / 255,
    Number.parseInt(clean.slice(2, 4), 16) / 255,
    Number.parseInt(clean.slice(4, 6), 16) / 255
  ]
}

/** `document` is set while this is the open document, and names the file the document reads now. */
type EditorSource = { sourceId: string; name: string; document?: { path: string; sha256: string } }

interface LoadedPage {
  inspection: NativeEditorInspectResult
  accessibility: NativeEditorAccessibilityReport
}

type DiscardAction =
  | { kind: 'close' }
  | { kind: 'page'; targetPage: number }
  | { kind: 'source'; source: EditorSource; sha256: string }
  | { kind: 'new_textbox'; bbox: [number, number, number, number] }
  | { kind: 'tool'; nextTool: NativeEditorToolMode }
  | { kind: 'pick_image' }
  | { kind: 'view'; nextView: NativeEditorViewMode }
  | { kind: 'continue_copy' }

async function inspectPage(sourceId: string, index: number, expectedSha?: string): Promise<LoadedPage> {
  const [inspection, accessibility] = await Promise.all([
    window.wpt.nativeEditorInspect(sourceId, index, expectedSha, 1.5),
    window.wpt.nativeEditorInspectAccessibility(sourceId, expectedSha)
  ])
  return { inspection, accessibility }
}

function releaseSource(sourceId: string): void {
  void window.wpt.nativeEditorClose(sourceId).catch(() => {
    // The window may already have released its sessions.
  })
}

export function nativeEditorChangeErrorText(error: unknown): string {
  if (!(error instanceof Error)) return String(error)
  const message = error.message
  const detail = message.replace(/^Error invoking remote method 'nativeEditor:(?:preview|apply)': Error: /, '')
  if (detail.startsWith('TAGGED_ACTUAL_TEXT_CONFLICT: ')) {
    return 'The paragraph was left unchanged because its screen-reader text conflicts with the edit.'
  }
  if (detail === 'TAGGED_LANGUAGE_CONFLICT' || detail.startsWith('TAGGED_LANGUAGE_CONFLICT: ')) {
    return 'The paragraph was left unchanged because its language settings are mixed, invalid, or unclear.'
  }
  if (detail === 'TAGGED_STRUCTURE_UNSAFE' || detail.startsWith('TAGGED_STRUCTURE_UNSAFE: ')) {
    return 'The edit was stopped because it could change how screen readers interpret the document. The original is unchanged.'
  }
  return message
}

/** The same, for the screen: never a file path or a raw system error. The edits stay queued. */
function changeErrorText(error: unknown): string {
  return plainError(nativeEditorChangeErrorText(error), 'LedgerPDF could not make that change. Your edits are still here. Try again.')
}

/** The exact refusal the main process throws when the saved PDF would differ from the reviewed preview. */
export const NATIVE_EDITOR_PREVIEW_MISMATCH =
  'The saved PDF would not match the preview you reviewed (for example, installed fonts changed). ' +
  'Nothing was saved. Preview again, review the result, then save.'

const APPLY_REMOTE_PREFIX = "Error invoking remote method 'nativeEditor:apply': Error: "

/** True only for that refusal, bare or with Electron's own nativeEditor:apply prefix. No substring matching. */
export function isNativeEditorPreviewMismatch(error: unknown): boolean {
  if (!(error instanceof Error)) return false
  const message = error.message
  return (
    message === NATIVE_EDITOR_PREVIEW_MISMATCH ||
    message === `${APPLY_REMOTE_PREFIX}${NATIVE_EDITOR_PREVIEW_MISMATCH}`
  )
}

function cleanNativeEditorError(error: unknown): string {
  return plainError(error, 'Could not open this PDF.')
}

export function queueNativeEditorOperation(
  stack: NativeEditorUndoStack<NativeEditorOperation>,
  op: NativeEditorOperation,
  declinedEdits: WeakSet<NativeEditorOperation>
): void {
  const index = op.kind === 'replace_paragraph'
    ? stack.items.findIndex((queued) => queued.kind === 'replace_paragraph' &&
      queued.paragraphId === op.paragraphId && declinedEdits.has(queued))
    : -1
  if (index >= 0) stack.replaceAt(index, op)
  else stack.push(op)
}

/** One page of the open document, changed. `output` is the version to put behind it. */
export interface DocumentEdit {
  from: { path: string; sha256: string }
  output: string
  outputSha256: string
  /** 0-based page in that file. */
  sourceIndex: number
}

export interface NativeEditorWorkspaceProps {
  binderPage?: BinderPageOriginal | null
  /**
   * Edits the open document. Returns why the change could not go in, or what the
   * person should know about it. Without this, every edit is saved as a copy.
   */
  onApplyToDocument?: (edit: DocumentEdit) => Promise<{ error: string } | { notice: string }>
  onClose: () => void
  onUnsavedChange?: (unsaved: boolean) => void
}

export function NativeEditorWorkspace({ binderPage = null, onApplyToDocument, onClose, onUnsavedChange }: NativeEditorWorkspaceProps): React.JSX.Element {
  const [source, setSource] = useState<EditorSource | null>(null)
  const [pageIndex, setPageIndex] = useState(0)
  const [inspectData, setInspectData] = useState<NativeEditorInspectResult | null>(null)
  const [accessibility, setAccessibility] = useState<NativeEditorAccessibilityReport | null>(null)
  const [tool, setTool] = useState<NativeEditorToolMode>('select')
  const [viewMode, setViewMode] = useState<NativeEditorViewMode>('edit')
  const [zoom, setZoom] = useState(1.0)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [paragraphDraft, setParagraphDraft] = useState('')
  const [inlineEditId, setInlineEditId] = useState<string | null>(null)
  const [allowExpand, setAllowExpand] = useState(false)
  const [fontFamily, setFontFamily] = useState<'Liberation Sans' | 'Bitstream Vera Sans'>('Liberation Sans')
  const [fontSizePt, setFontSizePt] = useState(11)
  const [bold, setBold] = useState(false)
  const [italic, setItalic] = useState(false)
  const [underline, setUnderline] = useState(false)
  const [strikethrough, setStrikethrough] = useState(false)
  const [colorHex, setColorHex] = useState('#111827')
  const [alignment, setAlignment] = useState<'left' | 'center' | 'right' | 'justify'>('left')
  const [listStyle, setListStyle] = useState<'none' | 'bullet' | 'numbered'>('none')
  const [pendingImage, setPendingImage] = useState<{ imageId: string; name: string } | null>(null)
  const [pendingImageAlt, setPendingImageAlt] = useState('')
  const [handoffsOpen, setHandoffsOpen] = useState(false)
  const [handoffs, setHandoffs] = useState<import('../../../../shared/native-editor').NativeEditorHandoffView[]>([])
  const [handoffAck, setHandoffAck] = useState<Record<string, boolean>>({})
  const [handoffError, setHandoffError] = useState('')
  const [dragStart, setDragStart] = useState<[number, number] | null>(null)
  const [dragCurrent, setDragCurrent] = useState<[number, number] | null>(null)
  const [newTextboxDraft, setNewTextboxDraft] = useState<{
    bbox: [number, number, number, number]
    text: string
  } | null>(null)

  const undoStackRef = useRef(new NativeEditorUndoStack<NativeEditorOperation>())
  const declinedEditsRef = useRef(new WeakSet<NativeEditorOperation>())
  const [opsVersion, setOpsVersion] = useState(0)
  const [preview, setPreview] = useState<NativeEditorPreviewResult | null>(null)
  const [previewOpsSnapshot, setPreviewOpsSnapshot] = useState<string | null>(null)
  const [evidenceAcknowledged, setEvidenceAcknowledged] = useState(false)
  const [savedResult, setSavedResult] = useState<NativeEditorApplyResult | null>(null)
  const [inspectBusy, setInspectBusy] = useState(false)
  const [previewBusy, setPreviewBusy] = useState(false)
  const [saveBusy, setSaveBusy] = useState(false)
  const busy = inspectBusy || previewBusy || saveBusy
  const [discardAction, setDiscardAction] = useState<DiscardAction | null>(null)
  const [fontQuestion, setFontQuestion] = useState<(NativeEditorFontQuestion & { opsSnapshot: string }) | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [statusNotice, setStatusNotice] = useState<string | null>(null)
  const [overflowWarning, setOverflowWarning] = useState<string | null>(null)

  const previewReqIdRef = useRef(0)
  const previewRef = useRef<NativeEditorPreviewResult | null>(null)
  previewRef.current = preview
  const selectedIdsRef = useRef<string[]>([])
  selectedIdsRef.current = selectedIds
  const inlineAbortRef = useRef(false)
  const inlineSessionRef = useRef<{
    paragraphId: string
    draft: string
    alignment: 'left' | 'center' | 'right' | 'justify'
  } | null>(null)
  const canvasWrapRef = useRef<HTMLDivElement>(null)
  const dialogRef = useRef<HTMLDivElement>(null)
  const chooseButtonRef = useRef<HTMLButtonElement>(null)
  const keepEditsButtonRef = useRef<HTMLButtonElement>(null)
  const keepFontButtonRef = useRef<HTMLButtonElement>(null)
  const sourceRef = useRef<EditorSource | null>(null)
  const pendingSourceRef = useRef<EditorSource | null>(null)
  const discardInvokerRef = useRef<HTMLElement | null>(null)
  const inspectInFlightRef = useRef(false)
  const chooseSeqRef = useRef(0)
  const initialBinderPageRef = useRef(binderPage)
  const editsDocumentRef = useRef(Boolean(onApplyToDocument))
  // A canceled picker leaves the binder page to open after all.
  const [openAgain, setOpenAgain] = useState(0)
  // True only while the binder's document loads by itself. The person asked for
  // nothing yet, so this load, unlike every other, must not hold the window open.
  const openingBinderPageRef = useRef(false)
  const mountedRef = useRef(false)

  const dismissDiscard = useCallback(() => {
    const pending = pendingSourceRef.current
    pendingSourceRef.current = null
    discardInvokerRef.current = null
    setDiscardAction(null)
    if (pending) releaseSource(pending.sourceId)
  }, [])

  const cancelDiscard = useCallback(() => {
    const invoker = discardInvokerRef.current
    dismissDiscard()
    if (invoker?.isConnected) invoker.focus()
  }, [dismissDiscard])

  useLayoutEffect(() => {
    mountedRef.current = true
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const background = document.querySelector<HTMLElement>('.app')
    const wasInert = background?.inert ?? false
    if (background) background.inert = true
    chooseButtonRef.current?.focus({ preventScroll: true })
    return () => {
      mountedRef.current = false
      previewReqIdRef.current += 1
      if (sourceRef.current) releaseSource(sourceRef.current.sourceId)
      if (pendingSourceRef.current) releaseSource(pendingSourceRef.current.sourceId)
      pendingSourceRef.current = null
      if (background) background.inert = wasInert
      if (opener?.isConnected) opener.focus({ preventScroll: true })
    }
  }, [])

  useLayoutEffect(() => {
    if (discardAction) keepEditsButtonRef.current?.focus({ preventScroll: true })
  }, [discardAction])

  useLayoutEffect(() => {
    if (fontQuestion && !discardAction) keepFontButtonRef.current?.focus({ preventScroll: true })
  }, [fontQuestion, discardAction])

  const operations = useMemo(() => {
    void opsVersion
    return undoStackRef.current.items
  }, [opsVersion])

  const isPreviewCurrent = Boolean(preview && previewOpsSnapshot === JSON.stringify(operations))

  const requiresEvidenceAcknowledgment = isPreviewCurrent && Boolean(preview?.evidenceImpact.invalidatedLinks.length)

  const page = inspectData?.page ?? null
  const primaryId = selectedIds[0] ?? null
  const singleSelectedId = selectedIds.length === 1 ? selectedIds[0] : null
  const selectedParagraph = useMemo(
    () => (singleSelectedId ? page?.paragraphs.find((p) => p.id === singleSelectedId) ?? null : null),
    [page, singleSelectedId]
  )
  const queuedParagraph = operations.slice().reverse().find(
    (op) => op.kind === 'replace_paragraph' && op.paragraphId === singleSelectedId
  )
  const hasParagraphDraft = Boolean(selectedParagraph?.editable && (
    (paragraphDraft !== paragraphEditableText(selectedParagraph) &&
      (queuedParagraph?.kind !== 'replace_paragraph' || paragraphDraft !== queuedParagraph.text)) ||
    (alignment !== ((queuedParagraph?.kind === 'replace_paragraph' ? queuedParagraph.alignment : undefined) ??
      selectedParagraph.alignment) && !(savedResult && alignment === selectedParagraph.alignment))
  ))
  /** What a paragraph will say once its queued edits are applied. */
  const pendingParagraphText = (id: string): string | undefined => {
    const op = operations.slice().reverse().find((o) => o.kind === 'replace_paragraph' && o.paragraphId === id)
    return op?.kind === 'replace_paragraph' && !savedResult ? op.text : undefined
  }
  const pendingTextRef = useRef(pendingParagraphText)
  pendingTextRef.current = pendingParagraphText
  /** The alignment its queued edits give a paragraph, or undefined when none of them set one. */
  const pendingParagraphAlignment = (id: string): 'left' | 'center' | 'right' | 'justify' | undefined => {
    const op = operations.slice().reverse().find((o) => o.kind === 'replace_paragraph' && o.paragraphId === id)
    return op?.kind === 'replace_paragraph' && !savedResult ? op.alignment : undefined
  }
  /** Whether an earlier edit set one, saved or not. The next edit is then applied on top of it. */
  const alignmentWasSet = (id: string): boolean => operations.some(
    (o) => o.kind === 'replace_paragraph' && o.paragraphId === id && Boolean(o.alignment))
  const alignmentWasSetRef = useRef(alignmentWasSet)
  alignmentWasSetRef.current = alignmentWasSet
  const pendingAlignmentRef = useRef(pendingParagraphAlignment)
  pendingAlignmentRef.current = pendingParagraphAlignment
  const hasUnfinishedTextboxText = Boolean(newTextboxDraft && newTextboxDraft.text.trim().length > 0)
  const hasUnsavedEdits = hasParagraphDraft || Boolean(newTextboxDraft) || (operations.length > 0 && !savedResult)
  useLayoutEffect(() => { onUnsavedChange?.(hasUnsavedEdits) }, [onUnsavedChange, hasUnsavedEdits])
  useLayoutEffect(() => () => { onUnsavedChange?.(false) }, [onUnsavedChange])
  const hasUnsavedEditsRef = useRef(hasUnsavedEdits)
  hasUnsavedEditsRef.current = hasUnsavedEdits

  const clearPreview = useCallback(() => {
    setPreview(null)
    setPreviewOpsSnapshot(null)
    setEvidenceAcknowledged(false)
    setFontQuestion(null)
  }, [])

  const showPage = useCallback((loaded: LoadedPage) => {
    setInspectData(loaded.inspection)
    setAccessibility(loaded.accessibility)
    setPageIndex(loaded.inspection.pageIndex)
    setSelectedIds([])
    inlineAbortRef.current = false
    inlineSessionRef.current = null
    setInlineEditId(null)
    setNewTextboxDraft(null)
    setParagraphDraft('')
    setAllowExpand(false)
    clearPreview()
    setSavedResult(null)
    setStatusNotice(null)
    setOverflowWarning(null)
    setViewMode('edit')
    undoStackRef.current.clear()
    setOpsVersion((v) => v + 1)
  }, [clearPreview])

  const replaceSource = useCallback((nextSource: EditorSource, loaded: LoadedPage) => {
    const previous = sourceRef.current
    sourceRef.current = nextSource
    setSource(nextSource)
    setPendingImage(null)
    setPendingImageAlt('')
    setTool('select')
    showPage(loaded)
    if (previous) releaseSource(previous.sourceId)
  }, [showPage])

  const runInspection = useCallback(async (task: () => Promise<void>) => {
    if (inspectInFlightRef.current) return
    inspectInFlightRef.current = true
    setInspectBusy(true)
    setError(null)
    try {
      await task()
    } catch (err) {
      if (mountedRef.current) setError(plainError(err, 'LedgerPDF could not finish that step. Try again.'))
    } finally {
      inspectInFlightRef.current = false
      if (mountedRef.current) setInspectBusy(false)
    }
  }, [])

  useEffect(() => {
    const initial = initialBinderPageRef.current
    if (!initial) return
    if (!initial.available) {
      setStatusNotice(initial.reason)
      return
    }
    const seq = ++chooseSeqRef.current
    openingBinderPageRef.current = true
    setInspectBusy(true)
    setError(null)
    setStatusNotice(null)
    void (async () => {
      let opened: { sourceId: string; name: string; pageIndex: number; sha256: string } | null = null
      try {
        opened = await window.wpt.nativeEditorOpenOriginal(initial.request, editsDocumentRef.current)
        if (!mountedRef.current || seq !== chooseSeqRef.current) return
        const loaded = await inspectPage(opened.sourceId, opened.pageIndex, opened.sha256)
        if (!mountedRef.current || seq !== chooseSeqRef.current) return
        const { path, sha256 } = initial.request
        replaceSource({ sourceId: opened.sourceId, name: opened.name,
          ...(editsDocumentRef.current ? { document: { path, sha256 } } : {}) }, loaded)
      } catch (err) {
        if (mountedRef.current && seq === chooseSeqRef.current) {
          setStatusNotice(cleanNativeEditorError(err))
        }
      } finally {
        if (
          opened &&
          sourceRef.current?.sourceId !== opened.sourceId &&
          pendingSourceRef.current?.sourceId !== opened.sourceId
        ) {
          releaseSource(opened.sourceId)
        }
        if (seq === chooseSeqRef.current) {
          if (mountedRef.current) setInspectBusy(false)
        }
      }
    })()
    return () => {
      chooseSeqRef.current += 1
    }
  }, [replaceSource, openAgain])

  // Close works while the first page opens. It has to keep working until the
  // finished page is on screen, or a click just before that is lost.
  useLayoutEffect(() => {
    if (!inspectBusy) openingBinderPageRef.current = false
  })

  const choosePdf = async (): Promise<void> => {
    // A page still being read belongs to the open file, so it finishes before another can replace it.
    if (previewBusy || saveBusy || inspectInFlightRef.current) return
    dismissDiscard()
    const invoker = document.activeElement as HTMLElement | null
    const seq = ++chooseSeqRef.current
    openingBinderPageRef.current = false
    setInspectBusy(true)
    setError(null)
    setStatusNotice(null)
    let picked: EditorSource | null = null
    try {
      picked = await window.wpt.nativeEditorChoosePdf()
      if (!mountedRef.current || seq !== chooseSeqRef.current) return
      if (!picked) {
        if (!sourceRef.current) setOpenAgain(n => n + 1)
        return
      }
      const loaded = await inspectPage(picked.sourceId, 0)
      if (!mountedRef.current || seq !== chooseSeqRef.current) return
      // Reopening after Save Copy starts fresh on the original. An unchanged
      // selection during editing keeps the current session and its history.
      const sameSource = source?.name === picked.name && inspectData?.sha256 === loaded.inspection.sha256
      if (sameSource && (!savedResult || hasUnsavedEditsRef.current)) return
      if (hasUnsavedEditsRef.current) {
        pendingSourceRef.current = picked
        discardInvokerRef.current = invoker
        setDiscardAction({ kind: 'source', source: picked, sha256: loaded.inspection.sha256 })
      } else {
        replaceSource(picked, loaded)
      }
    } catch (err) {
      if (mountedRef.current && seq === chooseSeqRef.current) {
        setError(cleanNativeEditorError(err))
      }
    } finally {
      if (
        picked &&
        sourceRef.current?.sourceId !== picked.sourceId &&
        pendingSourceRef.current?.sourceId !== picked.sourceId
      ) {
        releaseSource(picked.sourceId)
      }
      if (mountedRef.current && seq === chooseSeqRef.current) setInspectBusy(false)
    }
  }

  const executePickImage = async (): Promise<void> => {
    if (!source || busy) return
    try {
      const picked = await window.wpt.nativeEditorChooseImage(source.sourceId)
      if (!picked || !mountedRef.current || sourceRef.current !== source) return
      setPendingImage({ imageId: picked.imageId, name: picked.name })
      setPendingImageAlt('')
      setTool('image')
    } catch (err) {
      if (mountedRef.current && sourceRef.current === source) setError(plainError(err, 'LedgerPDF could not finish that step. Try again.'))
    }
  }

  const pickImage = async (): Promise<void> => {
    if (!source || busy) return
    if (hasUnfinishedTextboxText) {
      dismissDiscard()
      setError(null)
      discardInvokerRef.current = document.activeElement as HTMLElement | null
      setDiscardAction({ kind: 'pick_image' })
      return
    }
    await executePickImage()
  }

  const requestToolChange = (nextTool: NativeEditorToolMode): void => {
    if (nextTool === tool) return
    if (hasUnfinishedTextboxText) {
      dismissDiscard()
      setError(null)
      discardInvokerRef.current = document.activeElement as HTMLElement | null
      setDiscardAction({ kind: 'tool', nextTool })
      return
    }
    setTool(nextTool)
  }

  const requestViewModeChange = (nextView: NativeEditorViewMode): void => {
    if (nextView === viewMode) return
    if (hasUnfinishedTextboxText) {
      dismissDiscard()
      setError(null)
      discardInvokerRef.current = document.activeElement as HTMLElement | null
      setDiscardAction({ kind: 'view', nextView })
      return
    }
    setViewMode(nextView)
  }

  const queueOp = useCallback((op: NativeEditorOperation) => {
    if (busy) return
    previewReqIdRef.current += 1
    queueNativeEditorOperation(undoStackRef.current, op, declinedEditsRef.current)
    setOpsVersion((v) => v + 1)
    clearPreview()
    setStatusNotice(null)
    dismissDiscard()
    setOverflowWarning(null)
    setSavedResult(null)
  }, [busy, clearPreview, dismissDiscard])

  const handleUndo = useCallback(() => {
    if (busy || !undoStackRef.current.canUndo) return
    previewReqIdRef.current += 1
    undoStackRef.current.undo()
    setOpsVersion((v) => v + 1)
    clearPreview()
    dismissDiscard()
  }, [busy, clearPreview, dismissDiscard])

  const handleRedo = useCallback(() => {
    if (busy || !undoStackRef.current.canRedo) return
    previewReqIdRef.current += 1
    undoStackRef.current.redo()
    setOpsVersion((v) => v + 1)
    clearPreview()
    dismissDiscard()
  }, [busy, clearPreview, dismissDiscard])

  const selectedTextBox = useMemo(
    () => (singleSelectedId ? page?.textBoxes.find((tb) => tb.id === singleSelectedId) ?? null : null),
    [page, singleSelectedId]
  )
  const selectedImage = useMemo(
    () => (singleSelectedId ? page?.images.find((im) => im.id === singleSelectedId || im.editableObjectId === singleSelectedId) ?? null : null),
    [page, singleSelectedId]
  )
  const selectedVector = useMemo(
    () => (singleSelectedId ? page?.vectors.find((v) => v.id === singleSelectedId || v.editableObjectId === singleSelectedId) ?? null : null),
    [page, singleSelectedId]
  )

  const commitParagraphEdit = useCallback(
    (
      targetId?: string,
      overrideText?: string,
      overrideAlignment?: 'left' | 'center' | 'right' | 'justify'
    ) => {
      if (busy) return
      const resolvedId = targetId ?? (selectedParagraph ? selectedParagraph.id : null)
      inlineAbortRef.current = false
      inlineSessionRef.current = null
      setInlineEditId(null)
      if (!resolvedId) return
      const targetPara = page?.paragraphs.find((p) => p.id === resolvedId) ?? null
      if (!targetPara || !targetPara.editable) return
      const nextText = typeof overrideText === 'string' ? overrideText : paragraphDraft
      const nextAlign =
        overrideAlignment ??
        (selectedParagraph && selectedParagraph.id === targetPara.id
          ? alignment
          : pendingAlignmentRef.current(targetPara.id) ?? targetPara.alignment)
      const queuedText = pendingTextRef.current(targetPara.id)
      const queuedAlign = pendingAlignmentRef.current(targetPara.id)
      if (nextText === (queuedText ?? paragraphEditableText(targetPara)) &&
          nextAlign === (queuedAlign ?? targetPara.alignment)) return
      queueOp({
        kind: 'replace_paragraph',
        paragraphId: targetPara.id,
        text: nextText,
        ...(alignmentWasSetRef.current(targetPara.id) || nextAlign !== targetPara.alignment ? { alignment: nextAlign } : {}),
        allowExpandIntoClearSpace: allowExpand
      })
    },
    [busy, selectedParagraph, page, paragraphDraft, alignment, allowExpand, queueOp]
  )

  const commitInlineEdit = useCallback(
    (expectedId?: string, overrideText?: string) => {
      if (inlineAbortRef.current) {
        inlineAbortRef.current = false
        inlineSessionRef.current = null
        setInlineEditId(null)
        return
      }
      const session = inlineSessionRef.current
      if (!session) {
        setInlineEditId(null)
        return
      }
      if (expectedId && session.paragraphId !== expectedId) return
      inlineSessionRef.current = null
      commitParagraphEdit(session.paragraphId, overrideText ?? session.draft, session.alignment)
    },
    [commitParagraphEdit]
  )

  const cancelInlineEdit = useCallback(
    () => {
      inlineAbortRef.current = true
      const targetId = inlineSessionRef.current?.paragraphId ?? inlineEditId
      inlineSessionRef.current = null
      const p = targetId ? page?.paragraphs.find((item) => item.id === targetId) ?? null : null
      if (p) setParagraphDraft(pendingTextRef.current(p.id) ?? paragraphEditableText(p))
      setInlineEditId(null)
    },
    [inlineEditId, page]
  )

  const startInlineEdit = useCallback(
    (para: NonNullable<typeof selectedParagraph>) => {
      if (!para.editable) return
      if (inlineSessionRef.current && inlineSessionRef.current.paragraphId !== para.id) {
        commitInlineEdit()
      }
      const editable = pendingTextRef.current(para.id) ?? paragraphEditableText(para)
      const align = pendingAlignmentRef.current(para.id) ?? para.alignment
      inlineAbortRef.current = false
      inlineSessionRef.current = {
        paragraphId: para.id,
        draft: editable,
        alignment: align
      }
      setParagraphDraft(editable)
      setAlignment(align)
      setInlineEditId(para.id)
    },
    [commitInlineEdit]
  )

  const selectObject = useCallback((id: string, additive: boolean) => {
    const activeInline = inlineSessionRef.current
    if (activeInline && (additive || activeInline.paragraphId !== id)) {
      commitInlineEdit()
    }
    const prev = selectedIdsRef.current
    const next = additive ? (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]) : [id]
    selectedIdsRef.current = next
    setSelectedIds(next)
    if (next[0] !== prev[0]) {
      setAllowExpand(false)
    }
    if (next.length !== 1) {
      setInlineEditId(null)
      setParagraphDraft('')
      return
    }
    const para = page?.paragraphs.find((p) => p.id === next[0])
    if (para) {
      if (inlineSessionRef.current?.paragraphId !== para.id) {
        setInlineEditId(null)
        setParagraphDraft(pendingTextRef.current(para.id) ?? paragraphEditableText(para))
        setAlignment(pendingAlignmentRef.current(para.id) ?? para.alignment)
      }
    } else {
      setInlineEditId(null)
      setParagraphDraft('')
    }
  }, [page, commitInlineEdit])

  const handlePreview = async (): Promise<NativeEditorPreviewResult | undefined> => {
    // Read the list itself: approving a font changes it and previews again before a redraw.
    const queued = undoStackRef.current.items
    if (!source || !inspectData || queued.length === 0 || busy) return
    if (newTextboxDraft) {
      // Its Add and Cancel buttons are only drawn in the edit view.
      setViewMode('edit')
      setError(UNFINISHED_TEXTBOX)
      return
    }
    const reqId = ++previewReqIdRef.current
    const opsSnapshot = JSON.stringify(queued)
    const opsCopy = queued.map((op) => ({ ...op }))
    setFontQuestion(null)
    setEvidenceAcknowledged(false)
    setPreviewBusy(true)
    setError(null)
    setStatusNotice(null)
    dismissDiscard()
    setOverflowWarning(null)
    try {
      const res = await window.wpt.nativeEditorPreview(
        source.sourceId,
        pageIndex,
        inspectData.sha256,
        opsCopy,
        1.5
      )
      if (reqId !== previewReqIdRef.current) return
      if ('fontQuestion' in res) {
        setFontQuestion({ ...res.fontQuestion, opsSnapshot })
        return
      }
      setPreview(res)
      setPreviewOpsSnapshot(opsSnapshot)
      setViewMode('after')
      return res
    } catch (err) {
      if (reqId !== previewReqIdRef.current) return
      const msg = changeErrorText(err)
      if (/overflow|overlap|collid/i.test(msg)) setOverflowWarning(msg)
      setError(msg)
    } finally {
      if (reqId === previewReqIdRef.current) {
        setPreviewBusy(false)
      }
    }
  }

  /** The yes covers this one edit. The next edit that needs a font asks again. */
  const approveFont = (family: string): void => {
    if (!fontQuestion || busy) return
    const { operationIndex, opsSnapshot } = fontQuestion
    const queued = undoStackRef.current.items
    setFontQuestion(null)
    if (JSON.stringify(queued) !== opsSnapshot) return
    undoStackRef.current.replaceAt(operationIndex, {
      ...queued[operationIndex],
      approvedSubstitution: family
    } as NativeEditorOperation)
    setOpsVersion((v) => v + 1)
    void handlePreview()
  }

  const declineFont = useCallback((): void => {
    const queued = undoStackRef.current.items
    if (fontQuestion && JSON.stringify(queued) === fontQuestion.opsSnapshot) {
      const declined = queued[fontQuestion.operationIndex]
      if (declined?.kind === 'replace_paragraph') declinedEditsRef.current.add(declined)
    }
    setFontQuestion(null)
    setViewMode('edit')
    setStatusNotice('The font was not changed. Correct the queued edit or undo it.')
    chooseButtonRef.current?.focus({ preventScroll: true })
  }, [fontQuestion])

  const handleCancelPreview = useCallback(async (): Promise<void> => {
    if (saveBusy) return
    previewReqIdRef.current += 1
    clearPreview()
    setViewMode('edit')
    setPreviewBusy(false)
    setError(null)
    dismissDiscard()
    setStatusNotice('Preview cancelled — pending edits remain queued and original PDF is untouched.')
    if (source) {
      try {
        await window.wpt.nativeEditorCancelPreview(source.sourceId)
      } catch {
        // Ignore if session closed while cancelling
      }
    }
  }, [source, saveBusy, clearPreview, dismissDiscard])

  const handleSaveCopy = async (): Promise<void> => {
    if (!source || !inspectData || !preview || !isPreviewCurrent || busy) return
    if (newTextboxDraft) {
      setViewMode('edit')
      setError(UNFINISHED_TEXTBOX)
      return
    }
    if (requiresEvidenceAcknowledgment && !evidenceAcknowledged) return
    setSaveBusy(true)
    setError(null)
    setStatusNotice(null)
    dismissDiscard()
    try {
      const saved = await window.wpt.nativeEditorApply(
        source.sourceId,
        pageIndex,
        inspectData.sha256,
        operations,
        preview.previewId,
        requiresEvidenceAcknowledgment && evidenceAcknowledged ? true : undefined
      )
      if (saved) {
        setPreviewOpsSnapshot(null)
        setEvidenceAcknowledged(false)
        setSavedResult(saved)
      }
    } catch (err) {
      if (isNativeEditorPreviewMismatch(err)) {
        // Only the refused preview is stale. A newer preview, if any, stays. Queued edits stay too.
        const stillSameSource = mountedRef.current && sourceRef.current?.sourceId === source.sourceId
        if (stillSameSource && previewRef.current?.previewId === preview.previewId) {
          setPreview(null)
          setPreviewOpsSnapshot(null)
          setEvidenceAcknowledged(false)
          setViewMode('edit')
        }
        setError(NATIVE_EDITOR_PREVIEW_MISMATCH)
      } else {
        setError(changeErrorText(err))
      }
    } finally {
      setSaveBusy(false)
    }
  }

  /**
   * Put the queued changes into the open document. The change is previewed first
   * if it was not, because that is where a font question comes up. It can be
   * undone in the document, so a clean preview needs no second click.
   */
  const handleApplyToDocument = async (): Promise<void> => {
    if (!source?.document || !onApplyToDocument || !inspectData || busy) return
    const ready = isPreviewCurrent && preview ? preview : await handlePreview()
    if (!ready || !mountedRef.current || sourceRef.current !== source) return
    const linked = ready.evidenceImpact.invalidatedLinks.length > 0
    if (linked && !evidenceAcknowledged) return
    const edits = undoStackRef.current.items
    setSaveBusy(true)
    setError(null)
    setStatusNotice(null)
    dismissDiscard()
    try {
      const saved = await window.wpt.nativeEditorApply(source.sourceId, pageIndex, inspectData.sha256,
        edits, ready.previewId, linked ? true : undefined, true)
      if (!saved) return
      const document = { path: saved.output, sha256: saved.outputSha256 }
      const applied = await onApplyToDocument({ from: source.document, output: saved.output,
        outputSha256: saved.outputSha256, sourceIndex: pageIndex })
      if (!mountedRef.current) return
      if ('error' in applied) {
        clearPreview()
        setViewMode('edit')
        setError(applied.error)
        return
      }
      // The change is in the document from here on, whatever happens to this window.
      setSavedResult(saved)
      const next = await window.wpt.nativeEditorContinueCopy(source.sourceId, saved.continueId)
      try {
        const loaded = await inspectPage(next.sourceId, pageIndex, next.sha256)
        if (!mountedRef.current) return
        replaceSource({ ...next, document }, loaded)
        setStatusNotice(applied.notice)
      } finally {
        if (sourceRef.current?.sourceId !== next.sourceId) releaseSource(next.sourceId)
      }
    } catch (err) {
      if (!mountedRef.current) return
      if (isNativeEditorPreviewMismatch(err)) {
        clearPreview()
        setViewMode('edit')
        setError('The result would not match the preview (for example, installed fonts changed). Nothing was changed. Try again.')
      } else {
        setError(changeErrorText(err))
      }
    } finally {
      if (mountedRef.current) setSaveBusy(false)
    }
  }

  const executeContinueCopy = async (): Promise<void> => {
    if (!source || !savedResult || busy) return
    dismissDiscard()
    await runInspection(async () => {
      const next = await window.wpt.nativeEditorContinueCopy(source.sourceId, savedResult.continueId)
      try {
        if (!mountedRef.current) return
        const loaded = await inspectPage(next.sourceId, pageIndex, next.sha256)
        if (mountedRef.current) replaceSource(next, loaded)
      } finally {
        if (sourceRef.current?.sourceId !== next.sourceId) releaseSource(next.sourceId)
      }
    })
  }

  const handleContinueCopy = async (): Promise<void> => {
    if (!source || !savedResult || busy) return
    if (hasUnfinishedTextboxText) {
      dismissDiscard()
      setError(null)
      discardInvokerRef.current = document.activeElement as HTMLElement | null
      setDiscardAction({ kind: 'continue_copy' })
      return
    }
    await executeContinueCopy()
  }

  const requestClose = useCallback(() => {
    if (openingBinderPageRef.current) {
      onClose()
      return
    }
    if (busy || inspectInFlightRef.current) return
    if (hasUnsavedEdits) {
      dismissDiscard()
      setError(null)
      discardInvokerRef.current = document.activeElement as HTMLElement | null
      setDiscardAction({ kind: 'close' })
      return
    }
    onClose()
  }, [busy, hasUnsavedEdits, dismissDiscard, onClose])

  const changePage = (nextIdx: number): void => {
    if (!source || !inspectData) return
    void runInspection(async () => {
      const loaded = await inspectPage(source.sourceId, nextIdx, inspectData.sha256)
      if (mountedRef.current) showPage(loaded)
    })
  }

  const requestPageChange = (nextIdx: number): void => {
    if (!source || !inspectData || busy || inspectInFlightRef.current) return
    dismissDiscard()
    if (hasUnsavedEdits) {
      setError(null)
      discardInvokerRef.current = document.activeElement as HTMLElement | null
      setDiscardAction({ kind: 'page', targetPage: nextIdx })
      return
    }
    changePage(nextIdx)
  }

  const confirmDiscard = (): void => {
    if (!discardAction || busy || inspectInFlightRef.current) return
    if (discardAction.kind === 'source') {
      if (pendingSourceRef.current !== discardAction.source) return
      pendingSourceRef.current = null
      const { source: next, sha256 } = discardAction
      void runInspection(async () => {
        try {
          const loaded = await inspectPage(next.sourceId, 0, sha256)
          if (mountedRef.current) replaceSource(next, loaded)
        } finally {
          if (sourceRef.current?.sourceId !== next.sourceId) releaseSource(next.sourceId)
        }
      })
    } else if (discardAction.kind === 'page') {
      changePage(discardAction.targetPage)
    } else if (discardAction.kind === 'new_textbox') {
      setNewTextboxDraft({ bbox: discardAction.bbox, text: '' })
      setTool('select')
    } else if (discardAction.kind === 'tool') {
      setNewTextboxDraft(null)
      setTool(discardAction.nextTool)
    } else if (discardAction.kind === 'pick_image') {
      setNewTextboxDraft(null)
      void executePickImage()
    } else if (discardAction.kind === 'view') {
      setNewTextboxDraft(null)
      setViewMode(discardAction.nextView)
    } else if (discardAction.kind === 'continue_copy') {
      setNewTextboxDraft(null)
      void executeContinueCopy()
    } else {
      onClose()
    }
    dismissDiscard()
  }

  const deleteSelectedObjects = useCallback(() => {
    if (busy || !page || selectedIds.length === 0) return
    for (const id of selectedIds) {
      if (page.textBoxes.some((tb) => tb.id === id)) {
        queueOp({ kind: 'delete_textbox', objectId: id })
      } else if (page.images.some((im) => im.id === id || im.editableObjectId === id) || page.vectors.some((v) => v.id === id || v.editableObjectId === id)) {
        queueOp({ kind: 'delete_object', objectId: id })
      }
    }
  }, [busy, page, selectedIds, queueOp])

  const duplicateSelectedObjects = useCallback(() => {
    if (busy || !page || selectedIds.length === 0) return
    for (const id of selectedIds) {
      if (page.textBoxes.some((tb) => tb.id === id)) {
        queueOp({ kind: 'duplicate_textbox', objectId: id })
      } else if (page.images.some((im) => im.id === id || im.editableObjectId === id) || page.vectors.some((v) => v.id === id || v.editableObjectId === id)) {
        queueOp({ kind: 'duplicate_object', objectId: id })
      }
    }
  }, [busy, page, selectedIds, queueOp])

  // Keep the dialog's Tab handling active while commands are busy.
  useLayoutEffect(() => {
    const root = dialogRef.current
    if (!root) return
    const fontPrompt = fontQuestion && !discardAction ? keepFontButtonRef.current?.parentElement : null
    const handleDialogKey = dialogKeyHandler({
      root: {
        querySelectorAll: (selector) => (fontPrompt ?? root).querySelectorAll<HTMLElement>(selector),
        focus: (options) => root.focus(options)
      },
      active: () => document.activeElement,
      onEscape: () => {
        if (discardAction) {
          cancelDiscard()
        } else if (fontQuestion) {
          declineFont()
        } else if (inlineEditId || inlineSessionRef.current) {
          const inlineHadFocus = document.activeElement?.matches('.ne-inline-textarea')
          cancelInlineEdit()
          if (inlineHadFocus) chooseButtonRef.current?.focus({ preventScroll: true })
        } else if (selectedIds.length > 0) {
          setSelectedIds([])
        } else {
          requestClose()
        }
      }
    })
    const onKeyDown = (e: KeyboardEvent): void => {
      if (e.isComposing) return
      if (fontPrompt && e.key !== 'Tab' && e.key !== 'Escape') {
        // Keep the pending operation intact while the user chooses a font.
        if ((e.metaKey || e.ctrlKey) && ['z', 'y'].includes(e.key.toLowerCase())) {
          e.preventDefault()
          e.stopPropagation()
        }
        return
      }
      if (e.key === 'Tab' || e.key === 'Escape') {
        handleDialogKey(e)
        return
      }
      const target = e.target
      if (!(target instanceof HTMLElement) || !root.contains(target)) return
      const inInput = target.isContentEditable || target.matches('textarea, input, select')
      if (!inInput && !busy && (e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z') {
        e.preventDefault()
        if (e.shiftKey) handleRedo()
        else handleUndo()
        return
      }
      if (!inInput && !busy && (e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'd' && selectedIds.length > 0) {
        e.preventDefault()
        duplicateSelectedObjects()
        return
      }
      if (!inInput && !busy && (e.key === 'Delete' || e.key === 'Backspace') && selectedIds.length > 0 && page) {
        const hasDeletable = selectedIds.some(
          (id) =>
            page.textBoxes.some((tb) => tb.id === id) ||
            page.images.some((im) => im.id === id || im.editableObjectId === id) ||
            page.vectors.some((v) => v.id === id || v.editableObjectId === id)
        )
        if (hasDeletable) {
          e.preventDefault()
          deleteSelectedObjects()
        }
      }
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [discardAction, cancelDiscard, fontQuestion, declineFont, inlineEditId, cancelInlineEdit, selectedIds, page, busy, requestClose, handleUndo, handleRedo, duplicateSelectedObjects, deleteSelectedObjects])

  const fitZoom = useCallback(() => {
    if (!page || !canvasWrapRef.current) return
    const availW = Math.max(320, canvasWrapRef.current.clientWidth - 48)
    setZoom(Math.max(0.5, Math.min(2.5, Number((availW / page.displayWidthPt).toFixed(2)))))
  }, [page])

  const toCanvasPt = (e: React.PointerEvent<HTMLDivElement>): [number, number] => {
    const rect = e.currentTarget.getBoundingClientRect()
    return [screenPxToVisualPt(e.clientX - rect.left, zoom), screenPxToVisualPt(e.clientY - rect.top, zoom)]
  }

  const handleCanvasPointerDown = (e: React.PointerEvent<HTMLDivElement>): void => {
    if (viewMode !== 'edit' || !page) return
    if (tool === 'select' || tool === 'paragraph') return
    const pt = toCanvasPt(e)
    setDragStart(pt)
    setDragCurrent(pt)
  }

  const handleCanvasPointerMove = (e: React.PointerEvent<HTMLDivElement>): void => {
    if (!dragStart) return
    setDragCurrent(toCanvasPt(e))
  }

  const handleCanvasPointerUp = (): void => {
    if (!dragStart || !dragCurrent || !page) return
    const [x0, y0] = dragStart
    const [x1, y1] = dragCurrent
    const isClick = Math.hypot(x1 - x0, y1 - y0) < 6
    const clampedX0 = Math.max(6, Math.min(page.displayWidthPt - 26, x0))
    const clampedY0 = Math.max(6, Math.min(page.displayHeightPt - 26, y0))
    const bbox: [number, number, number, number] = isClick
      ? [clampedX0, clampedY0, Math.min(page.displayWidthPt - 6, clampedX0 + 200), Math.min(page.displayHeightPt - 6, clampedY0 + 70)]
      : [Math.min(x0, x1), Math.min(y0, y1), Math.max(x0, x1), Math.max(y0, y1)]

    if (tool === 'textbox') {
      if (hasUnfinishedTextboxText) {
        dismissDiscard()
        setError(null)
        discardInvokerRef.current = document.activeElement as HTMLElement | null
        setDiscardAction({ kind: 'new_textbox', bbox })
      } else {
        setNewTextboxDraft({ bbox, text: '' })
        setTool('select')
      }
    } else if (tool === 'image' && pendingImage) {
      const explicitAlt = pendingImageAlt.trim()
      queueOp({
        kind: 'insert_image',
        imageId: pendingImage.imageId,
        spec: {
          bbox,
          keepAspectRatio: true,
          ...(explicitAlt ? { altText: explicitAlt } : {})
        }
      })
      setPendingImage(null)
      setPendingImageAlt('')
      setTool('select')
    } else if (tool === 'rectangle' || tool === 'circle') {
      queueOp({
        kind: 'insert_vector',
        spec: {
          shape: tool,
          bbox,
          strokeRgb: hexToRgbNorm(colorHex),
          lineWidth: 1.5
        }
      })
      setTool('select')
    } else if (tool === 'line') {
      queueOp({
        kind: 'insert_vector',
        spec: {
          shape: 'line',
          x1Pt: x0,
          y1Pt: y0,
          x2Pt: isClick ? Math.min(page.displayWidthPt - 8, x0 + 140) : x1,
          y2Pt: isClick ? y0 : y1,
          strokeRgb: hexToRgbNorm(colorHex),
          lineWidth: 1.5
        }
      })
      setTool('select')
    }
    setDragStart(null)
    setDragCurrent(null)
  }

  const displayPng =
    viewMode === 'before' && preview
      ? preview.beforePngDataUrl
      : viewMode === 'after' && preview
        ? preview.afterPngDataUrl
        : viewMode === 'diff' && preview
          ? preview.diffPngDataUrl
          : inspectData?.pageImage?.pngDataUrl

  return (
    <div ref={dialogRef} className="ne-overlay" role="dialog" aria-modal="true" aria-label="Edit PDF" tabIndex={-1}>
      <div className="ne-shell">
        <header className="ne-header">
          <div className="ne-header-left">
            <h2>Edit PDF</h2>
            <button ref={chooseButtonRef} type="button" className="ne-btn-secondary" aria-disabled={busy} data-ne-navigation onClick={choosePdf}>
              {source ? 'Open Another PDF…' : 'Choose PDF…'}
            </button>
            <button
              type="button"
              className="ne-btn-secondary"
              onClick={async () => {
                const next = !handoffsOpen
                setHandoffsOpen(next)
                if (next) {
                  setHandoffError('')
                  try {
                    setHandoffs(await window.wpt.nativeEditorHandoffList())
                  } catch (e) {
                    setHandoffError(plainError(e, 'The agent requests could not be loaded.'))
                  }
                }
              }}
            >
              Agent Handoffs
            </button>
            {source && inspectData && (
              <span className="ne-file-badge">
                {source.name} · Page {pageIndex + 1} / {inspectData.pageCount}
                {inspectData.tagged ? ' · Tagged' : ''}
              </span>
            )}
          </div>
          <div className="ne-header-right">
            {inspectData && inspectData.pageCount > 1 && (
              <div className="ne-page-nav">
                <button
                  type="button"
                  className="ne-tool-btn"
                  disabled={pageIndex <= 0 || busy}
                  data-ne-navigation
                  onClick={() => requestPageChange(pageIndex - 1)}
                >
                  Prev
                </button>
                <button
                  type="button"
                  className="ne-tool-btn"
                  disabled={pageIndex >= inspectData.pageCount - 1 || busy}
                  data-ne-navigation
                  onClick={() => requestPageChange(pageIndex + 1)}
                >
                  Next
                </button>
              </div>
            )}
            <button type="button" className="ne-btn-secondary" aria-disabled={busy} data-ne-navigation onClick={requestClose}>
              Close
            </button>
          </div>
        </header>

        <NativeEditorToolbar
          tool={tool}
          onSelectTool={requestToolChange}
          onPickImage={pickImage}
          viewMode={viewMode}
          onChangeViewMode={requestViewModeChange}
          hasPreview={Boolean(preview)}
          canUndo={undoStackRef.current.canUndo}
          canRedo={undoStackRef.current.canRedo}
          onUndo={handleUndo}
          onRedo={handleRedo}
          zoom={zoom}
          onZoomChange={setZoom}
          onFitZoom={fitZoom}
          selectedIds={selectedIds}
          onAlignObjects={(a) => queueOp({ kind: 'align_objects', objectIds: selectedIds, alignment: a })}
          onDistributeObjects={(ax) => queueOp({ kind: 'distribute_objects', objectIds: selectedIds, axis: ax })}
          onReorderObject={(act) => !busy && primaryId && queueOp({ kind: 'reorder_object', objectId: primaryId, action: act })}
          onDuplicateSelected={duplicateSelectedObjects}
          onDeleteSelected={deleteSelectedObjects}
          hasOperations={operations.length > 0}
          isPreviewCurrent={isPreviewCurrent}
          evidenceAcknowledgment={requiresEvidenceAcknowledgment && !previewBusy ? {
            checked: evidenceAcknowledged,
            onChange: setEvidenceAcknowledged
          } : undefined}
          busy={busy}
          previewBusy={previewBusy}
          saveBusy={saveBusy}
          onPreview={handlePreview}
          onCancelPreview={handleCancelPreview}
          onSaveCopy={handleSaveCopy}
          onApplyToDocument={source?.document && onApplyToDocument ? () => void handleApplyToDocument() : undefined}
          fontFamily={fontFamily}
          onChangeFontFamily={setFontFamily}
          fontSizePt={fontSizePt}
          onChangeFontSizePt={setFontSizePt}
          bold={bold}
          onToggleBold={() => setBold((v) => !v)}
          italic={italic}
          onToggleItalic={() => setItalic((v) => !v)}
          underline={underline}
          onToggleUnderline={() => setUnderline((v) => !v)}
          strikethrough={strikethrough}
          onToggleStrikethrough={() => setStrikethrough((v) => !v)}
          colorHex={colorHex}
          onChangeColorHex={setColorHex}
          alignment={alignment}
          onChangeAlignment={(nextAlign) => {
            dismissDiscard()
            setAlignment(nextAlign)
            if (inlineSessionRef.current && inlineSessionRef.current.paragraphId === singleSelectedId) {
              inlineSessionRef.current.alignment = nextAlign
            }
          }}
          listStyle={listStyle}
          onChangeListStyle={setListStyle}
        />

        {error && (
          <div className="ne-banner ne-banner-error" role="alert">
            <span>{error}</span>
            <button type="button" className="ne-tool-btn" onClick={() => setError(null)}>Dismiss</button>
          </div>
        )}

        {discardAction && (
          <div className="ne-banner ne-banner-info" role="status">
            <span>
              {operations.length > 0 && !savedResult ? 'You have unsaved edits queued.' : 'You have an unsaved edit.'}{' '}
              {discardAction.kind === 'source'
                ? `Discard them to open ${discardAction.source.name}?`
                : discardAction.kind === 'page'
                  ? `Discard them to switch to page ${discardAction.targetPage + 1}?`
                  : discardAction.kind === 'new_textbox'
                    ? 'Discard the unfinished text box to draw a new one?'
                    : discardAction.kind === 'tool'
                      ? 'Discard the unfinished text box to switch tools?'
                      : discardAction.kind === 'pick_image'
                        ? 'Discard the unfinished text box to insert an image?'
                        : discardAction.kind === 'view'
                          ? `Discard the unfinished text box to switch to ${discardAction.nextView} view?`
                          : discardAction.kind === 'continue_copy'
                            ? 'Discard the unfinished text box to continue editing the saved copy?'
                            : 'Discard them to close the editor?'}
            </span>
            <button type="button" className="ne-tool-btn" data-ne-navigation onClick={confirmDiscard}>Discard edits</button>
            <button ref={keepEditsButtonRef} type="button" className="ne-tool-btn" data-ne-navigation onClick={cancelDiscard}>Dismiss</button>
          </div>
        )}

        {fontQuestion && !discardAction && (
          <div
            className="ne-banner ne-banner-info"
            role="alertdialog"
            aria-label="Use a different font?"
            aria-describedby="ne-font-question"
            data-ne-font-question
          >
            <span id="ne-font-question">{nativeEditorFontQuestionText(fontQuestion)}</span>
            {fontQuestion.candidates.map((family) => (
              <button key={family} type="button" className="ne-tool-btn" data-ne-navigation onClick={() => approveFont(family)}>
                Use {family}
              </button>
            ))}
            <button ref={keepFontButtonRef} type="button" className="ne-tool-btn" data-ne-navigation onClick={declineFont}>
              Don&apos;t change the font
            </button>
          </div>
        )}

        {statusNotice && !error && !discardAction && (
          <div className="ne-banner ne-banner-info" role="status">
            <span>{statusNotice}</span>
            <button type="button" className="ne-tool-btn" onClick={() => setStatusNotice(null)}>Dismiss</button>
          </div>
        )}

        {savedResult && source?.document && !busy && (
          <div className="ne-banner ne-banner-info" role="status">
            <span>Your change is in the open document, but this window could not show it. Close the editor to see it.</span>
          </div>
        )}

        {savedResult && !source?.document && (
          <div className="ne-banner ne-banner-success" role="status">
            <span>Saved copy: <strong>{savedResult.outputName}</strong> (original untouched).</span>
            <button type="button" className="ne-btn-primary" onClick={handleContinueCopy}>
              Continue editing this copy
            </button>
          </div>
        )}

        {tool === 'image' && pendingImage && (
          <div className="ne-banner ne-banner-info" role="status">
            <span>
              Placing <strong>{pendingImage.name}</strong> — click or drag on the page.
              {accessibility?.tagged ? ' Enter required alternative text first:' : ' Optional alt text:'}
            </span>
            <input
              type="text"
              aria-label="Image alternative text"
              className="ne-text-input"
              placeholder={accessibility?.tagged ? 'Describe image (required for tagged PDF)' : 'Optional alt text'}
              value={pendingImageAlt}
              onChange={(e) => setPendingImageAlt(e.target.value)}
            />
          </div>
        )}

        <div className="ne-queue-status" role="status">
          {page && operations.length === 0 && !savedResult && (
            <div className="ne-queue-empty">No changes yet. Click text or an object on the page to edit it.</div>
          )}
          {operations.length > 0 && !savedResult && (
            <div className="ne-banner ne-banner-info">
              <span>
                {operations.length} pending operation(s) queued
                {source?.document ? ' · Not in the document yet.'
                  : isPreviewCurrent ? ' · Preview verified and ready to save.' : ' · Click Preview Changes before saving.'}
              </span>
            </div>
          )}
        </div>

        {handoffsOpen && (
          <section className="ne-banner ne-banner-info" aria-label="Agent handoff proposals" style={{ flexDirection: 'column', alignItems: 'stretch', gap: 6 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <strong>Pending Agent Handoffs ({handoffs.length})</strong>
              <button type="button" className="ne-tool-btn" onClick={() => setHandoffsOpen(false)}>Hide</button>
            </div>
            {handoffError && <div className="ne-warning-box">{handoffError}</div>}
            {handoffs.length === 0 && !handoffError && <span>No agent-proposed edits waiting for review.</span>}
            {handoffs.map((h) => {
              const needsAck = (h.requiredConfirmations ?? []).includes('acknowledge_evidence_impact')
              const acked = Boolean(handoffAck[h.id])
              return (
                <div key={h.id} className="ne-font-card" data-ne-handoff-id={h.id}>
                  <div className="ne-font-head">
                    <strong>{h.status} · Page {h.pageIndex + 1} · {h.reason}</strong>
                    <span className="ne-badge">{h.id}</span>
                  </div>
                  <div style={{ fontSize: 12, display: 'flex', flexDirection: 'column', gap: 2 }}>
                    <div><strong>Source:</strong> {h.sourceName || h.sourcePath} <span style={{ opacity: 0.75 }}>({h.sourcePath})</span></div>
                    <div><strong>Output copy:</strong> {h.outputName || h.outputPath} <span style={{ opacity: 0.75 }}>({h.outputPath})</span></div>
                    {(h.operationSummaries?.length ?? 0) > 0 && (
                      <div>
                        <strong>Operation(s):</strong>{' '}
                        {h.operationSummaries!.join('; ')}
                      </div>
                    )}
                  </div>
                  {h.beforePngDataUrl && h.afterPngDataUrl && (
                    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 4 }}>
                      <figure style={{ margin: 0 }}>
                        <figcaption style={{ fontSize: 11, fontWeight: 600 }}>Before</figcaption>
                        <img
                          src={h.beforePngDataUrl}
                          alt={`Before preview for ${h.id}`}
                          style={{ maxWidth: 220, maxHeight: 260, border: '1px solid var(--border, #cbd5e1)', borderRadius: 4 }}
                        />
                      </figure>
                      <figure style={{ margin: 0 }}>
                        <figcaption style={{ fontSize: 11, fontWeight: 600 }}>After</figcaption>
                        <img
                          src={h.afterPngDataUrl}
                          alt={`After preview for ${h.id}`}
                          style={{ maxWidth: 220, maxHeight: 260, border: '1px solid var(--border, #cbd5e1)', borderRadius: 4 }}
                        />
                      </figure>
                    </div>
                  )}
                  {h.previewError && <div className="ne-warning-box">{h.previewError}</div>}
                  {h.warnings?.map((w, i) => <div key={i} className="ne-warning-box">{w}</div>)}
                  {h.status === 'interrupted' && (
                    <div style={{ display: 'flex', gap: 8, marginTop: 4 }}>
                      <button
                        type="button"
                        className="ne-tool-btn"
                        onClick={async () => {
                          setHandoffError('')
                          try {
                            const res = await window.wpt.nativeEditorHandoffResolve(h.id, 'dismiss')
                            if (!res.ok) setHandoffError(res.error || 'Dismiss failed')
                            setHandoffs(await window.wpt.nativeEditorHandoffList())
                          } catch (err) {
                            setHandoffError(plainError(err, 'That request could not be answered. Try again.'))
                          }
                        }}
                      >
                        Dismiss
                      </button>
                    </div>
                  )}
                  {h.status === 'pending' && !h.previewError && !h.expired && h.approvalDigest && (
                    <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
                      {needsAck && (
                        <label className="ne-checkbox-row">
                          <input
                            type="checkbox"
                            checked={acked}
                            onChange={(e) => setHandoffAck((prev) => ({ ...prev, [h.id]: e.target.checked }))}
                          />
                          Acknowledge linked evidence impact
                        </label>
                      )}
                      <button
                        type="button"
                        className="ne-btn-primary"
                        disabled={needsAck && !acked}
                        onClick={async () => {
                          setHandoffError('')
                          try {
                            const res = await window.wpt.nativeEditorHandoffResolve(h.id, 'approved', '', h.approvalDigest, acked)
                            if (!res.ok) setHandoffError(res.error || 'Approval failed')
                            setHandoffs(await window.wpt.nativeEditorHandoffList())
                          } catch (err) {
                            setHandoffError(plainError(err, 'That request could not be answered. Try again.'))
                          }
                        }}
                      >
                        Approve &amp; Save Copy
                      </button>
                      <button
                        type="button"
                        className="ne-tool-btn ne-danger-btn"
                        onClick={async () => {
                          setHandoffError('')
                          try {
                            const res = await window.wpt.nativeEditorHandoffResolve(h.id, 'rejected')
                            if (!res.ok) setHandoffError(res.error || 'Reject failed')
                            setHandoffs(await window.wpt.nativeEditorHandoffList())
                          } catch (err) {
                            setHandoffError(plainError(err, 'That request could not be answered. Try again.'))
                          }
                        }}
                      >
                        Reject
                      </button>
                    </div>
                  )}
                </div>
              )
            })}
          </section>
        )}
        <div className="ne-main-split">
          <div className="ne-canvas-area" ref={canvasWrapRef}>
            {!page ? (
              <div className="ne-empty-stage">
                <p>Open a saved PDF to edit native paragraphs, insert text boxes, add images or vector shapes, and verify accessibility structure.</p>
                <p>If you also need OCR, use OCR copy on an eligible original before editing. Then open the searchable copy in Edit PDF.</p>
                <button type="button" className="ne-btn-primary" aria-disabled={busy} onClick={choosePdf}>
                  Choose PDF…
                </button>
              </div>
            ) : (
              <div
                className="ne-page-surface"
                style={{
                  width: `${visualPtToScreenPx(page.displayWidthPt, zoom)}px`,
                  height: `${visualPtToScreenPx(page.displayHeightPt, zoom)}px`
                }}
                onPointerDown={handleCanvasPointerDown}
                onPointerMove={handleCanvasPointerMove}
                onPointerUp={handleCanvasPointerUp}
              >
                {displayPng && (
                  <img
                    src={displayPng}
                    alt={`Page ${pageIndex + 1}`}
                    className="ne-page-img"
                    draggable={false}
                  />
                )}

                {viewMode === 'edit' && (
                  <div className="ne-hit-layer">
                    {page.paragraphs.map((p) => {
                      const isSel = selectedIds.includes(p.id)
                      const isInline = inlineEditId === p.id
                      const style: React.CSSProperties = {
                        left: `${visualPtToScreenPx(p.bbox[0], zoom)}px`,
                        top: `${visualPtToScreenPx(p.bbox[1], zoom)}px`,
                        width: `${Math.max(8, visualPtToScreenPx(p.bbox[2] - p.bbox[0], zoom))}px`,
                        height: `${Math.max(8, visualPtToScreenPx(p.bbox[3] - p.bbox[1], zoom))}px`
                      }
                      const pending = pendingParagraphText(p.id)
                      const pageW = visualPtToScreenPx(page.displayWidthPt, zoom)
                      const boxLeft = visualPtToScreenPx(p.bbox[0], zoom)
                      // A short or small paragraph still gets an editor a person can read and type in.
                      const editW = Math.min(pageW, Math.max(260, visualPtToScreenPx(p.bbox[2] - p.bbox[0], zoom) + 16))
                      return isInline ? (
                        <textarea
                          key={p.id}
                          aria-label="Inline paragraph editor"
                          className="ne-inline-textarea"
                          style={{
                            ...style,
                            left: `${Math.max(0, Math.min(boxLeft, pageW - editW))}px`,
                            width: `${editW}px`,
                            height: `${Math.max(56, visualPtToScreenPx(p.bbox[3] - p.bbox[1], zoom) + 12)}px`,
                            fontSize: `${Math.max(13, p.fontSizePt * zoom)}px`
                          }}
                          autoFocus
                          value={paragraphDraft}
                          onChange={(e) => {
                            if (discardAction) dismissDiscard()
                            const val = e.target.value
                            if (inlineSessionRef.current?.paragraphId === p.id) {
                              inlineSessionRef.current.draft = val
                            }
                            setParagraphDraft(val)
                          }}
                          onBlur={(e) => {
                            if (e.relatedTarget?.closest('[data-ne-navigation]')) return
                            commitInlineEdit(p.id, e.currentTarget.value)
                          }}
                        />
                      ) : (
                        <div
                          key={p.id}
                          role="button"
                          tabIndex={0}
                          aria-label={`Paragraph: ${(pending ?? p.text).slice(0, 40)}${pending === undefined ? '' : ' (not saved yet)'}`}
                          className={`ne-obj-box ne-obj-para${isSel ? ' selected' : ''}`}
                          style={style}
                          onClick={(e) => {
                            e.stopPropagation()
                            selectObject(p.id, e.shiftKey)
                            if (tool === 'paragraph' && !e.shiftKey && p.editable) {
                              startInlineEdit(p)
                            }
                          }}
                          onDoubleClick={(e) => {
                            e.stopPropagation()
                            selectObject(p.id, false)
                            if (p.editable) {
                              startInlineEdit(p)
                            }
                          }}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.preventDefault()
                              e.stopPropagation()
                              selectObject(p.id, e.shiftKey)
                              if (e.key === 'Enter' && tool === 'paragraph' && !e.shiftKey && p.editable) {
                                startInlineEdit(p)
                              }
                            }
                          }}
                        >
                          {pending !== undefined && (
                            <span
                              className="ne-pending-text"
                              title="Not saved yet. Preview Changes shows the final layout."
                              style={{ fontSize: `${p.fontSizePt * zoom}px`, maxWidth: `${pageW - boxLeft}px` }}
                            >
                              {pending}
                            </span>
                          )}
                          {isSel && pending === undefined && (
                            <>
                              <span className="ne-handle nw" />
                              <span className="ne-handle ne" />
                              <span className="ne-handle sw" />
                              <span className="ne-handle se" />
                            </>
                          )}
                        </div>
                      )
                    })}

                    {[...page.textBoxes, ...page.images, ...page.vectors].map((obj) => {
                      const isSel = selectedIds.includes(obj.id)
                      return (
                        <div
                          key={obj.id}
                          role="button"
                          tabIndex={0}
                          aria-label={`${obj.kind} object`}
                          className={`ne-obj-box ne-obj-${obj.kind}${isSel ? ' selected' : ''}`}
                          style={{
                            left: `${visualPtToScreenPx(obj.bbox[0], zoom)}px`,
                            top: `${visualPtToScreenPx(obj.bbox[1], zoom)}px`,
                            width: `${Math.max(8, visualPtToScreenPx(obj.bbox[2] - obj.bbox[0], zoom))}px`,
                            height: `${Math.max(8, visualPtToScreenPx(obj.bbox[3] - obj.bbox[1], zoom))}px`
                          }}
                          onClick={(e) => {
                            e.stopPropagation()
                            selectObject(obj.id, e.shiftKey)
                          }}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.preventDefault()
                              e.stopPropagation()
                              selectObject(obj.id, e.shiftKey)
                            }
                          }}
                        >
                          {isSel && (
                            <>
                              <span className="ne-handle nw" />
                              <span className="ne-handle ne" />
                              <span className="ne-handle sw" />
                              <span className="ne-handle se" />
                            </>
                          )}
                        </div>
                      )
                    })}

                    {!savedResult && operations.some((op) => op.kind === 'insert_vector') && (
                      <svg className="ne-pending-shapes" role="img" aria-label="Shapes not saved yet"
                        viewBox={`0 0 ${page.displayWidthPt} ${page.displayHeightPt}`} preserveAspectRatio="none">
                        {operations.map((op, index) => {
                          if (op.kind !== 'insert_vector') return null
                          const { shape, bbox } = op.spec
                          const key = `pending-shape-${index}`
                          const rest = {
                            fill: 'none', strokeWidth: op.spec.lineWidth ?? 1,
                            stroke: `rgb(${(op.spec.strokeRgb ?? [0, 0, 0]).map((v) => Math.round(v * 255)).join(' ')})`
                          }
                          if (shape === 'line') {
                            return <line key={key} {...rest} x1={op.spec.x1Pt} y1={op.spec.y1Pt} x2={op.spec.x2Pt} y2={op.spec.y2Pt} />
                          }
                          if (!bbox) return null
                          const w = bbox[2] - bbox[0]
                          const h = bbox[3] - bbox[1]
                          return shape === 'circle' || shape === 'ellipse'
                            ? <ellipse key={key} {...rest} cx={bbox[0] + w / 2} cy={bbox[1] + h / 2} rx={w / 2} ry={h / 2} />
                            : <rect key={key} {...rest} x={bbox[0]} y={bbox[1]} width={w} height={h} />
                        })}
                      </svg>
                    )}

                    {!savedResult && operations.map((op, index) => op.kind === 'insert_image' && (
                      <span
                        key={`pending-image-${index}`}
                        className="ne-pending-image"
                        title="Not saved yet. Preview Changes shows the picture."
                        style={{
                          left: `${visualPtToScreenPx(op.spec.bbox[0], zoom)}px`,
                          top: `${visualPtToScreenPx(op.spec.bbox[1], zoom)}px`,
                          width: `${visualPtToScreenPx(op.spec.bbox[2] - op.spec.bbox[0], zoom)}px`,
                          height: `${visualPtToScreenPx(op.spec.bbox[3] - op.spec.bbox[1], zoom)}px`
                        }}
                      >
                        Image
                      </span>
                    ))}

                    {!savedResult && operations.map((op, index) => op.kind === 'insert_textbox' && (
                      <span
                        key={`pending-box-${index}`}
                        className="ne-pending-text ne-pending-box"
                        title="Not saved yet. Preview Changes shows the final layout."
                        style={{
                          left: `${visualPtToScreenPx(op.spec.bbox[0], zoom)}px`,
                          top: `${visualPtToScreenPx(op.spec.bbox[1], zoom)}px`,
                          width: `${visualPtToScreenPx(op.spec.bbox[2] - op.spec.bbox[0], zoom)}px`,
                          fontSize: `${(op.spec.fontSizePt ?? 11) * zoom}px`
                        }}
                      >
                        {op.spec.text}
                      </span>
                    ))}

                    {newTextboxDraft && (
                      <div
                        className="ne-new-textbox-overlay"
                        style={{
                          position: 'absolute',
                          left: `${visualPtToScreenPx(newTextboxDraft.bbox[0], zoom)}px`,
                          top: `${visualPtToScreenPx(newTextboxDraft.bbox[1], zoom)}px`,
                          width: `${Math.max(140, visualPtToScreenPx(newTextboxDraft.bbox[2] - newTextboxDraft.bbox[0], zoom))}px`,
                          zIndex: 20
                        }}
                        onPointerDown={(e) => e.stopPropagation()}
                        onClick={(e) => e.stopPropagation()}
                      >
                        <textarea
                          aria-label="New text box editor"
                          className="ne-inline-textarea ne-new-textbox-textarea"
                          placeholder="Type text for new box..."
                          style={{
                            width: '100%',
                            minHeight: `${Math.max(44, visualPtToScreenPx(newTextboxDraft.bbox[3] - newTextboxDraft.bbox[1], zoom))}px`,
                            fontSize: `${Math.max(9, fontSizePt * zoom)}px`
                          }}
                          autoFocus
                          value={newTextboxDraft.text}
                          onChange={(e) =>
                            setNewTextboxDraft((prev) => (prev ? { ...prev, text: e.target.value } : null))
                          }
                          onKeyDown={(e) => {
                            if (e.key === 'Escape') {
                              e.preventDefault()
                              e.stopPropagation()
                              setNewTextboxDraft(null)
                            }
                          }}
                        />
                        <div style={{ display: 'flex', gap: 6, marginTop: 4 }}>
                          <button
                            type="button"
                            className="ne-btn-primary"
                            disabled={!newTextboxDraft.text.trim()}
                            onClick={() => {
                              const trimmed = newTextboxDraft.text.trim()
                              if (!trimmed) return
                              queueOp({
                                kind: 'insert_textbox',
                                spec: {
                                  text: trimmed,
                                  bbox: newTextboxDraft.bbox,
                                  fontFamily,
                                  fontSizePt,
                                  bold,
                                  italic,
                                  underline,
                                  strikethrough,
                                  colorRgb: hexToRgbNorm(colorHex),
                                  alignment,
                                  listStyle
                                }
                              })
                              setNewTextboxDraft(null)
                            }}
                          >
                            Add Text Box
                          </button>
                          <button
                            type="button"
                            className="ne-tool-btn"
                            onClick={() => setNewTextboxDraft(null)}
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    )}

                    {dragStart && dragCurrent && (
                      <div
                        className="ne-drag-marquee"
                        style={{
                          left: `${visualPtToScreenPx(Math.min(dragStart[0], dragCurrent[0]), zoom)}px`,
                          top: `${visualPtToScreenPx(Math.min(dragStart[1], dragCurrent[1]), zoom)}px`,
                          width: `${visualPtToScreenPx(Math.abs(dragCurrent[0] - dragStart[0]), zoom)}px`,
                          height: `${visualPtToScreenPx(Math.abs(dragCurrent[1] - dragStart[1]), zoom)}px`
                        }}
                      />
                    )}
                  </div>
                )}
              </div>
            )}
          </div>

          <NativeEditorInspector
            pageModel={page}
            selectedId={primaryId}
            selectedCount={selectedIds.length}
            busy={busy}
            selectedParagraph={selectedParagraph}
            selectedTextBox={selectedTextBox}
            selectedImage={selectedImage}
            selectedVector={selectedVector}
            paragraphDraft={paragraphDraft}
            paragraphAlignment={alignment}
            correctingDeclinedEdit={operations.some((op) => op.kind === 'replace_paragraph' &&
              op.paragraphId === singleSelectedId && declinedEditsRef.current.has(op) && paragraphDraft !== op.text)}
            onChangeParagraphDraft={(nextText) => {
              dismissDiscard()
              setParagraphDraft(nextText)
              if (inlineSessionRef.current && inlineSessionRef.current.paragraphId === singleSelectedId) {
                inlineSessionRef.current.draft = nextText
              }
            }}
            allowExpand={allowExpand}
            onToggleAllowExpand={setAllowExpand}
            onCommitParagraphEdit={(pid) => commitParagraphEdit(pid)}
            onValidationError={setError}
            onSplitParagraph={(off) =>
              selectedParagraph &&
              queueOp({
                kind: 'split_paragraph',
                paragraphId: selectedParagraph.id,
                charOffset: off
              })
            }
            onUpdateTextBoxDraft={(oid, patch) => queueOp({ kind: 'update_textbox', objectId: oid, patch })}
            onTransformImage={(oid, patch) => queueOp({ kind: 'transform_image', objectId: oid, patch })}
            accessibility={accessibility}
            evidenceImpact={preview?.evidenceImpact ?? savedResult?.evidenceImpact ?? null}
            retainedHistoryNotice={inspectData?.retainedHistoryNotice ?? ''}
            overflowWarning={overflowWarning}
          />
        </div>
      </div>
    </div>
  )
}
