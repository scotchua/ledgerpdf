import { useEffect, useMemo, useRef, useState } from 'react'
import {
  formatAmount,
  parseMoney,
  sourceOf,
  tapeSourceIdentity,
  type BinderPage,
  type Session,
  type TapeSource
} from '../session'

type Word = { t: string; box: [number, number, number, number]; row?: string }
type Candidate = { source: TapeSource; value: number; negative: boolean; context: string }

function validWord(value: unknown): value is Word {
  if (!value || typeof value !== 'object') return false
  const word = value as Partial<Word>
  return typeof word.t === 'string' && Array.isArray(word.box) && word.box.length === 4 &&
    word.box.every((n) => typeof n === 'number' && Number.isFinite(n) && n >= 0 && n <= 1) &&
    word.box[0] < word.box[2] && word.box[1] < word.box[3]
}

/** Engine words are in the PDF's intrinsic display frame. Apply the user's turn. */
function rotatedRect(box: Word['box'], degrees: number): Word['box'] {
  const turn = ((degrees % 360) + 360) % 360
  const corners: Array<[number, number]> = [[box[0], box[1]], [box[2], box[1]], [box[2], box[3]], [box[0], box[3]]]
  const points = corners.map(([x, y]): [number, number] =>
    turn === 90 ? [1 - y, x] : turn === 180 ? [1 - x, 1 - y] : turn === 270 ? [y, 1 - x] : [x, y])
  return [Math.min(...points.map((p) => p[0])), Math.min(...points.map((p) => p[1])),
    Math.max(...points.map((p) => p[0])), Math.max(...points.map((p) => p[1]))]
}

function candidates(words: Word[], page: BinderPage, fingerprint: string, sourceIndex: number): Candidate[] {
  return words.flatMap((word) => {
    // A whole extracted word gives us an exact character box. Mixed text runs
    // cannot be narrowed honestly with this API, so they are not link targets.
    if (!/^(?:\(?[-−]?[£€$]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?\)?|\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?-)$/.test(word.t)) return []
    const read = parseMoney(word.t)
    if (!read || !Number.isSafeInteger(read.cents)) return []
    const nearby = (typeof word.row === 'string' && word.row.trim() ? word.row : word.t).slice(0, 150)
    return [{
      source: { page: page.id, rect: rotatedRect(word.box, page.rotate), text: word.t,
        fingerprint, sourceIndex },
      value: Math.abs(read.cents) / 100,
      negative: read.cents < 0,
      context: nearby || word.t
    }]
  })
}

function matchedSourceWord(words: unknown[], page: BinderPage, source: TapeSource): Word | undefined {
  return words.filter(validWord).find((word) => {
    if (word.t !== source.text) return false
    const rect = rotatedRect(word.box, page.rotate)
    return rect.every((n, i) => Math.abs(n - source.rect[i]) < 0.003)
  })
}

export function sourceWordPresent(words: unknown[], page: BinderPage, source: TapeSource): boolean {
  return !!matchedSourceWord(words, page, source)
}

/** A display-only row label from the verified extraction; never stored on the tape. */
export function sourceWordContext(words: unknown[], page: BinderPage, source: TapeSource): string | undefined {
  return matchedSourceWord(words, page, source)?.row?.trim() || undefined
}

export function TapeSourcePicker({ session, defaultPageId, onPick, onCancel }: {
  session: Session
  defaultPageId: string
  onPick: (candidate: Candidate) => void
  onCancel: () => void
}): React.JSX.Element {
  const [pageId, setPageId] = useState(defaultPageId)
  const [items, setItems] = useState<Candidate[]>([])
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
        const found = candidates((extracted.words ?? []).filter(validWord), page, identity.fingerprint!, identity.sourceIndex)
        setItems(found)
        if (!found.length) setMessage('No whole printed figures were found on this page.')
      })
      .catch((error) => { if (live) setMessage(error instanceof Error ? error.message : 'Source unavailable') })
      .finally(() => { if (live) setLoading(false) })
    return () => { live = false }
  }, [pageId, page?.rotate, page?.index, source?.path, source?.fingerprint?.sha256, identity?.fingerprint, identity?.sourceIndex])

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

export type { Candidate as TapeSourceCandidate }
