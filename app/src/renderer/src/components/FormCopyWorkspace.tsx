import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { FORM_TEXT_LIMIT } from '../../../shared/form-copy'
import type { FormCopyChange, FormCopyField, FormCopyFields, FormCopyPreview,
  FormCopySelection } from '../../../shared/form-copy'

function imageUrl(png: string): string { return `data:image/png;base64,${png}` }
function message(error: unknown): string {
  return error instanceof Error ? error.message : 'This form could not be read. Choose the PDF again.'
}
function location(rect: FormCopyField['rect']): string {
  return `${Math.round(rect[0] * 100)}% from left, ${Math.round(rect[1] * 100)}% from top`
}
function shown(value: string | boolean): string { return typeof value === 'boolean' ? value ? 'Checked' : 'Unchecked' : value || '(blank)' }

export function FormCopyWorkspace({ onClose }: { onClose: () => void }): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const chooser = useRef<HTMLButtonElement>(null)
  const editor = useRef<HTMLInputElement>(null)
  const previewSection = useRef<HTMLElement>(null)
  const doneButton = useRef<HTMLButtonElement>(null)
  const closeRef = useRef<() => void>(() => {})
  const generation = useRef(0)
  const sourceHash = useRef<string | null>(null)
  const sourceRef = useRef<FormCopySelection | null>(null)
  const saveInFlight = useRef(false)
  const [source, setSource] = useState<FormCopySelection | null>(null)
  const [pageIndex, setPageIndex] = useState(0)
  const [pageDraft, setPageDraft] = useState('1')
  const [pageCount, setPageCount] = useState<number | null>(null)
  const [listing, setListing] = useState<FormCopyFields | null>(null)
  const [fieldId, setFieldId] = useState<string | null>(null)
  const [value, setValue] = useState<string | boolean>('')
  const [preview, setPreview] = useState<FormCopyPreview | null>(null)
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
  const request: FormCopyChange | null = source && current && selected && value !== selected.value
    ? { page_index: pageIndex, source_sha256: current.source_sha256, field_id: selected.id, value }
    : null
  const working = choosing || loading || saving

  const invalidate = (): void => {
    ++generation.current
    if (sourceRef.current) void window.wpt.formCopyInvalidate(sourceRef.current.sourceId).catch(() => {})
    setPreview(null)
    setPreviewing(false)
    setError('')
    setAmbiguous([])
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
    } catch (reason) { if (run === generation.current) setError(message(reason)) }
    finally { if (run === generation.current) setChoosing(false) }
  }

  const changePage = (next: number): void => {
    if (working || pageCount === null || next < 0 || next >= pageCount || next === pageIndex) return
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

  const select = (field: FormCopyField): void => {
    if (working) return
    invalidate()
    setFieldId(field.id)
    setValue(field.value)
    requestAnimationFrame(() => editor.current?.focus())
  }

  const selectFromPage = (event: React.MouseEvent<HTMLDivElement>): void => {
    if (!current?.page_png || working) return
    const image = event.currentTarget.querySelector('img')
    if (!image) return
    const box = image.getBoundingClientRect()
    const x = (event.clientX - box.left) / box.width, y = (event.clientY - box.top) / box.height
    if (x < 0 || y < 0 || x > 1 || y > 1) return
    const hits = current.fields.filter((field) => {
      const [left, top, width, height] = field.rect
      return x >= left && x <= left + width && y >= top && y <= top + height
    })
    if (hits.length === 1) select(hits[0])
    else if (hits.length > 1) {
      invalidate()
      setAmbiguous(hits.map((field) => field.id))
      const first = [...(dialog.current?.querySelectorAll<HTMLButtonElement>('.form-copy-field-list button') ?? [])]
        .find((item) => item.dataset.fieldId === hits[0].id)
      first?.focus()
    }
  }

  const makePreview = async (): Promise<void> => {
    if (!source || !request || working || previewing) return
    const snapshot = request
    const run = ++generation.current
    setPreviewing(true)
    setError('')
    setPreview(null)
    try {
      const result = await window.wpt.formCopyPreview(source.sourceId, snapshot)
      if (run !== generation.current) return
      if (result.source_sha256 !== snapshot.source_sha256 || result.page_index !== snapshot.page_index ||
          result.field_id !== snapshot.field_id || result.after !== snapshot.value)
        throw new Error('The preview no longer matches this field. Preview it again.')
      setPreview(result)
    } catch (reason) { if (run === generation.current) setError(message(reason)) }
    finally { if (run === generation.current) setPreviewing(false) }
  }

  const save = async (): Promise<void> => {
    if (!source || !request || !preview || working || saveInFlight.current) return
    saveInFlight.current = true
    const snapshot = request
    const run = ++generation.current
    setSaving(true)
    setError('')
    try {
      const result = await window.wpt.formCopySave(source.sourceId, snapshot, preview.preview_id)
      if (run === generation.current && result) setSaved(result.output)
      else if (run === generation.current) setPreview(null)
    } catch (reason) {
      if (run === generation.current) { setError(message(reason)); setPreview(null) }
    }
    finally {
      saveInFlight.current = false
      if (run === generation.current) setSaving(false)
    }
  }

  const trapKeys = (event: React.KeyboardEvent): void => {
    event.stopPropagation()
    if (event.key !== 'Tab') return
    const controls = [...(dialog.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled)') ?? [])]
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
          {loading && <p role="status">Reading native fields on page {pageIndex + 1}…</p>}
          {current && <div className="form-copy-content">
            <div className={`form-copy-page${current.page_png ? ' is-pickable' : ''}`}
              aria-label={`PDF page ${pageIndex + 1} field positions`} onClick={selectFromPage}>
              {current.page_png ? <img src={imageUrl(current.page_png)} alt={`PDF page ${pageIndex + 1}; select a field from the list or tap its box`} />
                : <p>Page image unavailable. Choose a named field from the list.</p>}
              {current.page_png && current.fields.map((field) => <span key={field.id}
                className={`form-copy-field-box${field.id === fieldId ? ' is-selected' : ''}`}
                data-field-id={field.id} style={{ left: `${field.rect[0] * 100}%`, top: `${field.rect[1] * 100}%`,
                  width: `${field.rect[2] * 100}%`, height: `${field.rect[3] * 100}%` }} />)}
            </div>
            <div className="form-copy-detail">
              <h3>Fields on page {pageIndex + 1}</h3>
              <p>Select one named native field to fill in the new copy.</p>
              {ambiguous.length > 0 && <p className="form-copy-ambiguity" role="status">Several fields overlap here. Choose the exact field from the list.</p>}
              <div className="form-copy-field-list" aria-label="Native PDF form fields">
                {current.fields.length ? current.fields.map((field, index) => <button key={field.id} type="button"
                  className={field.id === fieldId ? 'is-selected' : ambiguous.includes(field.id) ? 'is-nearby' : ''}
                  data-field-id={field.id} aria-pressed={field.id === fieldId}
                  aria-label={`Field ${index + 1}: ${field.label}, ${field.kind === 'text' ? 'text' : 'checkbox'}, ${shown(field.value)}, ${location(field.rect)}`}
                  disabled={working} onClick={() => select(field)}>
                  <strong>{field.label}</strong><small>{field.kind === 'text' ? 'Text' : 'Checkbox'} · {shown(field.value)} · {location(field.rect)}</small>
                </button>) : <p>No supported native fields on this page.</p>}
              </div>
              <p className="form-copy-count">{current.fields.length} of {current.field_count} supported field{current.field_count === 1 ? '' : 's'} shown.</p>
              {selected && <div className="form-copy-editor">
                <h3>{selected.label}</h3>
                {selected.kind === 'text' ? <label>New text
                  <input ref={editor} type="text" aria-label="New text" maxLength={FORM_TEXT_LIMIT} value={typeof value === 'string' ? value : ''}
                    onChange={(event) => { invalidate(); setValue(event.target.value) }} disabled={working} />
                  <small>Use single-line standard keyboard characters; the text must fit in this field.</small>
                </label> : <label className="form-copy-checkbox">New checkbox value
                  <input ref={editor} type="checkbox" aria-label="New checkbox value" checked={value === true} disabled={working}
                    onChange={(event) => { invalidate(); setValue(event.target.checked) }} />
                  <span>{value === true ? 'Checked' : 'Unchecked'}</span>
                </label>}
                <div className="form-copy-actions">
                  <button type="button" onClick={() => { invalidate(); setFieldId(null) }} disabled={working}>Back to fields</button>
                  <button type="button" onClick={() => void makePreview()} disabled={!request || working || previewing}>
                    {previewing ? 'Previewing…' : 'Preview filled form'}</button>
                </div>
              </div>}
            </div>
          </div>}
          {preview && request && <section ref={previewSection} className="form-copy-preview" role="region" aria-label="Filled form preview" tabIndex={-1}>
            <h3>Preview before saving</h3>
            <p>Page {pageIndex + 1} · {selected?.label} · {location(preview.rect)}</p>
            <div className="form-copy-values"><p><strong>Before</strong> {shown(preview.before)}</p>
              <p><strong>After</strong> {shown(preview.after)}</p></div>
            <div className="form-copy-images">
              {preview.before_png && <figure><img src={imageUrl(preview.before_png)} alt="Form page before filling" /><figcaption>Before</figcaption></figure>}
              {preview.after_png && <figure><img src={imageUrl(preview.after_png)} alt="Form page after filling" /><figcaption>After</figcaption></figure>}
            </div>
            <div className="form-copy-actions">
              <button type="button" onClick={invalidate} disabled={working}>Change value</button>
              <button type="button" className="form-copy-primary" onClick={() => void save()} disabled={working}>Save filled copy…</button>
            </div>
          </section>}
        </>}
        {error && <p className="form-copy-error" role="alert">{error}</p>}
        <footer className="form-copy-foot">Tab moves between controls. Escape closes this workspace. Saving creates a separate PDF.</footer>
      </>}
    </section>
  </div>, document.body)
}
