import { useEffect, useRef, useState, type PointerEvent } from 'react'
import { useDiscardGuard } from './DiscardPrompt'
import { createPortal } from 'react-dom'
import type { ExtractSaved, ExtractSelection } from '../../../shared/extract-pages'
import { redactionBatchLimit, redactionCopyRectSchema, type RedactionCopyInfo, type RedactionCopyPreview,
  type RedactionBatchArea, type RedactionBatchPreview } from '../../../shared/redaction-copy'
import type { BinderPageOriginal } from '../edit-copy-original'

type Point = [number, number]
type Rect = RedactionCopyPreview['rect']
type Mask = RedactionBatchArea & { id: string }
type PageReview = { batchId: string; receipt: string; acknowledged: boolean }
type EditingDraft = { rect: Rect; fields: string[] }
const edges = ['Left', 'Top', 'Right', 'Bottom'] as const
const emptyFields = (): string[] => ['', '', '', '']
const png = (base64: string): string => 'data:image/png;base64,' + base64
const errorText = (error: unknown): string => {
  if (!(error instanceof Error)) return 'Could not prepare the redacted copy.'
  const cleaned = error.message.replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '').trim()
  return cleaned || 'Could not prepare the redacted copy.'
}

function selectedRect(fields: string[]): Rect | null {
  if (fields.some(value => value.trim() === '')) return null
  const parsed = redactionCopyRectSchema.safeParse(fields.map(value => Number(value) / 100))
  return parsed.success ? parsed.data : null
}

function pointOnPage(event: PointerEvent<HTMLDivElement>): Point {
  const box = event.currentTarget.getBoundingClientRect()
  const clamp = (n: number): number => Math.min(1, Math.max(0, n))
  return [clamp((event.clientX - box.left) / box.width), clamp((event.clientY - box.top) / box.height)]
}

function dragFields(first: Point, last: Point): string[] {
  if (first[0] === last[0] || first[1] === last[1]) return emptyFields()
  const edges = [Math.min(first[0], last[0]), Math.min(first[1], last[1]),
    Math.max(first[0], last[0]), Math.max(first[1], last[1])]
  return edges.map((v, index) => String((index < 2 ? Math.floor(v * 100000) : Math.ceil(v * 100000)) / 1000))
}

export function RedactionCopyWorkspace({ binderPage = null, onClose, onUnsavedChange }: { binderPage?: BinderPageOriginal | null; onClose: () => void; onUnsavedChange?: (unsaved: boolean) => void }): React.JSX.Element {
  const dialog = useRef<HTMLDialogElement>(null)
  const serial = useRef(0)
  const closeRef = useRef<() => void>(() => {})
  /** Saved areas, tracked separately for each single-area draft. */
  const savedMasks = useRef<Mask[] | null>(null)
  const savedDrafts = useRef<Record<number, string[]>>({})
  const chooseRef = useRef<() => Promise<void>>(async () => {})
  const selected = useRef<ExtractSelection | null>(null)
  const initialBinderPage = useRef(binderPage)
  // A canceled picker leaves the binder page to open after all.
  const [openAgain, setOpenAgain] = useState(0)
  const drag = useRef<{ pointer: number; point: Point } | null>(null)
  const saving = useRef(false)
  const changingPlan = useRef(false)
  const nextMaskId = useRef(0)
  const planVersion = useRef(0)
  const reviewHeading = useRef<HTMLHeadingElement>(null)
  const [source, setSource] = useState<ExtractSelection | null>(null)
  const [index, setIndex] = useState(0)
  const [original, setOriginal] = useState<RedactionCopyInfo | null>(null)
  const [drafts, setDrafts] = useState<Record<number, string[]>>({})
  const [editingDrafts, setEditingDrafts] = useState<Record<number, EditingDraft>>({})
  const [preview, setPreview] = useState<RedactionCopyPreview | null>(null)
  const [batchMode, setBatchMode] = useState(false)
  const [masks, setMasks] = useState<Mask[]>([])
  const [pageReviews, setPageReviews] = useState<Record<number, PageReview>>({})
  const [visibleReviewPage, setVisibleReviewPage] = useState<number | null>(null)
  const [visiblePreview, setVisiblePreview] = useState<RedactionBatchPreview | null>(null)
  const [visibleLoaded, setVisibleLoaded] = useState(false)
  const [saved, setSaved] = useState<ExtractSaved | null>(null)
  const [busy, setBusy] = useState<'choose' | 'page' | 'preview' | 'review' | 'invalidate' | 'save' | ''>('')
  const [message, setMessage] = useState('')
  const fields = drafts[index] ?? emptyFields()
  const rect = selectedRect(fields)
  const plannedAreas: RedactionBatchArea[] = masks.map(({ page_index, rect: area }) => ({ page_index, rect: area }))
  const affectedPages = [...new Set(masks.map(mask => mask.page_index))].sort((a, b) => a - b)
  const markedDraftPages = Object.entries(drafts)
    .filter(([, values]) => values.some(value => value.trim() !== ''))
    .map(([page]) => Number(page)).sort((a, b) => a - b)
  const pendingDraftPages = markedDraftPages.filter(page => drafts[page] !== savedDrafts.current[page])
  const otherDraftPages = pendingDraftPages.filter(page => page !== index)
  const otherSavedPages = Object.keys(savedDrafts.current).map(Number).filter(page => page !== index)
  const showSingleNotice = !batchMode && (otherDraftPages.length > 0 || otherSavedPages.length > 0)
  const hasDraft = pendingDraftPages.length > 0
  const visibleReview = visibleReviewPage !== null && visiblePreview?.page_index === visibleReviewPage
    ? { preview: visiblePreview, loaded: visibleLoaded,
        acknowledged: pageReviews[visibleReviewPage]?.acknowledged ?? false } : null
  const batchId = affectedPages.length ? pageReviews[affectedPages[0]]?.batchId : undefined
  const allReviewed = !!batchId && affectedPages.every(page => pageReviews[page]?.acknowledged &&
    pageReviews[page]?.batchId === batchId)
  const renderedPlanVersion = planVersion.current

  const setFields = (next: string[]): void => setDrafts(previous => ({ ...previous, [index]: next }))
  const clearDraft = (page: number): void => {
    setDrafts(previous => { const next = { ...previous }; delete next[page]; return next })
    setEditingDrafts(previous => { const next = { ...previous }; delete next[page]; return next })
  }
  const hideVisibleReview = (): void => {
    setVisibleReviewPage(null); setVisiblePreview(null); setVisibleLoaded(false)
  }

  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => {
      ++serial.current
      element?.close()
      const current = selected.current
      if (current) void window.wpt.extractPagesClose(current.sourceId).catch(() => {})
    }
  }, [])

  useEffect(() => { if (preview || visibleReview) reviewHeading.current?.focus() }, [preview, visibleReviewPage])

  const readPage = async (file: ExtractSelection, pageIndex: number): Promise<boolean> => {
    const run = ++serial.current
    drag.current = null
    setIndex(pageIndex)
    if (!batchMode) setPreview(null)
    else hideVisibleReview()
    setOriginal(null); setSaved(null)
    setMessage(''); setBusy('page')
    try {
      const result = await window.wpt.redactionPage(file.sourceId, pageIndex)
      if (run === serial.current) { setOriginal(result); return true }
    } catch (error) {
      if (run === serial.current) setMessage(errorText(error))
    } finally { if (run === serial.current) setBusy('') }
    return false
  }

  useEffect(() => {
    const initial = initialBinderPage.current
    if (!initial) return
    if (!initial.available) {
      setMessage(initial.reason)
      return
    }
    const run = ++serial.current
    setBusy('choose'); setMessage('')
    void (async () => {
      try {
        const file = await window.wpt.extractPagesOpenOriginal(initial.request, 'redact')
        if (run !== serial.current) {
          await window.wpt.extractPagesClose(file.sourceId).catch(() => {})
          return
        }
        selected.current = file
        ++planVersion.current
        savedDrafts.current = {}
        setDrafts({}); setEditingDrafts({}); setMasks([]); setPageReviews({}); hideVisibleReview()
        setPreview(null); setSaved(null)
        setSource(file)
        await readPage(file, file.pageIndex)
      } catch (error) {
        if (run === serial.current) setMessage(errorText(error))
      } finally {
        if (run === serial.current) setBusy('')
      }
    })()
  }, [openAgain])

  const areaCount = (masks === savedMasks.current ? 0 : masks.length) +
    pendingDraftPages.length
  const lost = !areaCount ? null
    : `${areaCount} marked ${areaCount === 1 ? 'area is' : 'areas are'} not saved in a redacted copy yet.`
  const discard = useDiscardGuard(busy === 'save', !!lost, onUnsavedChange)
  const close = (): void => {
    if (saving.current) return
    if (discard.asking) { discard.keep(); return }
    discard.guard(lost && `${lost} Close and lose ${areaCount === 1 ? 'it' : 'them'}?`, 'Close without saving', onClose)
  }
  closeRef.current = close
  // The browser lets a dialog refuse its own Escape only once without a click in between,
  // so Escape is handled here, before the dialog sees it.
  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      closeRef.current()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [])

  const choose = async (): Promise<void> => {
    const run = ++serial.current
    const reading = busy === 'page'
    setBusy('choose'); setMessage('')
    try {
      const file = await window.wpt.extractPagesOpen('redact')
      if (!file) {
        if (run !== serial.current) return
        if (!selected.current) setOpenAgain(n => n + 1)
        else if (reading) await readPage(selected.current, index)
        return
      }
      if (run !== serial.current) {
        await window.wpt.extractPagesClose(file.sourceId)
        return
      }
      selected.current = file
      ++planVersion.current
      savedDrafts.current = {}
      setDrafts({}); setEditingDrafts({}); setMasks([]); setPageReviews({}); hideVisibleReview()
      setPreview(null); setSaved(null)
      setSource(file)
      await readPage(file, 0)
    } catch (error) {
      if (run === serial.current) setMessage(errorText(error))
    } finally { if (run === serial.current) setBusy('') }
  }
  chooseRef.current = choose

  const invalidate = (): void => {
    ++serial.current
    setPreview(null); setSaved(null); setMessage('')
    if (selected.current) void window.wpt.extractPagesInvalidate(selected.current.sourceId).catch(() => {})
  }

  const replaceMasks = async (next: Mask[]): Promise<void> => {
    if (changingPlan.current || saving.current) return
    changingPlan.current = true
    const run = ++serial.current
    ++planVersion.current
    setMasks(next); setPageReviews({}); hideVisibleReview()
    setPreview(null); setSaved(null); setMessage(''); setBusy('invalidate')
    try {
      if (selected.current) await window.wpt.extractPagesInvalidate(selected.current.sourceId)
    } catch (error) {
      if (run === serial.current) setMessage(errorText(error))
    } finally {
      changingPlan.current = false
      if (run === serial.current) setBusy('')
    }
  }

  const enterBatch = async (): Promise<void> => {
    if (busy || batchMode) return
    const nextMasks: Mask[] = []
    const remainingDrafts: Record<number, string[]> = {}
    for (const page of markedDraftPages) {
      const area = selectedRect(drafts[page])
      if (area && nextMasks.length < redactionBatchLimit) {
        nextMasks.push({ id: String(++nextMaskId.current), page_index: page, rect: area })
      } else {
        remainingDrafts[page] = drafts[page]
      }
    }
    savedDrafts.current = {}
    setBatchMode(true)
    setDrafts(remainingDrafts)
    setEditingDrafts({})
    await replaceMasks(nextMasks)
  }

  const addMask = async (): Promise<void> => {
    if (!source || !rect || busy || masks.length >= redactionBatchLimit) return
    const editing = editingDrafts[index]
    const exactRect = editing && editing.fields.every((value, edge) => fields[edge] === value)
      ? editing.rect : rect
    clearDraft(index)
    await replaceMasks([...masks, { id: String(++nextMaskId.current), page_index: index, rect: exactRect }])
  }

  const removeMask = async (id: string): Promise<void> => {
    if (busy) return
    await replaceMasks(masks.filter(mask => mask.id !== id))
  }

  const editMask = async (mask: Mask): Promise<void> => {
    if (busy || !source || drafts[mask.page_index]?.some(value => value.trim() !== '')) return
    const editFields = mask.rect.map(value => String(value * 100))
    setDrafts(previous => ({ ...previous, [mask.page_index]: editFields }))
    setEditingDrafts(previous => ({ ...previous, [mask.page_index]: { rect: mask.rect, fields: editFields } }))
    await replaceMasks(masks.filter(item => item.id !== mask.id))
    if (mask.page_index !== index) await readPage(source, mask.page_index)
  }

  const clearPageMasks = async (): Promise<void> => {
    if (busy || changingPlan.current) return
    clearDraft(index)
    if (masks.some(mask => mask.page_index === index))
      await replaceMasks(masks.filter(mask => mask.page_index !== index))
  }

  const pointerDown = (event: PointerEvent<HTMLDivElement>): void => {
    if (busy || !original || !event.isPrimary || event.button !== 0) return
    if (!batchMode) invalidate()
    else { hideVisibleReview()
      setEditingDrafts(previous => { const next = { ...previous }; delete next[index]; return next }) }
    drag.current = { pointer: event.pointerId, point: pointOnPage(event) }
    event.currentTarget.setPointerCapture(event.pointerId)
    setFields(emptyFields())
  }
  const pointerMove = (event: PointerEvent<HTMLDivElement>): void => {
    if (drag.current?.pointer === event.pointerId)
      setFields(dragFields(drag.current.point, pointOnPage(event)))
  }
  const pointerUp = (event: PointerEvent<HTMLDivElement>): void => {
    if (drag.current?.pointer !== event.pointerId) return
    pointerMove(event)
    drag.current = null
    event.currentTarget.releasePointerCapture(event.pointerId)
  }

  const review = async (): Promise<void> => {
    if (!source || !rect || busy || drag.current || otherDraftPages.length) return
    const run = ++serial.current
    setBusy('preview'); setMessage(''); setSaved(null); setPreview(null)
    try {
      const result = await window.wpt.redactionPreview(source.sourceId, index, rect)
      if (run === serial.current) setPreview(result)
    } catch (error) {
      if (run === serial.current) setMessage(errorText(error))
    } finally { if (run === serial.current) setBusy('') }
  }

  const reviewBatchPage = async (pageIndex: number): Promise<void> => {
    if (!source || busy || changingPlan.current || !affectedPages.includes(pageIndex) || hasDraft) return
    if (index !== pageIndex || !original) {
      if (!await readPage(source, pageIndex)) return
    }
    const run = ++serial.current
    const version = planVersion.current
    setBusy('preview'); setMessage(''); setSaved(null); hideVisibleReview()
    try {
      const result = await window.wpt.redactionBatchPreview(source.sourceId, plannedAreas, pageIndex)
      if (run !== serial.current || version !== planVersion.current) return
      if (!result.before_png || !result.after_png) throw new Error('The complete before-and-after page preview is unavailable. Review cannot continue.')
      setPageReviews(previous => {
        const existingId = Object.values(previous)[0]?.batchId
        const retained = existingId && existingId !== result.batch_id ? {} : previous
        return { ...retained, [pageIndex]: { batchId: result.batch_id,
          receipt: result.page_preview_id, acknowledged: false } }
      })
      setVisiblePreview(result); setVisibleLoaded(false)
      setVisibleReviewPage(pageIndex)
    } catch (error) {
      if (run === serial.current) setMessage(errorText(error))
    } finally { if (run === serial.current) setBusy('') }
  }

  const markReviewed = async (): Promise<void> => {
    if (!source || visibleReviewPage === null || !visibleReview?.loaded || visibleReview.acknowledged || busy) return
    const { preview: result } = visibleReview
    const page = visibleReviewPage
    const run = ++serial.current
    const version = planVersion.current
    setBusy('review'); setMessage('')
    try {
      await window.wpt.redactionBatchReview(source.sourceId, result.batch_id, page, result.page_preview_id)
      if (run === serial.current && version === planVersion.current) setPageReviews(previous => {
        const entry = previous[page]
        return entry?.receipt === result.page_preview_id
          ? { ...previous, [page]: { ...entry, acknowledged: true } } : previous
      })
    } catch (error) {
      if (run === serial.current) setMessage(errorText(error))
    } finally { if (run === serial.current) setBusy('') }
  }

  const saveBatch = async (): Promise<void> => {
    if (!source || !batchId || !allReviewed || hasDraft || busy || saving.current) return
    const run = ++serial.current
    const version = planVersion.current
    saving.current = true
    setBusy('save'); setMessage('')
    try {
      const result = await window.wpt.redactionBatchSave(source.sourceId, batchId)
      if (run !== serial.current || version !== planVersion.current) return
      if (result) { savedMasks.current = masks; setSaved(result) }
      else setMessage('Save canceled. All reviewed pages remain ready.')
    } catch (error) {
      if (run === serial.current) { setPageReviews({}); hideVisibleReview(); setMessage(errorText(error)) }
    } finally {
      saving.current = false
      if (run === serial.current) setBusy('')
    }
  }

  const save = async (): Promise<void> => {
    if (!source || !preview || busy || saving.current || otherDraftPages.length) return
    const run = ++serial.current
    saving.current = true
    setBusy('save'); setMessage('')
    try {
      const result = await window.wpt.redactionSave(source.sourceId, preview.preview_id)
      if (run !== serial.current) return
      if (result) { savedDrafts.current[index] = fields; setSaved(result); setPreview(null) }
      else setMessage('Save canceled. The preview is ready.')
    } catch (error) {
      if (run === serial.current) { setPreview(null); setMessage(errorText(error)) }
    } finally {
      saving.current = false
      if (run === serial.current) setBusy('')
    }
  }

  const addAreasButton = <button type="button" disabled={!!busy} onClick={() => void enterBatch()}>Add more areas or pages…</button>
  const draftPageActions = source && otherDraftPages.map(page =>
    <div key={page} className="redaction-draft-actions">
      <button type="button" disabled={!!busy} onClick={() => void readPage(source, page)}>Go to draft on page {page + 1}</button>
      {!batchMode && <button type="button" disabled={!!busy} onClick={() => clearDraft(page)}>Clear draft on page {page + 1}</button>}
    </div>)

  return createPortal(<dialog ref={dialog} className="redaction-dialog" aria-labelledby="redaction-title"
    onCancel={event => { event.preventDefault(); close() }}>
    <section className="extract-pages-workspace redaction-workspace">
      <header className="extract-pages-header">
        <h2 id="redaction-title">Redact a PDF copy</h2>
        <button type="button" disabled={busy === 'save'} onClick={close}>Close</button>
      </header>
      {discard.prompt}
      <p>The copy turns every page into a 144 dpi image. Searchable text, links, bookmarks and editable annotations are removed.
        {batchMode ? ` Add up to ${redactionBatchLimit} areas, then inspect and mark every affected physical page reviewed.`
          : ' Only the rectangle you select is blacked out. Check the other pages for repeated information.'}</p>
      <div className="extract-pages-actions">
        <button type="button" disabled={busy === 'save'} onClick={() => discard.guard(
          lost && `${lost} Another PDF replaces ${areaCount === 1 ? 'it' : 'them'}.`, 'Continue without saving', () => void chooseRef.current())}>{source ? 'Change source PDF…' : 'Choose source PDF…'}</button>
        {source && <bdi>{source.name}</bdi>}
        {source && !batchMode && !showSingleNotice && addAreasButton}
        {batchMode && <strong>Batch: {masks.length} of {redactionBatchLimit} areas</strong>}
      </div>
      {source && <>
        <label>Physical page <select value={index} disabled={!!busy}
          onChange={event => void readPage(source, Number(event.target.value))}>
          {source.labels.map((label, i) => <option key={i} value={i}>{i + 1} of {source.page_count} · {label || '(blank label)'}</option>)}
        </select></label>
        {busy === 'page' && <p role="status">Reading page…</p>}
        {!original && !busy && <button type="button" onClick={() => void readPage(source, index)}>Retry page</button>}
      </>}
      {original?.before_png && <>
        <p id="redaction-drag-help">Drag across the original page or enter the four edges as percentages measured from the top left.
          {batchMode && ' The orange outline is an editable draft; dashed outlines are areas already in the batch.'}</p>
        <div className="redaction-surface" aria-describedby="redaction-drag-help" onPointerDown={pointerDown}
          onPointerMove={pointerMove} onPointerUp={pointerUp} onPointerCancel={event => {
            if (drag.current?.pointer === event.pointerId) { drag.current = null; setFields(emptyFields()) }
          }} onLostPointerCapture={event => {
            if (drag.current?.pointer === event.pointerId) { drag.current = null; setFields(emptyFields()) }
          }}>
          <img src={png(original.before_png)} alt={`Original physical page ${index + 1}`} draggable={false} />
          {batchMode && masks.filter(mask => mask.page_index === index).map(mask =>
            <div key={mask.id} className="redaction-rectangle redaction-rectangle--committed" aria-hidden="true"
              style={{ left: mask.rect[0] * 100 + '%', top: mask.rect[1] * 100 + '%',
                width: (mask.rect[2] - mask.rect[0]) * 100 + '%', height: (mask.rect[3] - mask.rect[1]) * 100 + '%' }} />)}
          {rect && <div className="redaction-rectangle redaction-rectangle--draft" aria-hidden="true" style={{ left: rect[0] * 100 + '%',
            top: rect[1] * 100 + '%', width: (rect[2] - rect[0]) * 100 + '%', height: (rect[3] - rect[1]) * 100 + '%' }} />}
        </div>
        <fieldset className="redaction-edges" disabled={!!busy}>
          <legend>Rectangle edges (%)</legend>
          {edges.map((edge, i) => <label key={edge}>{edge}
            <input type="number" inputMode="decimal" min="0" max="100" step="any" value={fields[i]}
              onChange={event => { if (!batchMode) invalidate(); else hideVisibleReview()
                setFields(fields.map((value, j) => i === j ? event.target.value : value)) }} />
          </label>)}
        </fieldset>
      </>}
      {showSingleNotice && <div className="redaction-pending-drafts">
        <p role="status">
          {!!otherDraftPages.length && <>You have unsaved marks on
            {otherDraftPages.length === 1 ? ' page ' : ' pages '}{otherDraftPages.map(page => page + 1).join(', ')}.
            Add or clear them before previewing or saving.</>}
          {!!otherSavedPages.length && <> This copy starts from the original. Areas saved on
            {otherSavedPages.length === 1 ? ' page ' : ' pages '}{otherSavedPages.map(page => page + 1).join(', ')} will still be visible.</>}
        </p>
        {addAreasButton}
        {draftPageActions}
      </div>}
      {original?.before_png && (!batchMode
        ? <div><button type="button" disabled={!!busy || !rect || !!otherDraftPages.length} onClick={() => void review()}>
          {busy === 'preview' ? 'Preparing preview…' : 'Preview redacted copy'}</button></div>
        : <div className="redaction-draft-actions">
          <button type="button" disabled={!!busy || !rect || masks.length >= redactionBatchLimit} onClick={() => void addMask()}>Add this area to batch</button>
          <button type="button" disabled={!!busy ||
            !fields.some(value => value.trim() !== '') && !masks.some(mask => mask.page_index === index)}
            onClick={() => void clearPageMasks()}>Clear this page’s draft and masks</button>
        </div>)}
      {batchMode && source && <section className="redaction-batch" aria-label="Batch redaction plan">
        <h3>Areas to black out</h3>
        {!masks.length && <p>No areas added yet. Draw a rectangle or enter its edges, then add it.</p>}
        {!!masks.length && <ol className="redaction-mask-list">{masks.map((mask, position) => <li key={mask.id}>
          <span>Area {position + 1} · Physical page {mask.page_index + 1} · {source.labels[mask.page_index] || '(blank label)'}
            <small>{mask.rect.map(value => (value * 100).toFixed(3)).join('%, ')}%</small></span>
          <button type="button" disabled={!!busy || !!drafts[mask.page_index]?.some(value => value.trim() !== '')}
            onClick={() => void editMask(mask)} aria-label={`Edit area ${position + 1}`}>Edit</button>
          <button type="button" disabled={!!busy} onClick={() => void removeMask(mask.id)} aria-label={`Remove area ${position + 1}`}>Remove</button>
        </li>)}</ol>}
        {hasDraft && <div className="redaction-pending-drafts" role="status">
          <p>Unadded {pendingDraftPages.length === 1 ? 'draft' : 'drafts'} on physical
            {pendingDraftPages.length === 1 ? ' page ' : ' pages '}{pendingDraftPages.map(page => page + 1).join(', ')}.
            {masks.length === redactionBatchLimit ? ' The batch is full. Remove an area or clear the remaining drafts.'
              : ` Add or clear ${pendingDraftPages.length === 1 ? 'it' : 'them'} before reviewing or saving.`}</p>
          {draftPageActions}
        </div>}
        {!!affectedPages.length && <>
          <h3>Review each affected page</h3>
          <ol className="redaction-review-list">{affectedPages.map(page => <li key={page}>
            <span>Physical page {page + 1} · {source.labels[page] || '(blank label)'} ·
              {pageReviews[page]?.acknowledged ? ' Reviewed' : ' Needs review'}</span>
            <button type="button" disabled={!!busy || hasDraft} onClick={() => void reviewBatchPage(page)}
              aria-label={`Preview redacted physical page ${page + 1}`}>
              {busy === 'preview' && index === page ? 'Preparing…' : 'Preview page'}</button>
          </li>)}</ol>
        </>}
      </section>}
      {!batchMode && preview?.after_png && <section className="redaction-result" aria-label="Redaction preview">
        <h3 ref={reviewHeading} tabIndex={-1}>Redacted physical page {preview.page_index + 1}</h3>
        <img src={png(preview.after_png)} alt={`Redacted physical page ${preview.page_index + 1}, showing the final blacked-out area`} />
        <p>The preview fits within 1,200 pixels. Check the saved copy at full zoom for any visible edges or repeated information.</p>
        <button type="button" disabled={!!busy || !!otherDraftPages.length} onClick={() => void save()}>{busy === 'save' ? 'Saving…' : 'Save image-only redacted PDF…'}</button>
      </section>}
      {batchMode && visibleReview && <section className="redaction-result redaction-batch-result" aria-label="Batch redaction preview">
        <h3 ref={reviewHeading} tabIndex={-1}>Review physical page {visibleReview.preview.page_index + 1}
          {' · '}{source?.labels[visibleReview.preview.page_index] || '(blank label)'}</h3>
        <div className="redaction-before-after">
          <figure><figcaption>Original page</figcaption><img src={png(visibleReview.preview.before_png!)}
            alt={`Original physical page ${visibleReview.preview.page_index + 1}`} /></figure>
          <figure><figcaption>Applied black masks — inspect this page</figcaption>
            <img key={visibleReview.preview.page_preview_id} src={png(visibleReview.preview.after_png!)}
              alt={`Redacted physical page ${visibleReview.preview.page_index + 1}`}
              onError={() => { setVisibleLoaded(false)
                setMessage('The redacted image could not be displayed. Preview this page again.') }}
              onLoad={() => { const page = visibleReview.preview.page_index
                const token = visibleReview.preview.page_preview_id
                if (renderedPlanVersion === planVersion.current && pageReviews[page]?.receipt === token)
                  setVisibleLoaded(true) }} /></figure>
        </div>
        <p>This view fits on screen. Inspect the saved image-only PDF at full zoom for edges and repeated information.</p>
        <button type="button" disabled={!!busy || !visibleReview.loaded || visibleReview.acknowledged}
          onClick={() => void markReviewed()}>
          {visibleReview.acknowledged ? 'Page reviewed' : busy === 'review' ? 'Marking reviewed…' : 'Mark this page reviewed'}</button>
      </section>}
      {batchMode && !!masks.length && <div className="redaction-batch-save">
        <p>{affectedPages.filter(page => pageReviews[page]?.acknowledged).length} of {affectedPages.length} affected pages reviewed.
          {hasDraft && ' Add or clear pending drafts first.'}</p>
        <button type="button" disabled={!!busy || !allReviewed || hasDraft} onClick={() => void saveBatch()}>
          {busy === 'save' ? 'Saving…' : 'Save image-only redacted PDF…'}</button>
      </div>}
      {message && <p role="status">{message}</p>}
      {saved && <p role="status">Saved redacted copy to <bdi>{saved.output}</bdi>.
        {saved.cleanupIncomplete && ' A temporary copy may remain in the selected folder.'}</p>}
    </section>
  </dialog>, document.body)
}
