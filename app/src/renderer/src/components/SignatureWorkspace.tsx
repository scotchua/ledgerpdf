import { useCallback, useEffect, useRef, useState } from 'react'
import { plainError } from '../../../shared/plain-errors'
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
  const [signingMode, setSigningMode] = useState<'certificate' | 'ephemeral'>('certificate')
  const [certId, setCertId] = useState<string | null>(null)
  const [certName, setCertName] = useState<string | null>(null)
  const [certPassword, setCertPassword] = useState('')
  const [signerName, setSignerName] = useState('')
  const [reason, setReason] = useState('Approved delivery copy')
  const [fieldName, setFieldName] = useState('')
  const [docMdpP, setDocMdpP] = useState<'' | '1' | '2' | '3'>('')
  const [savedPath, setSavedPath] = useState<string | null>(null)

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
      setCertPassword('')
      void window.wpt.sigClearCertificates().catch(() => {})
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
        if (res.signatureCount > 0) setDocMdpP('')
      })
      .catch((err) => {
        if (!active) return
        setError(plainError(err, 'The signatures in this PDF could not be checked.'))
      })
      .finally(() => {
        if (active) setBusy(false)
      })
    return () => { active = false }
  }, [sourcePath])

  const handleChooseCertificate = useCallback(async () => {
    setError(null)
    try {
      const picked = await window.wpt.sigChooseCertificate()
      if (!picked) return
      setCertId(picked.certificateId)
      setCertName(picked.name)
      setCertPassword('')
    } catch (err) {
      setError(plainError(err, 'That certificate file could not be used.'))
    }
  }, [])

  const handleSign = useCallback(async () => {
    if (!result?.source_sha256) return
    if (signingMode === 'certificate' && !certId) {
      setError('Choose a .p12 or .pfx signing certificate file first.')
      return
    }
    setBusy(true)
    setError(null)
    const submittedPassword = signingMode === 'certificate' ? certPassword : undefined
    try {
      const saved = await window.wpt.sigSignCopySave({
        path: sourcePath,
        expected_sha256: result.source_sha256,
        ...(signingMode === 'certificate' && certId
          ? { certificate_id: certId, certificate_password: submittedPassword ?? '' }
          : { signer_name: signerName.trim() || 'LedgerPDF Synthetic Reviewer' }),
        ...(signingMode === 'certificate' && signerName.trim() ? { signer_name: signerName.trim() } : {}),
        reason: reason.trim() || 'Approved delivery copy',
        ...(fieldName.trim() ? { field_name: fieldName.trim() } : {}),
        ...(docMdpP && result.signatureCount === 0 ? { docmdp_p: Number(docMdpP) as 1 | 2 | 3 } : {})
      })
      if (saved.cancelled) {
        onStatus?.('Signing cancelled. Original file unchanged.')
        return
      }
      setSavedPath(saved.result.output_path)
      setResult(saved.result.validation)
      onStatus?.(
        `Saved signed copy (${saved.result.fieldName}). Integrity verified; certificate trust depends on the recipient reader's trust list.`
      )
    } catch (err) {
      setError(plainError(err, 'The signed copy could not be saved. The original PDF is unchanged.'))
    } finally {
      setCertPassword('')
      setBusy(false)
    }
  }, [sourcePath, result, signingMode, certId, certPassword, signerName, reason, fieldName, docMdpP, onStatus])

  const handleRevalidate = useCallback(async () => {
    if (!savedPath) return
    setBusy(true)
    setError(null)
    try {
      const res = await window.wpt.sigValidate({ path: savedPath })
      setResult(res)
    } catch (err) {
      setError(plainError(err, 'The signatures in the saved copy could not be checked.'))
    } finally {
      setBusy(false)
    }
  }, [savedPath])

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
          <div className={`preflight-signal${error || (result && (!result.allIntegritiesValid || result.unaccountedSignatureData)) ? ' needs-attention' : ''}`}>
            {error || (result && (!result.allIntegritiesValid || result.unaccountedSignatureData)) ? '!' : '✓'}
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
            Certificate trust depends on the recipient reader&apos;s own trust list — LedgerPDF never claims a certificate
            is trusted when only integrity was checked. Passwords and private keys are never saved or logged.
            Signing always writes to a separate copy.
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
              {result.unaccountedSignatureData && (
                <div className="preflight-row attention" role="alert">
                  <span>!</span>
                  <p>
                    {result.unaccountedSignatureWarning ||
                      'This PDF contains signature data that LedgerPDF could not safely account for. Do not treat this document as unsigned; signing is refused.'}
                  </p>
                </div>
              )}
              <p>{result.note}</p>
              {result.signatures.length === 0 ? (
                result.unaccountedSignatureData ? (
                  <p>Signature status is incomplete because unaccounted signature data is present. Do not treat this document as unsigned.</p>
                ) : (
                  <p>This document has no digital signatures.</p>
                )
              ) : (
                <ul>
                  {result.signatures.map((s) => (
                    <li key={s.fieldName}>
                      <strong>{s.fieldName}</strong> — Integrity: <strong>{s.integrityValid ? 'VALID' : 'INVALID'}</strong> ·{' '}
                      Trust: <strong>{s.trustStatus}</strong> · Changes: <code>{s.changeStatus}</code> ·{' '}
                      Time: {s.cmsSigningTime || s.pdfSigningTime || 'unspecified'} ·{' '}
                      Signer: {s.certificate?.subject || 'unknown'}
                      {s.typedName && s.typedNameMatchesCertificate === false
                        ? ` · Name typed by signer (not verified): ${s.typedName}`
                        : ''} ·{' '}
                      Issuer: {s.certificate?.issuer || 'unknown'}
                      {s.reason ? ` · Reason: ${s.reason}` : ''}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}

          {!savedPath && (
            <section aria-label="Sign separate copy">
              <h3>Sign Separate Copy</h3>
              <div style={{ display: 'flex', gap: '12px', marginBottom: '8px', flexWrap: 'wrap' }}>
                <label>
                  <input
                    type="radio"
                    name="sig-mode"
                    checked={signingMode === 'certificate'}
                    onChange={() => setSigningMode('certificate')}
                  />{' '}
                  Certificate file (.p12 / .pfx)
                </label>
                <label>
                  <input
                    type="radio"
                    name="sig-mode"
                    checked={signingMode === 'ephemeral'}
                    onChange={() => setSigningMode('ephemeral')}
                  />{' '}
                  Synthetic test identity
                </label>
              </div>
              {signingMode === 'certificate' && (
                <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center', marginBottom: '8px' }}>
                  <button type="button" onClick={() => void handleChooseCertificate()} disabled={busy}>
                    Choose .p12 / .pfx certificate…
                  </button>
                  <span>{certName ? `Selected: ${certName}` : 'No certificate selected'}</span>
                  <label>
                    Certificate password{' '}
                    <input
                      type="password"
                      aria-label="Certificate password"
                      autoComplete="off"
                      value={certPassword}
                      onChange={(e) => setCertPassword(e.target.value)}
                    />
                  </label>
                </div>
              )}
              <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
                <label>
                  Signer name{' '}
                  <input
                    type="text"
                    aria-label="Signer name"
                    placeholder={signingMode === 'certificate' ? 'Defaults to certificate CN' : 'LedgerPDF Synthetic Reviewer'}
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
                  Field name{' '}
                  <input
                    type="text"
                    aria-label="Signature field name"
                    placeholder="Auto-generated if blank"
                    value={fieldName}
                    onChange={(e) => setFieldName(e.target.value)}
                  />
                </label>
                <label>
                  DocMDP{' '}
                  <select
                    aria-label="DocMDP level"
                    value={(result?.signatureCount ?? 0) > 0 ? '' : docMdpP}
                    disabled={busy || (result?.signatureCount ?? 0) > 0}
                    onChange={(e) => setDocMdpP(e.target.value as '' | '1' | '2' | '3')}
                  >
                    <option value="">None (approval)</option>
                    <option value="1">P=1 (no changes permitted)</option>
                    <option value="2">P=2 (forms &amp; signing)</option>
                    <option value="3">P=3 (comments, forms &amp; signing)</option>
                  </select>
                </label>
                {(result?.signatureCount ?? 0) > 0 && (
                  <p role="note">
                    Certification lock (DocMDP) can only be set on the first signature of an unsigned PDF.
                  </p>
                )}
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
              disabled={busy || !result || Boolean(result.unaccountedSignatureData) || (signingMode === 'certificate' && !certId)}
            >
              Sign separate copy…
            </button>
          )}
        </footer>
      </section>
    </div>
  )
}
