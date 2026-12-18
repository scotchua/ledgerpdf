import { useCallback, useEffect, useRef, useState } from 'react'
import type { SignatureValidationResult } from '../../../shared/pdf-signatures'
import { dialogKeyHandler } from '../dialog-focus'

export function SignatureWorkspace({
  sourcePath,
  sourceName,
  onClose,
  onStatus
}: {
  sourcePath: string
  sourceName: string
  onClose: () => void
  onStatus?: (message: string) => void
}): React.JSX.Element {
  const dialogRef = useRef<HTMLElement>(null)
  const headingRef = useRef<HTMLHeadingElement>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose

  const [busy, setBusy] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<SignatureValidationResult | null>(null)
  const [signerName, setSignerName] = useState('LedgerPDF Synthetic Reviewer')
  const [reason, setReason] = useState('Approved synthetic delivery copy')
  const [docMdpP, setDocMdpP] = useState<'' | '1' | '2' | '3'>('')
  const [savedPath, setSavedPath] = useState<string | null>(null)
  const [savedAnchor, setSavedAnchor] = useState<string | null>(null)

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

  useEffect(() => {
    let active = true
    setBusy(true)
    setError(null)
    window.wpt.sigValidate({ path: sourcePath })
      .then((res) => {
        if (!active) return
        setResult(res)
      })
      .catch((err) => {
        if (!active) return
        setError((err as Error).message)
      })
      .finally(() => {
        if (active) setBusy(false)
      })
    return () => { active = false }
  }, [sourcePath])

  const handleSign = useCallback(async () => {
    if (!result?.source_sha256) return
    setBusy(true)
    setError(null)
    try {
      const saved = await window.wpt.sigSignCopySave({
        path: sourcePath,
        expected_sha256: result.source_sha256,
        signer_name: signerName.trim() || 'LedgerPDF Synthetic Reviewer',
        reason: reason.trim() || 'Approved synthetic delivery copy',
        ...(docMdpP ? { docmdp_p: Number(docMdpP) as 1 | 2 | 3 } : {})
      })
      if (saved.cancelled) {
        onStatus?.('Signing cancelled. Original file unchanged.')
        return
      }
      setSavedPath(saved.result.output_path)
      setSavedAnchor(saved.result.ephemeralCertPem)
      setResult(saved.result.validation)
      onStatus?.(
        `Saved signed copy (${saved.result.fieldName}) using ephemeral synthetic identity; integrity and trust are reported separately.`
      )
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }, [sourcePath, result, signerName, reason, docMdpP, onStatus])

  const handleRevalidate = useCallback(async () => {
    if (!savedPath) return
    setBusy(true)
    setError(null)
    try {
      const res = await window.wpt.sigValidate({
        path: savedPath,
        ...(savedAnchor ? { trust_anchor_pem: savedAnchor } : {})
      })
      setResult(res)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }, [savedPath, savedAnchor])

  return (
    <div className="preflight-backdrop" onMouseDown={onClose}>
      <section
        ref={dialogRef}
        className="preflight"
        role="dialog"
        aria-modal="true"
        aria-label="Digital Signatures"
        tabIndex={-1}
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="preflight-head">
          <div className={`preflight-signal${error || (result && !result.allIntegritiesValid) ? ' needs-attention' : ''}`}>
            {error || (result && !result.allIntegritiesValid) ? '!' : '✓'}
          </div>
          <div>
            <h2 ref={headingRef} tabIndex={-1}>
              Digital Signatures {result ? `(${result.signatureCount})` : ''}
            </h2>
            <p>
              Source: <strong>{sourceName}</strong>
              {result ? ` · SHA-256 ${result.source_sha256.slice(0, 12)}…` : ''}
            </p>
          </div>
        </header>

        <div className="preflight-body">
          <div className="preflight-fact">
            Cryptographic <strong>integrity</strong> and certificate <strong>trust</strong> are reported separately.
            Signing uses an ephemeral synthetic X.509 identity (never personal keys or trust-store roots) and
            writes to a separate copy.
          </div>

          {busy && <p role="status">Working…</p>}
          {error && (
            <div className="preflight-row attention" role="alert">
              <span>!</span><p>{error}</p>
            </div>
          )}

          {result && (
            <section aria-label="Signature validation report" role="status">
              <h3>{savedPath ? 'Saved Signed Copy Validation' : 'Current Signature Validation'}</h3>
              {savedPath && <p>Output: <code>{savedPath}</code></p>}
              <p>{result.note}</p>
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
            </section>
          )}

          {!savedPath && (
            <section aria-label="Sign separate copy">
              <h3>Sign Separate Copy (Ephemeral Synthetic Identity)</h3>
              <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
                <label>
                  Signer name{' '}
                  <input
                    type="text"
                    aria-label="Signer name"
                    value={signerName}
                    onChange={(e) => setSignerName(e.target.value)}
                  />
                </label>
                <label>
                  Reason{' '}
                  <input
                    type="text"
                    aria-label="Signing reason"
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                  />
                </label>
                <label>
                  DocMDP{' '}
                  <select
                    aria-label="DocMDP level"
                    value={docMdpP}
                    onChange={(e) => setDocMdpP(e.target.value as '' | '1' | '2' | '3')}
                  >
                    <option value="">None (approval)</option>
                    <option value="1">P=1 (no changes permitted)</option>
                    <option value="2">P=2 (forms &amp; signing)</option>
                    <option value="3">P=3 (comments, forms &amp; signing)</option>
                  </select>
                </label>
              </div>
            </section>
          )}
        </div>

        <footer className="preflight-actions">
          <button type="button" onClick={onClose}>Cancel</button>
          {savedPath ? (
            <button type="button" className="primary" onClick={() => void handleRevalidate()} disabled={busy}>
              Re-validate saved copy
            </button>
          ) : (
            <button
              type="button"
              className="primary"
              onClick={() => void handleSign()}
              disabled={busy || !result}
            >
              Sign separate copy…
            </button>
          )}
        </footer>
      </section>
    </div>
  )
}
