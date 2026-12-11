import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { NATIVE_NOTE_AUTHOR_MAX, NATIVE_NOTE_CONTENTS_MAX, normalizeNoteAuthor, normalizeNoteContents,
  validNoteAuthor, validNoteContents } from '../../../shared/native-note'
import { TEXT_HIGHLIGHT_COLORS, TEXT_HIGHLIGHT_MAX_MATCHES, TEXT_HIGHLIGHT_STYLES, TEXT_HIGHLIGHT_STYLE_NAMES,
  type TextHighlightStyle, rangeLines, rangeProblem, rangeText, visibleHighlightAuthor,
  wordRange, type TextHighlightColor, type TextHighlightDraft, type TextHighlightPreview, type TextHighlightSaved,
  type TextHighlightSelection } from '../../../shared/text-highlight'
import type { NativeNotePage } from '../native-note-page'

/** Drop Electron's "Error invoking remote method" wrapper; only fixed text crosses IPC. */
function message(error: unknown): string {
  const raw = error instanceof Error ? error.message : ''
  const at = raw.lastIndexOf('Error: ')
  return (at >= 0 ? raw.slice(at + 7) : raw) || 'The highlight copy could not be prepared safely.'
}

const EDGE = /^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu
/** How a word is compared with the finder: case folded, edge punctuation ignored (as the engine does). */
const keyOf = (text: string): string => {
  const folded = text.toLowerCase()
  return folded.replace(EDGE, '') || folded
}

type Phase = 'none' | 'started' | 'done'

/**
 * Highlight chosen printed words on a separate copy of the page being viewed. The person picks the
 * first and last word on the rendered page (or finds a repeated phrase and picks one of its
 * occurrences), reviews a preview drawn from the new copy, then names a new file in the native save
 * dialog. Only word positions go to the main process; the quadrilaterals are derived from the
 * PDF's own text, one per line. Nothing is written until the last step, and neither the source PDF
 * nor the open binder is ever modified.
 */
export function TextHighlightWorkspace({ page, onClose }: { page: NativeNotePage | null; onClose: () => void }): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const firstField = useRef<HTMLInputElement>(null)
  const done = useRef<HTMLButtonElement>(null)
  const generation = useRef(0)
  const selectionRef = useRef<TextHighlightSelection | null>(null)
  const closeRef = useRef<() => void>(() => {})
  const saveInFlight = useRef(false)
  const [selection, setSelection] = useState<TextHighlightSelection | null>(null)
  const [author, setAuthor] = useState('')
  const [contents, setContents] = useState('')
  const [color, setColor] = useState<TextHighlightColor>('yellow')
  const [style, setStyle] = useState<TextHighlightStyle>('highlight')
  const [query, setQuery] = useState('')
  const [anchor, setAnchor] = useState<number | null>(null)
  const [range, setRange] = useState<{ start: number; end: number } | null>(null)
  const [phase, setPhase] = useState<Phase>('none')
  const [focused, setFocused] = useState<number | null>(null)
  const [preview, setPreview] = useState<{ result: TextHighlightPreview; draft: TextHighlightDraft } | null>(null)
  const [saved, setSaved] = useState<TextHighlightSaved | null>(null)
  const [opening, setOpening] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  selectionRef.current = selection

  const words = selection?.words ?? []
  const authorOk = validNoteAuthor(author)
  const contentsOk = contents === '' || validNoteContents(contents)
  const problem = range ? rangeProblem(words, range.start, range.end) : 'Choose the first and last word.'
  const draft = useMemo((): TextHighlightDraft | null => range && !problem && authorOk && contentsOk
    ? { startWord: range.start, endWord: range.end, text: rangeText(words, range.start, range.end),
      author: normalizeNoteAuthor(author), contents: normalizeNoteContents(contents), color, style }
    : null, [range, problem, authorOk, contentsOk, words, author, contents, color, style])
  const current = preview && draft && preview.draft.startWord === draft.startWord && preview.draft.endWord === draft.endWord &&
    preview.draft.text === draft.text && preview.draft.author === draft.author &&
    preview.draft.contents === draft.contents && preview.draft.color === draft.color && preview.draft.style === draft.style ? preview.result : null

  const matches = useMemo(() => {
    const tokens = query.split(/\s+/).filter(Boolean).map(keyOf)
    if (!selection || !tokens.length) return { total: 0, rows: [] as { start: number; end: number }[] }
    const keys = selection.words.map(entry => keyOf(entry.t))
    const found: { start: number; end: number }[] = []
    for (let at = 0; at + tokens.length <= keys.length; at++)
      if (tokens.every((token, step) => keys[at + step] === token)) found.push({ start: at, end: at + tokens.length - 1 })
    return { total: found.length, rows: found.slice(0, TEXT_HIGHLIGHT_MAX_MATCHES) }
  }, [query, selection])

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
      window.wpt.textHighlightOpen(page.request).then((opened) => {
        if (run !== generation.current) { void window.wpt.textHighlightClose(opened.highlightId).catch(() => {}); return }
        setSelection(opened)
      }).catch((cause) => { if (run === generation.current) setError(message(cause)) })
        .finally(() => { if (run === generation.current) setOpening(false) })
    }
    dialog.current?.focus({ preventScroll: true })
    return () => {
      ++generation.current
      if (selectionRef.current) void window.wpt.textHighlightClose(selectionRef.current.highlightId).catch(() => {})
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
        const controls = [...dialog.current.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), [tabindex="0"]')]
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
    const controls = [...(dialog.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), [tabindex="0"]') ?? [])]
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

  const busy = opening || previewing || saving

  /** One word chosen: the first click starts a range, the second ends it, and a shift click extends from the start. */
  const chooseWord = (index: number, extend: boolean): void => {
    if (busy || !words[index]?.ok) return
    invalidate()
    setFocused(index)
    if ((extend || phase === 'started') && anchor !== null) {
      setRange(wordRange(anchor, index)); setPhase('done')
    } else {
      setAnchor(index); setRange({ start: index, end: index }); setPhase('started')
    }
  }

  const chooseMatch = (start: number, end: number): void => {
    if (busy) return
    invalidate()
    setAnchor(start); setRange({ start, end }); setPhase('done'); setFocused(start)
    requestAnimationFrame(() => dialog.current?.querySelector<HTMLElement>(`[data-word="${start}"]`)
      ?.scrollIntoView({ block: 'center', inline: 'nearest' }))
  }

  const clearRange = (): void => {
    if (busy) return
    invalidate()
    setAnchor(null); setRange(null); setPhase('none')
  }

  const onWordKey = (event: React.KeyboardEvent<HTMLButtonElement>, index: number): void => {
    const step = event.key === 'ArrowRight' || event.key === 'ArrowDown' ? 1 : event.key === 'ArrowLeft' || event.key === 'ArrowUp' ? -1 : 0
    if (!step) return
    event.preventDefault()
    for (let next = index + step; next >= 0 && next < words.length; next += step) {
      if (!words[next].ok) continue
      setFocused(next)
      dialog.current?.querySelector<HTMLElement>(`[data-word="${next}"]`)?.focus()
      if (event.shiftKey && anchor !== null) { invalidate(); setRange(wordRange(anchor, next)); setPhase('done') }
      break
    }
  }

  const review = async (): Promise<void> => {
    if (!selection || !draft || opening || previewing || saving) return
    const run = ++generation.current
    const asked = draft
    setPreviewing(true); setPreview(null); setError(''); setNotice('')
    try {
      const result = await window.wpt.textHighlightPreview(selection.highlightId, asked)
      if (run !== generation.current) return
      if (result.source_sha256 !== selection.source_sha256 || result.page_index !== selection.page_index ||
          result.start_word !== asked.startWord || result.end_word !== asked.endWord || result.text !== asked.text ||
          result.color !== asked.color || result.style !== asked.style || result.author !== visibleHighlightAuthor(asked.author, 'user'))
        throw new Error('The preview no longer matches this selection. Preview again.')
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
      const result = await window.wpt.textHighlightSave(selection.highlightId, preview.draft, preview.result.preview_id)
      if (run === generation.current && result) setSaved(result)
      else if (run === generation.current) setNotice('Save canceled. Nothing was written. You can save this highlight when ready.')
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
  const lineCount = range && info ? rangeLines(info.words, range.start, range.end) : 0
  const inRange = (index: number): boolean => !!range && index >= range.start && index <= range.end
  const status = !range ? 'Click the first word to highlight. Then click the last word, or choose one word and preview it.' :
    phase === 'started' ? 'First word chosen. Click the last word to extend the range, or preview just this word.' :
      problem ?? `${range.end - range.start + 1} word${range.end === range.start ? '' : 's'} on ${lineCount} line${lineCount === 1 ? '' : 's'} chosen.`

  return createPortal(<div className="extract-pages-backdrop">
    <section ref={dialog} role="dialog" aria-modal="true" aria-label="Highlight text on a copy"
      className="extract-pages-workspace note-copy-workspace text-highlight-workspace" tabIndex={-1} onKeyDown={trapKeys}>
      <header className="extract-pages-head"><div><h2>Highlight text on a copy</h2>
        <p>A standard PDF highlight on the words you choose, in a new file. The original PDF and the open binder are not changed.</p></div>
        <button type="button" aria-label="Cancel highlighting text" onClick={close} disabled={saving}>Cancel</button></header>
      {!page && <p className="extract-pages-error" role="alert">Select a page first.</p>}
      {page && !page.available && <p className="extract-pages-error" role="alert">
        Binder page {page.pageNumber} cannot receive a highlight copy. {page.reason}</p>}
      {opening && <p role="status">Reading the page text from its original PDF…</p>}
      {error && <p className="extract-pages-error" role="alert">{error}</p>}
      {saved ? <div className="extract-pages-saved" role="status"><h3>PDF with highlight saved</h3>
        <p>{saved.output}</p>
        <p>The highlight is an ordinary PDF comment. Add the new file to a binder to list it under Comments.</p>
        {saved.cleanupIncomplete && <p className="extract-pages-notice">The PDF was saved successfully, but its private temporary copy could not be cleaned up.</p>}
        <button ref={done} type="button" onClick={close}>Done</button></div> : info && <>
        <p className="note-copy-source">Binder page {page?.available ? page.pageNumber : ''} from <bdi>{info.name}</bdi>,
          physical page {info.page_index + 1} of {info.page_count}
          {info.binder_rotation ? `, turned ${info.binder_rotation}° in the binder` : ''}.
          {info.existing_annotations > 0 ? ` ${info.existing_annotations} existing annotation${info.existing_annotations === 1 ? '' : 's'} on this page will be kept.` : ''}
          {' '}{info.selectable_words} of {info.word_count} words can be highlighted.</p>
        {info.selectable_words === 0 && <p className="extract-pages-error" role="alert">
          This page has no printed text that can be highlighted. A scan or a page with hidden text cannot be highlighted.</p>}
        <label className="note-copy-field">Author (full name, up to {NATIVE_NOTE_AUTHOR_MAX} characters)
          <input ref={firstField} type="text" aria-label="Highlight author" value={author} disabled={busy}
            aria-invalid={author !== '' && !authorOk}
            onChange={event => { invalidate(); setAuthor(event.target.value) }} />
        </label>
        <label className="note-copy-field">Comment (optional, up to {NATIVE_NOTE_CONTENTS_MAX.toLocaleString('en-US')} characters)
          <textarea aria-label="Highlight comment" rows={2} value={contents} disabled={busy}
            aria-invalid={contents !== '' && !contentsOk}
            onChange={event => { invalidate(); setContents(event.target.value) }} />
        </label>
        <label className="note-copy-field">Mark
          <select aria-label="Mark style" value={style} disabled={busy}
            onChange={event => { invalidate(); setStyle(event.target.value as TextHighlightStyle) }}>
            {TEXT_HIGHLIGHT_STYLES.map(name => <option key={name} value={name}>{TEXT_HIGHLIGHT_STYLE_NAMES[name]}</option>)}
          </select>
        </label>
        <label className="note-copy-field">Color
          <select aria-label="Highlight color" value={color} disabled={busy}
            onChange={event => { invalidate(); setColor(event.target.value as TextHighlightColor) }}>
            {TEXT_HIGHLIGHT_COLORS.map(name => <option key={name} value={name}>{name[0].toUpperCase() + name.slice(1)}</option>)}
          </select>
        </label>
        <label className="note-copy-field">Find repeated words (optional)
          <input type="text" aria-label="Find words on this page" value={query} disabled={busy}
            onChange={event => setQuery(event.target.value)} />
        </label>
        {query.trim() !== '' && <div className="text-highlight-matches" role="group" aria-label="Occurrences on this page">
          <p className="note-copy-status" role="status">{matches.total === 0 ? 'No match on this page.' :
            `${matches.total} occurrence${matches.total === 1 ? '' : 's'}${matches.total > matches.rows.length ? `, showing the first ${matches.rows.length}` : ''}. Choose one.`}</p>
          {matches.rows.map((row, at) => {
            const first = words[row.start]
            const before = words.slice(Math.max(0, row.start - 4), row.start).map(entry => entry.t).join(' ')
            const after = words.slice(row.end + 1, row.end + 5).map(entry => entry.t).join(' ')
            const label = rangeText(words, row.start, row.end)
            return <button type="button" key={row.start} className="text-highlight-match" disabled={busy}
              data-occurrence={at + 1} aria-pressed={range?.start === row.start && range.end === row.end}
              aria-label={`Occurrence ${at + 1} of ${matches.total}, line ${first.line}: ${before} ${label} ${after}`}
              onClick={() => chooseMatch(row.start, row.end)}>
              <span className="text-highlight-match-where">Occurrence {at + 1} of {matches.total} · line {first.line}</span>
              <span><bdi>{before} <mark>{label}</mark> {after}</bdi></span>
            </button>
          })}
        </div>}
        <p className="note-copy-bounds">
          One highlight is drawn per selected line, taken from the printed words themselves, never stretched across lines.
          Hidden, covered, rotated or overlapping text is shown dimmed and cannot be chosen. It is saved as a plain PDF
          comment, not a LedgerPDF review mark.
        </p>
        <div className="note-copy-stage-wrap">
          <div className="note-copy-stage text-highlight-stage" role="group"
            aria-label="Printed words. Use the arrow keys to move between words, Enter to choose the first and then the last word, and Shift with an arrow to extend.">
            <img alt={`Page ${info.page_index + 1} as displayed`} draggable={false}
              src={`data:image/png;base64,${current?.after_png ?? info.before_png ?? ''}`} />
            {!current && info.words.map((entry) => {
              const [left, top, right, bottom] = entry.box
              const chosen = inRange(entry.i)
              return <button type="button" key={entry.i} data-word={entry.i} data-line={entry.line}
                className={`text-highlight-word${chosen ? ' is-chosen' : ''}${entry.ok ? '' : ' is-unavailable'}`}
                style={{ left: `${left * 100}%`, top: `${top * 100}%`, width: `${(right - left) * 100}%`, height: `${(bottom - top) * 100}%` }}
                tabIndex={(focused ?? range?.start ?? info.words.find(item => item.ok)?.i) === entry.i ? 0 : -1}
                disabled={!entry.ok || busy} aria-pressed={chosen}
                aria-label={`${entry.t}, line ${entry.line}, word ${entry.i + 1}${entry.ok ? '' : ', cannot be highlighted'}`}
                onClick={event => chooseWord(entry.i, event.shiftKey)}
                onFocus={() => setFocused(entry.i)}
                onKeyDown={event => onWordKey(event, entry.i)} />
            })}
          </div>
        </div>
        <p className="note-copy-status" role="status">{status}</p>
        {!authorOk || !contentsOk
          ? <p className="extract-pages-input-error" role="status">
            {!authorOk ? 'Enter an author.' : 'The comment has too many characters or control characters.'}</p> : null}
        <div className="extract-pages-actions">
          <button type="button" onClick={clearRange} disabled={!range || busy}>Clear selection</button>
          <button type="button" onClick={() => void review()} disabled={!draft || busy}>
            {previewing ? 'Previewing…' : 'Preview highlight'}</button>
        </div>
        {current && <section className="extract-pages-preview" role="region" aria-label="Highlight preview">
          <h3>Review before saving</h3>
          <p>Shown by readers as <bdi>{current.author}</bdi>. “<bdi>{current.text}</bdi>”, occurrence {current.occurrence} of {current.occurrences},
            starting on line {current.line}, {current.line_count} line{current.line_count === 1 ? '' : 's'} highlighted.
            The page above is drawn from the new copy.</p>
          <div className="extract-pages-actions"><button className="extract-pages-primary" type="button"
            onClick={() => void save()} disabled={saving}>Save copy…</button></div>
        </section>}
        {notice && <p className="extract-pages-notice" role="status">{notice}</p>}
      </>}
      <footer>Saving asks for a new filename. An existing file is never replaced. Cancel at any step to change nothing.</footer>
    </section>
  </div>, document.body)
}
