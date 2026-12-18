import { useEffect, useRef } from 'react'
import type { TextRedactionApplyResult } from '../../../shared/text-redaction'
import { dialogKeyHandler } from '../dialog-focus'

export function TextRedactionWorkspace({
  result,
  onClose
}: {
  result: TextRedactionApplyResult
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
        aria-label="Vector Text Redaction Report"
        tabIndex={-1}
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="preflight-head">
          <div className={`preflight-signal${result.verification.verified ? '' : ' needs-attention'}`}>
            {result.verification.verified ? '✓' : '!'}
          </div>
          <div>
            <h2 ref={headingRef} tabIndex={-1}>Vector Redaction Complete</h2>
            <p>
              {result.redactedMatchCount} match(es) excised ({result.excisedCharCount} chars,{' '}
              {result.scrubbedMetadataCount} metadata/tag hit(s)) · {result.rasterizedPages} rasterized pages
            </p>
          </div>
        </header>
        <div className="preflight-body">
          <ul>
            <li>Raw stream & byte check: <strong>{result.verification.rawBytesClean ? 'CLEAN' : 'LEAK DETECTED'}</strong></li>
            {Object.entries(result.verification.extractors).map(([name, info]) => (
              <li key={name}>
                Extractor <code>{name}</code>: <strong>{info.clean ? 'CLEAN' : `LEAKS (${info.leaks.length})`}</strong>
              </li>
            ))}
          </ul>
        </div>
        <footer className="preflight-actions">
          <button type="button" className="primary" onClick={onClose}>Close</button>
        </footer>
      </section>
    </div>
  )
}
