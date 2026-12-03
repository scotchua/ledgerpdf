import { useEffect, useRef, useState } from 'react'
import { TICKMARK_PRESETS, tokenGlyph, type Session, legendEntries } from '../session'
import { adjacentMark, markLocations, type MarkLocation } from '../mark-navigation'

/**
 * What the tickmarks in this binder MEAN.
 *
 * A binder full of unexplained letters is the classic peer-review finding: the
 * preparer knew that "GL" meant agreed to the general ledger, and whoever picks
 * the file up in three years does not. So the legend is not decoration — it is
 * the part that makes the marks evidence.
 *
 * Two deliberate choices:
 *
 * - It lists only marks ACTUALLY USED. A legend showing a firm's whole palette
 *   tells a reader that fourteen tickmarks were available, not what the six in
 *   front of them mean, and every unused row invites "where is that one?"
 * - The presets are a starting point a firm edits, not a standard being
 *   asserted. Legends are firm-defined; ours would be a house style at best.
 */
export function LegendMenu({
  session,
  onMeaning,
  onAddStamp,
  onAddPage,
  selectedMarkId,
  onNavigateMark,
  busy
}: {
  session: Session
  onMeaning: (token: string, meaning: string) => void
  onAddStamp: (token: string, meaning: string) => void
  onAddPage: () => void
  selectedMarkId: string | null
  onNavigateMark: (location: MarkLocation) => void
  busy: boolean
}): React.JSX.Element {
  const [open, setOpen] = useState(false)
  const [finding, setFinding] = useState(false)
  const [filterKey, setFilterKey] = useState('')
  const wrap = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const away = (e: PointerEvent): void => {
      if (!wrap.current?.contains(e.target as Node)) setOpen(false)
    }
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        setOpen(false)
      }
    }
    document.addEventListener('pointerdown', away)
    document.addEventListener('keydown', esc, true)
    return () => {
      document.removeEventListener('pointerdown', away)
      document.removeEventListener('keydown', esc, true)
    }
  }, [open])

  const inUse = legendEntries(session)
  const allMarks = markLocations(session)
  const tokens = [...new Set(allMarks.map((mark) => mark.token))].sort()
  const graphicDefinitions = inUse.filter((row) => row.assetId)
  const graphicKey = (row: { token: string; assetId?: string; meaning: string }): string =>
    `graphic:${JSON.stringify([row.token, row.assetId, row.meaning])}`
  const filterOptions = [
    { key: '', label: 'All marks', token: undefined as string | undefined,
      graphicFilter: undefined as { assetId?: string; meaning?: string } | undefined },
    ...tokens.map((value) => ({ key: `token:${value}`, label: value, token: value,
      graphicFilter: undefined as { assetId?: string; meaning?: string } | undefined })),
    ...graphicDefinitions.map((row) => ({ key: graphicKey(row),
      label: `${row.token} · ${row.meaning} · artwork ${row.assetId!.slice(0, 12)}`,
      token: row.token, graphicFilter: { assetId: row.assetId, meaning: row.meaning } }))
  ]
  const selectedFilter = filterOptions.find((option) => option.key === filterKey) ?? filterOptions[0]
  const matches = markLocations(session, selectedFilter.token, selectedFilter.graphicFilter)
  const selectedIndex = matches.findIndex((mark) => mark.id === selectedMarkId)
  const undefinedCount = inUse.filter((r) => !r.meaning).length
  const palette = new Set(session.stamps ?? [])
  // Offer only what is not already available and not already explained:
  // - in the palette, or a fixed toolbar tool (tick, cross, note, F)
  // - or already carrying a meaning, which is all a fixed tool needs from here
  const spare = TICKMARK_PRESETS.filter(
    (p) =>
      !palette.has(p.token) &&
      !['tick', 'cross', 'note'].includes(p.token) &&
      !session.legend?.[p.token]
  )

  return (
    <span className="legendmenu" ref={wrap}>
      <button
        className={open ? 'on' : ''}
        onClick={() => setOpen((v) => !v)}
        title="What each tickmark in this binder means — and add the legend to the binder as a page"
      >
        {/* The dot is the only thing in this menu a reviewer needs to see from
            the outside: marks are in use with no meaning recorded. */}
        Legend{undefinedCount ? ' •' : ''}
      </button>

      {open && (
        <div className="menu legend-panel">
          <button className="mark-navigator-toggle" type="button" aria-expanded={finding}
            onClick={() => setFinding((value) => !value)}>
            {finding ? 'Hide mark navigator' : `Find marks (${allMarks.length})`}
          </button>
          {finding && (
            <div className="mark-navigator" aria-label="Mark navigator">
              <label htmlFor="mark-navigator-filter">Mark type or graphic definition</label>
              <select id="mark-navigator-filter" value={selectedFilter.key} onChange={(event) => setFilterKey(event.target.value)}>
                {filterOptions.map((option) => <option key={option.key} value={option.key}>{option.label}</option>)}
              </select>
              <div className="mark-navigator-controls">
                <button type="button" disabled={!matches.length} aria-label="Previous mark"
                  onClick={() => { const next = adjacentMark(matches, selectedMarkId, -1); if (next) onNavigateMark(next) }}>Previous</button>
                <span aria-live="polite">{selectedIndex < 0 ? 0 : selectedIndex + 1} of {matches.length}</span>
                <button type="button" disabled={!matches.length} aria-label="Next mark"
                  onClick={() => { const next = adjacentMark(matches, selectedMarkId, 1); if (next) onNavigateMark(next) }}>Next</button>
              </div>
              {matches.length === 0 && <p className="menu-note">No matching marks in this binder.</p>}
              <div className="mark-navigator-results">
                {matches.map((mark) => (
                  <button key={mark.id} type="button" className={mark.id === selectedMarkId ? 'on' : ''}
                    aria-current={mark.id === selectedMarkId ? 'true' : undefined}
                    onClick={() => onNavigateMark(mark)}>
                    <strong>{mark.token}</strong> · Binder page {mark.pageNumber} · {mark.pageContext}
                    {mark.context && <small>{mark.context}</small>}
                  </button>
                ))}
              </div>
            </div>
          )}
          <div className="menu-title">Tickmarks in this binder</div>
          {inUse.length === 0 ? (
            <p className="menu-note">
              No review marks placed yet. Once you mark up a page, every mark you used shows up here
              to be given a meaning.
            </p>
          ) : (
            <div className="legend-rows">
              {inUse.map((r) => (
                <div key={r.assetId ? JSON.stringify([r.token, r.assetId, r.meaning]) : r.token} className="legend-row">
                  <span className="legend-glyph">{r.glyph}</span>
                  {r.assetId && session.graphicAssets?.[r.assetId] && <img
                    src={`data:image/png;base64,${session.graphicAssets[r.assetId].pngBase64}`}
                    alt="Pinned stamp artwork" style={{ width: 30, height: 30, objectFit: 'contain' }} />}
                  <input
                    readOnly={!!r.assetId}
                    aria-label={r.assetId ? `Meaning recorded when ${r.token} was placed` : `Meaning for ${r.token}`}
                    value={r.meaning}
                    placeholder="What does this mark mean?"
                    maxLength={120}
                    onChange={(e) => onMeaning(r.token, e.target.value)}
                  />
                  <span className="legend-count" title="How many times this mark is used">
                    ×{r.count}
                  </span>
                  {r.assetId && <button type="button" style={{ minHeight: 44, minWidth: 44 }}
                    aria-label={`Find ${r.token} with meaning ${r.meaning} and artwork ${r.assetId.slice(0, 12)}`}
                    onClick={() => { setFilterKey(graphicKey(r)); setFinding(true) }}>Find</button>}
                </div>
              ))}
            </div>
          )}

          {spare.length > 0 && (
            <>
              <div className="menu-title">Add to your palette</div>
              <p className="menu-note">
                A starting set, not a standard — every firm defines its own. Click one to add it to
                your stamps with its meaning already filled in, then edit the wording to match your
                firm.
              </p>
              <div className="legend-presets">
                {spare.map((p) => (
                  <button
                    key={p.token}
                    className="legend-preset"
                    onClick={() => onAddStamp(p.token, p.meaning)}
                    title={p.meaning}
                  >
                    <span className="legend-glyph">{tokenGlyph(p.token)}</span>
                    <span className="legend-preset-name">{p.meaning}</span>
                  </button>
                ))}
              </div>
            </>
          )}

          <div className="menu-title">In the binder</div>
          <p className="menu-note">
            Adds the legend as a real page at the front of the binder — a normal page you can move,
            rename or delete. Run it again after marking up more and it replaces the old one.
          </p>
          <button className="legend-addpage" disabled={busy || !inUse.length} onClick={onAddPage}>
            Add legend page
          </button>
        </div>
      )}
    </span>
  )
}
