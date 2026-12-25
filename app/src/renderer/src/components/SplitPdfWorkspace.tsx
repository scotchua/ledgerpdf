import { plainError } from '../../../shared/plain-errors'
import { useCallback, useEffect, useRef, useState } from 'react'
import { dialogKeyHandler } from '../dialog-focus'
import type { BinderPageOriginal } from '../edit-copy-original'
import type {
  SplitApplyResult,
  SplitMode,
  SplitOutputDirSelection,
  SplitPdfHandoffView,
  SplitPdfSelection,
  SplitPreviewDesktopResponse
} from '../../../shared/split-pdf'

function cleanError(err: unknown): string {
  const raw = err instanceof Error ? err.message : String(err)
  return raw.replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '').trim() || 'Could not open this PDF.'
}

export function SplitPdfWorkspace({ binderPage = null, onClose }: { binderPage?: BinderPageOriginal | null; onClose: () => void }): React.JSX.Element {
  const rootRef = useRef<HTMLDivElement>(null)
  const choiceSeqRef = useRef(0)
  const initialBinderPageRef = useRef(binderPage)
  // A canceled picker leaves the binder page to open after all.
  const [openAgain, setOpenAgain] = useState(0)
  const [selection, setSelection] = useState<SplitPdfSelection | null>(null)
  const [outDir, setOutDir] = useState<SplitOutputDirSelection | null>(null)
  const [mode, setMode] = useState<SplitMode>('bookmarks')
  const [pagesPerPart, setPagesPerPart] = useState('2')
  const [prefix, setPrefix] = useState('')
  const [preview, setPreview] = useState<SplitPreviewDesktopResponse | null>(null)
  const [confirmStrip, setConfirmStrip] = useState(false)
  const [result, setResult] = useState<SplitApplyResult | null>(null)
  const [busy, setBusy] = useState(false)
  /** A preview or split of the chosen PDF is running, so that PDF stays chosen. */
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [handoffs, setHandoffs] = useState<SplitPdfHandoffView[]>([])
  const [handoffError, setHandoffError] = useState('')
  const [handoffConfirm, setHandoffConfirm] = useState<Record<string, boolean>>({})

  const loadHandoffs = useCallback(async () => {
    try {
      const res = await window.wpt.splitPdfHandoffList()
      if (!res.ok) {
        setHandoffError(res.error ?? 'Could not load handoffs.')
      } else {
        setHandoffError('')
        setHandoffs(res.views)
      }
    } catch (err) {
      setHandoffError(err instanceof Error ? err.message : String(err))
    }
  }, [])

  useEffect(() => {
    void loadHandoffs()
  }, [loadHandoffs])

  useEffect(() => {
    const prev = document.activeElement instanceof HTMLElement ? document.activeElement : null
    rootRef.current?.focus({ preventScroll: true })
    return () => {
      prev?.focus({ preventScroll: true })
    }
  }, [])

  useEffect(() => {
    return () => {
      if (selection?.grantId) {
        void window.wpt.splitPdfClose(selection.grantId).catch(() => {})
      }
    }
  }, [selection?.grantId])

  const onKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLDivElement>) => {
      if (!rootRef.current) return
      dialogKeyHandler({
        root: rootRef.current,
        active: () => (document.activeElement instanceof HTMLElement ? document.activeElement : null),
        onEscape: onClose
      })(e.nativeEvent as unknown as Parameters<ReturnType<typeof dialogKeyHandler>>[0])
    },
    [onClose]
  )

  useEffect(() => {
    const initial = initialBinderPageRef.current
    if (!initial) return
    if (!initial.available) {
      setNotice(initial.reason)
      return
    }
    const seq = ++choiceSeqRef.current
    setBusy(true)
    setError('')
    setNotice('')
    void (async () => {
      try {
        const opened = await window.wpt.splitPdfOpenOriginal(initial.request)
        if (seq !== choiceSeqRef.current) {
          void window.wpt.splitPdfClose(opened.grantId).catch(() => {})
          return
        }
        setSelection(opened)
        if (!opened.info.top_level_bookmarks.some((b) => b.page !== null)) {
          setMode('every_n')
        } else {
          setMode('bookmarks')
        }
      } catch (err) {
        if (seq === choiceSeqRef.current) setNotice(cleanError(err))
      } finally {
        if (seq === choiceSeqRef.current) setBusy(false)
      }
    })()
    return () => {
      choiceSeqRef.current += 1
    }
  }, [openAgain])

  const handleChoosePdf = async (): Promise<void> => {
    const seq = ++choiceSeqRef.current
    setError('')
    setNotice('')
    setResult(null)
    setPreview(null)
    setConfirmStrip(false)
    setBusy(true)
    try {
      const picked = await window.wpt.splitPdfChoosePdf()
      if (!picked) {
        if (!selection && seq === choiceSeqRef.current) setOpenAgain(n => n + 1)
        return
      }
      if (seq !== choiceSeqRef.current) {
        void window.wpt.splitPdfClose(picked.grantId).catch(() => {})
        return
      }
      setSelection(picked)
      if (!picked.info.top_level_bookmarks.some((b) => b.page !== null)) {
        setMode('every_n')
      } else {
        setMode('bookmarks')
      }
    } catch (err) {
      if (seq === choiceSeqRef.current) setError(cleanError(err))
    } finally {
      if (seq === choiceSeqRef.current) setBusy(false)
    }
  }

  const handleChooseOutDir = async (): Promise<void> => {
    setError('')
    setPreview(null)
    setResult(null)
    setBusy(true)
    try {
      const picked = await window.wpt.splitPdfChooseOutputDir()
      if (picked) setOutDir(picked)
    } catch (err) {
      setError(plainError(err, 'That folder could not be used. Choose another.'))
    } finally {
      setBusy(false)
    }
  }

  const handlePreview = async (): Promise<void> => {
    if (!selection || !outDir) {
      setError('Choose both a source PDF and an output folder first.')
      return
    }
    setError('')
    setResult(null)
    setConfirmStrip(false)
    setBusy(true)
    setWorking(true)
    try {
      const n = mode === 'every_n' ? Math.floor(Number(pagesPerPart)) : null
      const res = await window.wpt.splitPdfPreview({
        grantId: selection.grantId,
        dirGrantId: outDir.dirGrantId,
        mode,
        pagesPerPart: n,
        prefix: prefix.trim()
      })
      setPreview(res)
    } catch (err) {
      setPreview(null)
      setError(plainError(err, 'The split could not be previewed.'))
    } finally {
      setWorking(false)
      setBusy(false)
    }
  }

  const handleApply = async (): Promise<void> => {
    if (!preview) return
    setError('')
    setBusy(true)
    setWorking(true)
    try {
      const saved = await window.wpt.splitPdfApply({
        desktopPreviewId: preview.desktopPreviewId,
        confirmStripSession: confirmStrip
      })
      setResult(saved)
      setPreview(null)
    } catch (err) {
      setError(plainError(err, 'The split did not finish. Check the output folder before trying again.'))
    } finally {
      setWorking(false)
      setBusy(false)
    }
  }

  const handleResolveHandoff = async (
    view: SplitPdfHandoffView,
    decision: 'approved' | 'rejected' | 'dismiss'
  ): Promise<void> => {
    setHandoffError('')
    setBusy(true)
    try {
      const res = await window.wpt.splitPdfHandoffResolve(
        view.item.id,
        decision,
        view.freshDigest,
        Boolean(handoffConfirm[view.item.id])
      )
      if (!res.ok) setHandoffError(res.error ?? 'Could not resolve proposal.')
      await loadHandoffs()
    } catch (err) {
      setHandoffError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const pendingHandoffs = handoffs.filter((h) => h.item.status === 'pending')

  return (
    <div
      className="split-pdf-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Split PDF"
      onKeyDown={onKeyDown}
    >
      <div className="split-pdf-dialog" ref={rootRef} tabIndex={-1}>
        <header className="split-pdf-header">
          <div>
            <h2>Split PDF</h2>
            <p className="split-pdf-subtitle">
              Split by top-level bookmark or every N pages into new files. Source PDFs are never modified.
            </p>
          </div>
          <button type="button" className="split-pdf-close" onClick={onClose} aria-label="Close Split PDF">
            Close
          </button>
        </header>

        <div className="split-pdf-controls">
          {notice && <p className="split-pdf-meta" role="status">{notice}</p>}
          <div className="split-pdf-row">
            <button type="button" className="split-pdf-choose-src" onClick={() => void handleChoosePdf()} disabled={working}>
              {selection ? `Source: ${selection.name} (Choose a different PDF…)` : 'Choose PDF…'}
            </button>
            <button type="button" className="split-pdf-choose-dir" onClick={() => void handleChooseOutDir()} disabled={busy}>
              {outDir ? `Folder: ${outDir.name}` : 'Choose output folder…'}
            </button>
          </div>

          {selection && (
            <p className="split-pdf-meta">
              {selection.info.page_count} page(s) · {selection.info.top_level_bookmarks.length} top-level bookmark(s)
              {selection.info.has_binder_session ? ' · LedgerPDF binder (editable session will be stripped)' : ''}
            </p>
          )}

          <div className="split-pdf-row">
            <label>
              <input
                type="radio"
                name="split-mode"
                value="bookmarks"
                checked={mode === 'bookmarks'}
                onChange={() => { setMode('bookmarks'); setPreview(null) }}
              />{' '}
              By top-level bookmarks
            </label>
            <label>
              <input
                type="radio"
                name="split-mode"
                value="every_n"
                checked={mode === 'every_n'}
                onChange={() => { setMode('every_n'); setPreview(null) }}
              />{' '}
              Every{' '}
              <input
                type="number"
                min={1}
                max={500}
                className="split-pdf-n-input"
                value={pagesPerPart}
                disabled={mode !== 'every_n'}
                aria-label="Pages per part"
                onChange={(e) => { setPagesPerPart(e.target.value); setPreview(null) }}
              />{' '}
              page(s)
            </label>
            <label>
              Prefix:{' '}
              <input
                type="text"
                maxLength={64}
                className="split-pdf-prefix-input"
                value={prefix}
                placeholder="Optional"
                onChange={(e) => { setPrefix(e.target.value); setPreview(null) }}
              />
            </label>
            <button
              type="button"
              className="split-pdf-preview-btn"
              onClick={() => void handlePreview()}
              disabled={busy || !selection || !outDir}
            >
              Preview split
            </button>
          </div>
        </div>

        {error && <div className="split-pdf-error" role="alert">{error}</div>}

        {preview && (
          <section className="split-pdf-preview" aria-label="Split preview">
            <h3>
              Preview: {preview.parts.length} file(s) → {preview.outputDirName}
            </h3>
            <p className="split-pdf-nav-summary">
              Links: {preview.kept_links} kept, {preview.omitted_links} removed · Bookmarks: {preview.kept_bookmarks} kept, {preview.omitted_bookmarks} removed
            </p>
            {preview.warnings.length > 0 && (
              <ul className="split-pdf-warnings">
                {preview.warnings.map((w, i) => <li key={i}>{w}</li>)}
              </ul>
            )}
            <div className="split-pdf-table-wrap">
              <table className="split-pdf-table">
                <thead>
                  <tr>
                    <th>Filename</th>
                    <th>Pages</th>
                    <th>Labels</th>
                    <th>Links (kept/removed)</th>
                    <th>Bookmarks (kept/removed)</th>
                  </tr>
                </thead>
                <tbody>
                  {preview.parts.map((p) => (
                    <tr key={p.part_index}>
                      <td className="mono">{p.filename}</td>
                      <td>{p.page_range_display} ({p.page_count})</td>
                      <td>{p.labels.join(', ')}</td>
                      <td>{p.kept_links} / {p.omitted_links}</td>
                      <td>{p.kept_bookmarks} / {p.omitted_bookmarks}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {preview.will_strip_binder_session && (
              <label className="split-pdf-confirm-strip">
                <input
                  type="checkbox"
                  checked={confirmStrip}
                  onChange={(e) => setConfirmStrip(e.target.checked)}
                />{' '}
                I understand splitting removes the editable LedgerPDF binder session from each new file (visual marks remain).
              </label>
            )}

            <div className="split-pdf-actions">
              <button
                type="button"
                className="split-pdf-apply-btn primary"
                disabled={busy || (preview.will_strip_binder_session && !confirmStrip)}
                onClick={() => void handleApply()}
              >
                Split into {preview.parts.length} files
              </button>
            </div>
          </section>
        )}

        {result && (
          <section className="split-pdf-result" role="status">
            <h3>Saved {result.outputs.length} verified file(s)</h3>
            <ul>
              {result.outputs.map((o) => (
                <li key={o.filename} className="mono">{o.filename}</li>
              ))}
            </ul>
          </section>
        )}

        {(pendingHandoffs.length > 0 || handoffError) && (
          <section className="split-pdf-handoffs" aria-label="Agent split handoffs">
            <h3>Agent Split Proposals ({pendingHandoffs.length})</h3>
            {handoffError && <div className="split-pdf-error" role="alert">{handoffError}</div>}
            {pendingHandoffs.map((view) => (
              <div key={view.item.id} className="split-pdf-handoff-card">
                <div>
                  <strong>{view.item.params.mode === 'bookmarks' ? 'By bookmarks' : `Every ${view.item.params.pages_per_part} page(s)`}</strong>
                  {' — '}{view.item.reason}
                </div>
                {view.sourceName && (
                  <p className="split-pdf-meta split-pdf-handoff-source">
                    <strong>Source PDF:</strong> {view.sourceName}{' '}
                    <span className="mono">({view.sourcePath})</span>
                  </p>
                )}
                {view.outputDirName && (
                  <p className="split-pdf-meta split-pdf-handoff-dir">
                    <strong>Output folder:</strong> {view.outputDirName}{' '}
                    <span className="mono">({view.outputDirPath})</span>
                  </p>
                )}
                {view.freshError && <p className="split-pdf-error">{view.freshError}</p>}
                {view.freshPreview && (
                  <>
                    <p className="split-pdf-meta">
                      {view.freshPreview.parts.length} file(s) · Links removed: {view.freshPreview.omitted_links} · Bookmarks removed: {view.freshPreview.omitted_bookmarks}
                      {view.freshPreview.will_strip_binder_session ? ' · Strips editable binder session' : ''}
                    </p>
                    <ul className="split-pdf-handoff-files">
                      {view.freshPreview.parts.map((p) => (
                        <li key={p.part_index} className="mono">
                          {p.filename} (pages {p.page_range_display})
                        </li>
                      ))}
                    </ul>
                    {view.freshPreview.warnings.length > 0 && (
                      <ul className="split-pdf-warnings split-pdf-handoff-warnings">
                        {view.freshPreview.warnings.map((w, i) => <li key={i}>{w}</li>)}
                      </ul>
                    )}
                    {view.freshPreview.will_strip_binder_session && (
                      <label className="split-pdf-confirm-strip">
                        <input
                          type="checkbox"
                          checked={Boolean(handoffConfirm[view.item.id])}
                          onChange={(e) => setHandoffConfirm((prev) => ({ ...prev, [view.item.id]: e.target.checked }))}
                        />{' '}
                        Confirm stripping binder session
                      </label>
                    )}
                  </>
                )}
                <div className="split-pdf-actions">
                  <button
                    type="button"
                    disabled={
                      busy ||
                      view.expired ||
                      !view.freshDigest ||
                      Boolean(view.freshPreview?.will_strip_binder_session && !handoffConfirm[view.item.id])
                    }
                    onClick={() => void handleResolveHandoff(view, 'approved')}
                  >
                    Approve &amp; split
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleResolveHandoff(view, 'rejected')}
                  >
                    Reject
                  </button>
                </div>
              </div>
            ))}
          </section>
        )}
      </div>
    </div>
  )
}
