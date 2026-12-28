import { useEffect, useRef, useState } from 'react'
import type { PrintExecuteResult, PrintPreflightReport } from '../../../shared/print-preflight'
import { dialogKeyHandler } from '../dialog-focus'
import { groupPageBoxes } from '../../../shared/print-page-boxes'

export function PrintPreflightWorkspace({
  report,
  spoolId,
  busy = false,
  result = null,
  error = null,
  onExecute,
  onClose
}: {
  report: PrintPreflightReport
  spoolId?: string | null
  busy?: boolean
  result?: PrintExecuteResult | null
  error?: string | null
  onExecute?: (action: 'cancel' | 'virtual_capture' | 'system_viewer', dpi?: 300 | 600) => void | Promise<void>
  onClose: () => void
}): React.JSX.Element {
  const dialogRef = useRef<HTMLElement>(null)
  const headingRef = useRef<HTMLHeadingElement>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose
  const stateRef = useRef({ onExecute, spoolId, result, busy })
  stateRef.current = { onExecute, spoolId, result, busy }
  const [selectedDpi, setSelectedDpi] = useState<300 | 600>(300)
  const boxGroups = groupPageBoxes(report.pages)
  const usualGroup = boxGroups.find((group) => group.differs.length === 0)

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
      onEscape: () => {
        const cur = stateRef.current
        if (cur.onExecute && cur.spoolId && !cur.result && !cur.busy) {
          void cur.onExecute('cancel')
        } else {
          closeRef.current()
        }
      }
    })
    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('keydown', onKey, true)
      if (opener?.isConnected) opener.focus()
    }
  }, [])

  const handleCancel = (): void => {
    if (onExecute && spoolId && !result) {
      void onExecute('cancel')
    } else {
      onClose()
    }
  }

  return (
    <div className="preflight-backdrop" onMouseDown={handleCancel}>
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
          <div className={`preflight-signal${report.errorCount > 0 || result?.outcome === 'failed' ? ' needs-attention' : ''}`}>
            {report.errorCount > 0 || result?.outcome === 'failed' ? '!' : '✓'}
          </div>
          <div>
            <h2 ref={headingRef} tabIndex={-1}>Print Preflight Report</h2>
            <p>
              {report.pageCount} page{report.pageCount === 1 ? '' : 's'} ·{' '}
              {report.totalFonts} font{report.totalFonts === 1 ? '' : 's'} ({report.unembeddedFonts} unembedded) ·{' '}
              {report.mixedPageSizes ? 'Mixed page sizes' : 'Uniform page size'} ·{' '}
              {report.vectorReady ? 'Vector spool ready' : `${report.errorCount} error(s) require attention`}
            </p>
          </div>
        </header>

        <div className="preflight-body" tabIndex={0} aria-label="Page-level preflight details">
          <div className="preflight-fact">
            Review this report before confirming. LedgerPDF does not silently submit a print job:
            you may cancel, save a verified PDF copy to a new file name (300 or 600 DPI is a request, not a
            measured resolution; the saved copy is checked for vector text or paths on each page, which does not
            rule out images, and a copy with scanned, mixed or unconfirmed pages is saved but not described as vector),
            or open the system print dialog (macOS and Windows). The app sends the verified PDF unchanged to
            Chromium's built-in PDF viewer, which opens that dialog. What the operating system and printer
            driver receive, and whether the device output stays vector, depends on the system and the printer.
            You can cancel there or confirm a job with the OS print system (confirmation is not proof of
            paper output). If the dialog is unavailable, save the vector spool instead.
          </div>

          {error && (
            <div className="preflight-row attention" role="alert">
              <span>!</span><p>{error}</p>
            </div>
          )}

          {result && (
            <section aria-label="Print outcome" role="status">
              <h3>Outcome: {result.outcome}</h3>
              <p>
                Physical print job submitted: <strong>{result.printed ? 'Yes' : 'No'}</strong> ·{' '}
                Temp file cleaned up: <strong>{result.cleanedUp ? 'Yes' : 'No, not all removed yet'}</strong>
              </p>
              {result.printed && (
                <p>
                  Submitted through the system print dialog from the verified PDF
                  {result.vectorMode
                    ? ' (visible vector content confirmed on every page and no image-only page found, images may still be present; device output depends on the system and printer)'
                    : ' (not verified as all vector, see the note below)'}. Dialog
                  completion confirms submission to the OS print system, not physical paper output.
                </p>
              )}
              {result.reason && <p>{result.reason}</p>}
              {result.virtualCapture && (
                <p>
                  Saved copy: <code>{result.virtualCapture.spoolPath}</code> ({result.virtualCapture.dpi} DPI
                  requested, not measured, {result.virtualCapture.mode}, {result.virtualCapture.bytes} bytes,{' '}
                  {result.vectorMode
                    ? 'vector text or paths detected on each page, images may still be present'
                    : 'vector text or paths not confirmed on every page'})
                </p>
              )}
            </section>
          )}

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

          <section aria-label="Page boxes">
            <h3>Page boxes</h3>
            <p>
              {boxGroups.length === 1
                ? `${report.pages.length === 1 ? 'This page has one set of boxes.' : `All ${report.pages.length} pages have the same page boxes and rotation.`}`
                : `${boxGroups.length} different sets of page boxes or rotation.`}{' '}
              Sizes are the boxes recorded in this PDF, shown as the page is rotated and compared to the
              nearest 0.01 inch. Offsets are measured before rotation. They do not show what a printer will produce.
            </p>
            {boxGroups.map((group) => {
              const title = `${group.pageNumbers.length === 1 ? 'Page' : 'Pages'} ${group.pages}`
              return (
                <div key={group.pages} role="group" aria-label={title}>
                  <h4>{title}</h4>
                  {usualGroup && group.differs.length > 0 && (
                    <p>
                      <strong>
                        Differs from {usualGroup.pageNumbers.length === 1 ? 'page' : 'pages'} {usualGroup.pages}: {group.differs.join(', ')}
                      </strong>
                    </p>
                  )}
                  <p>{group.boxes.map((box) => <span key={box.label}>{box.label}: {box.text}<br /></span>)}</p>
                </div>
              )
            })}
          </section>

          <section aria-label="Per-page geometry and fonts">
            <h3>Pages</h3>
            <table className="preflight-pages">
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

          {onExecute && spoolId && !result && (
            <section aria-label="Virtual spool resolution">
              <label>
                Virtual vector spool resolution:{' '}
                <select
                  aria-label="Virtual spool resolution"
                  value={selectedDpi}
                  onChange={(e) => setSelectedDpi(Number(e.target.value) === 600 ? 600 : 300)}
                  disabled={busy}
                >
                  <option value={300}>300 DPI</option>
                  <option value={600}>600 DPI</option>
                </select>
              </label>
            </section>
          )}
        </div>

        <footer className="preflight-actions">
          {onExecute && spoolId && !result ? (
            <>
              <button type="button" onClick={handleCancel} disabled={busy}>Cancel</button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void onExecute('virtual_capture', selectedDpi)}
              >
                {busy ? 'Working…' : `Save vector spool (${selectedDpi} DPI)…`}
              </button>
              <button
                type="button"
                className="primary"
                disabled={busy}
                onClick={() => void onExecute('system_viewer')}
              >
                Open print dialog…
              </button>
            </>
          ) : (
            <button type="button" className="primary" onClick={onClose}>Close</button>
          )}
        </footer>
      </section>
    </div>
  )
}
