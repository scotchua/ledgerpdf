import { useEffect, useRef, useState } from 'react'
import { dialogKeyHandler, focusReturnTarget } from '../dialog-focus'

/**
 * Table to Excel: asks for the page that holds the table, then main asks for
 * the PDF and the new .xlsx name. Native text only; a scanned page needs a
 * searchable copy first.
 */
export default function TableExportDialog({ onRun, onClose }: {
  onRun: (page: number) => void
  onClose: () => void
}): React.JSX.Element {
  const [page, setPage] = useState('1')
  const dialog = useRef<HTMLElement>(null)
  const first = useRef<HTMLInputElement>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose

  useEffect(() => {
    const root = dialog.current
    if (!root) return
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    first.current?.focus()
    const onKey = dialogKeyHandler({
      root: {
        querySelectorAll: (selector) => root.querySelectorAll<HTMLElement>(selector),
        focus: (focusOptions) => root.focus(focusOptions)
      },
      active: () => document.activeElement,
      onEscape: () => closeRef.current()
    })
    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('keydown', onKey, true)
      const active = document.activeElement
      if (active && active !== document.body && active.isConnected && !root.contains(active)) return
      focusReturnTarget(
        opener,
        document.querySelectorAll<HTMLElement>('.pdf-tools-trigger'),
        (element) => element === document.body
      )?.focus()
    }
  }, [])
  const pageOk = /^[1-9][0-9]{0,4}$/.test(page.trim())

  return (
    <div className="locate-original-backdrop" onMouseDown={onClose}>
      <section ref={dialog} className="locate-original table-export-dialog" role="dialog" aria-modal="true"
        aria-labelledby="table-export-title" tabIndex={-1} onMouseDown={(e) => e.stopPropagation()}>
        <h2 id="table-export-title">Table to Excel</h2>
        <p className="lo-why">
          Groups the text on one page of a PDF you choose next into rows and columns and saves a new
          Excel workbook. Amounts become numbers. Check the result against the page; scanned pages
          need a searchable copy first.
        </p>
        <form onSubmit={(e) => { e.preventDefault(); if (pageOk) onRun(Number(page.trim())) }}>
          <label>Page number <input ref={first} value={page} inputMode="numeric" aria-invalid={!pageOk}
            onChange={(e) => setPage(e.target.value)} /></label>
          <div className="lo-foot">
            <button type="button" onClick={onClose}>Cancel</button>
            <button type="submit" disabled={!pageOk}>Choose PDF…</button>
          </div>
        </form>
      </section>
    </div>
  )
}
