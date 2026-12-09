import { useEffect, useId, useRef, useState } from 'react'
import { displayCommentText } from '../../../shared/source-comments'
import { formatBinderPageLabel, sourceOf, type Session } from '../session'
import type { NativeNotePage } from '../native-note-page'
import {
  commentsErrorText, useBinderComments,
  type BinderComment, type CommentKind, type CommentsPlan
} from '../useBinderComments'

const KIND_NAME: Record<CommentKind, string> = { Text: 'Note', Highlight: 'Highlight' }

/**
 * The native PDF notes and highlights saved inside the binder's source files, in
 * the navigation sidebar. Read-only: choosing a row only moves the viewer and
 * draws a temporary location indicator. It never edits a source, a LedgerPDF
 * review mark, the undo history or the saved binder.
 */
export function CommentsPanel({ session, plan, currentId, activeId, onReveal, onClear, onAddNote, onAddHighlight, notePage }: {
  session: Session
  plan: CommentsPlan
  /** The page the viewer is on. A late source check never overrides a newer move to another page. */
  currentId: string | null
  /** The comment whose location indicator is showing, if any. */
  activeId: string | null
  onReveal: (comment: BinderComment) => void
  onClear: () => void
  /** Opens the separate-copy sticky note workflow for the page being viewed. */
  onAddNote?: () => void
  /** Opens the separate-copy text highlight workflow for the page being viewed. */
  onAddHighlight?: () => void
  /** What the current page offers those workflows; its reason is shown when unavailable. */
  notePage?: NativeNotePage | null
}): React.JSX.Element {
  const [open, setOpen] = useState(false)
  const [kind, setKind] = useState<CommentKind | ''>('')
  const [notice, setNotice] = useState('')
  const [checking, setChecking] = useState(false)
  const { state, more, reload, confirm } = useBinderComments(plan, open, kind)
  const bodyId = useId()
  const list = useRef<HTMLDivElement>(null)
  const choice = useRef(0)
  const latestKey = useRef(plan.key)
  latestKey.current = plan.key
  const latestPage = useRef(currentId)
  latestPage.current = currentId
  const clear = useRef(onClear)
  clear.current = onClear

  // Leaving a listing (new binder state, filter, or collapsing) ends its indicator and any pending choice.
  useEffect(() => {
    setNotice('')
    setChecking(false)
    return () => { choice.current += 1; clear.current() }
  }, [plan.key, kind, open])

  const choose = async (comment: BinderComment): Promise<void> => {
    const mine = ++choice.current
    const startedAt = plan.key
    const startedOn = latestPage.current
    setNotice('')
    setChecking(true)
    try {
      const result = await confirm(comment)
      // A page change made while the source was being checked wins over this late result.
      if (mine !== choice.current || latestKey.current !== startedAt || latestPage.current !== startedOn) return
      if (result.status === 'found') onReveal(result.comment)
      else if (result.status === 'missing') {
        setNotice('That comment is no longer in its source. The list was refreshed.')
        reload()
      }
    } catch (error) {
      if (mine === choice.current && latestKey.current === startedAt) setNotice(commentsErrorText(error))
    } finally {
      if (mine === choice.current) setChecking(false)
    }
  }

  const pageIndex = new Map(session.pages.map((page, index) => [page.id, index]))
  const rows = state.comments
  const unavailable = plan.pages.length === 0
  const status = !open ? '' :
    unavailable ? 'No page has a verified PDF source to read comments from.' :
    state.error ? state.error :
    state.loading && !rows.length ? 'Reading comments…' :
    !rows.length ? 'No visible PDF notes or highlights.' :
    `${rows.length} comment${rows.length === 1 ? '' : 's'}${state.nextCursor ? ' so far' : ''}.`

  return <section className="panel comments-panel" aria-label="PDF comments">
    <div className="panel-head">
      <button type="button" className="comments-toggle" aria-expanded={open} aria-controls={bodyId}
        onClick={() => setOpen((value) => !value)}>
        <span aria-hidden="true">{open ? '▾' : '▸'}</span> Comments
      </button>
      {open && !unavailable && <button type="button" className="comments-reload" onClick={reload}
        aria-label="Reload PDF comments">Reload</button>}
      {onAddNote && <button type="button" className="comments-add-note" onClick={onAddNote}
        disabled={!notePage?.available}
        aria-label="Add a sticky note to a copy of the current page"
        title={notePage?.available ? 'Add an ordinary PDF sticky note to a new copy of this page’s PDF'
          : notePage ? notePage.reason : 'Select a page first'}>Add note…</button>}
      {onAddHighlight && <button type="button" className="comments-add-highlight" onClick={onAddHighlight}
        disabled={!notePage?.available}
        aria-label="Highlight printed text on a copy of the current page"
        title={notePage?.available ? 'Highlight printed words with a standard PDF highlight in a new copy of this page’s PDF'
          : notePage ? notePage.reason : 'Select a page first'}>Highlight text…</button>}
    </div>
    {(onAddNote || onAddHighlight) && notePage && !notePage.available && open &&
      <p className="comments-note-reason" role="status">Sticky note and highlight copies unavailable: {notePage.reason}</p>}
    {open && <div id={bodyId} className="comments-body"
      onKeyDown={(event) => {
        if (event.key === 'Escape') { event.stopPropagation(); clear.current(); return }
        if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
        const buttons = Array.from(list.current?.querySelectorAll<HTMLButtonElement>('.comments-row') ?? [])
        const at = buttons.indexOf(document.activeElement as HTMLButtonElement)
        if (at < 0) return
        event.preventDefault()
        buttons[Math.min(buttons.length - 1, Math.max(0, at + (event.key === 'ArrowDown' ? 1 : -1)))]?.focus()
      }}>
      <label className="comments-filter">Show
        <select aria-label="Comment kind" value={kind} onChange={(event) => setKind(event.target.value as CommentKind | '')}>
          <option value="">Notes and highlights</option>
          <option value="Text">Notes</option>
          <option value="Highlight">Highlights</option>
        </select>
      </label>
      <div className="comments-status" role="status" aria-live="polite">
        {status}
        {checking && <p>Checking the source…</p>}
        {notice && <p>{notice}</p>}
        {!unavailable && plan.unavailable > 0 && <p>{plan.unavailable} page{plan.unavailable === 1 ? '' : 's'} come from sources without PDF comments.</p>}
        {state.unreadablePages > 0 && <p>{state.unreadablePages} page{state.unreadablePages === 1 ? '' : 's'} could not be read from their reviewed source revision.</p>}
        {state.unlisted > 0 && <p>{state.unlisted} other annotation{state.unlisted === 1 ? '' : 's'} not listed (hidden, unsupported or unsafe).</p>}
      </div>
      <div className="comments-list" ref={list} aria-label="PDF comments">
        {rows.map((comment) => {
          const index = pageIndex.get(comment.pageId)
          const page = index === undefined ? undefined : session.pages[index]
          const logical = index === undefined ? '' : formatBinderPageLabel(session, index)
          const where = `Page ${comment.binderPage}${logical && logical !== String(comment.binderPage) ? ` · ${logical}` : ''}`
          const sourceName = page ? sourceOf(session, page)?.name ?? 'Unknown source' : 'Unknown source'
          const contents = comment.contents === undefined ? '' : displayCommentText(comment.contents)
          const author = comment.author === undefined ? '' : displayCommentText(comment.author)
          return <button type="button" key={comment.id} className="comments-row" data-comment-id={comment.id}
            data-comment-kind={comment.kind} data-page-id={comment.pageId}
            aria-current={comment.id === activeId ? 'true' : undefined}
            aria-label={`${where}, source page ${comment.sourcePage}, ${KIND_NAME[comment.kind]}${author ? ` by ${author}` : ''}${contents ? `: ${contents}` : ''}`}
            onClick={() => void choose(comment)}>
            <span className="comments-row-where">{where} · {KIND_NAME[comment.kind]}{author ? <> · <bdi>{author}</bdi></> : null}</span>
            {contents && <span className="comments-row-text"><bdi>{contents}</bdi></span>}
            <span className="comments-row-origin">{sourceName} · source page {comment.sourcePage}</span>
          </button>
        })}
      </div>
      {state.nextCursor && <button type="button" className="comments-more" disabled={state.loading} onClick={more}>
        {state.loading ? 'Reading…' : 'Show more'}</button>}
    </div>}
  </section>
}
