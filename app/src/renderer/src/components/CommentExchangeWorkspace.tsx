import { useCallback, useEffect, useRef, useState } from 'react'
import type {
  CommentStatusResult,
  ReviewStatusValue,
  XfdfExportResult,
  XfdfImportResult
} from '../../../shared/comment-exchange'
import { dialogKeyHandler } from '../dialog-focus'

interface ParentComment {
  id: string
  pageIndex: number
  author: string
  contents: string
  kind: string
}

const STATUS_VALUES: ReviewStatusValue[] = ['Accepted', 'Rejected', 'Cancelled', 'Completed']

export function CommentExchangeWorkspace({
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
  const [parents, setParents] = useState<ParentComment[]>([])
  const [latestStatuses, setLatestStatuses] = useState<Record<string, string>>({})
  const [selectedParentId, setSelectedParentId] = useState<string>('')
  const [statusValue, setStatusValue] = useState<ReviewStatusValue>('Accepted')
  const [author, setAuthor] = useState('Reviewer')
  const [statusResult, setStatusResult] = useState<CommentStatusResult | null>(null)
  const [xfdfExport, setXfdfExport] = useState<XfdfExportResult | null>(null)
  const [xfdfImport, setXfdfImport] = useState<XfdfImportResult | null>(null)
  const [savedPdfPath, setSavedPdfPath] = useState<string | null>(null)
  const [reloadedStatuses, setReloadedStatuses] = useState<Record<string, string> | null>(null)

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
    window.wpt.commentsReadStatuses({ path: sourcePath, includeParents: true })
      .then((res) => {
        if (!active) return
        setSourceSha(res.source_sha256)
        setLatestStatuses(res.latestStatusByParent)
        const list = res.parentComments ?? []
        setParents(list)
        if (list.length > 0) setSelectedParentId(list[0].id)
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

  const handleSaveStatus = useCallback(async () => {
    const parent = parents.find((p) => p.id === selectedParentId)
    if (!sourceSha || !parent) return
    setBusy(true)
    setError(null)
    try {
      const saved = await window.wpt.commentsSetStatusSave({
        path: sourcePath,
        expected_sha256: sourceSha,
        page_index: parent.pageIndex,
        parent_id: parent.id,
        status: statusValue,
        author: author.trim() || 'Reviewer'
      })
      if (saved.cancelled) {
        onStatus?.('Status reply save cancelled. Original file unchanged.')
        return
      }
      setStatusResult(saved.result)
      setSavedPdfPath(saved.result.output_path)
      setReloadedStatuses(null)
      onStatus?.(`Saved ${saved.result.state} review status reply to separate copy.`)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }, [sourcePath, sourceSha, parents, selectedParentId, statusValue, author, onStatus])

  const handleExportXfdf = useCallback(async () => {
    if (!sourceSha) return
    setBusy(true)
    setError(null)
    try {
      const saved = await window.wpt.commentsExportXfdfSave({
        path: sourcePath,
        expected_sha256: sourceSha
      })
      if (saved.cancelled) {
        onStatus?.('XFDF export cancelled.')
        return
      }
      setXfdfExport(saved.result)
      onStatus?.(`Exported ${saved.result.exportedCount} annotation(s) to XFDF.`)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }, [sourcePath, sourceSha, onStatus])

  const handleImportXfdf = useCallback(async () => {
    if (!sourceSha) return
    setBusy(true)
    setError(null)
    try {
      const saved = await window.wpt.commentsImportXfdfSave({
        path: sourcePath,
        expected_sha256: sourceSha
      })
      if (saved.cancelled) {
        onStatus?.('XFDF import cancelled.')
        return
      }
      setXfdfImport(saved.result)
      setSavedPdfPath(saved.result.output_path)
      setReloadedStatuses(null)
      onStatus?.(
        `Imported ${saved.result.importedCount} XFDF annotation(s), skipped ${saved.result.skippedDuplicatesCount} duplicate(s).`
      )
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }, [sourcePath, sourceSha, onStatus])

  const handleReload = useCallback(async () => {
    if (!savedPdfPath) return
    setBusy(true)
    setError(null)
    try {
      const res = await window.wpt.commentsReadStatuses({ path: savedPdfPath })
      setReloadedStatuses(res.latestStatusByParent)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }, [savedPdfPath])

  return (
    <div className="preflight-backdrop" onMouseDown={onClose}>
      <section
        ref={dialogRef}
        className="preflight"
        role="dialog"
        aria-modal="true"
        aria-label="Comment Status and XFDF Exchange"
        tabIndex={-1}
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="preflight-head">
          <div className={`preflight-signal${error ? ' needs-attention' : ''}`}>
            {error ? '!' : '✓'}
          </div>
          <div>
            <h2 ref={headingRef} tabIndex={-1}>Comment Status &amp; XFDF Exchange</h2>
            <p>
              Source: <strong>{sourceName}</strong>
              {sourceSha ? ` · SHA-256 ${sourceSha.slice(0, 12)}…` : ''}
            </p>
          </div>
        </header>

        <div className="preflight-body">
          <div className="preflight-fact">
            Writes ISO 32000-1 review status replies (<code>Accepted</code>, <code>Rejected</code>,{' '}
            <code>Cancelled</code>, <code>Completed</code>) and offline ISO 19444-1 XFDF exchange to separate copies.
            The original PDF is never overwritten.
          </div>

          {busy && <p role="status">Working…</p>}
          {error && (
            <div className="preflight-row attention" role="alert">
              <span>!</span><p>{error}</p>
            </div>
          )}

          <section aria-label="Review status reply controls">
            <h3>Existing Comments ({parents.length})</h3>
            {parents.length === 0 ? (
              <p>No eligible parent comments found in the source PDF.</p>
            ) : (
              <>
                <label style={{ display: 'block', marginBottom: '6px' }}>
                  Parent comment{' '}
                  <select
                    aria-label="Parent comment"
                    value={selectedParentId}
                    onChange={(e) => setSelectedParentId(e.target.value)}
                  >
                    {parents.map((p) => (
                      <option key={p.id} value={p.id}>
                        Page {p.pageIndex + 1} · {p.author || 'Unknown'}: {p.contents.slice(0, 48)}
                      </option>
                    ))}
                  </select>
                </label>
                <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', marginBottom: '6px' }}>
                  <label>
                    Status{' '}
                    <select
                      aria-label="Review status"
                      value={statusValue}
                      onChange={(e) => setStatusValue(e.target.value as ReviewStatusValue)}
                    >
                      {STATUS_VALUES.map((s) => (
                        <option key={s} value={s}>{s}</option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Author{' '}
                    <input
                      type="text"
                      aria-label="Reviewer author"
                      value={author}
                      onChange={(e) => setAuthor(e.target.value)}
                    />
                  </label>
                </div>
              </>
            )}
            {Object.keys(latestStatuses).length > 0 && (
              <p>Recorded statuses: {Object.entries(latestStatuses).map(([k, v]) => `${k}: ${v}`).join(', ')}</p>
            )}
          </section>

          {statusResult && (
            <section aria-label="Status reply saved" role="status">
              <h3>Review Status Reply Saved</h3>
              <p>
                Status: <strong>{statusResult.state}</strong> ({statusResult.stateModel}) by {statusResult.author}
              </p>
              <p>Output: <code>{statusResult.output_path}</code></p>
            </section>
          )}
          {xfdfExport && (
            <section aria-label="XFDF export saved" role="status">
              <h3>XFDF Export Saved</h3>
              <p>Exported {xfdfExport.exportedCount} annotation(s); {xfdfExport.unsupportedCount} unsupported.</p>
              <p>Output: <code>{xfdfExport.output_path}</code></p>
            </section>
          )}
          {xfdfImport && (
            <section aria-label="XFDF import saved" role="status">
              <h3>XFDF Import Saved</h3>
              <p>
                Imported {xfdfImport.importedCount} annotation(s); skipped {xfdfImport.skippedDuplicatesCount} duplicate(s);{' '}
                {xfdfImport.unsupportedCount} unsupported.
              </p>
              <p>Output: <code>{xfdfImport.output_path}</code></p>
            </section>
          )}
          {reloadedStatuses && (
            <section aria-label="Reloaded statuses">
              <h3>Reloaded Statuses from Saved Copy</h3>
              <p>{Object.entries(reloadedStatuses).map(([k, v]) => `${k}: ${v}`).join(', ') || 'None'}</p>
            </section>
          )}
        </div>

        <footer className="preflight-actions">
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="button" onClick={() => void handleExportXfdf()} disabled={busy || !sourceSha}>
            Export XFDF…
          </button>
          <button type="button" onClick={() => void handleImportXfdf()} disabled={busy || !sourceSha}>
            Import XFDF…
          </button>
          {savedPdfPath && (
            <button type="button" onClick={() => void handleReload()} disabled={busy}>
              Reload statuses
            </button>
          )}
          <button
            type="button"
            className="primary"
            onClick={() => void handleSaveStatus()}
            disabled={busy || !sourceSha || !selectedParentId}
          >
            Save status reply copy…
          </button>
        </footer>
      </section>
    </div>
  )
}
