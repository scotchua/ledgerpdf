import { useEffect, useRef } from 'react'
import type { PdfAExportResult } from '../../../shared/pdfa-export'
import { dialogKeyHandler } from '../dialog-focus'

export function PdfAExportWorkspace({
  result,
  onClose
}: {
  result: PdfAExportResult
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
        aria-label="PDF/A-2b Export Report"
        tabIndex={-1}
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="preflight-head">
          <div className={`preflight-signal${result.structuralValidation.passed ? '' : ' needs-attention'}`}>
            {result.structuralValidation.passed ? '✓' : '!'}
          </div>
          <div>
            <h2 ref={headingRef} tabIndex={-1}>{result.profile} ({result.standard})</h2>
            <p>Output SHA-256: <code>{result.output_sha256.slice(0, 16)}…</code></p>
          </div>
        </header>
        <div className="preflight-body">
          <section>
            <h3>Structural Checks</h3>
            <ul>
              {result.structuralValidation.checks.map((c) => (
                <li key={c.rule}>
                  <strong>{c.passed ? 'PASS' : 'FAIL'}</strong> — {c.rule}: {c.detail}
                </li>
              ))}
            </ul>
          </section>
          <section>
            <h3>Independent Validator ({result.independentValidator.validator})</h3>
            <p>
              Status: <strong>{result.independentValidator.status}</strong>
              {result.independentValidator.reason ? ` — ${result.independentValidator.reason}` : ''}
            </p>
          </section>
        </div>
        <footer className="preflight-actions">
          <button type="button" className="primary" onClick={onClose}>Close</button>
        </footer>
      </section>
    </div>
  )
}
