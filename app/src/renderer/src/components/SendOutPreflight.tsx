import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { footingPageLocation, type ReviewSnapshot } from '../review'
import {
  buildAccessibleStructure,
  confirmStructureDrafts,
  emptyStructureDrafts,
  structureReport,
  type AccessibleStructureReport,
  type StructureContext,
  type StructureDrafts,
  type StructureResult
} from '../accessible-structure'
import { AccessibleStructureEditor } from './AccessibleStructureEditor'
import { signoffRoleLabel, signoffStateLabel, type SignoffView } from '../section-signoff'
import type { BookmarkIndexPreview } from '../../../shared/bookmark-index'
import type { RecipientPreviewSource } from '../recipient-preview'
import { dialogKeyHandler, focusReturnTarget } from '../dialog-focus'
import { RecipientPagePreview } from './RecipientPagePreview'

/** Marks the visible control a person used to ask for the send-out copy. */
export const SEND_OUT_TRIGGER_ATTRIBUTE = 'data-send-out-trigger'

/**
 * Accessible export metadata. A blank or whitespace language is omitted so the
 * engine uses each page's source language (English fallback). The title is
 * independent of the language.
 */
export function accessibleExportMeta(title: string, lang: string): { title?: string; lang?: string } {
  const t = title.trim()
  const l = lang.trim()
  return { ...(t ? { title: t } : {}), ...(l ? { lang: l } : {}) }
}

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
  recipientPreview,
  includeAccessible = false,
  onIncludeAccessible,
  accessibleTitle = '',
  onAccessibleTitleChange,
  accessibleLang = '',
  onAccessibleLangChange,
  structureContext,
  onAccessibleStructureChange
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
  /** Optional PDF/UA-1 structural tagging opt-in (conformance pending independent veraPDF validation). */
  includeAccessible?: boolean
  onIncludeAccessible?: (included: boolean) => void
  accessibleTitle?: string
  onAccessibleTitleChange?: (value: string) => void
  accessibleLang?: string
  onAccessibleLangChange?: (value: string) => void
  /**
   * Page count and identity key for the binder as it is now. When present, the
   * accessible section lets a person describe headings and tables. Without it the
   * section is exactly the title and language fields.
   */
  structureContext?: StructureContext
  /** The checked description (or its problems) whenever it changes; null when there is nothing to send. */
  onAccessibleStructureChange?: (report: AccessibleStructureReport) => void
}): React.JSX.Element {
  const attention = snapshot.readiness.filter((finding) => finding.level === 'attention')
  const advisories = snapshot.readiness.filter((finding) => finding.level === 'advisory')
  const clear = attention.length === 0 && advisories.length === 0
  const signoffs = snapshot.sectionSignoffs
  const signedOff = (view?: SignoffView): string =>
    view ? `${view.record.initials} · ${view.record.date}` : 'not signed'
  const indexPages = indexPreview
    ? [...new Set(indexPreview.rows.map(row => row.index_page))]
    : []
  const dialog = useRef<HTMLElement>(null)
  const sendAnyway = useRef<HTMLButtonElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const indexButton = useRef<HTMLButtonElement>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose

  // Headings and tables described by the person. These drafts belong to this open
  // dialog only: they start empty, are never stored, and go away when it unmounts.
  const [drafts, setDrafts] = useState<StructureDrafts>(() => emptyStructureDrafts(structureContext?.key ?? ''))
  const [blockedSends, setBlockedSends] = useState(0)
  const structureSummary = useRef<HTMLDivElement>(null)
  const structureCheckContext = useMemo<StructureContext | null>(
    () => structureContext
      ? { ...structureContext, indexPageCount: includeIndex && indexPreview ? indexPreview.index_page_count : 0 }
      : null,
    [structureContext, includeIndex, indexPreview]
  )
  const structure = useMemo<StructureResult>(
    () => includeAccessible && structureCheckContext
      ? buildAccessibleStructure(drafts, structureCheckContext)
      : { status: 'none' },
    [includeAccessible, structureCheckContext, drafts]
  )
  const structureBlocked = structure.status === 'invalid'
  const structureStale = structureBlocked && !!structureCheckContext && drafts.stamp !== structureCheckContext.key
  const report = useMemo(() => structureReport(structure), [structure])
  const reportKey = JSON.stringify(report)
  const latestReport = useRef(report)
  latestReport.current = report
  const reportTo = useRef(onAccessibleStructureChange)
  reportTo.current = onAccessibleStructureChange
  // Publish the report before the corrected form can be submitted. A passive
  // effect can leave the parent's send handler one edit behind the visible form.
  useLayoutEffect(() => { reportTo.current?.(latestReport.current) }, [reportKey])
  useEffect(() => () => { reportTo.current?.(null) }, [])
  useEffect(() => { if (blockedSends > 0 && !structureBlocked) setBlockedSends(0) }, [blockedSends, structureBlocked])
  useEffect(() => { if (blockedSends > 0) structureSummary.current?.focus() }, [blockedSends])
  // Sending is refused, not skipped, while the description has problems: the copy
  // is never made with part of what the person asked for left out.
  const unlessStructureBlocked = (action: () => void) => (): void => {
    if (structureBlocked) setBlockedSends((count) => count + 1)
    else action()
  }

  // The dialog owns the keyboard while it is open: focus enters it, Tab stays on
  // its live controls in both directions, Escape dismisses it from any control,
  // and nothing typed reaches the binder shortcuts behind it. Default actions are
  // left alone, so fields, buttons and the scrollable preview keep working.
  useEffect(() => {
    const root = dialog.current
    if (!root) return
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    heading.current?.focus({ preventScroll: true })
    const handleDialogKey = dialogKeyHandler({
      root: {
        querySelectorAll: (selector) => root.querySelectorAll<HTMLElement>(selector),
        focus: (focusOptions) => root.focus(focusOptions)
      },
      active: () => document.activeElement,
      onEscape: () => closeRef.current()
    })
    const onKey = (event: KeyboardEvent): void => {
      // Both steps reuse one button. Holding Enter must not count as a second press.
      if (event.key === 'Enter' && event.repeat && event.target === sendAnyway.current) {
        event.preventDefault()
      }
      handleDialogKey(event)
    }
    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('keydown', onKey, true)
      // Give focus back, but never take it from a view that has just opened (the
      // review handoff) or from anything else that already holds it.
      const active = document.activeElement
      if (active && active !== document.body && active.isConnected && !root.contains(active)) return
      focusReturnTarget(
        opener,
        document.querySelectorAll<HTMLElement>(`[${SEND_OUT_TRIGGER_ATTRIBUTE}]`),
        (element) => element === document.body
      )?.focus()
    }
  }, [])

  // A busy index preview disables its own button, which drops focus to the page.
  // When the work ends, put focus back unless the person has already moved on.
  const wasBusy = useRef(false)
  useEffect(() => {
    if (indexBusy) { wasBusy.current = true; return }
    if (!wasBusy.current) return
    wasBusy.current = false
    const active = document.activeElement
    if (!active || active === document.body || !dialog.current?.contains(active)) indexButton.current?.focus()
  }, [indexBusy])

  return (
    <div className="preflight-backdrop" onMouseDown={onClose}>
      <section
        ref={dialog}
        className="preflight"
        role="dialog"
        aria-modal="true"
        aria-label="Send-out readiness"
        tabIndex={-1}
        onMouseDown={(event) => event.stopPropagation()}
      >
        <header className="preflight-head">
          <div className={`preflight-signal${attention.length ? ' needs-attention' : ''}`}>
            {attention.length ? '!' : '✓'}
          </div>
          <div>
            <h2 ref={heading} tabIndex={-1}>{attention.length ? 'Review before sending' : 'Send-out readiness'}</h2>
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

          {(snapshot.dispositionedFootingExceptions?.length ?? 0) > 0 && (
            <section className="preflight-group">
              <h3>Reviewer decisions</h3>
              <div className="preflight-row">
                <span>i</span>
                <p>{snapshot.dispositionedFootingExceptions.length} footing exception{snapshot.dispositionedFootingExceptions.length === 1 ? '' : 's'} resolved or waived by a reviewer. The reasons stay in your working binder and are not printed.</p>
              </div>
            </section>
          )}

          {(signoffs?.recorded ?? 0) > 0 && (
            <section className="preflight-group" aria-label="Section sign-offs">
              <h3>Section sign-offs</h3>
              {signoffs.sections.map((section) => (
                <div className="preflight-row" key={section.key}>
                  <span>{section.preparer && section.reviewer ? '✓' : 'i'}</span>
                  <p><bdi>{section.title}</bdi> (p.{section.firstPageNumber}) · Preparer {signedOff(section.preparer)}
                    {' '}· Reviewer {signedOff(section.reviewer)}</p>
                </div>
              ))}
              {signoffs.stale.map((view) => (
                <div className="preflight-row attention" key={view.record.id}>
                  <span>!</span>
                  <p><bdi>{view.record.title}</bdi> · {signoffRoleLabel(view.record.role)} {view.record.initials} · {view.record.date}:
                    {' '}{signoffStateLabel(view.state)}. Not counted as signed.</p>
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
            <button type="button" ref={indexButton} onClick={onPreviewIndex} disabled={indexBusy}>
              {indexBusy ? 'Preparing index preview…' : indexPreview ? 'Refresh index preview' : 'Preview index rows'}
            </button>
            {indexBusy && <p role="status">Checking the current bookmark titles and page destinations…</p>}
            {indexError && <p className="preflight-index-error" role="alert">Index unavailable: {indexError}
              {' '}You can send the copy without an index.</p>}
            {indexPreview && <div className="preflight-index-preview">
              <p><strong>{indexPreview.rows.length} bookmark {indexPreview.rows.length === 1 ? 'row' : 'rows'}</strong> on {indexPreview.index_page_count}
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

          {onIncludeAccessible && (
            <section className="preflight-index preflight-accessible" aria-label="Accessible tagged PDF export">
              <h3>Accessible tagged export (optional)</h3>
              <label className="preflight-index-optin">
                <input
                  type="checkbox"
                  checked={includeAccessible}
                  onChange={(event) => onIncludeAccessible(event.target.checked)}
                />
                Include accessible PDF/UA structure tags (conformance pending independent veraPDF validation)
              </label>
              <p>
                Adds <code>/MarkInfo</code>, <code>/Lang</code>, <code>/ViewerPreferences</code>, XMP{' '}
                <code>pdfuaid:part=1</code>, <code>/Tabs /S</code>, and <code>/StructTreeRoot</code> (preserving
                existing valid structure trees). Conformance pending independent veraPDF ua1 validation, live
                screen-reader (VoiceOver/NVDA) testing, and Windows native checks.
              </p>
              {includeAccessible && (
                <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', marginTop: '6px' }}>
                  <label>
                    Document title{' '}
                    <input
                      type="text"
                      value={accessibleTitle}
                      onChange={(e) => onAccessibleTitleChange?.(e.target.value)}
                      placeholder="LedgerPDF Accessible Workpaper"
                    />
                  </label>
                  <label>
                    Language override (BCP-47, optional){' '}
                    <input
                      type="text"
                      value={accessibleLang}
                      onChange={(e) => onAccessibleLangChange?.(e.target.value)}
                      placeholder="Auto"
                      aria-describedby="preflight-accessible-lang-help"
                      size={10}
                    />
                  </label>
                  <p id="preflight-accessible-lang-help" style={{ flexBasis: '100%', margin: 0 }}>
                    Leave blank to use each page's source language, with English as the fallback. Enter a
                    code such as fr-CA to override it.
                  </p>
                </div>
              )}
              {includeAccessible && structureCheckContext && (
                <AccessibleStructureEditor
                  drafts={drafts}
                  issues={structure.status === 'invalid' ? structure.issues : []}
                  context={structureCheckContext}
                  stale={structureStale}
                  onChange={setDrafts}
                  onConfirm={() => setDrafts((current) => confirmStructureDrafts(current, structureCheckContext.key))}
                  summaryVisible={blockedSends > 0}
                  summaryRef={structureSummary}
                />
              )}
            </section>
          )}
        </div>

        <footer className="preflight-actions">
          <button onClick={onClose}>Cancel</button>
          {attention.length ? (
            <>
              <button ref={sendAnyway} onClick={unlessStructureBlocked(onArmAnyway)} disabled={indexBusy} className={confirmAnyway ? 'preflight-anyway armed' : 'preflight-anyway'}>
                {confirmAnyway ? 'Send anyway — choose file' : 'Send anyway…'}
              </button>
              <button className="primary" onClick={onReview}>Review items</button>
            </>
          ) : (
            <button className="primary" onClick={unlessStructureBlocked(onContinue)} disabled={indexBusy}>Continue to save</button>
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
