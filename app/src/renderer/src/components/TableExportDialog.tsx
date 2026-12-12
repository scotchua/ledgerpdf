import { useEffect, useRef, useState } from 'react'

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
  const first = useRef<HTMLInputElement>(null)
  useEffect(() => { first.current?.focus() }, [])
  const pageOk = /^[1-9][0-9]{0,4}$/.test(page.trim())

  return (
    <div className="locate-original-backdrop" onMouseDown={onClose}
      onKeyDown={(e) => { if (e.key === 'Escape') onClose() }}>
      <section className="locate-original table-export-dialog" role="dialog" aria-modal="true"
        aria-labelledby="table-export-title" onMouseDown={(e) => e.stopPropagation()}>
        <h2 id="table-export-title">Table to Excel</h2>
        <p className="lo-why">
          Groups the text on one page of a PDF you choose next into rows and columns and saves a new
          Excel workbook. Amounts become numbers. Check the result against the page; scanned pages
          need a searchable copy first.
        </p>
        <label>Page number <input ref={first} value={page} inputMode="numeric" aria-invalid={!pageOk}
          onChange={(e) => setPage(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && pageOk) onRun(Number(page.trim())) }} /></label>
        <div className="lo-foot">
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="button" disabled={!pageOk} onClick={() => onRun(Number(page.trim()))}>Choose PDF…</button>
        </div>
      </section>
    </div>
  )
}
