import { useLayoutEffect, useRef } from 'react'
import { escapeCompareBidi, type CompareRangeRow, type CompareSelection } from '../../../shared/compare-pages'
import { overviewCategory, overviewFlags } from './compare-document-categories'

export interface DocumentOverview {
  start: number
  rows: CompareRangeRow[]
  beforeSha256: string
  afterSha256: string
  beforeCount: number
  afterCount: number
  stopped: boolean
}

interface Props {
  before: CompareSelection
  after: CompareSelection
  overview: DocumentOverview | null
  startDraft: string
  onStartDraft: (value: string) => void
  busy: boolean
  error: string
  onStart: () => void
  onResume: () => void
  onNextWindow: () => void
  onStop: () => void
  onDiscard: () => void
  onRow: (row: CompareRangeRow) => void
}

export function CompareDocumentOverview({ before, after, overview, startDraft, onStartDraft,
  busy, error, onStart, onResume, onNextWindow, onStop, onDiscard, onRow }: Props): React.JSX.Element {
  const stopButton = useRef<HTMLButtonElement>(null)
  const nextButton = useRef<HTMLButtonElement>(null)
  const startButton = useRef<HTMLButtonElement>(null)
  const wasBusy = useRef(false)
  useLayoutEffect(() => {
    if (busy) stopButton.current?.focus()
    else if (wasBusy.current) (nextButton.current ?? startButton.current)?.focus()
    wasBusy.current = busy
  }, [busy])
  const total = Math.max(before.pageCount, after.pageCount)
  const examined = overview?.rows.length ?? 0
  const end = overview ? Math.min(total, overview.start + 200) : 0
  const next = overview ? overview.start + examined : 0
  const remaining = Math.max(0, total - next)
  const inWindow = overview ? Math.max(0, end - next) : 0
  return <section className="compare-overview" aria-label="Document comparison overview">
    <div className="compare-overview-intro">
      <div><h3>Compare document positions</h3>
        <p>Compare up to 200 positions from the chosen start. Pages pair by physical position; an inserted page can shift later rows. This does not align matching workpapers.</p></div>
      <div className="compare-overview-start">
        <label>Start at physical position
          <input type="number" min={1} max={total} inputMode="numeric" value={startDraft} disabled={busy}
            aria-label="Document comparison start position"
            onChange={(event) => onStartDraft(event.target.value)}
            onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); onStart() } }} />
        </label>
        <button ref={startButton} type="button" className="primary" disabled={busy} onClick={onStart}>Compare this range</button>
      </div>
    </div>
    <p className="compare-overview-sources">Pinned PDFs: Before <bdi dir="auto">{escapeCompareBidi(before.name)}</bdi>
      <code title={before.sha256}> SHA-256 {before.sha256.slice(0, 12)}…</code> · {before.pageCount} pages;
      After <bdi dir="auto">{escapeCompareBidi(after.name)}</bdi>
      <code title={after.sha256}> SHA-256 {after.sha256.slice(0, 12)}…</code> · {after.pageCount} pages.</p>
    {error && <p className="compare-error" role="alert">{error}</p>}
    {overview && <>
      <p className="compare-overview-progress" role="status">
        {examined ? `Examined physical positions ${overview.start + 1}–${next} of ${total}.` : 'No positions examined yet.'}
        {' '}This overview holds at most 200 positions, checked in batches of up to 8.
        {remaining ? ` ${remaining} later position${remaining === 1 ? '' : 's'} not examined here.` : ' All positions through the end were examined.'}
        {overview.start ? ` Earlier positions 1–${overview.start} are outside this overview.` : ''}
        {overview.stopped ? ' Current scan stopped.' : ''}
      </p>
      <div className="compare-overview-actions">
        {busy && <button ref={stopButton} type="button" onClick={onStop}>Stop current batch</button>}
        {inWindow > 0 && !busy && <button ref={nextButton} type="button" className="primary" onClick={onResume}>
          Resume remaining positions</button>}
        {inWindow === 0 && remaining > 0 && <button ref={nextButton} type="button" className="primary"
          disabled={busy} onClick={onNextWindow}>Start next 200 positions</button>}
        <button type="button" onClick={onDiscard}>Discard overview</button>
      </div>
      <ol className="compare-overview-rows" start={overview.start + 1}>
        {overview.rows.map((row) => {
          const category = overviewCategory(row)
          const flags = overviewFlags(row)
          return <li key={row.page}>
            <button type="button" data-compare-position={row.page} disabled={busy} onClick={() => onRow(row)}
              aria-label={`Physical position ${row.page + 1}: ${category}${flags.length ? `. ${flags.join('; ')}` : ''}. Open detail.`}>
              <span className="compare-overview-position">{row.page + 1}</span>
              <span className="compare-overview-category">{category}</span>
              <span className="compare-overview-flags">{flags.join(' · ') || (row.kind === 'pair' ? 'Native text complete; no sampled change found' :
                row.kind === 'unavailable' ? 'Neither comparison can be treated as clean' : 'No page at this position on one side')}</span>
              <span aria-hidden="true">›</span>
            </button>
          </li>
        })}
      </ol>
      {!overview.rows.length && !busy && <p>No completed rows in this overview.</p>}
    </>}
  </section>
}
