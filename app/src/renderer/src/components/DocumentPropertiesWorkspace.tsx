import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { documentPropertiesChangesSchema, documentPropertiesErrorCode, documentPropertiesErrorMessage, expectedPropertyChanges,
  type DocumentPropertiesChanges, type DocumentPropertiesPreview,
  type DocumentPropertiesSaved, type DocumentPropertiesSelection } from '../../../shared/document-properties'
import type { BinderPageOriginal } from '../edit-copy-original'

function openOriginalPropertiesError(cause: unknown): string {
  const raw = cause instanceof Error ? cause.message : ''
  if (/\bDOC_PROPERTIES_[A-Z_]+\b/.test(raw)) return documentPropertiesErrorMessage(cause)
  const cleaned = raw.replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '').trim()
  return cleaned || 'This binder page has no verified original PDF. Choose the PDF yourself.'
}

type PreviewRecord = {
  selection: DocumentPropertiesSelection
  changes: DocumentPropertiesChanges
  reply: DocumentPropertiesPreview
  generation: number
}

function shown(value: string | null): string {
  return value === null ? '(missing or blank)' : value
}

function displayPreference(value: boolean | null): string {
  return value === true ? 'On' : value === false ? 'Off' : 'Could not determine'
}

export function DocumentPropertiesWorkspace({ binderPage = null, onClose }: { binderPage?: BinderPageOriginal | null; onClose: () => void }): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const chooseButton = useRef<HTMLButtonElement>(null)
  const previewButton = useRef<HTMLButtonElement>(null)
  const saveButton = useRef<HTMLButtonElement>(null)
  const closeRef = useRef<() => void>(() => {})
  const generation = useRef(0)
  const selectionRef = useRef<DocumentPropertiesSelection | null>(null)
  const initialBinderPageRef = useRef(binderPage)
  // A canceled picker leaves the binder page to open after all.
  const [openAgain, setOpenAgain] = useState(0)
  const choosingRef = useRef(false)
  const previewingRef = useRef(false)
  const savingRef = useRef(false)
  const invalidations = useRef<Promise<void>>(Promise.resolve())
  const [selection, setSelection] = useState<DocumentPropertiesSelection | null>(null)
  const [changeTitle, setChangeTitle] = useState(false)
  const [changeLanguage, setChangeLanguage] = useState(false)
  const [title, setTitle] = useState('')
  const [language, setLanguage] = useState('')
  const [preview, setPreview] = useState<PreviewRecord | null>(null)
  const [saved, setSaved] = useState<DocumentPropertiesSaved | null>(null)
  const [choosing, setChoosing] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const draft = useMemo(() => {
    const proposed: Record<string, string> = {}
    if (changeTitle) proposed.title = title
    if (changeLanguage) proposed.language = language
    const parsed = documentPropertiesChangesSchema.safeParse(proposed)
    if (!parsed.success) {
      return { changes: null, changedFields: [] as string[], issue: changeTitle || changeLanguage
        ? 'Enter a nonblank title of up to 256 characters and a supported language tag such as en-US.'
        : 'Select Title or Language to propose a change.' }
    }
    const changedFields = selection ? expectedPropertyChanges(selection.info, parsed.data) : []
    return { changes: parsed.data, changedFields, issue: changedFields.length
      ? '' : 'Change at least one selected value before previewing.' }
  }, [changeTitle, changeLanguage, title, language, selection])

  const release = (selected: DocumentPropertiesSelection | null): void => {
    if (selected) void window.wpt.propertiesClose(selected.sourceId).catch(() => {})
  }

  const close = (): void => {
    if (savingRef.current) return
    ++generation.current
    onClose()
  }
  closeRef.current = close

  useLayoutEffect(() => {
    const prior = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const background = document.querySelector<HTMLElement>('.app')
    if (background) background.inert = true
    chooseButton.current?.focus()
    return () => {
      ++generation.current
      release(selectionRef.current)
      selectionRef.current = null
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
        if (!savingRef.current) closeRef.current()
        return
      }
      if (event.key !== 'Tab' || !dialog.current) return
      const controls = [...dialog.current.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled)')]
        .filter(item => item.offsetParent !== null)
      if (!controls.length) return
      const active = document.activeElement
      if (!dialog.current.contains(active) || active === dialog.current ||
          event.shiftKey && active === controls[0] ||
          !event.shiftKey && active === controls.at(-1)) {
        event.preventDefault()
        ;(event.shiftKey ? controls.at(-1) : controls[0])?.focus()
      }
    }
    document.addEventListener('keydown', onKey, true)
    return () => document.removeEventListener('keydown', onKey, true)
  }, [])

  useLayoutEffect(() => {
    if ((choosing || previewing || saving) && dialog.current &&
        !dialog.current.contains(document.activeElement)) dialog.current.focus()
  }, [choosing, previewing, saving])
  useLayoutEffect(() => { if (saved && !saving) chooseButton.current?.focus() }, [saved, saving])

  const invalidate = (): void => {
    ++generation.current
    const selected = selectionRef.current
    if (selected) {
      invalidations.current = invalidations.current.then(() =>
        window.wpt.propertiesInvalidate(selected.sourceId)).catch(() => {})
    }
    previewingRef.current = false
    setPreview(null)
    setPreviewing(false)
    setSaved(null)
    setError('')
    setNotice('')
  }

  useEffect(() => {
    const initial = initialBinderPageRef.current
    if (!initial) return
    if (!initial.available) {
      setNotice(initial.reason)
      return
    }
    const run = ++generation.current
    setError('')
    setNotice('')
    setChoosing(true)
    void (async () => {
      try {
        const opened = await window.wpt.propertiesOpenOriginal(initial.request)
        if (run !== generation.current) {
          release(opened)
          return
        }
        selectionRef.current = opened
        setSelection(opened)
        setPreview(null)
        setSaved(null)
        setChangeTitle(false)
        setChangeLanguage(false)
        setTitle(opened.info.title ?? '')
        setLanguage(opened.info.language ?? '')
      } catch (cause) {
        if (run === generation.current) setNotice(openOriginalPropertiesError(cause))
      } finally {
        if (run === generation.current) setChoosing(false)
      }
    })()
  }, [openAgain])

  const choose = async (): Promise<void> => {
    if (choosingRef.current || savingRef.current) return
    choosingRef.current = true
    const run = ++generation.current
    const previous = selectionRef.current
    previewingRef.current = false
    setPreviewing(false)
    setError('')
    setNotice('')
    setChoosing(true)
    try {
      const picked = await window.wpt.propertiesChoose()
      if (run !== generation.current) {
        release(picked)
        return
      }
      if (!picked) {
        setPreview(current => current && current.selection === previous
          ? { ...current, generation: run } : current)
        if (!previous) setOpenAgain(n => n + 1)
        return
      }
      selectionRef.current = picked
      setSelection(picked)
      setPreview(null)
      setSaved(null)
      setChangeTitle(false)
      setChangeLanguage(false)
      setTitle(picked.info.title ?? '')
      setLanguage(picked.info.language ?? '')
    } catch (cause) {
      if (run === generation.current) {
        const message = documentPropertiesErrorMessage(cause)
        if (documentPropertiesErrorCode(cause) === 'DOC_PROPERTIES_SOURCE_CHANGED') {
          release(previous)
          selectionRef.current = null
          setSelection(null)
          setPreview(null)
          setSaved(null)
        } else {
          setPreview(current => current && current.selection === previous
            ? { ...current, generation: run } : current)
        }
        setError(message)
      }
    } finally {
      choosingRef.current = false
      if (run === generation.current) {
        setChoosing(false)
        requestAnimationFrame(() => chooseButton.current?.focus())
      }
    }
  }

  const makePreview = async (): Promise<void> => {
    const selected = selectionRef.current
    if (!selected || !draft.changes || draft.issue || choosingRef.current || previewingRef.current || savingRef.current) return
    previewingRef.current = true
    const run = ++generation.current
    const changes = draft.changes
    const expected = draft.changedFields
    setPreview(null)
    setSaved(null)
    setError('')
    setNotice('')
    setPreviewing(true)
    try {
      await invalidations.current
      if (run !== generation.current || selectionRef.current !== selected) return
      const reply = await window.wpt.propertiesPreview(selected.sourceId, changes)
      if (run !== generation.current || selectionRef.current !== selected) return
      if (reply.source_sha256 !== selected.info.source_sha256 ||
          reply.page_count !== selected.info.page_count ||
          reply.display_doc_title !== selected.info.display_doc_title ||
          JSON.stringify(reply.changed_fields) !== JSON.stringify(expected))
        throw new Error('DOC_PROPERTIES_VERIFY_FAILED')
      setPreview({ selection: selected, changes, reply, generation: run })
      requestAnimationFrame(() => saveButton.current?.focus())
    } catch (cause) {
      if (run === generation.current) setError(documentPropertiesErrorMessage(cause))
    } finally {
      if (run === generation.current) {
        previewingRef.current = false
        setPreviewing(false)
      }
    }
  }

  const save = async (): Promise<void> => {
    const selected = selectionRef.current
    const record = preview
    if (!selected || !record || record.selection !== selected ||
        record.generation !== generation.current || savingRef.current || choosingRef.current) return
    savingRef.current = true
    const run = generation.current
    setSaving(true)
    setError('')
    setNotice('')
    try {
      const output = await window.wpt.propertiesSave(selected.sourceId, record.changes, record.reply.preview_sha256)
      if (run !== generation.current || selectionRef.current !== selected) return
      if (output) {
        setSaved(output)
        setPreview(null)
      } else {
        setNotice('Save canceled. You can choose a destination again.')
        requestAnimationFrame(() => saveButton.current?.focus())
      }
    } catch (cause) {
      if (run === generation.current) setError(documentPropertiesErrorMessage(cause))
    } finally {
      savingRef.current = false
      if (run === generation.current) setSaving(false)
    }
  }

  const amendTitle = (value: string): void => { invalidate(); setTitle(value) }
  const amendLanguage = (value: string): void => { invalidate(); setLanguage(value) }
  const optTitle = (checked: boolean): void => { invalidate(); setChangeTitle(checked) }
  const optLanguage = (checked: boolean): void => { invalidate(); setChangeLanguage(checked) }
  const proposed = preview?.changes

  return createPortal(
    <div className="document-properties-backdrop">
      <section className="document-properties-workspace" role="dialog" aria-modal="true"
        aria-labelledby="document-properties-title" ref={dialog} tabIndex={-1}>
        <header className="document-properties-head">
          <div>
            <h2 id="document-properties-title">Edit PDF title and language in a copy</h2>
            <p>Choose a saved plain static PDF. Saving rewrites a separate full PDF copy; the source and open binder stay unchanged.</p>
          </div>
          <button type="button" onClick={close} disabled={saving} aria-label="Close document properties">Close</button>
        </header>
        <div className="document-properties-source">
          <button type="button" ref={chooseButton} onClick={() => void choose()} disabled={choosingRef.current || saving}>
            {selection ? 'Choose another PDF…' : 'Choose PDF…'}
          </button>
          {selection && <strong dir="auto" title={selection.name}>{selection.name}</strong>}
          {choosing && <span role="status">Loading PDF…</span>}
        </div>
        {error && <p className="document-properties-error" role="alert">{error}</p>}
        {notice && <p className="document-properties-notice" role="status">{notice}</p>}
        {selection && <>
          <div className="document-properties-current">
            <h3>Current PDF properties</h3>
            <dl>
              <div><dt>Title</dt><dd dir="auto">{shown(selection.info.title)}</dd></div>
              <div><dt>Language</dt><dd dir="auto">{shown(selection.info.language)}</dd></div>
              <div><dt>Display document title preference</dt><dd>{displayPreference(selection.info.display_doc_title)} · preserved</dd></div>
            </dl>
          </div>
          {!saved && <>
            <div className="document-properties-edits">
              <h3>Proposed changes</h3>
              <label className="document-properties-option">
                <input type="checkbox" checked={changeTitle} onChange={(event) => optTitle(event.target.checked)}
                  disabled={saving || choosing} /> Change title
              </label>
              <input aria-label="New PDF title" value={title} onChange={(event) => amendTitle(event.target.value)}
                disabled={!changeTitle || saving || choosing} maxLength={512} placeholder="New title" />
              <label className="document-properties-option">
                <input type="checkbox" checked={changeLanguage} onChange={(event) => optLanguage(event.target.checked)}
                  disabled={saving || choosing} /> Change language
              </label>
              <input aria-label="New PDF language" value={language} onChange={(event) => amendLanguage(event.target.value)}
                disabled={!changeLanguage || saving || choosing} maxLength={20} placeholder="en-US" />
              <p>Enter a language tag such as en-US. A selected value must differ from the current value.</p>
            </div>
            {!preview && <p className="document-properties-guidance" aria-live="polite">{draft.issue}</p>}
            <div className="document-properties-actions">
              <button type="button" ref={previewButton} onClick={() => void makePreview()}
                disabled={!!draft.issue || choosing || previewing || saving}>Preview changes</button>
              {previewing && <span role="status">Preparing preview…</span>}
            </div>
          </>}
          {preview && proposed && <section className="document-properties-preview" aria-label="Exact property changes">
            <h3>Before → after</h3>
            {preview.reply.changed_fields.includes('title') && <div>
              <strong>Title</strong><span dir="auto">{shown(selection.info.title)}</span><span aria-hidden="true">→</span>
              <span dir="auto">{proposed.title}</span>
            </div>}
            {preview.reply.changed_fields.includes('language') && <div>
              <strong>Language</strong><span dir="auto">{shown(selection.info.language)}</span><span aria-hidden="true">→</span>
              <span dir="auto">{proposed.language}</span>
            </div>}
            <p>Display document title preference: {displayPreference(preview.reply.display_doc_title)} · unchanged</p>
            <p>This preview is bound to these exact values. Editing either value requires a new preview.</p>
            <button type="button" ref={saveButton} onClick={() => void save()} disabled={saving || choosing}>
              {saving ? 'Saving…' : 'Save edited copy…'}
            </button>
          </section>}
          {saved && <p className="document-properties-saved" role="status">
            Edited copy saved as <strong dir="auto">{saved.name}</strong>.
            {saved.cleanupIncomplete && ' A temporary file could not be removed from the destination folder.'}
          </p>}
        </>}
      </section>
    </div>, document.body
  )
}
