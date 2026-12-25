import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { bookmarkSectionIndices, EXTRACT_MAX_SELECTED_PAGES, parseExtractRange, type ExtractPlan, type ExtractPreview,
  type ExtractSelection, type ExtractSaved } from '../../../shared/extract-pages'
import { cropMarginsSchema, type CropMargins, type CropPageInfo,
  type CropPagePlan, type CropPagePreview } from '../../../shared/crop-page'
import type { SearchableCopyBackend, SearchableCopyPreview } from '../../../shared/searchable-copy'
import type { BinderPageOriginal } from '../edit-copy-original'

type Mode = 'extract' | 'crop' | 'searchable'
const edges = ['left', 'top', 'right', 'bottom'] as const
const emptyMargins = (): Record<(typeof edges)[number], string> =>
  ({ left: '0', top: '0', right: '0', bottom: '0' })

function message(error: unknown): string {
  if (!(error instanceof Error)) return 'The pages could not be extracted safely.'
  const cleaned = error.message.replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '').trim()
  return cleaned || 'The pages could not be extracted safely.'
}

export function ExtractPagesWorkspace({ initialMode = 'extract', binderPage = null, onClose }:
  { initialMode?: Mode; binderPage?: BinderPageOriginal | null; onClose: () => void }): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const chooser = useRef<HTMLButtonElement>(null)
  const previewRegion = useRef<HTMLElement>(null)
  const done = useRef<HTMLButtonElement>(null)
  const generation = useRef(0)
  const sourceRef = useRef<ExtractSelection | null>(null)
  const initialBinderPage = useRef(binderPage)
  // A canceled picker leaves the binder page to open after all.
  const [openAgain, setOpenAgain] = useState(0)
  const initialModeRef = useRef(initialMode)
  const closeRef = useRef<() => void>(() => {})
  const saveInFlight = useRef(false)
  const [source, setSource] = useState<ExtractSelection | null>(null)
  const [mode, setMode] = useState<Mode>(initialMode)
  const [range, setRange] = useState('')
  const [sectionId, setSectionId] = useState('')
  const [preview, setPreview] = useState<ExtractPreview | null>(null)
  const [cropPageIndex, setCropPageIndex] = useState(0)
  const [cropInfo, setCropInfo] = useState<CropPageInfo | null>(null)
  const [cropPreview, setCropPreview] = useState<CropPagePreview | null>(null)
  const [scanPageIndex, setScanPageIndex] = useState(0)
  const [scanBackend, setScanBackend] = useState<'automatic' | SearchableCopyBackend>('automatic')
  const [scanPreview, setScanPreview] = useState<SearchableCopyPreview | null>(null)
  const [selectedWord, setSelectedWord] = useState(0)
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
    try { return { indices: sectionId ? bookmarkSectionIndices(source, sectionId) : parseExtractRange(range, source.page_count), error: '' } }
    catch (cause) { return { indices: [] as number[], error: message(cause) } }
  }, [range, source, sectionId])
  const section = source?.bookmark_sections?.find(item => item.section_id === sectionId)
  const plan: ExtractPlan | null = source && parsed.indices.length
    ? { source_sha256: source.source_sha256, page_indices: parsed.indices, ...(sectionId ? { section_id: sectionId } : {}) }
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
    setScanPreview(null)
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
    if (preview || cropPreview || scanPreview) {
      previewRegion.current?.scrollIntoView({ block: 'nearest' })
      previewRegion.current?.focus({ preventScroll: true })
    }
  }, [preview, cropPreview, scanPreview])
  useEffect(() => {
    if (dialog.current && !dialog.current.contains(document.activeElement)) dialog.current.focus({ preventScroll: true })
  }, [choosing, previewing, readingCrop, saving, saved])

  useEffect(() => {
    const initial = initialBinderPage.current
    if (!initial) return
    if (!initial.available) {
      setNotice(initial.reason)
      return
    }
    const run = ++generation.current
    const startMode = initialModeRef.current
    setChoosing(true); setError(''); setNotice('')
    void (async () => {
      try {
        const selected = await window.wpt.extractPagesOpenOriginal(initial.request, startMode)
        if (run !== generation.current) {
          void window.wpt.extractPagesClose(selected.sourceId).catch(() => {})
          return
        }
        setSource(selected)
        setSectionId('')
        setRange(String(selected.pageIndex + 1))
        setPreview(null)
        setCropInfo(null)
        setCropPreview(null)
        setScanPreview(null)
        setCropPageIndex(selected.pageIndex)
        setScanPageIndex(selected.pageIndex)
        setMarginsDraft(emptyMargins())
        setSaved(null)
        if (startMode === 'crop') {
          const info = await window.wpt.cropPageInfo(selected.sourceId, selected.pageIndex)
          if (run === generation.current) setCropInfo(info)
        }
      } catch (cause) {
        if (run === generation.current) setNotice(message(cause))
      } finally {
        if (run === generation.current) setChoosing(false)
      }
    })()
  }, [openAgain])

  const choose = async (): Promise<void> => {
    if (previewing || saving) return
    const run = ++generation.current
    setChoosing(true); setError(''); setNotice('')
    try {
      const selected = await window.wpt.extractPagesOpen(mode)
      if (!selected) {
        if (!source && run === generation.current) setOpenAgain(n => n + 1)
        return
      }
      if (run !== generation.current) {
        void window.wpt.extractPagesClose(selected.sourceId).catch(() => {})
        return
      }
      setSource(selected)
      setSectionId('')
      setRange('1')
      setPreview(null)
      setCropInfo(null)
      setCropPreview(null)
      setScanPreview(null)
      setCropPageIndex(0)
      setScanPageIndex(0)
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
    setScanPreview(null)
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
    setScanPreview(null)
    setSaved(null)
    setError('')
    setNotice('')
    if (source) {
      // OCR inspection returns page labels but does not inspect the outline.
      const needsOutline = next === 'extract' && !source.bookmark_sections_status
      if (needsOutline) setChoosing(true)
      try {
        await window.wpt.extractPagesInvalidate(source.sourceId)
        if (needsOutline && run === generation.current) {
          const info = await window.wpt.extractPagesInfo(source.sourceId)
          if (run === generation.current) setSource({ ...source, ...info })
        }
      } catch (cause) { if (run === generation.current) setError(message(cause)) }
      finally { if (needsOutline && run === generation.current) setChoosing(false) }
      if (run === generation.current && next === 'crop') void inspectCropPage(source, cropPageIndex)
    }
  }

  const reviewSearchable = async (): Promise<void> => {
    if (!source || choosing || previewing || saving) return
    const run = ++generation.current
    setPreviewing(true); setScanPreview(null); setError(''); setNotice('')
    try {
      const result = await window.wpt.searchableCopyPreview(source.sourceId, scanPageIndex,
        scanBackend === 'automatic' ? undefined : scanBackend)
      if (run !== generation.current) return
      if (result.source_sha256 !== source.source_sha256 ||
          result.page_count !== source.page_count || result.page_index !== scanPageIndex ||
          result.label !== source.labels[scanPageIndex])
        throw new Error('The OCR preview no longer matches this physical page.')
      setSelectedWord(0)
      setScanPreview(result)
    } catch (cause) { if (run === generation.current) setError(message(cause)) }
    finally { if (run === generation.current) setPreviewing(false) }
  }

  const saveSearchable = async (): Promise<void> => {
    if (!source || !scanPreview || scanPreview.word_count === 0 || saving || saveInFlight.current) return
    saveInFlight.current = true
    const run = ++generation.current
    setSaving(true); setError(''); setNotice('')
    try {
      const result = await window.wpt.searchableCopySave(source.sourceId, scanPageIndex,
        scanPreview.preview_id)
      if (run === generation.current && result) setSaved(result)
      else if (run === generation.current) setNotice('Save canceled. You can save this OCR preview when ready.')
    } catch (cause) {
      if (run === generation.current) {
        const detail = message(cause)
        setError(detail)
        if (/changed|choose the saved PDF again/i.test(detail)) setScanPreview(null)
      }
    } finally {
      saveInFlight.current = false
      if (run === generation.current) setSaving(false)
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
          result.page_indices.length !== plan.page_indices.length ||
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
    <section ref={dialog} role="dialog" aria-modal="true" aria-label="PDF page copy tools"
      className="extract-pages-workspace" tabIndex={-1} onKeyDown={trapKeys}>
      <header className="extract-pages-head"><div><h2>PDF page copy tools</h2>
        <p>Choose a saved PDF and work with its physical pages.</p></div>
        <button type="button" aria-label="Close PDF page copy tools" onClick={close} disabled={saving}>Close</button></header>
      <div className="extract-pages-modes" role="group" aria-label="PDF copy operation">
        <button type="button" aria-pressed={mode === 'extract'} disabled={choosing || previewing || saving || readingCrop}
          onClick={() => void switchMode('extract')}>Extract pages</button>
        <button type="button" aria-pressed={mode === 'crop'} disabled={choosing || previewing || saving || readingCrop}
          onClick={() => void switchMode('crop')}>Crop a page</button>
        <button type="button" aria-pressed={mode === 'searchable'} disabled={choosing || previewing || saving || readingCrop}
          onClick={() => void switchMode('searchable')}>Make searchable copy</button>
      </div>
      {saved ? <div className="extract-pages-saved" role="status"><h3>{mode === 'crop' ? 'Cropped PDF saved' : mode === 'searchable' ? 'Searchable PDF saved' : 'Extracted PDF saved'}</h3>
        <p>{saved.output}</p>
        {saved.cleanupIncomplete && <p className="extract-pages-notice">The PDF was saved successfully, but its private temporary copy could not be cleaned up.</p>}
        <button ref={done} type="button" onClick={close}>Done</button></div> : <>
        <div className="extract-pages-source"><button ref={chooser} type="button" onClick={() => void choose()}
          disabled={previewing || readingCrop || saving}>{source ? 'Choose another PDF…' : 'Choose a PDF…'}</button>
          <strong>{source?.name ?? 'Select an ordinary saved PDF.'}</strong></div>
        {source && mode === 'extract' && <>
          {source.bookmark_sections_status === 'available' && <label className="extract-pages-crop-page">
            Bookmark section
            <select aria-label="Bookmark section" value={sectionId} disabled={choosing || previewing || saving}
              onChange={event => { invalidate(); setSectionId(event.target.value) }}>
              <option value="">Enter physical pages manually</option>
              {source.bookmark_sections?.map(item => {
                const tooLong = item.last_page - item.first_page + 1 > EXTRACT_MAX_SELECTED_PAGES
                return <option key={item.section_id} value={item.section_id} disabled={tooLong} dir="auto">
                  {item.ordinal}. {item.title} · pages {item.first_page}–{item.last_page}{tooLong ? ' · exceeds 100 pages' : ''}
                </option>
              })}
            </select>
          </label>}
          {source.bookmark_sections_status === 'ambiguous' && <p>Bookmark destinations do not establish complete sections. Enter the physical pages to extract.</p>}
          {!!section && <p>Section {section.ordinal} · <bdi>{section.title}</bdi> · physical pages {section.first_page}–{section.last_page}.
            {section.last_page === source.page_count && ' This final section includes all pages through the end of the PDF.'}
            {section.ordinal === 1 && section.first_page > 1 && ` The ${section.first_page - 1} preceding page(s) are excluded.`}
          </p>}
          {!section && <label className="extract-pages-range">Physical pages in output order
            <input type="text" aria-label="Physical pages in output order" value={range}
              placeholder="3, 1-2" disabled={choosing || previewing || saving}
              onChange={event => { invalidate(); setRange(event.target.value) }} />
            <small>Use commas and ascending ranges. “3, 1-2” makes output pages 3, 1, then 2.</small>
          </label>}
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
            {section && <p>Section {section.ordinal} · <bdi>{section.title}</bdi> · physical pages {section.first_page}–{section.last_page} of {source.page_count}.</p>}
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
        {source && mode === 'searchable' && <>
          <label className="extract-pages-crop-page">Physical scanned page
            <select aria-label="Physical scanned page" value={scanPageIndex}
              disabled={choosing || previewing || saving}
              onChange={event => { invalidate(); setScanPageIndex(Number(event.target.value)) }}>
              {source.labels.map((label, index) => <option key={index} value={index} dir="auto">
                Physical page {index + 1} · {label || '(blank)'}
              </option>)}
            </select>
          </label>
          <label className="extract-pages-crop-page">On-device recognition
            <select aria-label="On-device recognition" value={scanBackend}
              disabled={choosing || previewing || saving}
              onChange={event => {
                invalidate()
                setScanBackend(event.target.value as 'automatic' | SearchableCopyBackend)
              }}>
              <option value="automatic">Automatic local backend</option>
              <option value="macos-vision">macOS Vision</option>
              <option value="tesseract">Tesseract</option>
            </select>
          </label>
          <p className="extract-pages-crop-warning">OCR text is an estimate, not verified evidence. The original PDF and open binder stay unchanged.</p>
          <div className="extract-pages-actions"><button type="button" onClick={() => void reviewSearchable()}
            disabled={choosing || previewing || saving}>
            {previewing ? 'Recognizing text…' : 'Preview searchable page'}</button></div>
          {scanPreview && <section ref={previewRegion} className="extract-pages-preview searchable-copy-preview"
            role="region" aria-label="Searchable page preview" tabIndex={-1}>
            <h3>Review recognized text on physical page {scanPreview.page_index + 1}</h3>
            <p>Original label: <bdi>{scanPreview.label || '(blank)'}</bdi> · {scanPreview.word_count} word{scanPreview.word_count === 1 ? '' : 's'} · {scanPreview.backend === 'macos-vision' ? 'macOS Vision' : 'Tesseract'} on this device · {scanPreview.confidence_floor}% confidence floor</p>
            <div className="extract-pages-crop-images searchable-copy-images">
              <figure><figcaption>Original page</figcaption>
                {scanPreview.before_png && <img alt={`Original scanned physical page ${scanPreview.page_index + 1}`}
                  src={`data:image/png;base64,${scanPreview.before_png}`} />}</figure>
              <figure><figcaption>Searchable copy preview</figcaption>
                {scanPreview.after_png && <div className="searchable-copy-image-stage">
                  <img alt={`Searchable preview of physical page ${scanPreview.page_index + 1}`}
                    src={`data:image/png;base64,${scanPreview.after_png}`} />
                  {scanPreview.words[selectedWord] && <span className="searchable-copy-word-box" aria-hidden="true"
                    style={{ left: `${scanPreview.words[selectedWord].rect[0] * 100}%`,
                      top: `${scanPreview.words[selectedWord].rect[1] * 100}%`,
                      width: `${(scanPreview.words[selectedWord].rect[2] - scanPreview.words[selectedWord].rect[0]) * 100}%`,
                      height: `${(scanPreview.words[selectedWord].rect[3] - scanPreview.words[selectedWord].rect[1]) * 100}%` }} />}
                </div>}</figure>
            </div>
            {scanPreview.word_count > 0 ? <div className="searchable-copy-words" role="list" aria-label="Recognized words and locations">
              {scanPreview.words.map((word, index) => <div key={index} role="listitem">
                <button type="button" className={selectedWord === index ? 'is-selected' : ''}
                  onClick={() => setSelectedWord(index)}
                  aria-label={`Word ${index + 1} of ${scanPreview.word_count}: ${word.text}, ${Math.round(word.confidence)} percent confidence, left ${Math.round(word.rect[0] * 100)} percent, top ${Math.round(word.rect[1] * 100)} percent`}>
                  <bdi>{word.text}</bdi><span>{Math.round(word.confidence)}% confidence</span>
                  <span>Box {word.rect.map(value => value.toFixed(3)).join(', ')}</span>
                </button></div>)}</div> : <p>No words were recognized on this page. Choose another scanned page.</p>}
            <div className="extract-pages-actions"><button className="extract-pages-primary" type="button"
              onClick={() => void saveSearchable()} disabled={saving || scanPreview.word_count === 0}>
              Save searchable PDF…</button></div>
          </section>}
        </>}
        {notice && <p className="extract-pages-notice" role="status">{notice}</p>}
        {error && <p className="extract-pages-error" role="alert">{error}</p>}
        <footer>Tab moves between controls. Escape closes this workspace.</footer>
      </>}
    </section>
  </div>, document.body)
}
