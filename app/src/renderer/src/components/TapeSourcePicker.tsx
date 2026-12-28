import { useEffect, useMemo, useRef, useState } from 'react'
import { plainError } from '../../../shared/plain-errors'
import { formatAmount, sourceOf, tapeSourceIdentity, type Session } from '../session'
import { printedFigures, type TapeSourceCandidate } from '../printed-figures'

export function TapeSourcePicker({ session, defaultPageId, onPick, onCancel }: {
  session: Session
  defaultPageId: string
  onPick: (candidate: TapeSourceCandidate) => void
  onCancel: () => void
}): React.JSX.Element {
  const [pageId, setPageId] = useState(defaultPageId)
  const [items, setItems] = useState<TapeSourceCandidate[]>([])
  const [loading, setLoading] = useState(false)
  const [message, setMessage] = useState('')
  const [query, setQuery] = useState('')
  const search = useRef<HTMLInputElement>(null)
  const page = session.pages.find((p) => p.id === pageId)
  const source = page ? sourceOf(session, page) : undefined
  const identity = page ? tapeSourceIdentity(session, page) : undefined

  useEffect(() => { search.current?.focus() }, [])

  useEffect(() => {
    let live = true
    setItems([])
    if (!page || !source?.fingerprint?.sha256 || !identity?.fingerprint) {
      setMessage('This page has no verified source identity; a figure cannot be linked.')
      setLoading(false)
      return
    }
    setLoading(true)
    setMessage('')
    void window.wpt.pageWords(source.path, page.index, source.fingerprint.sha256)
      .then((res) => {
        if (!live) return
        if (!res.ok) throw new Error(res.error || 'Text extraction failed')
        const data = res.text as { pages?: Array<{ words?: unknown[]; words_truncated?: boolean; source?: string }> } | undefined
        const extracted = data?.pages?.[0]
        if (!extracted || extracted.source !== 'pdf' || extracted.words_truncated) {
          setMessage(extracted?.words_truncated ? 'This page has too many words to select safely.' : 'No selectable printed text on this page.')
          return
        }
        const found = printedFigures(extracted.words ?? [], page, identity.fingerprint!, identity.sourceIndex)
        setItems(found)
        if (!found.length) setMessage('No whole printed figures were found on this page.')
      })
      .catch((error) => { if (live) setMessage(plainError(error, 'The source page could not be read.')) })
      .finally(() => { if (live) setLoading(false) })
    return () => { live = false }
  }, [pageId, page?.rotate, page?.crop, page?.index, source?.path, source?.fingerprint?.sha256, identity?.fingerprint, identity?.sourceIndex])

  const visible = useMemo(() => items.filter((candidate) =>
    `${candidate.source.text} ${candidate.context}`.toLowerCase().includes(query.toLowerCase())), [items, query])

  return (
    <div className="kp-source-picker" role="region" aria-label="Choose printed figure"
      onKeyDown={(event) => {
        if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); onCancel() }
      }}>
      <div className="kp-source-head"><strong>Choose printed figure</strong><button onClick={onCancel}>Cancel</button></div>
      <label>Page <select value={pageId} onChange={(event) => setPageId(event.target.value)}>
        {session.pages.map((p, i) => <option value={p.id} key={p.id}>{i + 1} · {sourceOf(session, p)?.name ?? 'Unavailable'}</option>)}
      </select></label>
      <input ref={search} type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Find amount or nearby text" aria-label="Find printed figure" />
      {loading && <p role="status">Reading page…</p>}
      {!loading && message && <p role="status">{message}</p>}
      <div className="kp-source-list">
        {visible.map((candidate, i) => <button key={`${candidate.source.rect.join(',')}:${i}`} onClick={() => onPick(candidate)}>
          <strong>{candidate.negative ? '−' : ''}{formatAmount(candidate.value)}</strong><span>{candidate.context}</span>
        </button>)}
      </div>
    </div>
  )
}

export type { TapeSourceCandidate } from '../printed-figures'
