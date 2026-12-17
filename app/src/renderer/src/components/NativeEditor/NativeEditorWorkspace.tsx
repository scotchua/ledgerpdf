import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  NativeEditorUndoStack,
  screenPxToVisualPt,
  visualPtToScreenPx,
  type NativeEditorAccessibilityReport,
  type NativeEditorApplyResult,
  type NativeEditorInspectResult,
  type NativeEditorOperation,
  type NativeEditorPreviewResult,
  type NativeEditorToolMode,
  type NativeEditorViewMode
} from '../../../../shared/native-editor'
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

export interface NativeEditorWorkspaceProps {
  onClose: () => void
}

export function NativeEditorWorkspace({ onClose }: NativeEditorWorkspaceProps): React.JSX.Element {
  const [source, setSource] = useState<{ sourceId: string; name: string } | null>(null)
  const [pageIndex, setPageIndex] = useState(0)
  const [inspectData, setInspectData] = useState<NativeEditorInspectResult | null>(null)
  const [accessibility, setAccessibility] = useState<NativeEditorAccessibilityReport | null>(null)
  const [tool, setTool] = useState<NativeEditorToolMode>('select')
  const [viewMode, setViewMode] = useState<NativeEditorViewMode>('edit')
  const [zoom, setZoom] = useState(1.0)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [paragraphDraft, setParagraphDraft] = useState('')
  const [inlineEditId, setInlineEditId] = useState<string | null>(null)
  const [allowExpand, setAllowExpand] = useState(true)
  const [approvedSub, setApprovedSub] = useState('')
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
  const [dragStart, setDragStart] = useState<[number, number] | null>(null)
  const [dragCurrent, setDragCurrent] = useState<[number, number] | null>(null)

  const undoStackRef = useRef(new NativeEditorUndoStack<NativeEditorOperation>())
  const [opsVersion, setOpsVersion] = useState(0)
  const [preview, setPreview] = useState<NativeEditorPreviewResult | null>(null)
  const [previewOpsSnapshot, setPreviewOpsSnapshot] = useState<string | null>(null)
  const [savedResult, setSavedResult] = useState<NativeEditorApplyResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [statusNotice, setStatusNotice] = useState<string | null>(null)
  const [overflowWarning, setOverflowWarning] = useState<string | null>(null)

  const previewReqIdRef = useRef(0)
  const canvasWrapRef = useRef<HTMLDivElement>(null)
  const returnFocusRef = useRef<HTMLElement | null>(null)
  const sourceRef = useRef<{ sourceId: string; name: string } | null>(null)
  sourceRef.current = source

  useEffect(() => {
    returnFocusRef.current = document.activeElement as HTMLElement | null
    return () => {
      if (sourceRef.current) void window.wpt.nativeEditorClose(sourceRef.current.sourceId)
      returnFocusRef.current?.focus?.()
    }
  }, [])

  const operations = useMemo(() => {
    void opsVersion
    return undoStackRef.current.items
  }, [opsVersion])

  const isPreviewCurrent = Boolean(preview && previewOpsSnapshot === JSON.stringify(operations))

  const loadPage = useCallback(async (srcId: string, idx: number, expectedSha?: string) => {
    setBusy(true)
    setError(null)
    try {
      const [insp, a11y] = await Promise.all([
        window.wpt.nativeEditorInspect(srcId, idx, expectedSha, 1.5),
        window.wpt.nativeEditorInspectAccessibility(srcId, expectedSha)
      ])
      setInspectData(insp)
      setAccessibility(a11y)
      setPageIndex(idx)
      setSelectedIds([])
      setInlineEditId(null)
      setParagraphDraft('')
      setApprovedSub('')
      setPreview(null)
      setPreviewOpsSnapshot(null)
      setStatusNotice(null)
      setViewMode('edit')
      undoStackRef.current.clear()
      setOpsVersion((v) => v + 1)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }, [])

  const choosePdf = async (): Promise<void> => {
    setError(null)
    try {
      const picked = await window.wpt.nativeEditorChoosePdf()
      if (!picked) return
      if (source) await window.wpt.nativeEditorClose(source.sourceId)
      setSource(picked)
      setSavedResult(null)
      await loadPage(picked.sourceId, 0)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }

  const pickImage = async (): Promise<void> => {
    if (!source) return
    try {
      const picked = await window.wpt.nativeEditorChooseImage(source.sourceId)
      if (!picked) return
      setPendingImage({ imageId: picked.imageId, name: picked.name })
      setTool('image')
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }

  const queueOp = useCallback((op: NativeEditorOperation) => {
    undoStackRef.current.push(op)
    setOpsVersion((v) => v + 1)
    setPreviewOpsSnapshot(null)
    setStatusNotice(null)
    setOverflowWarning(null)
    setSavedResult(null)
  }, [])

  const handleUndo = useCallback(() => {
    if (!undoStackRef.current.canUndo) return
    undoStackRef.current.undo()
    setOpsVersion((v) => v + 1)
    setPreviewOpsSnapshot(null)
  }, [])

  const handleRedo = useCallback(() => {
    if (!undoStackRef.current.canRedo) return
    undoStackRef.current.redo()
    setOpsVersion((v) => v + 1)
    setPreviewOpsSnapshot(null)
  }, [])

  const page = inspectData?.page ?? null
  const primaryId = selectedIds[0] ?? null
  const selectedParagraph = useMemo(
    () => page?.paragraphs.find((p) => p.id === primaryId) ?? null,
    [page, primaryId]
  )
  const selectedTextBox = useMemo(
    () => page?.textBoxes.find((tb) => tb.id === primaryId) ?? null,
    [page, primaryId]
  )
  const selectedImage = useMemo(
    () => page?.images.find((im) => im.id === primaryId || im.editableObjectId === primaryId) ?? null,
    [page, primaryId]
  )
  const selectedVector = useMemo(
    () => page?.vectors.find((v) => v.id === primaryId || v.editableObjectId === primaryId) ?? null,
    [page, primaryId]
  )

  const selectObject = useCallback((id: string, additive: boolean) => {
    setSelectedIds((prev) => (additive ? (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]) : [id]))
    const para = page?.paragraphs.find((p) => p.id === id)
    if (para) {
      setParagraphDraft(para.text)
      setAlignment(para.alignment)
    }
  }, [page])

  const commitParagraphEdit = useCallback((overrideText?: string) => {
    if (!selectedParagraph) return
    const nextText = typeof overrideText === 'string' ? overrideText : paragraphDraft
    queueOp({
      kind: 'replace_paragraph',
      paragraphId: selectedParagraph.id,
      text: nextText,
      alignment,
      ...(approvedSub ? { approvedSubstitution: approvedSub } : {}),
      allowExpandIntoClearSpace: allowExpand
    })
    setInlineEditId(null)
  }, [selectedParagraph, paragraphDraft, alignment, approvedSub, allowExpand, queueOp])

  const handlePreview = async (): Promise<void> => {
    if (!source || !inspectData || operations.length === 0) return
    const reqId = ++previewReqIdRef.current
    setBusy(true)
    setError(null)
    setStatusNotice(null)
    setOverflowWarning(null)
    try {
      const res = await window.wpt.nativeEditorPreview(
        source.sourceId,
        pageIndex,
        inspectData.sha256,
        operations,
        1.5
      )
      if (reqId !== previewReqIdRef.current) return
      setPreview(res)
      setPreviewOpsSnapshot(JSON.stringify(operations))
      setViewMode('after')
    } catch (err) {
      if (reqId !== previewReqIdRef.current) return
      const msg = err instanceof Error ? err.message : String(err)
      if (/overflow|overlap|collid/i.test(msg)) setOverflowWarning(msg)
      setError(msg)
    } finally {
      if (reqId === previewReqIdRef.current) {
        setBusy(false)
      }
    }
  }

  const handleCancelPreview = useCallback(async (): Promise<void> => {
    previewReqIdRef.current += 1
    setPreview(null)
    setPreviewOpsSnapshot(null)
    setViewMode('edit')
    setBusy(false)
    setError(null)
    setStatusNotice('Preview cancelled — pending edits remain queued and original PDF is untouched.')
    if (source) {
      try {
        await window.wpt.nativeEditorCancelPreview(source.sourceId)
      } catch {
        // Ignore if session closed while cancelling
      }
    }
  }, [source])

  const handleSaveCopy = async (): Promise<void> => {
    if (!source || !inspectData || !preview || !isPreviewCurrent) return
    setBusy(true)
    setError(null)
    setStatusNotice(null)
    try {
      const saved = await window.wpt.nativeEditorApply(
        source.sourceId,
        pageIndex,
        inspectData.sha256,
        operations,
        preview.previewId
      )
      if (saved) setSavedResult(saved)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const handleContinueCopy = async (): Promise<void> => {
    if (!source || !savedResult) return
    setBusy(true)
    setError(null)
    try {
      const cont = await window.wpt.nativeEditorContinueCopy(source.sourceId, savedResult.continueId)
      await window.wpt.nativeEditorClose(source.sourceId)
      setSource({ sourceId: cont.sourceId, name: cont.name })
      setSavedResult(null)
      await loadPage(cont.sourceId, pageIndex, cont.sha256)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  // Keyboard shortcuts
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent): void => {
      const target = e.target as HTMLElement | null
      const inInput = target && (target.tagName === 'TEXTAREA' || target.tagName === 'INPUT' || target.tagName === 'SELECT')
      if (e.key === 'Escape') {
        e.stopPropagation()
        if (inlineEditId) {
          setInlineEditId(null)
        } else if (selectedIds.length > 0) {
          setSelectedIds([])
        } else {
          onClose()
        }
        return
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z') {
        e.preventDefault()
        if (e.shiftKey) handleRedo()
        else handleUndo()
        return
      }
      if (!inInput && (e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'd' && primaryId) {
        e.preventDefault()
        if (selectedTextBox) queueOp({ kind: 'duplicate_textbox', objectId: primaryId })
        else queueOp({ kind: 'duplicate_object', objectId: primaryId })
        return
      }
      if (!inInput && (e.key === 'Delete' || e.key === 'Backspace') && primaryId && (selectedTextBox || selectedImage || selectedVector)) {
        e.preventDefault()
        if (selectedTextBox) queueOp({ kind: 'delete_textbox', objectId: primaryId })
        else queueOp({ kind: 'delete_object', objectId: primaryId })
      }
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [inlineEditId, selectedIds, primaryId, selectedTextBox, selectedImage, selectedVector, onClose, handleUndo, handleRedo, queueOp])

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
    const bbox: [number, number, number, number] = isClick
      ? [x0, y0, Math.min(page.displayWidthPt - 6, x0 + 200), Math.min(page.displayHeightPt - 6, y0 + 70)]
      : [Math.min(x0, x1), Math.min(y0, y1), Math.max(x0, x1), Math.max(y0, y1)]

    if (tool === 'textbox') {
      queueOp({
        kind: 'insert_textbox',
        spec: {
          text: 'New editable text',
          bbox,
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
      setTool('select')
    } else if (tool === 'image' && pendingImage) {
      queueOp({
        kind: 'insert_image',
        imageId: pendingImage.imageId,
        spec: {
          bbox,
          keepAspectRatio: true,
          ...(accessibility?.tagged ? { altText: pendingImage.name } : {})
        }
      })
      setPendingImage(null)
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
    <div className="ne-overlay" role="dialog" aria-modal="true" aria-label="Edit PDF">
      <div className="ne-shell">
        <header className="ne-header">
          <div className="ne-header-left">
            <h2>Edit PDF</h2>
            <button type="button" className="ne-btn-secondary" onClick={choosePdf}>
              {source ? 'Open Another PDF…' : 'Choose PDF…'}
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
                  onClick={() => source && loadPage(source.sourceId, pageIndex - 1, inspectData.sha256)}
                >
                  Prev
                </button>
                <button
                  type="button"
                  className="ne-tool-btn"
                  disabled={pageIndex >= inspectData.pageCount - 1 || busy}
                  onClick={() => source && loadPage(source.sourceId, pageIndex + 1, inspectData.sha256)}
                >
                  Next
                </button>
              </div>
            )}
            <button type="button" className="ne-btn-secondary" onClick={onClose}>
              Close
            </button>
          </div>
        </header>

        <NativeEditorToolbar
          tool={tool}
          onSelectTool={setTool}
          onPickImage={pickImage}
          viewMode={viewMode}
          onChangeViewMode={setViewMode}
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
          onReorderObject={(act) => primaryId && queueOp({ kind: 'reorder_object', objectId: primaryId, action: act })}
          onDuplicateSelected={() => {
            if (!primaryId) return
            if (selectedTextBox) queueOp({ kind: 'duplicate_textbox', objectId: primaryId })
            else queueOp({ kind: 'duplicate_object', objectId: primaryId })
          }}
          onDeleteSelected={() => {
            if (!primaryId) return
            if (selectedTextBox) queueOp({ kind: 'delete_textbox', objectId: primaryId })
            else queueOp({ kind: 'delete_object', objectId: primaryId })
          }}
          hasOperations={operations.length > 0}
          isPreviewCurrent={isPreviewCurrent}
          busy={busy}
          onPreview={handlePreview}
          onCancelPreview={handleCancelPreview}
          onSaveCopy={handleSaveCopy}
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
          onChangeAlignment={setAlignment}
          listStyle={listStyle}
          onChangeListStyle={setListStyle}
        />

        {error && (
          <div className="ne-banner ne-banner-error" role="alert">
            <span>{error}</span>
            <button type="button" className="ne-tool-btn" onClick={() => setError(null)}>Dismiss</button>
          </div>
        )}

        {statusNotice && !error && (
          <div className="ne-banner ne-banner-info" role="status">
            <span>{statusNotice}</span>
            <button type="button" className="ne-tool-btn" onClick={() => setStatusNotice(null)}>Dismiss</button>
          </div>
        )}

        {savedResult && (
          <div className="ne-banner ne-banner-success" role="status">
            <span>Saved copy: <strong>{savedResult.outputName}</strong> (original untouched).</span>
            <button type="button" className="ne-btn-primary" onClick={handleContinueCopy}>
              Continue editing this copy
            </button>
          </div>
        )}

        {operations.length > 0 && !savedResult && (
          <div className="ne-banner ne-banner-info" role="status">
            <span>
              {operations.length} pending operation(s) queued
              {isPreviewCurrent ? ' · Preview verified and ready to save.' : ' · Click Preview Changes before saving.'}
            </span>
          </div>
        )}

        <div className="ne-main-split">
          <div className="ne-canvas-area" ref={canvasWrapRef}>
            {!page ? (
              <div className="ne-empty-stage">
                <p>Open any saved PDF to edit native paragraphs, insert text boxes, add images or vector shapes, and verify accessibility structure.</p>
                <button type="button" className="ne-btn-primary" onClick={choosePdf}>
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
                      return isInline ? (
                        <textarea
                          key={p.id}
                          aria-label="Inline paragraph editor"
                          className="ne-inline-textarea"
                          style={{ ...style, fontSize: `${Math.max(9, p.fontSizePt * zoom)}px` }}
                          autoFocus
                          value={paragraphDraft}
                          onChange={(e) => setParagraphDraft(e.target.value)}
                          onBlur={(e) => commitParagraphEdit(e.currentTarget.value)}
                        />
                      ) : (
                        <div
                          key={p.id}
                          role="button"
                          tabIndex={0}
                          aria-label={`Paragraph: ${p.text.slice(0, 40)}`}
                          className={`ne-obj-box ne-obj-para${isSel ? ' selected' : ''}`}
                          style={style}
                          onClick={(e) => {
                            e.stopPropagation()
                            selectObject(p.id, e.shiftKey)
                            if (tool === 'paragraph') {
                              setParagraphDraft(p.text)
                              setInlineEditId(p.id)
                            }
                          }}
                          onDoubleClick={(e) => {
                            e.stopPropagation()
                            selectObject(p.id, false)
                            setParagraphDraft(p.text)
                            setInlineEditId(p.id)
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
            selectedParagraph={selectedParagraph}
            selectedTextBox={selectedTextBox}
            selectedImage={selectedImage}
            selectedVector={selectedVector}
            paragraphDraft={paragraphDraft}
            onChangeParagraphDraft={setParagraphDraft}
            allowExpand={allowExpand}
            onToggleAllowExpand={setAllowExpand}
            approvedSub={approvedSub}
            onChangeApprovedSub={setApprovedSub}
            onCommitParagraphEdit={() => commitParagraphEdit()}
            onSplitParagraph={(off) =>
              selectedParagraph &&
              queueOp({
                kind: 'split_paragraph',
                paragraphId: selectedParagraph.id,
                charOffset: off,
                ...(approvedSub ? { approvedSubstitution: approvedSub } : {})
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
