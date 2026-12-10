import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { NATIVE_NOTE_AUTHOR_MAX, NATIVE_NOTE_CONTENTS_MAX, NATIVE_NOTE_SIZE, normalizeNoteAuthor,
  normalizeNoteContents, pointOnPage, validNoteAuthor, validNoteContents, visibleNoteAuthor,
  type NativeNoteDraft, type NativeNotePreview, type NativeNoteSaved,
  type NativeNoteSelection } from '../../../shared/native-note'
import { clampedCenter, type NativeNotePage } from '../native-note-page'

/** Drop Electron's "Error invoking remote method" wrapper; only fixed text crosses IPC. */
function message(error: unknown): string {
  const raw = error instanceof Error ? error.message : ''
  const at = raw.lastIndexOf('Error: ')
  return (at >= 0 ? raw.slice(at + 7) : raw) || 'The note copy could not be prepared safely.'
}

const STEP = 0.01

/**
 * Add an ordinary native sticky note to a separate copy of the page being viewed.
 * The person writes the full author and the text, chooses the note center on the
 * rendered page, reviews the placement preview, then names a new file in the
 * native save dialog. Nothing is written until that last step, and neither the
 * source PDF nor the open binder is ever modified.
 */
export function NativeNoteWorkspace({ page, onClose }: { page: NativeNotePage | null; onClose: () => void }): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const firstField = useRef<HTMLInputElement>(null)
  const stage = useRef<HTMLDivElement>(null)
  const done = useRef<HTMLButtonElement>(null)
  const generation = useRef(0)
  const selectionRef = useRef<NativeNoteSelection | null>(null)
  const closeRef = useRef<() => void>(() => {})
  const saveInFlight = useRef(false)
  const [selection, setSelection] = useState<NativeNoteSelection | null>(null)
  const [author, setAuthor] = useState('')
  const [contents, setContents] = useState('')
  const [point, setPoint] = useState<{ nx: number; ny: number } | null>(null)
  const [preview, setPreview] = useState<{ result: NativeNotePreview; draft: NativeNoteDraft } | null>(null)
  const [saved, setSaved] = useState<NativeNoteSaved | null>(null)
  const [opening, setOpening] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  selectionRef.current = selection

  const authorOk = validNoteAuthor(author)
  const contentsOk = validNoteContents(contents)
  const draft = useMemo((): NativeNoteDraft | null => point && authorOk && contentsOk
    ? { nx: point.nx, ny: point.ny, author: normalizeNoteAuthor(author), contents: normalizeNoteContents(contents) }
    : null, [point, author, contents, authorOk, contentsOk])
  const current = preview && draft && preview.draft.nx === draft.nx && preview.draft.ny === draft.ny &&
    preview.draft.author === draft.author && preview.draft.contents === draft.contents ? preview.result : null

  const close = (): void => {
    if (saveInFlight.current) return
    ++generation.current
    onClose()
  }
  closeRef.current = close

  // Any edit makes an earlier preview and any in-flight one stale.
  const invalidate = (): void => {
    ++generation.current
    setPreview(null)
    setPreviewing(false)
    setError('')
    setNotice('')
  }

  useEffect(() => {
    const prior = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const background = document.querySelector<HTMLElement>('.app')
    if (background) background.inert = true
    const run = ++generation.current
    if (page?.available) {
      setOpening(true)
      window.wpt.nativeNoteOpen(page.request).then((opened) => {
        if (run !== generation.current) { void window.wpt.nativeNoteClose(opened.noteId).catch(() => {}); return }
        setSelection(opened)
      }).catch((cause) => { if (run === generation.current) setError(message(cause)) })
        .finally(() => { if (run === generation.current) setOpening(false) })
    }
    dialog.current?.focus({ preventScroll: true })
    return () => {
      ++generation.current
      if (selectionRef.current) void window.wpt.nativeNoteClose(selectionRef.current.noteId).catch(() => {})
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
        const controls = [...dialog.current.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), [tabindex="0"]')]
          .filter(item => item.offsetParent !== null)
        ;(event.shiftKey ? controls.at(-1) : controls[0])?.focus()
      }
    }
    document.addEventListener('keydown', onKey, true)
    return () => document.removeEventListener('keydown', onKey, true)
  }, [])

  useEffect(() => { if (selection) firstField.current?.focus() }, [selection])
  useEffect(() => { if (saved) done.current?.focus() }, [saved])

  const trapKeys = (event: React.KeyboardEvent): void => {
    event.stopPropagation()
    if (event.key !== 'Tab') return
    const controls = [...(dialog.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), [tabindex="0"]') ?? [])]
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

  const choosePoint = (next: { nx: number; ny: number } | null): void => {
    if (!next || saving) return
    invalidate()
    setPoint(next)
  }

  const onStagePointer = (event: React.MouseEvent<HTMLDivElement>): void => {
    const box = stage.current?.getBoundingClientRect()
    if (!box) return
    choosePoint(pointOnPage(event.clientX - box.left, event.clientY - box.top, box.width, box.height))
  }

  const onStageKey = (event: React.KeyboardEvent<HTMLDivElement>): void => {
    const delta = event.shiftKey ? STEP * 5 : STEP
    const moves: Record<string, [number, number]> = {
      ArrowLeft: [-delta, 0], ArrowRight: [delta, 0], ArrowUp: [0, -delta], ArrowDown: [0, delta]
    }
    const move = moves[event.key]
    if (move) {
      event.preventDefault()
      const from = point ?? { nx: 0.5, ny: 0.5 }
      choosePoint({ nx: Math.min(1, Math.max(0, +(from.nx + move[0]).toFixed(5))),
        ny: Math.min(1, Math.max(0, +(from.ny + move[1]).toFixed(5))) })
    } else if ((event.key === 'Enter' || event.key === ' ') && !point) {
      event.preventDefault()
      choosePoint({ nx: 0.5, ny: 0.5 })
    }
  }

  const review = async (): Promise<void> => {
    if (!selection || !draft || opening || previewing || saving) return
    const run = ++generation.current
    const asked = draft
    setPreviewing(true); setPreview(null); setError(''); setNotice('')
    try {
      const result = await window.wpt.nativeNotePreview(selection.noteId, asked)
      if (run !== generation.current) return
      if (result.source_sha256 !== selection.source_sha256 || result.page_index !== selection.page_index ||
          result.nx !== asked.nx || result.ny !== asked.ny ||
          result.author !== visibleNoteAuthor(asked.author, 'user') || result.contents !== asked.contents)
        throw new Error('The preview no longer matches this note. Preview again.')
      setPreview({ result, draft: asked })
    } catch (cause) { if (run === generation.current) setError(message(cause)) }
    finally { if (run === generation.current) setPreviewing(false) }
  }

  const save = async (): Promise<void> => {
    if (!selection || !draft || !preview || !current || saving || saveInFlight.current) return
    saveInFlight.current = true
    const run = ++generation.current
    setSaving(true); setError(''); setNotice('')
    try {
      const result = await window.wpt.nativeNoteSave(selection.noteId, preview.draft, preview.result.preview_id)
      if (run === generation.current && result) setSaved(result)
      else if (run === generation.current) setNotice('Save canceled. Nothing was written. You can save this note when ready.')
    } catch (cause) {
      if (run === generation.current) {
        const detail = message(cause)
        setError(detail)
        if (/changed|open the page again/i.test(detail)) setPreview(null)
      }
    } finally {
      saveInFlight.current = false
      if (run === generation.current) setSaving(false)
    }
  }

  const info = selection
  const shownCenter = info && point
    ? (current ? { nx: current.center_nx, ny: current.center_ny }
      : clampedCenter(point.nx, point.ny, info.display_size[0], info.display_size[1]))
    : null
  const markerStyle = info && shownCenter ? {
    left: `${shownCenter.nx * 100}%`, top: `${shownCenter.ny * 100}%`,
    width: `${NATIVE_NOTE_SIZE / info.display_size[0] * 100}%`,
    height: `${NATIVE_NOTE_SIZE / info.display_size[1] * 100}%`
  } : undefined
  const moved = !!(info && point && shownCenter &&
    (Math.abs(shownCenter.nx - point.nx) > 1e-6 || Math.abs(shownCenter.ny - point.ny) > 1e-6))
  const busy = opening || previewing || saving

  return createPortal(<div className="extract-pages-backdrop">
    <section ref={dialog} role="dialog" aria-modal="true" aria-label="Add a sticky note to a copy"
      className="extract-pages-workspace note-copy-workspace" tabIndex={-1} onKeyDown={trapKeys}>
      <header className="extract-pages-head"><div><h2>Add a sticky note to a copy</h2>
        <p>An ordinary PDF note in a new file. The original PDF and the open binder are not changed.</p></div>
        <button type="button" aria-label="Cancel adding a sticky note" onClick={close} disabled={saving}>Cancel</button></header>
      {!page && <p className="extract-pages-error" role="alert">Select a page first.</p>}
      {page && !page.available && <p className="extract-pages-error" role="alert">
        Binder page {page.pageNumber} cannot receive a note copy. {page.reason}</p>}
      {opening && <p role="status">Reading the page from its original PDF…</p>}
      {error && <p className="extract-pages-error" role="alert">{error}</p>}
      {saved ? <div className="extract-pages-saved" role="status"><h3>PDF with sticky note saved</h3>
        <p>{saved.output}</p>
        <p>The note is an ordinary PDF comment. Add the new file to a binder to list it under Comments.</p>
        {saved.cleanupIncomplete && <p className="extract-pages-notice">The PDF was saved successfully, but its private temporary copy could not be cleaned up.</p>}
        <button ref={done} type="button" onClick={close}>Done</button></div> : info && <>
        <p className="note-copy-source">Binder page {page?.available ? page.pageNumber : ''} from <bdi>{info.name}</bdi>,
          physical page {info.page_index + 1} of {info.page_count}
          {info.binder_rotation ? `, turned ${info.binder_rotation}° in the binder` : ''}.
          {info.existing_annotations > 0 ? ` ${info.existing_annotations} existing annotation${info.existing_annotations === 1 ? '' : 's'} on this page will be kept.` : ''}</p>
        <label className="note-copy-field">Author (full name, up to {NATIVE_NOTE_AUTHOR_MAX} characters)
          <input ref={firstField} type="text" aria-label="Note author" value={author} disabled={busy}
            aria-invalid={author !== '' && !authorOk}
            onChange={event => { invalidate(); setAuthor(event.target.value) }} />
        </label>
        <label className="note-copy-field">Note text (up to {NATIVE_NOTE_CONTENTS_MAX.toLocaleString('en-US')} characters)
          <textarea aria-label="Note text" rows={4} value={contents} disabled={busy}
            aria-invalid={contents !== '' && !contentsOk}
            onChange={event => { invalidate(); setContents(event.target.value) }} />
        </label>
        <p className="note-copy-bounds">
          Readers show the author exactly as typed. The note is a {NATIVE_NOTE_SIZE} point square and its center is the point you choose;
          near an edge it is moved inward so it stays on the page. It is saved as a plain PDF comment, not a LedgerPDF review mark.
        </p>
        <div className="note-copy-stage-wrap">
          <div ref={stage} className="note-copy-stage" role="button" tabIndex={0} aria-disabled={busy}
            aria-label={point ? `Note center at ${Math.round(point.nx * 100)} percent across and ${Math.round(point.ny * 100)} percent down. Click the page or use the arrow keys to move it.`
              : 'Rendered page. Click where the note center should go, or press Enter to start from the middle and use the arrow keys.'}
            onClick={onStagePointer} onKeyDown={onStageKey}>
            <img alt={`Page ${info.page_index + 1} as displayed`} draggable={false}
              src={`data:image/png;base64,${current?.after_png ?? info.before_png ?? ''}`} />
            {markerStyle && !current && <span className="note-copy-marker" style={markerStyle} aria-hidden="true" />}
          </div>
        </div>
        <p className="note-copy-status" role="status">
          {!point ? 'Click the page to choose the note center.' :
            moved ? 'Near the edge: the note will sit just inside the page.' : 'Note center chosen.'}
        </p>
        {!point || !authorOk || !contentsOk
          ? <p className="extract-pages-input-error" role="status">
            {!authorOk ? 'Enter an author.' : !contentsOk ? 'Enter the note text.' : 'Choose where the note goes.'}</p> : null}
        <div className="extract-pages-actions">
          <button type="button" onClick={() => void review()} disabled={!draft || busy}>
            {previewing ? 'Previewing…' : 'Preview note'}</button>
        </div>
        {current && <section className="extract-pages-preview" role="region" aria-label="Sticky note preview">
          <h3>Review before saving</h3>
          <p>Shown by readers as <bdi>{current.author}</bdi>. The preview above is drawn from the new copy.
            {current.clamped ? ' The note was moved inward to stay on the page.' : ' The note center is where you chose.'}</p>
          <div className="extract-pages-actions"><button className="extract-pages-primary" type="button"
            onClick={() => void save()} disabled={saving}>Save copy…</button></div>
        </section>}
        {notice && <p className="extract-pages-notice" role="status">{notice}</p>}
      </>}
      <footer>Saving asks for a new filename. An existing file is never replaced. Cancel at any step to change nothing.</footer>
    </section>
  </div>, document.body)
}
