import { useEffect, useRef } from 'react'
import type { PrintPreflightReport } from '../../../shared/print-preflight'
import { dialogKeyHandler } from '../dialog-focus'

export function PrintPreflightWorkspace({
  report,
  onClose
}: {
  report: PrintPreflightReport
  onClose: () => void
}): React.JSX.Element {
  const dialogRef = useRef<HTMLElement>(null)
  const headingRef = useRef<HTMLHeadingElement>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose

  useEffect(() => {
    const root = dialogRef.current
    if (!root) return
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    headingRef.current?.focus({ preventScroll: true })
    const onKey = dialogKeyHandler({
      root: {
        querySelectorAll: (sel) => root.querySelectorAll<HTMLElement>(sel),
        focus: (opts) => root.focus(opts)
      },
      active: () => document.activeElement,
      onEscape: () => closeRef.current()
    })
    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('keydown', onKey, true)
      if (opener?.isConnected) opener.focus()
    }
  }, [])

  return (
    <div className="preflight-backdrop" onMouseDown={onClose}>
      <section
        ref={dialogRef}
        className="preflight"
        role="dialog"
        aria-modal="true"
        aria-label="Vector Print Preflight Report"
        tabIndex={-1}
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="preflight-head">
          <div className={`preflight-signal${report.errorCount > 0 ? ' needs-attention' : ''}`}>
            {report.errorCount > 0 ? '!' : '✓'}
          </div>
          <div>
            <h2 ref={headingRef} tabIndex={-1}>Print Preflight Report</h2>
            <p>
              {report.pageCount} page{report.pageCount === 1 ? '' : 's'} ·{' '}
              {report.totalFonts} font{report.totalFonts === 1 ? '' : 's'} ({report.unembeddedFonts} unembedded) ·{' '}
              {report.mixedPageSizes ? 'Mixed page sizes' : 'Uniform page size'} ·{' '}
              {report.vectorReady ? 'Vector print ready' : `${report.errorCount} error(s) require attention`}
            </p>
          </div>
        </header>

        <div className="preflight-body" tabIndex={0} aria-label="Page-level preflight details">
          <section aria-label="Color spaces and output intents">
            <h3>Color spaces</h3>
            <p>{report.colorSpaces.length ? report.colorSpaces.join(', ') : 'None declared'}</p>
            <p>
              Output intents:{' '}
              {report.outputIntents.length
                ? report.outputIntents.map((i) => `${i.subtype} (${i.identifier || 'unnamed'})`).join(', ')
                : 'None'}
            </p>
          </section>

          {report.findings.length > 0 && (
            <section aria-label="Preflight findings">
              <h3>Findings ({report.findings.length})</h3>
              <ul>
                {report.findings.map((f, idx) => (
                  <li key={`${f.code}-${idx}`} data-severity={f.severity}>
                    <strong>[{f.severity.toUpperCase()}]</strong>{' '}
                    {f.pageNumber ? `Page ${f.pageNumber}: ` : ''}{f.message}
                  </li>
                ))}
              </ul>
            </section>
          )}

          <section aria-label="Per-page geometry and fonts">
            <h3>Pages</h3>
            <table>
              <thead>
                <tr>
                  <th scope="col">Page</th>
                  <th scope="col">Displayed Size (pt)</th>
                  <th scope="col">Rotation</th>
                  <th scope="col">Fonts</th>
                  <th scope="col">Color Spaces</th>
                  <th scope="col">Clipping Risks</th>
                </tr>
              </thead>
              <tbody>
                {report.pages.map((p) => (
                  <tr key={p.pageIndex}>
                    <td>{p.pageNumber}</td>
                    <td>{p.displaySizePt[0]} × {p.displaySizePt[1]}</td>
                    <td>{p.rotate}°</td>
                    <td>{p.fonts.length} ({p.fonts.filter((f) => !f.embedded).length} unembedded)</td>
                    <td>{p.colorSpaces.join(', ') || 'none'}</td>
                    <td>{p.clippingRisks.length ? p.clippingRisks.join('; ') : 'None'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        </div>

        <footer className="preflight-actions">
          <button type="button" className="primary" onClick={onClose}>Close</button>
        </footer>
      </section>
    </div>
  )
}
