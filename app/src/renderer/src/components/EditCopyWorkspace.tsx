import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import type { EditCopyEdit, EditCopyPreview, EditCopyTargets } from '../../../shared/edit-copy'

type Source = { sourceId: string; name: string }
type Target = EditCopyTargets['targets'][number]

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : 'The PDF could not be read. Choose it again.'
}

function imageUrl(base64: string): string {
  return `data:image/png;base64,${base64}`
}

function position(rect: [number, number, number, number]): string {
  return `${Math.round(rect[0] * 100)}% from left, ${Math.round(rect[1] * 100)}% from top`
}

function targetLabel(target: Target): string {
  return `${target.text}, ${position(target.rect)}${target.row && target.row !== target.text ? `, ${target.row}` : ''}`
}

/** Resolve a touch against actual ink first, then an invisible 44px minimum area. */
function targetAtPoint(targets: Target[], x: number, y: number, width: number, height: number):
  { target?: Target; nearby?: Target[] } {
  const measured = targets.map((target) => {
    const [left, top, right, bottom] = target.rect
    const x1 = left * width, y1 = top * height, x2 = right * width, y2 = bottom * height
    const cx = (x1 + x2) / 2, cy = (y1 + y2) / 2
    const distance = Math.hypot(Math.max(x1 - x, 0, x - x2), Math.max(y1 - y, 0, y - y2))
    const exact = x >= x1 && x <= x2 && y >= y1 && y <= y2
    const expanded = Math.abs(x - cx) <= Math.max(22, (x2 - x1) / 2) &&
      Math.abs(y - cy) <= Math.max(22, (y2 - y1) / 2)
    return { target, distance, exact, expanded }
  })
  const exact = measured.filter((item) => item.exact)
  if (exact.length === 1) return { target: exact[0].target }
  if (exact.length > 1) return { nearby: exact.map((item) => item.target) }
  const nearby = measured.filter((item) => item.expanded).sort((a, b) => a.distance - b.distance)
  if (!nearby.length) return {}
  if (nearby.length === 1 || nearby[1].distance - nearby[0].distance > 3)
    return { target: nearby[0].target }
  return { nearby: nearby.filter((item) => item.distance - nearby[0].distance <= 3).map((item) => item.target) }
}

export function EditCopyWorkspace({ onClose }: { onClose: () => void }): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const closeRef = useRef<() => void>(() => {})
  const chooseButton = useRef<HTMLButtonElement>(null)
  const replacementInput = useRef<HTMLInputElement>(null)
  const pageImage = useRef<HTMLImageElement>(null)
  const restoreButton = useRef<HTMLButtonElement>(null)
  const doneButton = useRef<HTMLButtonElement>(null)
  const previewSection = useRef<HTMLElement>(null)
  const generation = useRef(0)
  const expectedSha = useRef<string | null>(null)
  const [source, setSource] = useState<Source | null>(null)
  const [pageIndex, setPageIndex] = useState(0)
  const [pageDraft, setPageDraft] = useState('1')
  const [targets, setTargets] = useState<EditCopyTargets | null>(null)
  const [documentInfo, setDocumentInfo] = useState<Pick<EditCopyTargets, 'sha256' | 'pageCount' | 'parentSha256'> | null>(null)
  const [targetId, setTargetId] = useState<string | null>(null)
  const [nearbyIds, setNearbyIds] = useState<string[]>([])
  const [replacement, setReplacement] = useState('')
  const [preview, setPreview] = useState<EditCopyPreview | null>(null)
  const [loading, setLoading] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [choosing, setChoosing] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [restoring, setRestoring] = useState(false)
  const [restoreConfirm, setRestoreConfirm] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState<{ output: string; outputSha256: string; kind: 'edit' | 'restore' } | null>(null)

  const selected = targets?.targets.find((item) => item.id === targetId) ?? null
  const validTargets = targets?.pageIndex === pageIndex ? targets : null
  // Preview is cancellable: changing the page, run, or replacement invalidates
  // its token and the late response is discarded. File dialogs/save stay locked.
  const working = choosing || loading || loadingMore || saving || restoring

  useEffect(() => {
    const prior = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const background = document.querySelector<HTMLElement>('.app')
    if (background) background.inert = true
    chooseButton.current?.focus()
    return () => {
      ++generation.current
      if (background) background.inert = false
      if (prior?.isConnected) prior.focus()
    }
  }, [])
  useEffect(() => {
    const onDocumentKey = (event: KeyboardEvent): void => {
      if (event.isComposing) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        closeRef.current()
      } else if (event.key === 'Tab' && dialog.current && !dialog.current.contains(document.activeElement)) {
        event.preventDefault()
        const controls = [...dialog.current.querySelectorAll<HTMLElement>(
          'button:not(:disabled), input:not(:disabled), textarea:not(:disabled), [tabindex="0"]'
        )].filter((item) => item.offsetParent !== null)
        ;(event.shiftKey ? controls.at(-1) : controls[0])?.focus()
      }
    }
    document.addEventListener('keydown', onDocumentKey, true)
    return () => document.removeEventListener('keydown', onDocumentKey, true)
  }, [])
  useEffect(() => { if (saved) doneButton.current?.focus() }, [saved])
  useEffect(() => { if (restoreConfirm) restoreButton.current?.focus() }, [restoreConfirm])
  useEffect(() => {
    if (!preview) return
    previewSection.current?.scrollIntoView({ block: 'start', behavior: 'auto' })
    previewSection.current?.focus({ preventScroll: true })
  }, [preview])
  useEffect(() => {
    if (dialog.current && !dialog.current.contains(document.activeElement))
      dialog.current.focus({ preventScroll: true })
  }, [choosing, loading, loadingMore, previewing, saving, restoring, targets, saved])

  useEffect(() => {
    if (!source) return
    const run = ++generation.current
    setLoading(true)
    setError('')
    setTargets(null)
    setPreview(null)
    void window.wpt.editCopyTargets(source.sourceId, pageIndex, expectedSha.current ?? undefined)
      .then((result) => {
        if (run !== generation.current) return
        if (expectedSha.current && result.sha256 !== expectedSha.current) throw new Error('The PDF changed. Choose it again.')
        expectedSha.current = result.sha256
        setDocumentInfo({ sha256: result.sha256, pageCount: result.pageCount, parentSha256: result.parentSha256 })
        setTargets(result)
        setPageDraft(String(pageIndex + 1))
      })
      .catch((reason: unknown) => {
        if (run !== generation.current) return
        setError(errorText(reason))
      })
      .finally(() => { if (run === generation.current) setLoading(false) })
    return () => { ++generation.current }
  }, [source, pageIndex])

  const invalidate = (): void => {
    ++generation.current
    setPreviewing(false)
    setPreview(null)
    setError('')
    setNearbyIds([])
  }

  const close = (): void => {
    if (saving || restoring) return
    ++generation.current
    onClose()
  }
  closeRef.current = close

  const choose = async (): Promise<void> => {
    if (working) return
    invalidate()
    const run = ++generation.current
    setChoosing(true)
    setError('')
    try {
      const chosen = await window.wpt.editCopyOpen()
      if (run !== generation.current || !chosen) return
      expectedSha.current = null
      setSource(chosen)
      setPageIndex(0)
      setPageDraft('1')
      setTargets(null)
      setDocumentInfo(null)
      setTargetId(null)
      setReplacement('')
      setPreview(null)
      setRestoreConfirm(false)
      setSaved(null)
    } catch (reason) {
      if (run === generation.current) setError(errorText(reason))
    } finally {
      if (run === generation.current) setChoosing(false)
    }
  }

  const changePage = (next: number): void => {
    if (!documentInfo || working || next < 0 || next >= documentInfo.pageCount || next === pageIndex) return
    invalidate()
    setTargetId(null)
    setReplacement('')
    setRestoreConfirm(false)
    setPageIndex(next)
    setPageDraft(String(next + 1))
  }

  const submitPage = (): void => {
    const number = Number(pageDraft)
    if (!documentInfo || !Number.isInteger(number) || number < 1 || number > documentInfo.pageCount) {
      setPageDraft(String(pageIndex + 1))
      return
    }
    changePage(number - 1)
  }

  const select = (target: Target): void => {
    if (working) return
    invalidate()
    setTargetId(target.id)
    setReplacement(target.text)
    setRestoreConfirm(false)
    requestAnimationFrame(() => replacementInput.current?.focus())
  }

  const selectFromPage = (event: React.MouseEvent<HTMLDivElement>): void => {
    const image = pageImage.current
    if (!validTargets?.pageImage || !image || working || validTargets.capped) return
    const bounds = image.getBoundingClientRect()
    const x = event.clientX - bounds.left, y = event.clientY - bounds.top
    if (x < 0 || y < 0 || x > bounds.width || y > bounds.height) return
    const choice = targetAtPoint(validTargets.targets, x, y, bounds.width, bounds.height)
    if (choice.target) { select(choice.target); return }
    if (choice.nearby?.length) {
      invalidate()
      setTargetId(null)
      setReplacement('')
      setNearbyIds(choice.nearby.map((item) => item.id))
      requestAnimationFrame(() => {
        const first = [...(dialog.current?.querySelectorAll<HTMLButtonElement>('.edit-copy-target-list button') ?? [])]
          .find((item) => item.dataset.targetId === choice.nearby?.[0].id)
        first?.scrollIntoView({ block: 'nearest' })
        first?.focus({ preventScroll: true })
      })
    }
  }

  const loadMore = async (): Promise<void> => {
    if (!source || !validTargets || validTargets.nextOffset == null || working || previewing) return
    const prior = validTargets
    const run = ++generation.current
    setLoadingMore(true)
    setError('')
    try {
      const next = await window.wpt.editCopyTargets(source.sourceId, pageIndex, prior.sha256, prior.nextOffset ?? undefined)
      if (run !== generation.current) return
      if (next.sha256 !== prior.sha256 || next.pageIndex !== pageIndex)
        throw new Error('The PDF changed while loading more text. Choose it again.')
      const seen = new Set(prior.targets.map((item) => item.id))
      const added = next.targets.filter((item) => !seen.has(item.id))
      if (!added.length && next.nextOffset === prior.nextOffset)
        throw new Error('No more text runs could be loaded on this page.')
      setTargets({ ...next, targets: [...prior.targets, ...added], pageImage: prior.pageImage ?? next.pageImage })
    } catch (reason) {
      if (run === generation.current) setError(errorText(reason))
    } finally {
      if (run === generation.current) setLoadingMore(false)
    }
  }

  const edit: EditCopyEdit | null = source && validTargets && selected && replacement !== selected.text
    ? { pageIndex, targetId: selected.id, expectedSha256: validTargets.sha256, replacement }
    : null

  const makePreview = async (): Promise<void> => {
    if (!source || !edit || working || previewing) return
    const request = edit
    const run = ++generation.current
    setPreviewing(true)
    setError('')
    setPreview(null)
    try {
      const result = await window.wpt.editCopyPreview(source.sourceId, request)
      if (run !== generation.current) return
      if (result.sha256 !== request.expectedSha256 || result.pageIndex !== request.pageIndex ||
          result.targetId !== request.targetId || result.after !== request.replacement) {
        throw new Error('The preview no longer matches this edit. Preview it again.')
      }
      setPreview(result)
    } catch (reason) {
      if (run === generation.current) setError(errorText(reason))
    } finally {
      if (run === generation.current) setPreviewing(false)
    }
  }

  const save = async (): Promise<void> => {
    if (!source || !edit || !preview || working) return
    const request = edit
    const previewId = preview.previewId
    const run = ++generation.current
    setSaving(true)
    setError('')
    try {
      const result = await window.wpt.editCopySave(source.sourceId, request, previewId)
      if (run !== generation.current) return
      if (result) setSaved({ ...result, kind: 'edit' })
    } catch (reason) {
      if (run === generation.current) setError(errorText(reason))
    } finally {
      if (run === generation.current) setSaving(false)
    }
  }

  const restore = async (): Promise<void> => {
    if (!source || !documentInfo?.parentSha256 || working) return
    const run = ++generation.current
    setRestoring(true)
    setError('')
    try {
      const result = await window.wpt.editCopyRestore(source.sourceId, documentInfo.sha256)
      if (run !== generation.current) return
      if (result) setSaved({ ...result, kind: 'restore' })
    } catch (reason) {
      if (run === generation.current) setError(errorText(reason))
    } finally {
      if (run === generation.current) setRestoring(false)
    }
  }

  const trapKeys = (event: React.KeyboardEvent): void => {
    event.stopPropagation()
    if (event.nativeEvent.isComposing || event.key !== 'Tab') return
    const controls = [...(dialog.current?.querySelectorAll<HTMLElement>(
      'button:not(:disabled), input:not(:disabled), textarea:not(:disabled), [tabindex="0"]'
    ) ?? [])].filter((item) => item.offsetParent !== null)
    if (!controls.length) return
    const first = controls[0]
    const last = controls[controls.length - 1]
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus() }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus() }
  }

  return createPortal(<div className="edit-copy-backdrop">
    <section ref={dialog} className="edit-copy-workspace" role="dialog" tabIndex={-1} aria-modal="true" aria-label="Edit a copy of a PDF"
      onKeyDown={trapKeys}>
      <header className="edit-copy-head">
        <div><h2>Edit a copy of a PDF</h2><p>Choose a saved PDF on disk. Unsaved binder changes are not included. The open binder stays as is.</p></div>
        <button type="button" aria-label="Close Edit a copy" onClick={close} disabled={saving || restoring}>Close</button>
      </header>
      {saved ? <div className="edit-copy-saved" role="status">
        <h3>{saved.kind === 'restore' ? 'Original restored as a new copy' : 'Edited copy saved'}</h3>
        <p>{saved.output}</p>
        <button ref={doneButton} type="button" onClick={close}>Done</button>
      </div> : <>
        <div className="edit-copy-source">
          <button ref={chooseButton} type="button" onClick={() => void choose()} disabled={working}>
            {source ? 'Choose a different PDF…' : 'Choose a PDF…'}
          </button>
          <span>{source?.name ?? 'Select an on-disk PDF to begin.'}</span>
        </div>
        {source && <>
          <nav className="edit-copy-page-nav" aria-label="Edit copy page navigation">
            <button type="button" onClick={() => changePage(pageIndex - 1)} disabled={working || !documentInfo || pageIndex === 0}>Previous page</button>
            <label>Page <input aria-label="Edit copy page number" inputMode="numeric" type="number" min={1}
              max={documentInfo?.pageCount} value={pageDraft} disabled={working || !documentInfo}
              onChange={(event) => setPageDraft(event.target.value)} onBlur={submitPage}
              onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); submitPage() } }} />
              {documentInfo ? `of ${documentInfo.pageCount}` : ''}</label>
            <button type="button" onClick={() => changePage(pageIndex + 1)} disabled={working || !documentInfo || pageIndex >= documentInfo.pageCount - 1}>Next page</button>
          </nav>
          {loading && <p className="edit-copy-progress" role="status">Reading page {pageIndex + 1}…</p>}
          {validTargets && <div className="edit-copy-content">
            <div className={`edit-copy-page${validTargets.pageImage && !validTargets.capped ? ' is-pickable' : ''}`}
              aria-label={`Page ${pageIndex + 1} native text positions`} onClick={selectFromPage}>
              {validTargets.pageImage ? <img ref={pageImage} src={imageUrl(validTargets.pageImage)} alt={`PDF page ${pageIndex + 1}; tap printed text to choose a run`} />
                : <div className="edit-copy-no-image">Page image unavailable. Select a run by its text and position.</div>}
              {validTargets.pageImage && validTargets.targets.map((target) => <span key={`box:${target.id}`}
                className={`edit-copy-target-box${target.id === targetId ? ' is-selected' : ''}`}
                data-target-id={target.id} data-target-top={target.rect[1]}
                style={{ left: `${target.rect[0] * 100}%`, top: `${target.rect[1] * 100}%`,
                  width: `${(target.rect[2] - target.rect[0]) * 100}%`,
                  height: `${(target.rect[3] - target.rect[1]) * 100}%` }} />)}
            </div>
            <div className="edit-copy-detail">
              <h3>Native text on page {pageIndex + 1}</h3>
              <p>{validTargets.capped
                ? 'Choose a numbered run, or load all runs to enable tapping this page.'
                : 'Tap printed text or choose its numbered run. Identical words are separate targets.'}</p>
              {nearbyIds.length > 0 && <p className="edit-copy-ambiguity" role="status">
                Several runs are close here. Choose the exact one from the highlighted list rows.
              </p>}
              <div className="edit-copy-target-list" aria-label="Exact native text runs">
                {validTargets.targets.length ? validTargets.targets.map((target, index) =>
                  <button key={target.id} type="button" className={target.id === targetId ? 'is-selected' : nearbyIds.includes(target.id) ? 'is-nearby' : ''}
                    data-target-id={target.id} data-target-top={target.rect[1]} data-target-left={target.rect[0]}
                    aria-pressed={target.id === targetId} aria-label={`Run ${index + 1}: ${targetLabel(target)}`}
                    disabled={working} onClick={() => select(target)}>
                    <strong>{target.text}</strong><small>Run {index + 1} · {target.row && target.row !== target.text ? `${target.row} · ` : ''}{position(target.rect)}</small>
                  </button>) : <p>No editable native text runs on this page.</p>}
              </div>
              <p className="edit-copy-target-count" role="status">
                Showing {validTargets.targets.length} of {validTargets.targetCount} native runs.
                {validTargets.capped && validTargets.nextOffset == null ? ' The remaining runs are unavailable.' : ''}
              </p>
              {validTargets.nextOffset != null && <button type="button" onClick={() => void loadMore()} disabled={working || previewing}>
                {loadingMore ? 'Loading more…' : 'Load more text runs'}
              </button>}
              {selected && <div className="edit-copy-editor">
                <label htmlFor="edit-copy-replacement">Replacement text</label>
                <input ref={replacementInput} id="edit-copy-replacement" value={replacement} disabled={working}
                  onChange={(event) => { invalidate(); setReplacement(event.target.value) }} />
                <div className="edit-copy-actions">
                  <button type="button" onClick={() => { invalidate(); setTargetId(null); setReplacement('') }} disabled={working}>Back to targets</button>
                  <button type="button" onClick={() => void makePreview()} disabled={!edit || working || previewing}>
                    {previewing ? 'Previewing…' : 'Preview edit'}</button>
                </div>
              </div>}
            </div>
          </div>}
          {preview && edit && <section ref={previewSection} className="edit-copy-preview" aria-label="Edit preview" tabIndex={-1}>
            <h3>Preview before saving</h3>
            <p>Page {pageIndex + 1} · Run {(validTargets?.targets.findIndex((item) => item.id === targetId) ?? -1) + 1} · {selected?.row || selected?.text} · {selected ? position(selected.rect) : ''}</p>
            <div className="edit-copy-values"><p><strong>Before</strong> <span>{preview.before}</span></p>
              <p><strong>After</strong> <span>{preview.after}</span></p></div>
            {preview.affectedLinks > 0 && <p className="edit-copy-links">{preview.affectedLinks} saved tape source link{preview.affectedLinks === 1 ? '' : 's'} on this page will need review in the edited copy.</p>}
            <div className="edit-copy-preview-images">
              {preview.beforeImage && <figure><img src={imageUrl(preview.beforeImage)} alt="Page before edit" /><figcaption>Before</figcaption></figure>}
              {preview.afterImage && <figure><img src={imageUrl(preview.afterImage)} alt="Page after edit" /><figcaption>After</figcaption></figure>}
            </div>
            <div className="edit-copy-actions">
              <button type="button" onClick={() => { invalidate(); setPreview(null) }} disabled={working}>Edit replacement</button>
              <button type="button" className="edit-copy-primary" onClick={() => void save()} disabled={working}>Save edited copy…</button>
            </div>
          </section>}
          {documentInfo?.parentSha256 && <div className="edit-copy-restore">
            {restoreConfirm ? <>
              <p>Choose the PDF this copy was edited from, then choose a new destination and name. Nothing is written until both choices are confirmed. This copy and the open binder stay unchanged.</p>
              <button type="button" onClick={() => setRestoreConfirm(false)} disabled={working}>Back</button>
              <button ref={restoreButton} type="button" onClick={() => void restore()} disabled={working}>Choose prior PDF and save new copy…</button>
            </> : <button type="button" onClick={() => { invalidate(); setRestoreConfirm(true) }} disabled={working}>
              Restore original as a new copy…</button>}
          </div>}
        </>}
        {error && <p className="edit-copy-error" role="alert">{error}</p>}
        <footer className="edit-copy-foot">Tab moves between controls. Escape closes this workspace. Every save creates a separate PDF.</footer>
      </>}
    </section>
  </div>, document.body)
}
