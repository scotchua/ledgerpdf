import { useEffect, useRef, useState, type PointerEvent } from 'react'
import { createPortal } from 'react-dom'
import type { ExtractSaved, ExtractSelection } from '../../../shared/extract-pages'
import { redactionCopyRectSchema, type RedactionCopyInfo, type RedactionCopyPreview } from '../../../shared/redaction-copy'

type Point = [number, number]
type Rect = RedactionCopyPreview['rect']
const edges = ['Left', 'Top', 'Right', 'Bottom'] as const
const emptyFields = (): string[] => ['', '', '', '']
const png = (base64: string): string => 'data:image/png;base64,' + base64
const errorText = (error: unknown): string => error instanceof Error ? error.message : 'Could not prepare the redacted copy.'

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

export function RedactionCopyWorkspace({ onClose }: { onClose: () => void }): React.JSX.Element {
  const dialog = useRef<HTMLDialogElement>(null)
  const serial = useRef(0)
  const selected = useRef<ExtractSelection | null>(null)
  const drag = useRef<{ pointer: number; point: Point } | null>(null)
  const saving = useRef(false)
  const reviewHeading = useRef<HTMLHeadingElement>(null)
  const [source, setSource] = useState<ExtractSelection | null>(null)
  const [index, setIndex] = useState(0)
  const [original, setOriginal] = useState<RedactionCopyInfo | null>(null)
  const [fields, setFields] = useState(emptyFields)
  const [preview, setPreview] = useState<RedactionCopyPreview | null>(null)
  const [saved, setSaved] = useState<ExtractSaved | null>(null)
  const [busy, setBusy] = useState<'choose' | 'page' | 'preview' | 'save' | ''>('')
  const [message, setMessage] = useState('')
  const rect = selectedRect(fields)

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

  useEffect(() => { if (preview) reviewHeading.current?.focus() }, [preview])

  const readPage = async (file: ExtractSelection, pageIndex: number): Promise<void> => {
    const run = ++serial.current
    drag.current = null
    setIndex(pageIndex); setFields(emptyFields()); setPreview(null); setOriginal(null); setSaved(null)
    setMessage(''); setBusy('page')
    try {
      const result = await window.wpt.redactionPage(file.sourceId, pageIndex)
      if (run === serial.current) setOriginal(result)
    } catch (error) {
      if (run === serial.current) setMessage(errorText(error))
    } finally { if (run === serial.current) setBusy('') }
  }

  const choose = async (): Promise<void> => {
    const run = ++serial.current
    setBusy('choose'); setMessage('')
    try {
      const file = await window.wpt.extractPagesOpen('redact')
      if (!file) return
      if (run !== serial.current) {
        await window.wpt.extractPagesClose(file.sourceId)
        return
      }
      selected.current = file
      setSource(file)
      await readPage(file, 0)
    } catch (error) {
      if (run === serial.current) setMessage(errorText(error))
    } finally { if (run === serial.current) setBusy('') }
  }

  const invalidate = (): void => {
    ++serial.current
    setPreview(null); setSaved(null); setMessage('')
    if (selected.current) void window.wpt.extractPagesInvalidate(selected.current.sourceId).catch(() => {})
  }

  const pointerDown = (event: PointerEvent<HTMLDivElement>): void => {
    if (busy || !original || !event.isPrimary || event.button !== 0) return
    invalidate()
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
    if (!source || !rect || busy || drag.current) return
    const run = ++serial.current
    setBusy('preview'); setMessage(''); setSaved(null); setPreview(null)
    try {
      const result = await window.wpt.redactionPreview(source.sourceId, index, rect)
      if (run === serial.current) setPreview(result)
    } catch (error) {
      if (run === serial.current) setMessage(errorText(error))
    } finally { if (run === serial.current) setBusy('') }
  }

  const save = async (): Promise<void> => {
    if (!source || !preview || busy || saving.current) return
    const run = ++serial.current
    saving.current = true
    setBusy('save'); setMessage('')
    try {
      const result = await window.wpt.redactionSave(source.sourceId, preview.preview_id)
      if (run !== serial.current) return
      if (result) { setSaved(result); setPreview(null) }
      else setMessage('Save canceled. The preview is ready.')
    } catch (error) {
      if (run === serial.current) { setPreview(null); setMessage(errorText(error)) }
    } finally {
      saving.current = false
      if (run === serial.current) setBusy('')
    }
  }

  return createPortal(<dialog ref={dialog} className="redaction-dialog" aria-labelledby="redaction-title"
    onCancel={event => { event.preventDefault(); if (!saving.current) onClose() }}>
    <section className="extract-pages-workspace redaction-workspace">
      <header className="extract-pages-header">
        <h2 id="redaction-title">Redact a PDF copy</h2>
        <button type="button" disabled={busy === 'save'} onClick={onClose}>Close</button>
      </header>
      <p>The copy turns every page into a 144 dpi image. Searchable text, links, bookmarks and editable annotations are removed.
        Only the rectangle you select is blacked out. Check the other pages for repeated information.</p>
      <div className="extract-pages-actions">
        <button type="button" disabled={!!busy} onClick={() => void choose()}>{source ? 'Change source PDF…' : 'Choose source PDF…'}</button>
        {source && <bdi>{source.name}</bdi>}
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
        <p id="redaction-drag-help">Drag across the original page or enter the four edges as percentages measured from the top left.</p>
        <div className="redaction-surface" aria-describedby="redaction-drag-help" onPointerDown={pointerDown}
          onPointerMove={pointerMove} onPointerUp={pointerUp} onPointerCancel={event => {
            if (drag.current?.pointer === event.pointerId) { drag.current = null; setFields(emptyFields()) }
          }} onLostPointerCapture={event => {
            if (drag.current?.pointer === event.pointerId) { drag.current = null; setFields(emptyFields()) }
          }}>
          <img src={png(original.before_png)} alt={`Original physical page ${index + 1}`} draggable={false} />
          {rect && <div className="redaction-rectangle" aria-hidden="true" style={{ left: rect[0] * 100 + '%',
            top: rect[1] * 100 + '%', width: (rect[2] - rect[0]) * 100 + '%', height: (rect[3] - rect[1]) * 100 + '%' }} />}
        </div>
        <fieldset className="redaction-edges" disabled={!!busy}>
          <legend>Rectangle edges (%)</legend>
          {edges.map((edge, i) => <label key={edge}>{edge}
            <input type="number" inputMode="decimal" min="0" max="100" step="any" value={fields[i]}
              onChange={event => { invalidate(); setFields(fields.map((value, j) => i === j ? event.target.value : value)) }} />
          </label>)}
        </fieldset>
        <div><button type="button" disabled={!!busy || !rect} onClick={() => void review()}>
          {busy === 'preview' ? 'Preparing preview…' : 'Preview redacted copy'}</button></div>
      </>}
      {preview?.after_png && <section className="redaction-result" aria-label="Redaction preview">
        <h3 ref={reviewHeading} tabIndex={-1}>Redacted physical page {preview.page_index + 1}</h3>
        <img src={png(preview.after_png)} alt={`Redacted physical page ${preview.page_index + 1}, showing the final blacked-out area`} />
        <p>The preview fits within 1,200 pixels. Check the saved copy at full zoom for any visible edges or repeated information.</p>
        <button type="button" disabled={!!busy} onClick={() => void save()}>{busy === 'save' ? 'Saving…' : 'Save image-only redacted PDF…'}</button>
      </section>}
      {message && <p role="status">{message}</p>}
      {saved && <p role="status">Saved redacted copy to <bdi>{saved.output}</bdi>.
        {saved.cleanupIncomplete && ' A temporary copy may remain in the selected folder.'}</p>}
    </section>
  </dialog>, document.body)
}
