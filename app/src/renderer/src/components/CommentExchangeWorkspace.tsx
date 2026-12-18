import { useEffect, useRef } from 'react'
import type { CommentStatusResult, XfdfExportResult, XfdfImportResult } from '../../../shared/comment-exchange'
import { dialogKeyHandler } from '../dialog-focus'

export function CommentExchangeWorkspace({
  statusResult,
  xfdfExport,
  xfdfImport,
  onClose
}: {
  statusResult?: CommentStatusResult | null
  xfdfExport?: XfdfExportResult | null
  xfdfImport?: XfdfImportResult | null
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
        aria-label="Comment Status and XFDF Exchange Report"
        tabIndex={-1}
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="preflight-head">
          <div className="preflight-signal">✓</div>
          <div>
            <h2 ref={headingRef} tabIndex={-1}>Comment Status &amp; XFDF Exchange</h2>
          </div>
        </header>
        <div className="preflight-body">
          {statusResult && (
            <section>
              <h3>Review Status Reply</h3>
              <p>Status: <strong>{statusResult.state}</strong> ({statusResult.stateModel}) by {statusResult.author}</p>
            </section>
          )}
          {xfdfExport && (
            <section>
              <h3>XFDF Export</h3>
              <p>Exported {xfdfExport.exportedCount} annotation(s); {xfdfExport.unsupportedCount} unsupported.</p>
            </section>
          )}
          {xfdfImport && (
            <section>
              <h3>XFDF Import</h3>
              <p>
                Imported {xfdfImport.importedCount} annotation(s); skipped {xfdfImport.skippedDuplicatesCount} duplicate(s);{' '}
                {xfdfImport.unsupportedCount} unsupported.
              </p>
            </section>
          )}
        </div>
        <footer className="preflight-actions">
          <button type="button" className="primary" onClick={onClose}>Close</button>
        </footer>
      </section>
    </div>
  )
}
