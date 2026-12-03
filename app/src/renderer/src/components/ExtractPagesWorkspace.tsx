import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { parseExtractRange, type ExtractPlan, type ExtractPreview,
  type ExtractSelection, type ExtractSaved } from '../../../shared/extract-pages'

function message(error: unknown): string {
  return error instanceof Error ? error.message : 'The pages could not be extracted safely.'
}

export function ExtractPagesWorkspace({ onClose }: { onClose: () => void }): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const chooser = useRef<HTMLButtonElement>(null)
  const previewRegion = useRef<HTMLElement>(null)
  const done = useRef<HTMLButtonElement>(null)
  const generation = useRef(0)
  const sourceRef = useRef<ExtractSelection | null>(null)
  const closeRef = useRef<() => void>(() => {})
  const saveInFlight = useRef(false)
  const [source, setSource] = useState<ExtractSelection | null>(null)
  const [range, setRange] = useState('')
  const [preview, setPreview] = useState<ExtractPreview | null>(null)
  const [saved, setSaved] = useState<ExtractSaved | null>(null)
  const [choosing, setChoosing] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  sourceRef.current = source

  const parsed = useMemo(() => {
    if (!source) return { indices: [] as number[], error: '' }
    try { return { indices: parseExtractRange(range, source.page_count), error: '' } }
    catch (cause) { return { indices: [] as number[], error: message(cause) } }
  }, [range, source])
  const plan: ExtractPlan | null = source && parsed.indices.length
    ? { source_sha256: source.source_sha256, page_indices: parsed.indices }
    : null

  const invalidate = (): void => {
    ++generation.current
    if (sourceRef.current) void window.wpt.extractPagesInvalidate(sourceRef.current.sourceId).catch(() => {})
    setPreview(null)
    setPreviewing(false)
    setError('')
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
      if (sourceRef.current) void window.wpt.extractPagesClose(sourceRef.current.sourceId).catch(() => {})
      if (background) background.inert = false
      if (prior?.isConnected) prior.focus()
    }
  }, [])

  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.isComposing) return
      if (event.key === 'Escape') {
        event.preventDefault(); event.stopPropagation(); closeRef.current()
      } else if (event.key === 'Tab' && dialog.current && !dialog.current.contains(document.activeElement)) {
        event.preventDefault()
        const controls = [...dialog.current.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled)')]
          .filter(item => item.offsetParent !== null)
        ;(event.shiftKey ? controls.at(-1) : controls[0])?.focus()
      }
    }
    document.addEventListener('keydown', onKey, true)
    return () => document.removeEventListener('keydown', onKey, true)
  }, [])
  useEffect(() => { if (saved) done.current?.focus() }, [saved])
  useEffect(() => {
    if (preview) { previewRegion.current?.scrollIntoView({ block: 'nearest' }); previewRegion.current?.focus({ preventScroll: true }) }
  }, [preview])
  useEffect(() => {
    if (dialog.current && !dialog.current.contains(document.activeElement)) dialog.current.focus({ preventScroll: true })
  }, [choosing, previewing, saving, saved])

  const choose = async (): Promise<void> => {
    if (choosing || previewing || saving) return
    const run = ++generation.current
    setChoosing(true); setError(''); setNotice('')
    try {
      const selected = await window.wpt.extractPagesOpen()
      if (run !== generation.current || !selected) return
      setSource(selected)
      setRange('1')
      setPreview(null)
      setSaved(null)
    } catch (cause) { if (run === generation.current) setError(message(cause)) }
    finally { if (run === generation.current) setChoosing(false) }
  }

  const review = async (): Promise<void> => {
    if (!source || !plan || choosing || previewing || saving) return
    const run = ++generation.current
    setPreviewing(true); setPreview(null); setError(''); setNotice('')
    try {
      const result = await window.wpt.extractPagesPreview(source.sourceId, plan)
      if (run !== generation.current) return
      if (result.source_sha256 !== plan.source_sha256 ||
          result.page_indices.some((index, position) => index !== plan.page_indices[position]))
        throw new Error('The extraction preview no longer matches this page order.')
      setPreview(result)
    } catch (cause) { if (run === generation.current) setError(message(cause)) }
    finally { if (run === generation.current) setPreviewing(false) }
  }

  const save = async (): Promise<void> => {
    if (!source || !plan || !preview || saving || saveInFlight.current) return
    saveInFlight.current = true
    const run = ++generation.current
    setSaving(true); setError(''); setNotice('')
    try {
      const result = await window.wpt.extractPagesSave(source.sourceId, plan, preview.preview_id)
      if (run === generation.current && result) setSaved(result)
      else if (run === generation.current) setNotice('Save canceled. You can save this preview when ready.')
    } catch (cause) {
      if (run === generation.current) {
        const detail = message(cause)
        setError(detail)
        if (/changed|choose the saved PDF again/i.test(detail)) setPreview(null)
      }
    } finally {
      saveInFlight.current = false
      if (run === generation.current) setSaving(false)
    }
  }

  const trapKeys = (event: React.KeyboardEvent): void => {
    event.stopPropagation()
    if (event.key !== 'Tab') return
    const controls = [...(dialog.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled)') ?? [])]
      .filter(item => item.offsetParent !== null)
    if (!controls.length) return
    if (document.activeElement === dialog.current) {
      event.preventDefault(); (event.shiftKey ? controls.at(-1) : controls[0])?.focus()
    } else if (event.shiftKey && document.activeElement === controls[0]) {
      event.preventDefault(); controls.at(-1)?.focus()
    } else if (!event.shiftKey && document.activeElement === controls.at(-1)) {
      event.preventDefault(); controls[0].focus()
    }
  }

  return createPortal(<div className="extract-pages-backdrop">
    <section ref={dialog} role="dialog" aria-modal="true" aria-label="Extract pages to a new PDF"
      className="extract-pages-workspace" tabIndex={-1} onKeyDown={trapKeys}>
      <header className="extract-pages-head"><div><h2>Extract pages</h2>
        <p>Choose a saved PDF and the physical pages to copy.</p></div>
        <button type="button" aria-label="Close Extract pages" onClick={close} disabled={saving}>Close</button></header>
      {saved ? <div className="extract-pages-saved" role="status"><h3>Extracted PDF saved</h3>
        <p>{saved.output}</p>
        {saved.cleanupIncomplete && <p className="extract-pages-notice">The PDF was saved successfully, but its private temporary copy could not be cleaned up.</p>}
        <button ref={done} type="button" onClick={close}>Done</button></div> : <>
        <div className="extract-pages-source"><button ref={chooser} type="button" onClick={() => void choose()}
          disabled={choosing || previewing || saving}>{source ? 'Choose another PDF…' : 'Choose a PDF…'}</button>
          <strong>{source?.name ?? 'Select an ordinary saved PDF.'}</strong></div>
        {source && <>
          <label className="extract-pages-range">Physical pages in output order
            <input type="text" aria-label="Physical pages in output order" value={range}
              placeholder="3, 1-2" disabled={choosing || previewing || saving}
              onChange={event => { invalidate(); setRange(event.target.value) }} />
            <small>Use commas and ascending ranges. “3, 1-2” makes output pages 3, 1, then 2.</small>
          </label>
          {parsed.error && <p className="extract-pages-input-error" role="status">{parsed.error}</p>}
          {plan && <section className="extract-pages-list" aria-label="Selected pages in output order">
            <h3>{plan.page_indices.length} page{plan.page_indices.length === 1 ? '' : 's'} in the new PDF</h3>
            <ol>{plan.page_indices.map((index, position) => <li key={position}>
              <strong>Output page {position + 1}</strong><span>Physical page {index + 1}</span>
              <span>Original label: <bdi>{source.labels[index] === '' ? '(blank)' : source.labels[index]}</bdi></span>
            </li>)}</ol></section>}
          <div className="extract-pages-actions"><button type="button" onClick={() => void review()}
            disabled={!plan || choosing || previewing || saving}>
            {previewing ? 'Previewing…' : 'Preview extracted pages'}</button></div>
          {preview && <section ref={previewRegion} className="extract-pages-preview" role="region"
            aria-label="Extraction preview" tabIndex={-1}>
            <h3>Review before saving</h3>
            <p>{preview.page_indices.length} pages will be copied in the order shown above.</p>
            <p>{preview.omitted_bookmarks} bookmark{preview.omitted_bookmarks === 1 ? '' : 's'} and {preview.omitted_links} link{preview.omitted_links === 1 ? '' : 's'} will be omitted from the new PDF.</p>
            <div className="extract-pages-actions"><button className="extract-pages-primary" type="button"
              onClick={() => void save()} disabled={saving}>Save extracted PDF…</button></div>
          </section>}
        </>}
        {notice && <p className="extract-pages-notice" role="status">{notice}</p>}
        {error && <p className="extract-pages-error" role="alert">{error}</p>}
        <footer>Tab moves between controls. Escape closes this workspace.</footer>
      </>}
    </section>
  </div>, document.body)
}
