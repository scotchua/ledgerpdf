import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { COMMENT_REPLY_SAVED_NOTICE, type CommentReplyDraft, type CommentReplyPreview, type CommentReplySaved,
  type CommentReplySelection } from '../../../shared/comment-reply'
import { NATIVE_NOTE_AUTHOR_MAX, NATIVE_NOTE_CONTENTS_MAX, normalizeNoteAuthor, normalizeNoteContents,
  validNoteAuthor, validNoteContents, visibleNoteAuthor } from '../../../shared/native-note'
import { displayCommentText } from '../../../shared/source-comments'
import type { CommentReplyTarget } from '../comment-reply-target'

/** Drop Electron's "Error invoking remote method" wrapper; only fixed text crosses IPC. */
function message(error: unknown): string {
  const raw = error instanceof Error ? error.message : ''
  const at = raw.lastIndexOf('Error: ')
  return (at >= 0 ? raw.slice(at + 7) : raw) || 'The reply copy could not be prepared safely.'
}

const KIND_NAME = { Text: 'Note', Highlight: 'Highlight', Underline: 'Underline', StrikeOut: 'Strikethrough' } as const

/**
 * Reply to one listed note or highlight in a separate copy of its PDF. The person
 * writes the full author and the reply, reviews the preview drawn from the new copy,
 * then names a new file in the native save dialog. Nothing is written until that
 * last step, canceling it changes nothing, and neither the source PDF nor the open
 * binder is ever modified. The parent is the exact comment the person chose; the
 * reply is never attached by author, text or position.
 */
export function CommentReplyWorkspace({ target, onClose }: { target: CommentReplyTarget; onClose: () => void }): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const firstField = useRef<HTMLInputElement>(null)
  const done = useRef<HTMLButtonElement>(null)
  const generation = useRef(0)
  const selectionRef = useRef<CommentReplySelection | null>(null)
  const closeRef = useRef<() => void>(() => {})
  const saveInFlight = useRef(false)
  const [selection, setSelection] = useState<CommentReplySelection | null>(null)
  const [author, setAuthor] = useState('')
  const [contents, setContents] = useState('')
  const [preview, setPreview] = useState<{ result: CommentReplyPreview; draft: CommentReplyDraft } | null>(null)
  const [saved, setSaved] = useState<CommentReplySaved | null>(null)
  const [opening, setOpening] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  selectionRef.current = selection

  const authorOk = validNoteAuthor(author)
  const contentsOk = validNoteContents(contents)
  const draft = useMemo((): CommentReplyDraft | null => authorOk && contentsOk
    ? { author: normalizeNoteAuthor(author), contents: normalizeNoteContents(contents) } : null,
  [author, contents, authorOk, contentsOk])
  const current = preview && draft && preview.draft.author === draft.author &&
    preview.draft.contents === draft.contents ? preview.result : null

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
    if (target.page.available) {
      setOpening(true)
      window.wpt.commentReplyOpen({ ...target.page.request, parentId: target.comment.sourceCommentId }).then((opened) => {
        if (run !== generation.current) { void window.wpt.commentReplyClose(opened.replyId).catch(() => {}); return }
        setSelection(opened)
      }).catch((cause) => { if (run === generation.current) setError(message(cause)) })
        .finally(() => { if (run === generation.current) setOpening(false) })
    }
    dialog.current?.focus({ preventScroll: true })
    return () => {
      ++generation.current
      if (selectionRef.current) void window.wpt.commentReplyClose(selectionRef.current.replyId).catch(() => {})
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

  const review = async (): Promise<void> => {
    if (!selection || !draft || opening || previewing || saving) return
    const run = ++generation.current
    const asked = draft
    setPreviewing(true); setPreview(null); setError(''); setNotice('')
    try {
      const result = await window.wpt.commentReplyPreview(selection.replyId, asked)
      if (run !== generation.current) return
      if (result.source_sha256 !== selection.source_sha256 || result.page_index !== selection.page_index ||
          result.parent.id !== selection.parent.id ||
          result.author !== visibleNoteAuthor(asked.author, 'user') || result.contents !== asked.contents)
        throw new Error('The preview no longer matches this reply. Preview again.')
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
      const result = await window.wpt.commentReplySave(selection.replyId, preview.draft, preview.result.preview_id)
      if (run === generation.current && result) setSaved(result)
      else if (run === generation.current) setNotice('Save canceled. Nothing was written. You can save this reply when ready.')
    } catch (cause) {
      if (run === generation.current) {
        const detail = message(cause)
        setError(detail)
        if (/changed|open the comment again|no longer in its pdf/i.test(detail)) setPreview(null)
      }
    } finally {
      saveInFlight.current = false
      if (run === generation.current) setSaving(false)
    }
  }

  const info = selection
  const parent = info?.parent
  const busy = opening || previewing || saving
  const page = target.page
  const parentAuthor = parent?.author === undefined ? '' : displayCommentText(parent.author)
  const parentText = parent?.contents === undefined ? '' : displayCommentText(parent.contents)

  return createPortal(<div className="extract-pages-backdrop">
    <section ref={dialog} role="dialog" aria-modal="true" aria-label="Reply to a comment in a copy"
      className="extract-pages-workspace note-copy-workspace reply-copy-workspace" tabIndex={-1} onKeyDown={trapKeys}>
      <header className="extract-pages-head"><div><h2>Reply to a comment in a copy</h2>
        <p>A plain-text reply in a new PDF file. The original PDF and the open binder are not changed.</p></div>
        <button type="button" aria-label="Cancel adding a reply" onClick={close} disabled={saving}>Cancel</button></header>
      {!page.available && <p className="extract-pages-error" role="alert">
        Binder page {page.pageNumber} cannot receive a reply copy. {page.reason}</p>}
      {opening && <p role="status">Reading the comment from its original PDF…</p>}
      {error && <p className="extract-pages-error" role="alert">{error}</p>}
      {saved ? <div className="extract-pages-saved" role="status"><h3>PDF with reply saved</h3>
        <p>{saved.output}</p>
        <p>{COMMENT_REPLY_SAVED_NOTICE}</p>
        {saved.cleanupIncomplete && <p className="extract-pages-notice">The PDF was saved successfully, but its private temporary copy could not be cleaned up.</p>}
        <button ref={done} type="button" onClick={close}>Done</button></div> : info && parent && <>
        <section className="reply-copy-parent" aria-label="Comment being replied to">
          <p className="note-copy-source">Replying to {KIND_NAME[parent.kind]} {parent.ordinal} on physical page {info.page_index + 1} of {info.page_count} in <bdi>{info.name}</bdi>
            {parentAuthor ? <> by <bdi>{parentAuthor}</bdi></> : null}
            {parent.reply_count > 0 ? `. It already has ${parent.reply_count} repl${parent.reply_count === 1 ? 'y' : 'ies'}, which are kept.` : '.'}</p>
          {parentText && <blockquote className="reply-copy-parent-text"><bdi>{parentText}</bdi></blockquote>}
        </section>
        <label className="note-copy-field">Author (full name, up to {NATIVE_NOTE_AUTHOR_MAX} characters)
          <input ref={firstField} type="text" aria-label="Reply author" value={author} disabled={busy}
            aria-invalid={author !== '' && !authorOk}
            onChange={event => { invalidate(); setAuthor(event.target.value) }} />
        </label>
        <label className="note-copy-field">Reply text (up to {NATIVE_NOTE_CONTENTS_MAX.toLocaleString('en-US')} characters)
          <textarea aria-label="Reply text" rows={4} value={contents} disabled={busy}
            aria-invalid={contents !== '' && !contentsOk}
            onChange={event => { invalidate(); setContents(event.target.value) }} />
        </label>
        <p className="note-copy-bounds">
          Readers show the author exactly as typed. The reply is saved as a plain PDF comment attached to this exact note or highlight, not a LedgerPDF review mark.
        </p>
        <div className="note-copy-stage-wrap">
          <div className="note-copy-stage reply-copy-page">
            <img alt={`Page ${info.page_index + 1} as displayed`} draggable={false}
              src={`data:image/png;base64,${current?.after_png ?? info.before_png ?? ''}`} />
          </div>
        </div>
        {!authorOk || !contentsOk
          ? <p className="extract-pages-input-error" role="status">{!authorOk ? 'Enter an author.' : 'Enter the reply text.'}</p> : null}
        <div className="extract-pages-actions">
          <button type="button" onClick={() => void review()} disabled={!draft || busy}>
            {previewing ? 'Previewing…' : 'Preview reply'}</button>
        </div>
        {current && <section className="extract-pages-preview" role="region" aria-label="Reply preview">
          <h3>Review before saving</h3>
          <p>Shown by readers as <bdi>{displayCommentText(current.author)}</bdi>, a reply to {KIND_NAME[parent.kind]} {parent.ordinal}. The page above is drawn from the new copy.</p>
          <div className="extract-pages-actions"><button className="extract-pages-primary" type="button"
            onClick={() => void save()} disabled={saving}>Save copy…</button></div>
        </section>}
        {notice && <p className="extract-pages-notice" role="status">{notice}</p>}
      </>}
      <footer>Saving asks for a new filename. An existing file is never replaced. Cancel at any step to change nothing.</footer>
    </section>
  </div>, document.body)
}
