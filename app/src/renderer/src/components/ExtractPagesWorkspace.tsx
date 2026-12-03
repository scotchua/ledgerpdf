import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { parseExtractRange, type ExtractPlan, type ExtractPreview,
  type ExtractSelection, type ExtractSaved } from '../../../shared/extract-pages'
import { cropMarginsSchema, type CropMargins, type CropPageInfo,
  type CropPagePlan, type CropPagePreview } from '../../../shared/crop-page'

type Mode = 'extract' | 'crop'
const edges = ['left', 'top', 'right', 'bottom'] as const
const emptyMargins = (): Record<(typeof edges)[number], string> =>
  ({ left: '0', top: '0', right: '0', bottom: '0' })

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
  const [mode, setMode] = useState<Mode>('extract')
  const [range, setRange] = useState('')
  const [preview, setPreview] = useState<ExtractPreview | null>(null)
  const [cropPageIndex, setCropPageIndex] = useState(0)
  const [cropInfo, setCropInfo] = useState<CropPageInfo | null>(null)
  const [cropPreview, setCropPreview] = useState<CropPagePreview | null>(null)
  const [marginsDraft, setMarginsDraft] = useState(emptyMargins)
  const [readingCrop, setReadingCrop] = useState(false)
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
  const cropPlan = useMemo((): { plan: CropPagePlan | null; error: string } => {
    if (!source || !cropInfo) return { plan: null, error: '' }
    if (edges.some(edge => !/^\d+(?:\.\d{1,3})?$/.test(marginsDraft[edge].trim())))
      return { plan: null, error: 'Enter nonnegative margins with up to three decimal places.' }
    const margins = Object.fromEntries(edges.map(edge => [edge, Number(marginsDraft[edge])])) as CropMargins
    if (!cropMarginsSchema.safeParse(margins).success)
      return { plan: null, error: 'Enter at least one positive margin, no greater than 20,000 points.' }
    if (cropInfo.display_size[0] - margins.left - margins.right < 1 ||
        cropInfo.display_size[1] - margins.top - margins.bottom < 1)
      return { plan: null, error: 'Leave at least one visible point in both directions.' }
    return { plan: { source_sha256: source.source_sha256, page_index: cropInfo.page_index,
      margins }, error: '' }
  }, [source, cropInfo, marginsDraft])

  const invalidate = (): void => {
    ++generation.current
    if (sourceRef.current) void window.wpt.extractPagesInvalidate(sourceRef.current.sourceId).catch(() => {})
    setPreview(null)
    setCropPreview(null)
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
        const controls = [...dialog.current.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled)')]
          .filter(item => item.offsetParent !== null)
        ;(event.shiftKey ? controls.at(-1) : controls[0])?.focus()
      }
    }
    document.addEventListener('keydown', onKey, true)
    return () => document.removeEventListener('keydown', onKey, true)
  }, [])
  useEffect(() => { if (saved) done.current?.focus() }, [saved])
  useEffect(() => {
    if (preview || cropPreview) {
      previewRegion.current?.scrollIntoView({ block: 'nearest' })
      previewRegion.current?.focus({ preventScroll: true })
    }
  }, [preview, cropPreview])
  useEffect(() => {
    if (dialog.current && !dialog.current.contains(document.activeElement)) dialog.current.focus({ preventScroll: true })
  }, [choosing, previewing, readingCrop, saving, saved])

  const choose = async (): Promise<void> => {
    if (choosing || previewing || saving) return
    const run = ++generation.current
    setChoosing(true); setError(''); setNotice('')
    try {
      const selected = await window.wpt.extractPagesOpen(mode)
      if (run !== generation.current || !selected) return
      setSource(selected)
      setRange('1')
      setPreview(null)
      setCropInfo(null)
      setCropPreview(null)
      setCropPageIndex(0)
      setMarginsDraft(emptyMargins())
      setSaved(null)
      if (mode === 'crop') {
        const info = await window.wpt.cropPageInfo(selected.sourceId, 0)
        if (run === generation.current) setCropInfo(info)
      }
    } catch (cause) { if (run === generation.current) setError(message(cause)) }
    finally { if (run === generation.current) setChoosing(false) }
  }

  const inspectCropPage = async (selected: ExtractSelection, index: number): Promise<void> => {
    const run = ++generation.current
    setCropPageIndex(index)
    setCropInfo(null)
    setCropPreview(null)
    setReadingCrop(true)
    setError('')
    setNotice('')
    try {
      const info = await window.wpt.cropPageInfo(selected.sourceId, index)
      if (run === generation.current && info.source_sha256 === selected.source_sha256 &&
          info.page_index === index) setCropInfo(info)
    } catch (cause) { if (run === generation.current) setError(message(cause)) }
    finally { if (run === generation.current) setReadingCrop(false) }
  }

  const switchMode = async (next: Mode): Promise<void> => {
    if (next === mode || choosing || previewing || saving || readingCrop) return
    const run = ++generation.current
    setMode(next)
    setPreview(null)
    setCropInfo(null)
    setCropPreview(null)
    setSaved(null)
    setError('')
    setNotice('')
    if (source) {
      try { await window.wpt.extractPagesInvalidate(source.sourceId) }
      catch (cause) { if (run === generation.current) setError(message(cause)) }
      if (run === generation.current && next === 'crop') void inspectCropPage(source, cropPageIndex)
    }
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

  const reviewCrop = async (): Promise<void> => {
    if (!source || !cropPlan.plan || choosing || readingCrop || previewing || saving) return
    const run = ++generation.current
    setPreviewing(true); setCropPreview(null); setError(''); setNotice('')
    try {
      const result = await window.wpt.cropPagePreview(source.sourceId, cropPlan.plan)
      if (run !== generation.current) return
      if (result.source_sha256 !== cropPlan.plan.source_sha256 ||
          result.page_index !== cropPlan.plan.page_index ||
          edges.some(edge => result.margins[edge] !== cropPlan.plan?.margins[edge]))
        throw new Error('The crop preview no longer matches these margins.')
      setCropPreview(result)
    } catch (cause) { if (run === generation.current) setError(message(cause)) }
    finally { if (run === generation.current) setPreviewing(false) }
  }

  const saveCrop = async (): Promise<void> => {
    if (!source || !cropPlan.plan || !cropPreview || saving || saveInFlight.current) return
    saveInFlight.current = true
    const run = ++generation.current
    setSaving(true); setError(''); setNotice('')
    try {
      const result = await window.wpt.cropPageSave(source.sourceId, cropPlan.plan, cropPreview.preview_id)
      if (run === generation.current && result) setSaved(result)
      else if (run === generation.current) setNotice('Save canceled. You can save this crop when ready.')
    } catch (cause) {
      if (run === generation.current) {
        const detail = message(cause)
        setError(detail)
        if (/changed|choose the saved PDF again/i.test(detail)) setCropPreview(null)
      }
    } finally {
      saveInFlight.current = false
      if (run === generation.current) setSaving(false)
    }
  }

  const trapKeys = (event: React.KeyboardEvent): void => {
    event.stopPropagation()
    if (event.key !== 'Tab') return
    const controls = [...(dialog.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled)') ?? [])]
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
    <section ref={dialog} role="dialog" aria-modal="true" aria-label="Extract or crop pages"
      className="extract-pages-workspace" tabIndex={-1} onKeyDown={trapKeys}>
      <header className="extract-pages-head"><div><h2>Extract or crop pages</h2>
        <p>Choose a saved PDF and work with its physical pages.</p></div>
        <button type="button" aria-label="Close Extract or crop pages" onClick={close} disabled={saving}>Close</button></header>
      <div className="extract-pages-modes" role="group" aria-label="PDF copy operation">
        <button type="button" aria-pressed={mode === 'extract'} disabled={choosing || previewing || saving || readingCrop}
          onClick={() => void switchMode('extract')}>Extract pages</button>
        <button type="button" aria-pressed={mode === 'crop'} disabled={choosing || previewing || saving || readingCrop}
          onClick={() => void switchMode('crop')}>Crop a page</button>
      </div>
      {saved ? <div className="extract-pages-saved" role="status"><h3>{mode === 'crop' ? 'Cropped PDF saved' : 'Extracted PDF saved'}</h3>
        <p>{saved.output}</p>
        {saved.cleanupIncomplete && <p className="extract-pages-notice">The PDF was saved successfully, but its private temporary copy could not be cleaned up.</p>}
        <button ref={done} type="button" onClick={close}>Done</button></div> : <>
        <div className="extract-pages-source"><button ref={chooser} type="button" onClick={() => void choose()}
          disabled={choosing || previewing || readingCrop || saving}>{source ? 'Choose another PDF…' : 'Choose a PDF…'}</button>
          <strong>{source?.name ?? 'Select an ordinary saved PDF.'}</strong></div>
        {source && mode === 'extract' && <>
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
        {source && mode === 'crop' && <>
          <label className="extract-pages-crop-page">Physical page to crop
            <select aria-label="Physical page to crop" value={cropPageIndex}
              disabled={choosing || previewing || readingCrop || saving}
              onChange={event => void inspectCropPage(source, Number(event.target.value))}>
              {source.labels.map((label, index) => <option key={index} value={index} dir="auto">
                Physical page {index + 1} · {label || '(blank)'}
              </option>)}
            </select>
          </label>
          {readingCrop && <p role="status">Reading the selected page…</p>}
          {!readingCrop && !cropInfo && <div className="extract-pages-actions">
            <button type="button" onClick={() => void inspectCropPage(source, cropPageIndex)}
              disabled={choosing || previewing || saving}>Retry reading physical page {cropPageIndex + 1}</button>
          </div>}
          {cropInfo && <>
            <p className="extract-pages-crop-identity">Physical page {cropInfo.page_index + 1} of {cropInfo.page_count}
              {' · '}Original label: <bdi>{cropInfo.label || '(blank)'}</bdi>
              {' · '}Visible size {cropInfo.display_size[0]} × {cropInfo.display_size[1]} pt
              {' · '}Rotation {cropInfo.rotation}°</p>
            <div className="extract-pages-crop-margins" role="group" aria-label="Crop margins in display points">
              {edges.map(edge => <label key={edge}>{edge[0].toUpperCase() + edge.slice(1)} margin (pt)
                <input type="text" inputMode="decimal" aria-label={`${edge} crop margin in points`}
                  value={marginsDraft[edge]} disabled={choosing || previewing || saving}
                  onChange={event => {
                    invalidate()
                    setMarginsDraft(previous => ({ ...previous, [edge]: event.target.value }))
                  }} />
              </label>)}
            </div>
            {cropPlan.error && <p className="extract-pages-input-error" role="status">{cropPlan.error}</p>}
            <p className="extract-pages-crop-warning">Content outside the crop remains in the PDF. Cropping is not redaction.</p>
            <div className="extract-pages-actions"><button type="button" onClick={() => void reviewCrop()}
              disabled={!cropPlan.plan || choosing || readingCrop || previewing || saving}>
              {previewing ? 'Previewing…' : 'Preview cropped page'}</button></div>
            <section className="extract-pages-crop-images" aria-label="Crop page images">
              <figure><figcaption>Source page</figcaption>
                {cropInfo.before_png && <img alt={`Original physical page ${cropInfo.page_index + 1}`}
                  src={`data:image/png;base64,${cropInfo.before_png}`} />}</figure>
              {cropPreview && <figure><figcaption>After crop · {cropPreview.new_display_size[0]} × {cropPreview.new_display_size[1]} pt</figcaption>
                {cropPreview.after_png && <img alt={`Preview of cropped physical page ${cropPreview.page_index + 1}`}
                  src={`data:image/png;base64,${cropPreview.after_png}`} />}</figure>}
            </section>
            {cropPreview && <section ref={previewRegion} className="extract-pages-preview" role="region"
              aria-label="Crop preview" tabIndex={-1}>
              <h3>Review the cropped page</h3>
              <p>Only physical page {cropPreview.page_index + 1} changes its visible area. Other pages remain in this copy.</p>
              <div className="extract-pages-actions"><button className="extract-pages-primary" type="button"
                onClick={() => void saveCrop()} disabled={saving}>Save cropped PDF…</button></div>
            </section>}
          </>}
        </>}
        {notice && <p className="extract-pages-notice" role="status">{notice}</p>}
        {error && <p className="extract-pages-error" role="alert">{error}</p>}
        <footer>Tab moves between controls. Escape closes this workspace.</footer>
      </>}
    </section>
  </div>, document.body)
}
