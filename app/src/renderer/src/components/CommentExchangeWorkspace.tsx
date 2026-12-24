import { plainError } from '../../../shared/plain-errors'
import { useCallback, useEffect, useRef, useState } from 'react'
import type {
  CommentStatuses,
  CommentStatusParent,
  CommentStatusResult,
  ReviewActorKind,
  ReviewDecisionOrigin,
  ReviewImportedBy,
  ReviewStatusValue,
  XfdfExportResult,
  XfdfImportResult
} from '../../../shared/comment-exchange'
import { dialogKeyHandler } from '../dialog-focus'

const STATUS_VALUES: ReviewStatusValue[] = ['Accepted', 'Rejected', 'Cancelled', 'Completed']

function formatDecisionOrigin(meta?: {
  origin: ReviewDecisionOrigin
  importedBy: ReviewImportedBy | null
  recordedBy: ReviewActorKind | null
}): string {
  if (!meta) return 'Source not recorded'
  if (meta.origin === 'imported') {
    return meta.importedBy === 'agent' ? 'Imported by an agent' : 'Imported by a person'
  }
  if (meta.origin === 'ledgerpdf') {
    return meta.recordedBy === 'agent'
      ? 'Recorded in LedgerPDF by an agent'
      : 'Recorded in LedgerPDF by a person'
  }
  return 'Source not recorded'
}

function ReviewHistories({ statuses }: { statuses: CommentStatuses }): React.JSX.Element {
  const histories = Object.entries(statuses.historyByParent)
  if (histories.length === 0) return <p>None</p>
  return (
    <ul>
      {histories.map(([key, history]) => {
        const parent = history[0]
        if (!parent) return null
        const latestMeta = statuses.latestStatusMetaByParent?.[key]
        const latestOrigin = formatDecisionOrigin(latestMeta ?? parent)
        return (
          <li key={key}>
            Page {parent.parentPageIndex + 1}, annotation {parent.parentSlot + 1}
            {' · '}{parent.parentName}{' · '}<strong>{statuses.latestStatusByParent[key]}</strong>
            {' · '}<span data-origin-label="latest">{latestOrigin}</span>
            <details>
              <summary>History ({history.length})</summary>
              <ol>
                {history.map((entry) => (
                  <li key={`${entry.pageIndex}:${entry.slot}`}>
                    {entry.state}{entry.author ? ` by ${entry.author}` : ''}
                    {' · '}<span data-origin-label="history">{formatDecisionOrigin(entry)}</span>
                    {entry.contents ? ` · ${entry.contents}` : ''}
                  </li>
                ))}
              </ol>
            </details>
          </li>
        )
      })}
    </ul>
  )
}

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
  const [parents, setParents] = useState<CommentStatusParent[]>([])
  const [statuses, setStatuses] = useState<CommentStatuses | null>(null)
  const [selectedParentId, setSelectedParentId] = useState<string>('')
  const [statusValue, setStatusValue] = useState<ReviewStatusValue>('Accepted')
  const [author, setAuthor] = useState('Reviewer')
  const [statusResult, setStatusResult] = useState<CommentStatusResult | null>(null)
  const [xfdfExport, setXfdfExport] = useState<XfdfExportResult | null>(null)
  const [xfdfImport, setXfdfImport] = useState<XfdfImportResult | null>(null)
  const [savedPdfPath, setSavedPdfPath] = useState<string | null>(null)
  const [reloadedStatuses, setReloadedStatuses] = useState<CommentStatuses | null>(null)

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
        setStatuses(res)
        const list = res.parentComments ?? []
        setParents(list)
        if (list.length > 0) setSelectedParentId(list[0].id)
      })
      .catch((err) => {
        if (!active) return
        setError(plainError(err, 'That did not work. Nothing was changed.'))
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
      setError(plainError(err, 'That did not work. Nothing was changed.'))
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
      const warnCount = saved.result.warnings?.length ?? 0
      const unsupCount = saved.result.unsupported?.length ?? saved.result.unsupportedCount
      if (warnCount > 0 || unsupCount > 0) {
        onStatus?.(
          `XFDF exported with warnings: ${saved.result.exportedCount} annotation(s) exported, ${warnCount} warning(s), ${unsupCount} unsupported.`
        )
      } else {
        onStatus?.(`Exported ${saved.result.exportedCount} annotation(s) to XFDF.`)
      }
    } catch (err) {
      setError(plainError(err, 'That did not work. Nothing was changed.'))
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
      const warnCount = saved.result.warnings?.length ?? 0
      const unsupCount = saved.result.unsupported?.length ?? saved.result.unsupportedCount
      const decisionCount = saved.result.importedReviewDecisionsCount ?? 0
      if (warnCount > 0 || unsupCount > 0) {
        onStatus?.(
          `XFDF imported with warnings: ${saved.result.importedCount} annotation(s), ${decisionCount} review decision(s), ${warnCount} warning(s), ${unsupCount} unsupported.`
        )
      } else {
        onStatus?.(
          `Imported ${saved.result.importedCount} XFDF annotation(s) (${decisionCount} review decision(s)), skipped ${saved.result.skippedDuplicatesCount} duplicate(s).`
        )
      }
    } catch (err) {
      setError(plainError(err, 'That did not work. Nothing was changed.'))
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
      setReloadedStatuses(res)
    } catch (err) {
      setError(plainError(err, 'That did not work. Nothing was changed.'))
    } finally {
      setBusy(false)
    }
  }, [savedPdfPath])

  const exportWarnings = xfdfExport?.warnings ?? []
  const exportUnsupported = xfdfExport?.unsupported ?? []
  const exportHasWarnings = exportWarnings.length > 0 || exportUnsupported.length > 0

  const importWarnings = xfdfImport?.warnings ?? []
  const importUnsupported = xfdfImport?.unsupported ?? []
  const importHasWarnings = importWarnings.length > 0 || importUnsupported.length > 0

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
          <div className={`preflight-signal${error || exportHasWarnings || importHasWarnings ? ' needs-attention' : ''}`}>
            {error || exportHasWarnings || importHasWarnings ? '!' : '✓'}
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
                        Page {p.pageIndex + 1}, annotation {p.slot + 1} · {p.author || 'Unknown'}: {p.contents.slice(0, 48)}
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
            {statuses && Object.keys(statuses.historyByParent).length > 0 && (
              <>
                <h4>Recorded statuses</h4>
                <ReviewHistories statuses={statuses} />
              </>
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
            <section aria-label="XFDF export saved" role={exportHasWarnings ? 'alert' : 'status'}>
              <h3>{exportHasWarnings ? 'XFDF Export Saved with Warnings' : 'XFDF Export Saved'}</h3>
              {exportHasWarnings && (
                <div className="preflight-row attention">
                  <span>!</span>
                  <p>
                    Completed with {exportWarnings.length} warning(s) and {exportUnsupported.length} unsupported item(s). Review before sharing.
                  </p>
                </div>
              )}
              <p>Exported {xfdfExport.exportedCount} annotation(s); {xfdfExport.unsupportedCount} unsupported; {exportWarnings.length} warning(s).</p>
              {exportWarnings.length > 0 && (
                <ul>
                  {exportWarnings.map((w, i) => (
                    <li key={`ew-${i}`}>
                      Page {w.pageIndex + 1} · {w.name || w.subtype || 'annotation'} · {w.reason}
                      {w.unsupportedStyles?.length ? ` (${w.unsupportedStyles.join(', ')})` : ''}
                    </li>
                  ))}
                </ul>
              )}
              {exportUnsupported.length > 0 && (
                <ul>
                  {exportUnsupported.map((u, i) => (
                    <li key={`eu-${i}`}>
                      {u.name || `annotation ${u.slot + 1}`} ({u.subtype}, page {u.pageIndex + 1}) · {u.reason || 'unsupported annotation type'}
                    </li>
                  ))}
                </ul>
              )}
              <p>Output: <code>{xfdfExport.output_path}</code></p>
            </section>
          )}
          {xfdfImport && (
            <section aria-label="XFDF import saved" role={importHasWarnings ? 'alert' : 'status'}>
              <h3>{importHasWarnings ? 'XFDF Import Saved with Warnings' : 'XFDF Import Saved'}</h3>
              {importHasWarnings && (
                <div className="preflight-row attention">
                  <span>!</span>
                  <p>
                    Completed with {importWarnings.length} warning(s) and {importUnsupported.length} unsupported item(s). Review before relying on this copy.
                  </p>
                </div>
              )}
              <p>
                Imported {xfdfImport.importedCount} annotation(s);{' '}
                <strong>{xfdfImport.importedReviewDecisionsCount ?? 0} review decision(s) imported</strong>;{' '}
                skipped {xfdfImport.skippedDuplicatesCount} duplicate(s); {xfdfImport.unsupportedCount} unsupported;{' '}
                {importWarnings.length} warning(s).
              </p>
              {importWarnings.length > 0 && (
                <ul>
                  {importWarnings.map((w, i) => (
                    <li key={`iw-${i}`}>
                      Page {w.pageIndex + 1} · {w.name || w.tag || 'annotation'} · {w.reason}
                      {w.unsupportedStyles?.length ? ` (${w.unsupportedStyles.join(', ')})` : ''}
                    </li>
                  ))}
                </ul>
              )}
              {importUnsupported.length > 0 && (
                <ul>
                  {importUnsupported.map((u, i) => (
                    <li key={`iu-${i}`}>
                      {u.name || u.tag} ({u.tag}, page {u.page || '?'}) · {u.reason || 'unsupported annotation type'}
                    </li>
                  ))}
                </ul>
              )}
              <p>Output: <code>{xfdfImport.output_path}</code></p>
            </section>
          )}
          {reloadedStatuses && (
            <section aria-label="Reloaded statuses">
              <h3>Reloaded Statuses from Saved Copy</h3>
              <ReviewHistories statuses={reloadedStatuses} />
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
