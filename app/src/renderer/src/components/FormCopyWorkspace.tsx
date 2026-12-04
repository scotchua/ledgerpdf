import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { FORM_TEXT_LIMIT } from '../../../shared/form-copy'
import type { FormBatchChange, FormBatchPlan, FormBatchPreview, FormCopyField,
  FormCopyFields, FormCopySelection } from '../../../shared/form-copy'

interface QueuedField extends FormBatchChange {
  label: string; kind: FormCopyField['kind']; before: string | boolean; options?: FormCopyField['options']
}
function queueKey(item: Pick<FormBatchChange, 'page_index' | 'field_id'>): string {
  return `${item.page_index}:${item.field_id}`
}

function imageUrl(png: string): string { return `data:image/png;base64,${png}` }
function message(error: unknown): string {
  return error instanceof Error ? error.message : 'This form could not be read. Choose the PDF again.'
}
function location(rect: FormCopyField['rect']): string {
  return `${Math.round(rect[0] * 100)}% from left, ${Math.round(rect[1] * 100)}% from top`
}
const fieldKinds = { text: 'Text', checkbox: 'Checkbox', choice: 'Dropdown', radio: 'Radio group' }
function positions(field: FormCopyField): { rect: FormCopyField['rect']; option?: string }[] {
  return field.kind === 'radio'
    ? (field.options ?? []).flatMap(option => option.rect ? [{ rect: option.rect, option: option.value }] : [])
    : [{ rect: field.rect }]
}
function shown(value: string | boolean, options?: FormCopyField['options']): string {
  if (typeof value === 'boolean') return value ? 'Checked' : 'Unchecked'
  const label = options?.find(option => option.value === value)?.label
  return label && label !== value ? `${label} (${value})` : value || '(blank)'
}

export function FormCopyWorkspace({ onClose }: { onClose: () => void }): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const chooser = useRef<HTMLButtonElement>(null)
  const editor = useRef<HTMLInputElement | HTMLSelectElement>(null)
  const setEditor = (element: HTMLInputElement | HTMLSelectElement | null): void => { editor.current = element }
  const previewSection = useRef<HTMLElement>(null)
  const doneButton = useRef<HTMLButtonElement>(null)
  const closeRef = useRef<() => void>(() => {})
  const generation = useRef(0)
  const sourceHash = useRef<string | null>(null)
  const sourceRef = useRef<FormCopySelection | null>(null)
  const queuedFocus = useRef<QueuedField | null>(null)
  const saveInFlight = useRef(false)
  const [source, setSource] = useState<FormCopySelection | null>(null)
  const [pageIndex, setPageIndex] = useState(0)
  const [pageDraft, setPageDraft] = useState('1')
  const [pageCount, setPageCount] = useState<number | null>(null)
  const [listing, setListing] = useState<FormCopyFields | null>(null)
  const [fieldId, setFieldId] = useState<string | null>(null)
  const [value, setValue] = useState<string | boolean>('')
  const [preview, setPreview] = useState<FormBatchPreview | null>(null)
  const [queue, setQueue] = useState<QueuedField[]>([])
  const [notice, setNotice] = useState('')
  const [saved, setSaved] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [choosing, setChoosing] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [ambiguous, setAmbiguous] = useState<string[]>([])
  sourceRef.current = source

  const current = listing?.page_index === pageIndex ? listing : null
  const selected = current?.fields.find((field) => field.id === fieldId) ?? null
  const queuedSelected = selected ? queue.find(item => item.page_index === pageIndex && item.field_id === selected.id) : null
  const pending = !!selected && value !== (queuedSelected?.value ?? selected.value)
  const request: QueuedField | null = source && current && selected && value !== selected.value
    ? { page_index: pageIndex, field_id: selected.id, label: selected.label,
      kind: selected.kind, before: selected.value, value, options: selected.options }
    : null
  const working = choosing || loading || saving

  const upsertQueue = (item: QueuedField, prior = queue): QueuedField[] => {
    const index = prior.findIndex(row => queueKey(row) === queueKey(item))
    if (index < 0) return [...prior, item]
    return prior.map((row, at) => at === index ? item : row)
  }

  const planFor = (rows: QueuedField[], inspect?: string): FormBatchPlan | null =>
    sourceHash.current && rows.length ? { source_sha256: sourceHash.current,
      changes: rows.map(({ page_index, field_id, value }) => ({ page_index, field_id, value })),
      preview_field_id: inspect } : null

  const invalidate = (): void => {
    ++generation.current
    if (sourceRef.current) void window.wpt.formCopyInvalidate(sourceRef.current.sourceId).catch(() => {})
    setPreview(null)
    setPreviewing(false)
    setError('')
    setAmbiguous([])
    setNotice('')
  }

  const close = (): void => {
    if (saveInFlight.current) return
    ++generation.current
    onClose()
  }
  closeRef.current = close

  useEffect(() => {
    const prior = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const background = document.querySelector<HTMLElement>('.app')
    if (background) background.inert = true
    chooser.current?.focus()
    return () => {
      ++generation.current
      if (sourceRef.current) void window.wpt.formCopyClose(sourceRef.current.sourceId).catch(() => {})
      if (background) background.inert = false
      if (prior?.isConnected) prior.focus()
    }
  }, [])

  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.isComposing) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        closeRef.current()
      } else if (event.key === 'Tab' && dialog.current && !dialog.current.contains(document.activeElement)) {
        event.preventDefault()
        const controls = [...dialog.current.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled)')]
          .filter((item) => item.offsetParent !== null)
        ;(event.shiftKey ? controls.at(-1) : controls[0])?.focus()
      }
    }
    document.addEventListener('keydown', onKey, true)
    return () => document.removeEventListener('keydown', onKey, true)
  }, [])

  useEffect(() => { if (saved) doneButton.current?.focus() }, [saved])
  useEffect(() => {
    if (!preview) return
    previewSection.current?.scrollIntoView({ block: 'start', behavior: 'auto' })
    previewSection.current?.focus({ preventScroll: true })
  }, [preview])
  useEffect(() => {
    if (dialog.current && !dialog.current.contains(document.activeElement))
      dialog.current.focus({ preventScroll: true })
  }, [choosing, loading, previewing, saving, listing, saved])

  useEffect(() => {
    if (!source) return
    const run = ++generation.current
    setLoading(true)
    setListing(null)
    setPreview(null)
    setError('')
    void window.wpt.formCopyFields(source.sourceId, pageIndex, sourceHash.current ?? undefined)
      .then((result) => {
        if (run !== generation.current) return
        if (sourceHash.current && result.source_sha256 !== sourceHash.current)
          throw new Error('The saved PDF changed. Choose it again.')
        sourceHash.current = result.source_sha256
        setPageCount(result.page_count)
        setListing(result)
        setPageDraft(String(pageIndex + 1))
        if (queuedFocus.current?.page_index === pageIndex) {
          const target = queuedFocus.current
          queuedFocus.current = null
          if (result.fields.some(field => field.id === target.field_id)) {
            setFieldId(target.field_id)
            setValue(target.value)
            requestAnimationFrame(() => editor.current?.focus())
          }
        }
      })
      .catch((reason: unknown) => { if (run === generation.current) setError(message(reason)) })
      .finally(() => { if (run === generation.current) setLoading(false) })
    return () => { ++generation.current }
  }, [source, pageIndex])

  const choose = async (): Promise<void> => {
    if (working) return
    invalidate()
    const run = ++generation.current
    setChoosing(true)
    try {
      const picked = await window.wpt.formCopyOpen()
      if (run !== generation.current || !picked) return
      sourceHash.current = null
      setSource(picked)
      setPageIndex(0)
      setPageDraft('1')
      setPageCount(null)
      setListing(null)
      setFieldId(null)
      setValue('')
      setSaved(null)
      setQueue([])
    } catch (reason) { if (run === generation.current) setError(message(reason)) }
    finally { if (run === generation.current) setChoosing(false) }
  }

  const changePage = (next: number): void => {
    if (working || pageCount === null || next < 0 || next >= pageCount || next === pageIndex) return
    if (pending) {
      setPageDraft(String(pageIndex + 1))
      setNotice('This field has an unqueued change. Add it to the queue or discard it before changing pages.')
      return
    }
    invalidate()
    setFieldId(null)
    setValue('')
    setPageIndex(next)
    setPageDraft(String(next + 1))
  }
  const submitPage = (): void => {
    const next = Number(pageDraft)
    if (pageCount === null || !Number.isInteger(next) || next < 1 || next > pageCount) {
      setPageDraft(String(pageIndex + 1))
      return
    }
    changePage(next - 1)
  }

  const select = (field: FormCopyField, option?: string): void => {
    if (working) return
    if (field.id === fieldId && option === undefined) return
    if (pending && field.id !== fieldId) {
      setNotice('This field has an unqueued change. Add it to the queue or discard it before selecting another field.')
      return
    }
    invalidate()
    setFieldId(field.id)
    setValue(option ?? queue.find(item => item.page_index === pageIndex && item.field_id === field.id)?.value ?? field.value)
    requestAnimationFrame(() => editor.current?.focus())
  }

  const selectFromPage = (event: React.MouseEvent<HTMLDivElement>): void => {
    if (!current?.page_png || working) return
    const image = event.currentTarget.querySelector('img')
    if (!image) return
    const box = image.getBoundingClientRect()
    const x = (event.clientX - box.left) / box.width, y = (event.clientY - box.top) / box.height
    if (x < 0 || y < 0 || x > 1 || y > 1) return
    const hits = current.fields.flatMap(field => positions(field).filter(({ rect: [left, top, width, height] }) =>
      x >= left && x < left + width && y >= top && y < top + height
    ).map(pos => ({ field, option: pos.option })))
    if (hits.length === 1) select(hits[0].field, hits[0].option)
    else if (hits.length > 1) {
      invalidate()
      setAmbiguous(hits.map(hit => hit.field.id))
      const first = [...(dialog.current?.querySelectorAll<HTMLButtonElement>('.form-copy-field-list button') ?? [])]
        .find((item) => item.dataset.fieldId === hits[0].field.id)
      first?.focus()
    }
  }

  const queueCurrent = (): void => {
    if (!request) return
    if (queue.length >= 24 && !queuedSelected) {
      setError('A form packet can contain at most 24 distinct fields.')
      return
    }
    invalidate()
    setQueue(upsertQueue(request))
    setNotice(`${request.label} on page ${request.page_index + 1} added to the queue.`)
  }

  const removeQueued = (item: QueuedField): void => {
    invalidate()
    setQueue(rows => rows.filter(row => queueKey(row) !== queueKey(item)))
    if (selected?.id === item.field_id && pageIndex === item.page_index) {
      setValue(selected.value)
      setNotice('Queued field and its current draft removed.')
    }
  }

  const editQueued = (item: QueuedField): void => {
    if (pending) { setNotice('Add or discard the unqueued change before opening another queued field.'); return }
    if (item.page_index === pageIndex && current) {
      const field = current.fields.find(field => field.id === item.field_id)
      if (field) select(field)
    } else {
      queuedFocus.current = item
      changePage(item.page_index)
    }
  }

  const discardDraft = (): void => {
    if (!selected) return
    invalidate()
    setValue(queuedSelected?.value ?? selected.value)
    setNotice('Unqueued change discarded.')
  }

  const makePreview = async (inspect?: string, existing?: QueuedField[]): Promise<void> => {
    if (!source || working || previewing) return
    if (!existing && pending && !request) {
      setNotice('Remove this queued field or discard the unqueued change before previewing.')
      return
    }
    const rows = existing ?? (request && pending ? upsertQueue(request) : queue)
    if (rows.length > 24) { setError('A form packet can contain at most 24 distinct fields.'); return }
    const preferred = inspect ?? (selected && rows.some(row => row.field_id === selected.id) ? selected.id : rows[0]?.field_id)
    const snapshot = planFor(rows, preferred)
    if (!snapshot) return
    if (!existing) setQueue(rows)
    const run = ++generation.current
    setPreviewing(true)
    setError('')
    if (!existing) setPreview(null)
    try {
      const result = await window.wpt.formCopyBatchPreview(source.sourceId, snapshot)
      if (run !== generation.current) return
      if (result.source_sha256 !== snapshot.source_sha256 || result.changes.length !== rows.length ||
          result.changes.some((change, index) => queueKey(change) !== queueKey(rows[index]) ||
            change.before !== rows[index].before || change.after !== rows[index].value || change.kind !== rows[index].kind))
        throw new Error('The preview no longer matches this queue. Preview it again.')
      setPreview(result)
    } catch (reason) { if (run === generation.current) setError(message(reason)) }
    finally { if (run === generation.current) setPreviewing(false) }
  }

  const save = async (): Promise<void> => {
    if (!source || !preview || working || saveInFlight.current) return
    saveInFlight.current = true
    const snapshot = planFor(queue)
    if (!snapshot) { saveInFlight.current = false; return }
    const run = ++generation.current
    setSaving(true)
    setError('')
    try {
      const result = await window.wpt.formCopyBatchSave(source.sourceId, snapshot, preview.preview_id)
      if (run === generation.current && result) setSaved(result.output)
      else if (run === generation.current) setNotice('Save canceled. The preview is ready; choose Save again when you are ready.')
    } catch (reason) {
      if (run === generation.current) {
        const detail = message(reason)
        setError(detail)
        if (/changed|choose the saved PDF again/i.test(detail)) setPreview(null)
      }
    }
    finally {
      saveInFlight.current = false
      if (run === generation.current) setSaving(false)
    }
  }

  const trapKeys = (event: React.KeyboardEvent): void => {
    event.stopPropagation()
    if (event.key !== 'Tab') return
    const controls = [...(dialog.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled)') ?? [])]
      .filter((item) => item.offsetParent !== null)
    if (!controls.length) return
    if (document.activeElement === dialog.current) {
      event.preventDefault()
      ;(event.shiftKey ? controls.at(-1) : controls[0])?.focus()
    } else if (event.shiftKey && document.activeElement === controls[0]) {
      event.preventDefault(); controls.at(-1)?.focus()
    } else if (!event.shiftKey && document.activeElement === controls.at(-1)) {
      event.preventDefault(); controls[0].focus()
    }
  }

  return createPortal(<div className="form-copy-backdrop">
    <section ref={dialog} role="dialog" aria-modal="true" aria-label="Fill a form in a copy" tabIndex={-1}
      className="form-copy-workspace" onKeyDown={trapKeys}>
      <header className="form-copy-head">
        <div><h2>Fill a form in a copy</h2><p>Choose a saved PDF. The open binder and original PDF stay unchanged.</p></div>
        <button type="button" aria-label="Close form copy" onClick={close} disabled={saving}>Close</button>
      </header>
      {saved ? <div className="form-copy-saved" role="status">
        <h3>Filled form copy saved</h3><p>{saved}</p>
        <button ref={doneButton} type="button" onClick={close}>Done</button>
      </div> : <>
        <div className="form-copy-source">
          <button ref={chooser} type="button" onClick={() => void choose()} disabled={working}>
            {source ? 'Choose another PDF…' : 'Choose a PDF form…'}</button>
          <span>{source?.name ?? 'Select an on-disk PDF with native form fields.'}</span>
        </div>
        {source && <>
          <nav className="form-copy-pages" aria-label="Form PDF pages">
            <button type="button" onClick={() => changePage(pageIndex - 1)} disabled={working || pageCount === null || pageIndex === 0}>Previous page</button>
            <label>Page <input aria-label="Form PDF page number" type="number" inputMode="numeric" min={1}
              max={pageCount ?? undefined} value={pageDraft} disabled={working || pageCount === null}
              onChange={(event) => setPageDraft(event.target.value)} onBlur={submitPage}
              onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); submitPage() } }} />
              {pageCount === null ? '' : `of ${pageCount}`}</label>
            <button type="button" onClick={() => changePage(pageIndex + 1)} disabled={working || pageCount === null || pageIndex >= pageCount - 1}>Next page</button>
          </nav>
          <section className="form-copy-queue" aria-label="Queued form changes">
            <div className="form-copy-queue-head"><h3>Changes in this new copy</h3>
              <strong role="status">{queue.length} of 24 fields queued</strong></div>
            {queue.length ? <div className="form-copy-queue-list">{queue.map((item, index) =>
              <div className="form-copy-queue-row" key={queueKey(item)}>
                <button type="button" onClick={() => editQueued(item)} disabled={working}
                  aria-label={`Edit queued field ${index + 1}, page ${item.page_index + 1}, ${item.label}`}>
                  <strong>{index + 1}. Page {item.page_index + 1} · {item.label}</strong>
                  <small>{shown(item.before, item.options)} → {shown(item.value, item.options)}</small>
                </button>
                <button type="button" onClick={() => removeQueued(item)} disabled={working}
                  aria-label={`Remove ${item.label} on page ${item.page_index + 1} from queue`}>Remove</button>
              </div>)}</div> : <p>Choose a field below, then add its value. You can queue fields on other pages before saving once.</p>}
            <div className="form-copy-actions">
              <button type="button" className="form-copy-primary" onClick={() => void makePreview()}
                disabled={working || previewing || (!queue.length && !request)}>
                {previewing ? 'Previewing…' : `Preview filled form${queue.length > 1 ? ` (${queue.length} fields)` : ''}`}</button>
            </div>
          </section>
          {pending && <p className="form-copy-pending" role="status">Unqueued change on page {pageIndex + 1}. Add it to the queue or discard it before moving away.</p>}
          {notice && <p className="form-copy-notice" role="status">{notice}</p>}
          {loading && <p role="status">Reading native fields on page {pageIndex + 1}…</p>}
          {current && <div className="form-copy-content">
            <div className={`form-copy-page${current.page_png ? ' is-pickable' : ''}`}
              aria-label={`PDF page ${pageIndex + 1} field positions`} onClick={selectFromPage}>
              {current.page_png ? <img src={imageUrl(current.page_png)} alt={`PDF page ${pageIndex + 1}; select a field from the list or tap its box`} />
                : <p>Page image unavailable. Choose a named field from the list.</p>}
              {current.page_png && current.fields.flatMap(field => positions(field).map(({rect, option}) => <span key={JSON.stringify([field.id, option])}
                className={`form-copy-field-box${field.id === fieldId ? ' is-selected' : ''}`}
                data-field-id={field.id} data-option={option} style={{ left: `${rect[0] * 100}%`, top: `${rect[1] * 100}%`,
                  width: `${rect[2] * 100}%`, height: `${rect[3] * 100}%` }} />))}
            </div>
            <div className="form-copy-detail">
              <h3>Fields on page {pageIndex + 1}</h3>
              <p>Select one named native field to fill in the new copy.</p>
              {ambiguous.length > 0 && <p className="form-copy-ambiguity" role="status">Several fields overlap here. Choose the exact field from the list.</p>}
              <div className="form-copy-field-list" aria-label="Native PDF form fields">
                {current.fields.length ? current.fields.map((field, index) => <button key={field.id} type="button"
                  className={field.id === fieldId ? 'is-selected' : ambiguous.includes(field.id) ? 'is-nearby' : ''}
                  data-field-id={field.id} aria-pressed={field.id === fieldId}
                  aria-label={`Field ${index + 1}: ${field.label}, ${fieldKinds[field.kind].toLowerCase()}, ${shown(field.value, field.options)}, ${location(field.rect)}`}
                  disabled={working} onClick={() => select(field)}>
                  <strong>{field.label}</strong><small>{fieldKinds[field.kind]} · {shown(field.value, field.options)} · {location(field.rect)}</small>
                </button>) : <p>No supported native fields on this page.</p>}
              </div>
              <p className="form-copy-count">{current.fields.length} of {current.field_count} supported field{current.field_count === 1 ? '' : 's'} shown.</p>
              {selected && <div className="form-copy-editor">
                <h3>{selected.label}</h3>
                {selected.kind === 'text' ? <label>New text
                  <input ref={setEditor} type="text" aria-label="New text" maxLength={FORM_TEXT_LIMIT} value={typeof value === 'string' ? value : ''}
                    onChange={(event) => { invalidate(); setValue(event.target.value) }} disabled={working} />
                  <small>Use single-line standard keyboard characters; the text must fit in this field.</small>
                </label> : selected.kind === 'choice' ? <label>Dropdown selection
                  <select ref={setEditor} value={String(value)} disabled={working}
                    onChange={(event) => { invalidate(); setValue(event.target.value) }}>
                    {selected.value === '' && <option value="" disabled>Choose an option</option>}
                    {selected.options?.map(option => <option key={option.value} value={option.value}>
                      {shown(option.value, selected.options)}
                    </option>)}
                  </select>
                </label> : selected.kind === 'radio' ? <fieldset className="form-copy-radio" disabled={working}>
                  <legend>Choose one option for {selected.label}</legend>
                  {selected.options?.map((option, index) => <label key={option.value}>
                    <input type="radio" name={selected.id} value={option.value} checked={value === option.value}
                      ref={value === option.value || (value === '' && index === 0) ? setEditor : undefined}
                      onChange={() => { invalidate(); setValue(option.value) }} />
                    <span>{shown(option.value, selected.options)}
                      {option.rect && <small>{location(option.rect)}</small>}
                    </span>
                  </label>)}
                </fieldset> : <label className="form-copy-checkbox">New checkbox value
                  <input ref={setEditor} type="checkbox" aria-label="New checkbox value" checked={value === true} disabled={working}
                    onChange={(event) => { invalidate(); setValue(event.target.checked) }} />
                  <span>{value === true ? 'Checked' : 'Unchecked'}</span>
                </label>}
                <div className="form-copy-actions">
                  <button type="button" onClick={() => {
                    if (pending) { setNotice('Add or discard this unqueued change before going back to fields.'); return }
                    invalidate(); setFieldId(null)
                  }} disabled={working}>Back to fields</button>
                  {pending && <button type="button" onClick={discardDraft} disabled={working}>Discard unqueued change</button>}
                  {queuedSelected && !request && <button type="button" onClick={() => removeQueued(queuedSelected)} disabled={working}>Remove from queue</button>}
                  <button type="button" onClick={queueCurrent} disabled={!request || !pending || working || previewing}>
                    {queuedSelected ? 'Update queued field' : 'Add to queue'}</button>
                </div>
              </div>}
            </div>
          </div>}
          {preview && <section ref={previewSection} className="form-copy-preview" role="region" aria-label="Filled form preview" tabIndex={-1}>
            <h3>Preview all {preview.changes.length} queued field{preview.changes.length === 1 ? '' : 's'} before saving</h3>
            <div className="form-copy-preview-list" aria-label="Preview field crops">{preview.changes.map((item, index) =>
              <button key={queueKey(item)} type="button" disabled={working || previewing}
                aria-pressed={preview.preview_field_id === item.field_id}
                onClick={() => void makePreview(item.field_id, queue)}>
                {index + 1}. Page {item.page_index + 1} · {item.label} · {shown(item.before, queue[index]?.options)} → {shown(item.after, queue[index]?.options)}
              </button>)}</div>
            {(() => {
              const inspected = preview.changes.find(item => item.field_id === preview.preview_field_id) ?? preview.changes[0]
              const options = queue.find(item => queueKey(item) === queueKey(inspected))?.options
              return <><p>Inspecting page {inspected.page_index + 1} · {inspected.label} · {location(inspected.rect)}</p>
                <div className="form-copy-values"><p><strong>Before</strong> {shown(inspected.before, options)}</p>
                  <p><strong>After</strong> {shown(inspected.after, options)}</p></div></>
            })()}
            <div className="form-copy-images">
              {preview.before_png && <figure><img src={imageUrl(preview.before_png)} alt="Form page before filling" /><figcaption>Before</figcaption></figure>}
              {preview.after_png && <figure><img src={imageUrl(preview.after_png)} alt="Form page after filling" /><figcaption>After</figcaption></figure>}
            </div>
            <div className="form-copy-actions">
              <button type="button" onClick={invalidate} disabled={working || previewing}>Change value</button>
              <button type="button" className="form-copy-primary" onClick={() => void save()} disabled={working || previewing}>Save filled copy…</button>
            </div>
          </section>}
        </>}
        {error && <p className="form-copy-error" role="alert">{error}</p>}
        <footer className="form-copy-foot">Tab moves between controls. Escape closes this workspace. Saving creates a separate PDF.</footer>
      </>}
    </section>
  </div>, document.body)
}
