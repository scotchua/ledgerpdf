import { plainError } from '../../../shared/plain-errors'
import { useCallback, useEffect, useRef, useState } from 'react'
import type { PdfAExportResult } from '../../../shared/pdfa-export'
import type { PrintPreflightReport } from '../../../shared/print-preflight'
import { dialogKeyHandler } from '../dialog-focus'

/** One line per finding, with the pages it is on, instead of one line per page. */
function groupedFindings(report: PrintPreflightReport): Array<{ severity: string; message: string; pages: string }> {
  const groups = new Map<string, { severity: string; message: string; on: Set<number> }>()
  for (const { severity, message, pageNumber } of report.findings) {
    const key = `${severity} ${message}`
    const group = groups.get(key) ?? { severity, message, on: new Set<number>() }
    if (typeof pageNumber === 'number') group.on.add(pageNumber)
    groups.set(key, group)
  }
  return [...groups.values()].map(({ severity, message, on }) => {
    const pages = [...on].sort((a, b) => a - b)
    const shown = pages.slice(0, 8).join(', ') + (pages.length > 8 ? ` and ${pages.length - 8} more` : '')
    return { severity, message, pages: pages.length ? ` (page${pages.length > 1 ? 's' : ''} ${shown})` : '' }
  })
}

export function PdfAExportWorkspace({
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
  const [sourceSha, setSourceSha] = useState<string | null>(null)
  const [preflight, setPreflight] = useState<PrintPreflightReport | null>(null)
  const [result, setResult] = useState<PdfAExportResult | null>(null)
  const [reloadedPreflight, setReloadedPreflight] = useState<PrintPreflightReport | null>(null)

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
    window.wpt.pdfAPreflight({ path: sourcePath })
      .then((res) => {
        if (!active) return
        setSourceSha(res.source_sha256)
        setPreflight(res.preflight)
      })
      .catch((err) => {
        if (!active) return
        setError(plainError(err, 'This PDF could not be checked.'))
      })
      .finally(() => {
        if (active) setBusy(false)
      })
    return () => { active = false }
  }, [sourcePath])

  const handleSave = useCallback(async () => {
    if (!sourceSha) return
    setBusy(true)
    setError(null)
    try {
      const saved = await window.wpt.pdfASave({ path: sourcePath, expectedSha256: sourceSha })
      if (saved.cancelled) {
        onStatus?.('PDF/A-2b export cancelled. Original file unchanged.')
        return
      }
      setResult(saved.result)
      setReloadedPreflight(null)
      onStatus?.(
        `Saved PDF/A-2b copy (${saved.result.output_sha256.slice(0, 12)}…) — independent veraPDF validator: ${saved.result.independentValidator.status}.`
      )
    } catch (err) {
      setError(plainError(err, 'The PDF/A copy could not be saved and checked. If a new file is there, do not use it.'))
    } finally {
      setBusy(false)
    }
  }, [sourcePath, sourceSha, onStatus])

  const handleReload = useCallback(async () => {
    if (!result?.output_path) return
    setBusy(true)
    setError(null)
    try {
      const check = await window.wpt.pdfAPreflight({ path: result.output_path })
      setReloadedPreflight(check.preflight)
    } catch (err) {
      setError(plainError(err, 'The saved copy could not be checked.'))
    } finally {
      setBusy(false)
    }
  }, [result])

  return (
    <div className="preflight-backdrop" onMouseDown={onClose}>
      <section
        ref={dialogRef}
        className="preflight"
        role="dialog"
        aria-modal="true"
        aria-label="PDF/A-2b Export"
        tabIndex={-1}
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="preflight-head">
          <div className={`preflight-signal${error || (result && !result.structuralValidation.passed) ? ' needs-attention' : ''}`}>
            {error || (result && !result.structuralValidation.passed) ? '!' : '✓'}
          </div>
          <div>
            <h2 ref={headingRef} tabIndex={-1}>Export PDF/A-2b Copy</h2>
            <p>
              Source: <strong>{sourceName}</strong>
              {sourceSha ? ` · SHA-256 ${sourceSha.slice(0, 12)}…` : ''}
            </p>
          </div>
        </header>

        <div className="preflight-body">
          <div className="preflight-fact">
            Exports a separate archival copy targeting <strong>PDF/A-2b (ISO 19005-2:2011)</strong>.
            The original PDF is never modified. Full conformance remains pending until an independent
            <strong> veraPDF --flavour 2b</strong> run passes.
          </div>

          {busy && <p role="status">Working…</p>}
          {error && (
            <div className="preflight-row attention" role="alert">
              <span>!</span><p>{error}</p>
            </div>
          )}

          {preflight && !result && (
            <section aria-label="PDF/A preflight preview">
              <h3>Source Preflight</h3>
              <p>
                {preflight.pageCount} page(s) · {preflight.totalFonts} font(s) ({preflight.unembeddedFonts} unembedded) ·{' '}
                Color spaces: {preflight.colorSpaces.join(', ') || 'none'}
              </p>
              {preflight.findings.length > 0 && (
                <ul>
                  {groupedFindings(preflight).map((f) => (
                    <li key={f.message}>
                      <strong>{f.severity === 'error' ? 'Problem' : 'Check'}:</strong> {f.message}{f.pages}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}

          {result && (
            <>
              <section aria-label="PDF/A export result" role="status">
                <h3>{result.profile} ({result.standard}) Saved</h3>
                <p>Output: <code>{result.output_path}</code></p>
                <p>Output SHA-256: <code>{result.output_sha256}</code></p>
                <ul>
                  {result.structuralValidation.checks.map((c) => (
                    <li key={c.rule}>
                      <strong>{c.passed ? 'PASS' : 'FAIL'}</strong> — {c.rule}: {c.detail}
                    </li>
                  ))}
                </ul>
              </section>
              <section aria-label="Independent validator status">
                <h3>Independent Validator ({result.independentValidator.validator})</h3>
                <p>
                  Status: <strong>{result.independentValidator.status}</strong>
                  {result.independentValidator.reason ? ` — ${result.independentValidator.reason}` : ''}
                </p>
              </section>
            </>
          )}

          {reloadedPreflight && (
            <section aria-label="Reloaded saved copy check">
              <h3>Reloaded Saved Copy</h3>
              <p>
                {reloadedPreflight.pageCount} page(s) · Output intents:{' '}
                {reloadedPreflight.outputIntents.map((oi) => `${oi.subtype} (${oi.identifier})`).join(', ') || 'None'} ·{' '}
                Unembedded fonts: {reloadedPreflight.unembeddedFonts}
              </p>
            </section>
          )}
        </div>

        <footer className="preflight-actions">
          <button type="button" onClick={onClose}>Cancel</button>
          {result ? (
            <button type="button" className="primary" onClick={() => void handleReload()} disabled={busy}>
              Re-inspect saved copy
            </button>
          ) : (
            <button type="button" className="primary" onClick={() => void handleSave()} disabled={busy || !sourceSha}>
              Save PDF/A-2b copy…
            </button>
          )}
        </footer>
      </section>
    </div>
  )
}
