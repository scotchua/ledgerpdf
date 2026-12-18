import { useEffect, useRef } from 'react'
import type { SignatureValidationResult } from '../../../shared/pdf-signatures'
import { dialogKeyHandler } from '../dialog-focus'

export function SignatureWorkspace({
  result,
  onClose
}: {
  result: SignatureValidationResult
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
        aria-label="Digital Signature Validation Report"
        tabIndex={-1}
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="preflight-head">
          <div className={`preflight-signal${result.allIntegritiesValid ? '' : ' needs-attention'}`}>
            {result.allIntegritiesValid ? '✓' : '!'}
          </div>
          <div>
            <h2 ref={headingRef} tabIndex={-1}>Digital Signatures ({result.signatureCount})</h2>
            <p>{result.note}</p>
          </div>
        </header>
        <div className="preflight-body">
          {result.signatures.length === 0 ? (
            <p>This document has no digital signatures.</p>
          ) : (
            <ul>
              {result.signatures.map((s) => (
                <li key={s.fieldName}>
                  <strong>{s.fieldName}</strong> — Integrity: <strong>{s.integrityValid ? 'VALID' : 'INVALID'}</strong> ·{' '}
                  Trust: <strong>{s.trustStatus}</strong> · Changes: <code>{s.changeStatus}</code> ·{' '}
                  Time: {s.cmsSigningTime || s.pdfSigningTime || 'unspecified'} ·{' '}
                  Signer: {s.certificate?.subject || 'unknown'}
                </li>
              ))}
            </ul>
          )}
        </div>
        <footer className="preflight-actions">
          <button type="button" className="primary" onClick={onClose}>Close</button>
        </footer>
      </section>
    </div>
  )
}
