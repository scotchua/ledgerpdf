import { footingPageLocation, type ReviewSnapshot } from '../review'
import type { BookmarkIndexPreview } from '../../../shared/bookmark-index'
import type { RecipientPreviewSource } from '../recipient-preview'
import { RecipientPagePreview } from './RecipientPagePreview'

/**
 * The deliberate boundary between a working binder and the permanent copy.
 *
 * This does not claim the accounting is correct. It names the mechanical and
 * review evidence LedgerPDF can actually prove, then leaves the professional
 * judgment with the person sending the file.
 */
export function SendOutPreflight({
  snapshot,
  confirmAnyway,
  onArmAnyway,
  onReview,
  onContinue,
  onClose,
  indexPreview,
  indexBusy,
  indexError,
  includeIndex,
  onPreviewIndex,
  onIncludeIndex,
  recipientPreview
}: {
  snapshot: ReviewSnapshot
  confirmAnyway: boolean
  onArmAnyway: () => void
  onReview: () => void
  onContinue: () => void
  onClose: () => void
  indexPreview: BookmarkIndexPreview | null
  indexBusy: boolean
  indexError: string | null
  includeIndex: boolean
  onPreviewIndex: () => void
  onIncludeIndex: (included: boolean) => void
  /** When present, offers an on-request picture of one page of the recipient copy. */
  recipientPreview?: RecipientPreviewSource | null
}): React.JSX.Element {
  const attention = snapshot.readiness.filter((finding) => finding.level === 'attention')
  const advisories = snapshot.readiness.filter((finding) => finding.level === 'advisory')
  const clear = attention.length === 0 && advisories.length === 0
  const indexPages = indexPreview
    ? [...new Set(indexPreview.rows.map(row => row.index_page))]
    : []

  return (
    <div className="preflight-backdrop" onMouseDown={onClose}>
      <section
        className="preflight"
        role="dialog"
        aria-modal="true"
        aria-label="Send-out readiness"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <header className="preflight-head">
          <div className={`preflight-signal${attention.length ? ' needs-attention' : ''}`}>
            {attention.length ? '!' : '✓'}
          </div>
          <div>
            <h2>{attention.length ? 'Review before sending' : 'Send-out readiness'}</h2>
            <p>
              {clear
                ? 'LedgerPDF found no open review or binder-structure checks.'
                : attention.length
                  ? 'This binder still has items that normally deserve a reviewer’s attention.'
                  : 'No open exceptions. Read the advisories before creating the copy.'}
            </p>
          </div>
        </header>

        <div className="preflight-body">
          <div className="preflight-fact">
            The copy will have marks printed on permanently and no editable LedgerPDF session.
            Your working binder is not changed.
          </div>

          {attention.length > 0 && (
            <section className="preflight-group">
              <h3>Needs attention</h3>
              {attention.map((finding) => (
                <div className="preflight-row attention" key={finding.kind}>
                  <span>!</span><p>{finding.message}</p>
                </div>
              ))}
              {snapshot.footingExceptions.map((item) => (
                <div className="preflight-row attention" key={item.id}>
                  <span>!</span>
                  <p>{footingPageLocation(item)} · {item.id}: {item.detail}
                    {item.followUps.length ? ` · ${item.followUps.length} follow-up${item.followUps.length === 1 ? '' : 's'} recorded; still open` : ''}
                  </p>
                </div>
              ))}
            </section>
          )}

          {advisories.length > 0 && (
            <section className="preflight-group">
              <h3>Advisories</h3>
              {advisories.map((finding) => (
                <div className="preflight-row" key={finding.kind}>
                  <span>i</span><p>{finding.message}</p>
                </div>
              ))}
            </section>
          )}

          {clear && (
            <div className="preflight-clear">
              <b>No open items detected.</b>
              <span>This is a mechanical readiness check, not an audit conclusion.</span>
            </div>
          )}

          <section className="preflight-index" aria-label="Printable workpaper index">
            <h3>Printable workpaper index (optional)</h3>
            <p>Append clickable index pages after the binder pages. Each row links to an original physical page.</p>
            <button type="button" onClick={onPreviewIndex} disabled={indexBusy}>
              {indexBusy ? 'Preparing index preview…' : indexPreview ? 'Refresh index preview' : 'Preview index rows'}
            </button>
            {indexBusy && <p role="status">Checking the current bookmark titles and page destinations…</p>}
            {indexError && <p className="preflight-index-error" role="alert">Index unavailable: {indexError}
              {' '}You can send the copy without an index.</p>}
            {indexPreview && <div className="preflight-index-preview">
              <p><strong>{indexPreview.rows.length} bookmark rows</strong> on {indexPreview.index_page_count}
                {' '}index {indexPreview.index_page_count === 1 ? 'page' : 'pages'}, after
                {' '}{indexPreview.binder_page_count} binder pages. The appended outline entry is
                {' '}<bdi>{indexPreview.outline_title}</bdi>.</p>
              <div className="preflight-index-pages">
                {indexPages.map(indexPage => <section key={indexPage} aria-label={`Index page ${indexPage}`}>
                  <h4>Index page {indexPage} · <bdi>{indexPreview.index_labels[indexPage - 1]}</bdi></h4>
                  <ol>{indexPreview.rows.filter(row => row.index_page === indexPage).map((row, position) =>
                    <li key={`${indexPage}-${position}`} style={{ paddingInlineStart: `${Math.min(row.depth, 8) * 12}px` }}>
                      <span className="preflight-index-title"><bdi>{row.title}</bdi></span>
                      <span className="preflight-index-destination">Physical page {row.page_number} ·
                        {' '}<bdi>{row.page_label === '' ? '(blank label)' : row.page_label}</bdi></span>
                    </li>)}</ol>
                </section>)}
              </div>
              <label className="preflight-index-optin">
                <input type="checkbox" checked={includeIndex} onChange={event => onIncludeIndex(event.target.checked)} />
                Include this reviewed index in the recipient copy
              </label>
            </div>}
          </section>

          {recipientPreview && <RecipientPagePreview source={recipientPreview} />}
        </div>

        <footer className="preflight-actions">
          <button onClick={onClose}>Cancel</button>
          {attention.length ? (
            <>
              <button onClick={onArmAnyway} disabled={indexBusy} className={confirmAnyway ? 'preflight-anyway armed' : 'preflight-anyway'}>
                {confirmAnyway ? 'Send anyway — choose file' : 'Send anyway…'}
              </button>
              <button className="primary" onClick={onReview}>Review items</button>
            </>
          ) : (
            <button className="primary" onClick={onContinue} disabled={indexBusy}>Continue to save</button>
          )}
        </footer>
        {confirmAnyway && (
          <p className="preflight-confirm">
            Click “Send anyway — choose file” again to accept the listed items.
          </p>
        )}
      </section>
    </div>
  )
}
