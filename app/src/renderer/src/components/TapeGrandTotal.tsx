import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { grandTotal } from '../tape-grand-total'
import { formatCalculatorMemoryCents } from '../calculator-memory'
import type { Session } from '../session'

function money(decimal: string): string {
  return decimal.startsWith('-') ? `−$${decimal.slice(1)}` : `$${decimal}`
}
function variance(cents: number): string {
  const decimal = formatCalculatorMemoryCents(cents)
  return money(decimal)
}

/** An explicit, read-only rollup of saved tape records in this binder. */
export function TapeGrandTotal({ session, unplacedBuffer, onClose }: {
  session: Session
  unplacedBuffer: string
  onClose: () => void
}): React.JSX.Element {
  const panel = useRef<HTMLElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const saved = session.tapes ?? []
  const existing = new Set(saved.map(tape => tape.id))
  const missing = selectedIds.filter(id => !existing.has(id))
  const options = useMemo(() => saved.map(tape => {
    try {
      const result = grandTotal(session, [tape.id])
      const row = result.rows.find(item => item.tapeId === tape.id)
      return { tapeId: tape.id, row, error: !row ? 'Tape is unavailable.' : '' }
    } catch (cause) {
      return { tapeId: tape.id, row: null,
        error: cause instanceof Error ? cause.message : 'Tape is unavailable for this total.' }
    }
  }), [session])
  const invalid = selectedIds.some(id => options.find(option => option.tapeId === id)?.error)
  const calculation = useMemo(() => {
    if (!selectedIds.length) return { result: null, error: '' }
    if (missing.length) return { result: null, error: 'A selected tape is missing from the binder.' }
    if (invalid) return { result: null,
      error: options.find(option => selectedIds.includes(option.tapeId) && option.error)?.error ?? 'A selected tape is unavailable.' }
    try {
      const result = grandTotal(session, selectedIds)
      if (result.rows.length !== selectedIds.length ||
          result.rows.some(row => !selectedIds.includes(row.tapeId)))
        return { result: null, error: 'The selected tapes changed. Review the selection.' }
      return { result, error: '' }
    } catch (cause) {
      return { result: null, error: cause instanceof Error ? cause.message : 'Grand total is unavailable.' }
    }
  }, [session, selectedIds, missing.length, invalid, options])

  useEffect(() => {
    const prior = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const background = document.querySelector<HTMLElement>('.app')
    if (background) background.inert = true
    heading.current?.focus()
    return () => {
      if (background) background.inert = false
      if (prior?.isConnected) prior.focus()
    }
  }, [])
  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.isComposing) return
      if (event.key === 'Escape') {
        event.preventDefault(); event.stopPropagation(); closeRef.current()
      } else if (event.key === 'Tab' && panel.current && !panel.current.contains(document.activeElement)) {
        event.preventDefault()
        const controls = [...panel.current.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled)')]
          .filter(item => item.offsetParent !== null)
        ;(event.shiftKey ? controls.at(-1) : controls[0])?.focus()
      }
    }
    document.addEventListener('keydown', onKey, true)
    return () => document.removeEventListener('keydown', onKey, true)
  }, [])

  const toggle = (id: string): void => {
    setSelectedIds(ids => ids.includes(id) ? ids.filter(item => item !== id) : [...ids, id])
  }
  const trapKeys = (event: React.KeyboardEvent): void => {
    event.stopPropagation()
    if (event.key !== 'Tab') return
    const controls = [...(panel.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled)') ?? [])]
      .filter(item => item.offsetParent !== null)
    if (!controls.length) return
    if (document.activeElement === panel.current || document.activeElement === heading.current) {
      event.preventDefault(); (event.shiftKey ? controls.at(-1) : controls[0])?.focus()
    } else if (event.shiftKey && document.activeElement === controls[0]) {
      event.preventDefault(); controls.at(-1)?.focus()
    } else if (!event.shiftKey && document.activeElement === controls.at(-1)) {
      event.preventDefault(); controls[0].focus()
    }
  }

  return createPortal(<div className="grand-total-backdrop">
    <section ref={panel} className="grand-total-workspace" role="dialog" aria-modal="true"
      aria-label="Calculator grand total" tabIndex={-1} onKeyDown={trapKeys}>
      <header className="grand-total-head"><div><h2 ref={heading} tabIndex={-1}>Grand total</h2>
        <p>Select the placed tapes to include.</p></div>
        <button type="button" aria-label="Close Grand total" onClick={onClose}>Close</button></header>
      <p className="grand-total-scope">This sums each saved tape’s displayed result after per-step cent rounding. The current calculator input is excluded until a line is placed. Saved open findings remain visible even when current arithmetic agrees; this is not a new verification.</p>
      {unplacedBuffer && <p className="grand-total-pending" role="status">
        Unplaced calculator input “{unplacedBuffer}” is excluded. Press = on its tape to add the line before including it.
      </p>}
      <div className="grand-total-actions">
        <button type="button" disabled={!saved.length} onClick={() => setSelectedIds(saved.map(tape => tape.id))}>Select all saved tapes</button>
        <button type="button" disabled={!selectedIds.length} onClick={() => setSelectedIds([])}>Clear selection</button>
      </div>
      <section className="grand-total-options" aria-label="Saved tapes">
        <h3>Saved tapes</h3>
        {options.length ? options.map(({ tapeId, row, error }) => <label key={tapeId}
          className={`grand-total-option${selectedIds.includes(tapeId) ? ' is-selected' : ''}`}>
          <input type="checkbox" checked={selectedIds.includes(tapeId)} onChange={() => toggle(tapeId)}
            aria-label={`Include tape ${tapeId}`} />
          {row ? <span><strong>Page {row.pageNumber}{row.pageLabel && row.pageLabel !== String(row.pageNumber) ? ` · ${row.pageLabel}` : ''} · {row.title || 'Untitled tape'}</strong>
            <small>Tape <code>{tapeId}</code> · Total {money(row.decimal)}
              {row.currentDifferenceCents !== null ? ` · Current difference ${variance(row.currentDifferenceCents)}` : ''}
              {row.openFindings.length ? ` · ${row.openFindings.length} open finding${row.openFindings.length === 1 ? '' : 's'}` : ''}</small></span>
            : <span><strong>Tape <code>{tapeId}</code></strong><small>{error}</small></span>}
        </label>) : <p>No saved tapes in this binder.</p>}
        {missing.map(id => <div className="grand-total-missing" key={id}>
          <span>Selected tape <code>{id}</code> is missing from the binder.</span>
          <button type="button" onClick={() => setSelectedIds(ids => ids.filter(item => item !== id))}>Remove missing tape</button>
        </div>)}
      </section>
      <section className="grand-total-result" aria-label="Selected tape grand total" aria-live="polite">
        <h3>{selectedIds.length} tape{selectedIds.length === 1 ? '' : 's'} selected</h3>
        {!selectedIds.length ? <p>Choose at least one saved tape to calculate a grand total.</p> :
          !calculation.result ? <p className="grand-total-invalid">{calculation.error} Remove or review the affected selection to calculate again.</p> : <>
            <output aria-label="Grand total amount">{money(calculation.result.decimal)}</output>
            <p>{calculation.result.rows.reduce((count, row) => count + row.openFindings.length, 0)} open findings on the selected tapes</p>
            <h4>Contributions</h4>
            <ol>{calculation.result.rows.map(row => <li key={row.tapeId}>
              <div className="grand-total-contribution">Page {row.pageNumber}{row.pageLabel && row.pageLabel !== String(row.pageNumber) ? ` · ${row.pageLabel}` : ''} · {row.title || 'Untitled tape'}
                <small>Tape <code>{row.tapeId}</code>{row.currentDifferenceCents !== null ? ` · Current difference ${variance(row.currentDifferenceCents)}` : ''}</small>
                {row.openFindings.length > 0 && <div className="grand-total-findings" role="list"
                  aria-label={`Open findings for tape ${row.tapeId}`}>
                  {row.openFindings.map((finding, index) => <p role="listitem" key={`${finding.id}:${index}`}>
                    <b>Open finding {finding.id} · {session.pages.some(page => page.id === finding.pageId)
                      ? `recorded on page ${session.pages.findIndex(page => page.id === finding.pageId) + 1}`
                      : `removed page ${finding.pageId}`}</b> — {finding.detail}
                  </p>)}
                </div>}
              </div>
              <strong>{money(row.decimal)}</strong>
            </li>)}</ol>
          </>}
      </section>
      <footer>Selection and calculation are read-only. Escape closes this view.</footer>
    </section>
  </div>, document.body)
}
