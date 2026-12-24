import { useEffect, useRef, useState } from 'react'
import { SHAPE_COLORS } from '../session'
import { footingPageLocation, type ReviewFootingException, type ReviewSnapshot } from '../review'
import { footingDecisionLabel, type FootingDecision } from '../footing-exceptions'
import { evidenceLocation } from '../handoff'
import type { FilingSection } from '../review-filing'
import type { SignSectionInput } from '../section-signoff'
import { SectionSignoffPanel } from './SectionSignoffPanel'

export type ReviewTab = 'attention' | 'coverage' | 'ai' | 'handoff'

function plural(n: number, one: string): string {
  return `${n} ${one}${n === 1 ? '' : 's'}`
}

function shortTime(iso?: string): string {
  if (!iso) return ''
  const value = new Date(iso)
  return Number.isNaN(value.getTime()) ? '' : value.toLocaleString()
}

/**
 * The reviewer's front door into a finished binder.
 *
 * This is deliberately a drawer, not more ribbon. Review is a distinct pass
 * over the work: walk the exceptions, check coverage, inspect automation, then
 * return to the page. Everything displayed here is derived by review.ts, so it
 * cannot disagree with the MCP queue or the eventual send-out preflight.
 */
export function ReviewCenter({
  snapshot,
  tab,
  onTab,
  onJump,
  onResolve,
  onFollowUpFooting,
  onDispositionFooting,
  onOpenRegister,
  registerError,
  onRevert,
  onResolveHandoff,
  filingSections,
  reviewerInitials,
  onRecordFiling,
  onSignSection,
  onClose
}: {
  snapshot: ReviewSnapshot
  tab: ReviewTab
  onTab: (tab: ReviewTab) => void
  onJump: (pageId: string) => void
  onResolve: (pageId: string, status: 'reviewed' | 'na') => void
  onFollowUpFooting: (id: string, reason: string, by: string) => void
  /** Returns an error message when the decision was refused; the panel then stays open. */
  onDispositionFooting?: (
    id: string, decision: FootingDecision, reason: string, by: string, seenFollowUps: number, seenProposals: number
  ) => string | undefined
  onOpenRegister: () => void
  registerError: string
  onRevert: (run: string) => void
  onResolveHandoff: (id: string) => void
  filingSections: FilingSection[]
  reviewerInitials: string
  onRecordFiling: (inputIndex: number, sectionId: string, reason: string, by: string) => void
  /** Records a person's section sign-off. Returns an error when refused. Absent means read-only. */
  onSignSection?: (input: SignSectionInput) => string | undefined
  onClose: () => void
}): React.JSX.Element {
  const attentionChecks = snapshot.readiness.filter((finding) => finding.level === 'attention')
  const advisoryChecks = snapshot.readiness.filter((finding) => finding.level === 'advisory')
  const agentRuns = snapshot.runs.filter((run) => run.run !== 'you')
  const drawer = useRef<HTMLElement>(null)
  const [filingDraft, setFilingDraft] = useState({ id: '', section: '', reason: '', by: reviewerInitials })
  const [footingDraft, setFootingDraft] = useState({ id: '', reason: '', by: reviewerInitials })
  const openCount = snapshot.active.length + snapshot.footingExceptions.length + snapshot.handoffPending.length
  const dispositioned = snapshot.dispositionedFootingExceptions ?? []
  const [decisionDraft, setDecisionDraft] = useState<{
    id: string; decision: FootingDecision; reason: string; by: string; seen: number; seenProposals: number
  } | null>(null)
  const [decisionError, setDecisionError] = useState('')
  const decisionReason = useRef<HTMLTextAreaElement>(null)
  const dispositionedSection = useRef<HTMLElement>(null)
  const decisionKey = decisionDraft ? `${decisionDraft.id}:${decisionDraft.decision}` : ''

  useEffect(() => {
    if (decisionKey) decisionReason.current?.focus()
  }, [decisionKey])

  const openDecision = (item: ReviewFootingException, decision: FootingDecision): void => {
    setDecisionError('')
    setDecisionDraft({
      id: item.id, decision, reason: '', by: reviewerInitials,
      seen: item.followUps.length, seenProposals: item.proposals?.length ?? 0
    })
  }
  /**
   * The trigger button unmounts while its confirmation is open, so a saved
   * element reference goes stale. Find the mounted trigger by exact decision and
   * finding ID once the buttons have rendered again.
   */
  const focusDecisionTrigger = (id: string, decision: FootingDecision): void => {
    requestAnimationFrame(() => {
      const buttons = drawer.current?.querySelectorAll<HTMLButtonElement>('button[data-footing-decision]') ?? []
      for (const button of buttons) {
        if (button.dataset.footingId === id && button.dataset.footingDecision === decision) {
          button.focus()
          return
        }
      }
    })
  }
  const closeDecision = (): void => {
    const target = decisionDraft
    setDecisionDraft(null)
    setDecisionError('')
    if (target) focusDecisionTrigger(target.id, target.decision)
  }
  // A follow-up or AI proposal that lands after the draft opened invalidates it: the
  // reviewer must see the new record before the decision can be confirmed.
  const draftItem = decisionDraft ? snapshot.footingExceptions.find((item) => item.id === decisionDraft.id) : undefined
  const draftStale = !!decisionDraft && !!draftItem &&
    (draftItem.followUps.length !== decisionDraft.seen || (draftItem.proposals?.length ?? 0) !== decisionDraft.seenProposals)
  const draftGone = !!decisionDraft && !draftItem
  useEffect(() => {
    // The finding was decided elsewhere or removed: nothing is left to confirm.
    if (draftGone) { setDecisionDraft(null); setDecisionError('') }
  }, [draftGone])
  const acknowledgeUpdate = (): void => {
    if (!decisionDraft || !draftItem) return
    setDecisionError('')
    setDecisionDraft({ ...decisionDraft, seen: draftItem.followUps.length, seenProposals: draftItem.proposals?.length ?? 0 })
  }
  const confirmDecision = (): void => {
    if (!decisionDraft || !decisionDraft.reason.trim() || !decisionDraft.by.trim() || draftStale) return
    const error = onDispositionFooting?.(
      decisionDraft.id, decisionDraft.decision, decisionDraft.reason, decisionDraft.by,
      decisionDraft.seen, decisionDraft.seenProposals
    )
    if (error) return setDecisionError(error)
    setDecisionDraft(null)
    setDecisionError('')
    // The finding has moved to the decided list; keep keyboard focus in the drawer.
    requestAnimationFrame(() => dispositionedSection.current?.focus())
  }

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    drawer.current?.querySelector<HTMLButtonElement>('.review-close')?.focus()
    return () => { if (previous?.isConnected) previous.focus() }
  }, [])

  return (
    <div className="review-backdrop" onMouseDown={onClose}>
      <aside
        ref={drawer}
        className="review-drawer"
        role="dialog"
        aria-modal="true"
        aria-label="Review center"
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === 'Escape' && !event.metaKey && !event.ctrlKey && !event.altKey) {
            event.preventDefault()
            event.stopPropagation()
            onClose()
            return
          }
          if (event.key !== 'Tab') {
            event.stopPropagation()
            return
          }
          const controls = [...event.currentTarget.querySelectorAll<HTMLElement>(
            'button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), summary, [tabindex="0"]'
          )]
          const first = controls[0]
          const last = controls[controls.length - 1]
          if (event.shiftKey && document.activeElement === first) {
            event.preventDefault()
            last?.focus()
          } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault()
            first?.focus()
          }
        }}
      >
        <header className="review-head">
          <div>
            <h2>Review center</h2>
            <p>
              {openCount
                ? `${plural(openCount, 'item')} ${openCount === 1 ? 'needs' : 'need'} attention`
                : snapshot.handoffPending.length ? 'Compilation needs review' : 'No flagged findings'}
              {' · '}{plural(snapshot.statuses.unset, 'page')} without review status
            </p>
          </div>
          <button className="review-close" onClick={onClose} aria-label="Close review center">
            ×
          </button>
        </header>

        <div className="review-overview" aria-label="Binder review overview">
          <div><b>{snapshot.pageCount}</b><span>pages</span></div>
          <div className={openCount ? 'has-attention' : ''}>
            <b>{openCount}</b><span>open items</span>
          </div>
          <div><b>{snapshot.resolved.length + Object.keys(snapshot.handoff?.resolutions ?? {}).length +
            Object.keys(snapshot.handoff?.filingDecisions ?? {}).length}</b><span>resolved</span></div>
          <div><b>{dispositioned.length}</b><span>footing decided</span></div>
          <div><b>{snapshot.statuses.unset}</b><span>without status</span></div>
        </div>

        <nav className="review-tabs" aria-label="Review center sections">
          <button className={tab === 'attention' ? 'is-current' : ''} onClick={() => onTab('attention')}>
            Needs attention{openCount ? ` ${openCount}` : ''}
          </button>
          <button className={tab === 'coverage' ? 'is-current' : ''} onClick={() => onTab('coverage')}>
            Coverage
          </button>
          <button className={tab === 'ai' ? 'is-current' : ''} onClick={() => onTab('ai')}>
            AI work{snapshot.agentCreatedItems ? ` ${snapshot.agentCreatedItems}` : ''}
          </button>
          {snapshot.handoff && (
            <button className={tab === 'handoff' ? 'is-current' : ''} onClick={() => onTab('handoff')}>Compilation</button>
          )}
        </nav>

        <div className="review-body">
          {tab === 'attention' && (
            <>
              {attentionChecks.filter((finding) => finding.kind !== 'open-items' && finding.kind !== 'footing-exceptions' && finding.kind !== 'compilation-handoff').map((finding) => (
                <div className="review-alert" key={finding.kind}>
                  <b>Check:</b> {finding.message}
                </div>
              ))}
              {snapshot.connectorIssues.map((issue) => (
                <div className="review-connector" key={`${issue.label}:${issue.kind}`}>
                  <div>
                    <b>Connector {issue.label}</b>
                    <span>
                      {issue.kind === 'unpaired'
                        ? 'has only one end'
                        : issue.kind === 'too-many-ends'
                          ? 'is used more than twice'
                          : 'lost one or both page links'}
                    </span>
                  </div>
                  <div>
                    {issue.pageIds.map((pageId, index) => (
                      <button key={pageId} onClick={() => onJump(pageId)}>
                        p.{issue.pageNumbers[index] ?? '?'}
                      </button>
                    ))}
                  </div>
                </div>
              ))}

              {snapshot.footingExceptions.length > 0 && (
                <section className="review-register-option" aria-label="Internal exception workbook">
                  <div>
                    <b>Internal exception workbook</b>
                    <p>Preview all open footing findings and recorded follow-ups in a separate local Excel file. It is not attached to the recipient copy.</p>
                  </div>
                  <button type="button" onClick={onOpenRegister}>Preview internal workbook…</button>
                  {registerError && <p role="alert">{registerError}</p>}
                </section>
              )}

              {snapshot.footingExceptions.map((item) => (
                <article className="review-item footing-exception" key={item.id}>
                  <div className="review-item-head">
                    {item.pageNumber !== null
                      ? <button className="review-page-link" onClick={() => onJump(item.page)}>{footingPageLocation(item)}</button>
                      : <span>{footingPageLocation(item)}</span>}
                    {item.removedPage
                      ? <span>Former label <bdi>{item.removedPage.label || '(blank)'}</bdi></span>
                      : <span title={item.sourceName}>{item.sourceName}</span>}
                    <b>Footing exception {item.id}</b>
                  </div>
                  <p>{item.detail}</p>
                  <p className="review-no-note">Open exception · {item.author || 'No initials'}{item.actor === 'agent' ? ' · AI' : ''} · {shortTime(item.created)}</p>
                  {item.followUps.map((followUp, index) => (
                    <div className="review-note" key={`${item.id}:follow-up:${index}`}>
                      <p>Follow-up: {followUp.reason}</p>
                      <span>{followUp.by}{followUp.actor === 'agent' ? ' · AI' : ''} · Saved {shortTime(followUp.at)}</span>
                    </div>
                  ))}
                  <div className="review-filing">
                    <label>
                      Follow-up reason
                      <textarea
                        aria-label={`Follow-up reason for ${item.id}`}
                        value={footingDraft.id === item.id ? footingDraft.reason : ''}
                        onChange={(event) => setFootingDraft({
                          ...(footingDraft.id === item.id ? footingDraft : { id: item.id, reason: '', by: reviewerInitials }),
                          id: item.id, reason: event.target.value
                        })}
                      />
                    </label>
                    <label>
                      Your initials
                      <input
                        aria-label={`Reviewer initials for ${item.id}`}
                        value={footingDraft.id === item.id ? footingDraft.by : reviewerInitials}
                        onChange={(event) => setFootingDraft({
                          ...(footingDraft.id === item.id ? footingDraft : { id: item.id, reason: '', by: reviewerInitials }),
                          id: item.id, by: event.target.value
                        })}
                      />
                    </label>
                    <button
                      disabled={footingDraft.id !== item.id || !footingDraft.reason.trim() || !footingDraft.by.trim()}
                      onClick={() => {
                        onFollowUpFooting(item.id, footingDraft.reason, footingDraft.by)
                        setFootingDraft({ id: '', reason: '', by: reviewerInitials })
                      }}
                    >Save follow-up</button>
                    <p>Saving a follow-up keeps your reason with the binder. The footing exception stays open.</p>
                  </div>
                  {item.proposals?.map((proposal, index) => (
                    <div className="review-note" key={`${item.id}:proposal:${index}`}>
                      <p>AI proposed {footingDecisionLabel(proposal.decision)}: {proposal.reason}</p>
                      <span>{proposal.by} · AI · Saved {shortTime(proposal.at)} · A human reviewer must decide; the exception stays open.</span>
                    </div>
                  ))}
                  {decisionDraft?.id === item.id ? (
                    <div
                      className="review-filing footing-decision"
                      role="group"
                      aria-label={`${footingDecisionLabel(decisionDraft.decision)} ${item.id}`}
                      onKeyDown={(event) => {
                        if (event.key !== 'Escape') return
                        event.preventDefault()
                        event.stopPropagation()
                        closeDecision()
                      }}
                    >
                      <p>
                        <b>{decisionDraft.decision === 'resolved' ? 'Resolve' : 'Waive'} footing exception {item.id}?</b>
                        {' '}This records your decision with your initials and the time. It is kept with the finding and cannot be changed here.
                        The original difference, tape and source evidence stay in the binder.
                      </p>
                      <label>
                        {decisionDraft.decision === 'resolved' ? 'Why it is resolved' : 'Why it is waived'} (required)
                        <textarea
                          ref={decisionReason}
                          aria-label={`Reason to ${decisionDraft.decision === 'resolved' ? 'resolve' : 'waive'} ${item.id}`}
                          aria-required="true"
                          value={decisionDraft.reason}
                          onChange={(event) => setDecisionDraft({ ...decisionDraft, reason: event.target.value })}
                        />
                      </label>
                      <label>
                        Your initials (required)
                        <input
                          aria-label={`Initials to ${decisionDraft.decision === 'resolved' ? 'resolve' : 'waive'} ${item.id}`}
                          aria-required="true"
                          value={decisionDraft.by}
                          onChange={(event) => setDecisionDraft({ ...decisionDraft, by: event.target.value })}
                          onKeyDown={(event) => {
                            if (event.key === 'Enter') { event.preventDefault(); confirmDecision() }
                          }}
                        />
                      </label>
                      <div className="review-actions">
                        <button
                          type="button"
                          disabled={!decisionDraft.reason.trim() || !decisionDraft.by.trim() || draftStale}
                          onClick={confirmDecision}
                        >Confirm {decisionDraft.decision === 'resolved' ? 'Resolve' : 'Waive'}</button>
                        {draftStale && (
                          <button type="button" onClick={acknowledgeUpdate}>I have reviewed the update</button>
                        )}
                        <button type="button" onClick={closeDecision}>Cancel</button>
                      </div>
                      {draftStale && (
                        <p role="alert">
                          {item.id} changed after you opened this decision. A follow-up or AI proposal was added above.
                          Review it, then confirm you have seen it, or cancel. Nothing was saved.
                        </p>
                      )}
                      {!draftStale && decisionError && <p role="alert">{decisionError}</p>}
                    </div>
                  ) : (
                    <div className="review-actions">
                      <button type="button" aria-label={`Resolve ${item.id}`}
                        data-footing-id={item.id} data-footing-decision="resolved"
                        onClick={() => openDecision(item, 'resolved')}>Resolve…</button>
                      <button type="button" aria-label={`Waive ${item.id}`}
                        data-footing-id={item.id} data-footing-decision="waived"
                        onClick={() => openDecision(item, 'waived')}>Waive…</button>
                    </div>
                  )}
                </article>
              ))}

              {dispositioned.length > 0 && (
                <section
                  ref={dispositionedSection}
                  tabIndex={-1}
                  className="review-resolved footing-dispositioned"
                  aria-label="Resolved and waived footing exceptions"
                >
                  <h3>{plural(dispositioned.length, 'resolved or waived footing exception')}</h3>
                  <p className="review-no-note">Decided by a reviewer. Not counted as open. The original finding and history are retained.</p>
                  {dispositioned.map((item) => (
                    <article className="review-item footing-exception footing-decided" key={item.id}>
                      <div className="review-item-head">
                        {item.pageNumber !== null
                          ? <button className="review-page-link" onClick={() => onJump(item.page)}>{footingPageLocation(item)}</button>
                          : <span>{footingPageLocation(item)}</span>}
                        <b>Footing exception {item.id} · {footingDecisionLabel(item.disposition!.decision)}</b>
                      </div>
                      <p>{item.detail}</p>
                      <p className="review-no-note">Originally recorded by {item.author || 'No initials'}{item.actor === 'agent' ? ' · AI' : ''} · {shortTime(item.created)}</p>
                      {item.followUps.map((followUp, index) => (
                        <div className="review-note" key={`${item.id}:decided-follow-up:${index}`}>
                          <p>Follow-up: {followUp.reason}</p>
                          <span>{followUp.by}{followUp.actor === 'agent' ? ' · AI' : ''} · Saved {shortTime(followUp.at)}</span>
                        </div>
                      ))}
                      {item.proposals?.map((proposal, index) => (
                        <div className="review-note" key={`${item.id}:decided-proposal:${index}`}>
                          <p>AI proposed {footingDecisionLabel(proposal.decision)}: {proposal.reason}</p>
                          <span>{proposal.by} · AI · Saved {shortTime(proposal.at)}</span>
                        </div>
                      ))}
                      <div className="review-note">
                        <p>{footingDecisionLabel(item.disposition!.decision)}: {item.disposition!.reason}</p>
                        <span>{item.disposition!.by} · Decided {shortTime(item.disposition!.at)}</span>
                      </div>
                    </article>
                  ))}
                </section>
              )}

              {snapshot.handoffPending.map((item) => (
                <article className="review-item handoff-item" key={item.id}>
                  <b>{item.label}</b>
                  <p>{item.detail}</p>
                  <div className="review-actions">
                    {[...new Set(item.pageIds)].filter((id) => snapshot.pageNumbers[id]).map((id) => (
                      <button key={id} onClick={() => onJump(id)}>Evidence p.{snapshot.pageNumbers[id]}</button>
                    ))}
                    {!item.id.startsWith('filing:') && (
                      <button onClick={() => onResolveHandoff(item.id)}>Resolve item</button>
                    )}
                  </div>
                  {item.id.startsWith('filing:') && (
                    <div className="review-filing">
                      <label>
                        File under
                        <select
                          aria-label="Filing section"
                          value={filingDraft.id === item.id ? filingDraft.section : ''}
                          onChange={(event) => setFilingDraft({
                            ...(filingDraft.id === item.id ? filingDraft : { id: item.id, section: '', reason: '', by: reviewerInitials }),
                            id: item.id, section: event.target.value
                          })}
                        >
                          <option value="">Choose a section</option>
                          {filingSections.map((section) => (
                            <option key={section.id} value={section.id}>{section.title}</option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Why it belongs there
                        <textarea
                          aria-label="Filing reason"
                          value={filingDraft.id === item.id ? filingDraft.reason : ''}
                          onChange={(event) => setFilingDraft({
                            ...(filingDraft.id === item.id ? filingDraft : { id: item.id, section: '', reason: '', by: reviewerInitials }),
                            id: item.id, reason: event.target.value
                          })}
                        />
                      </label>
                      <label>
                        Your initials
                        <input
                          aria-label="Reviewer initials"
                          value={filingDraft.id === item.id ? filingDraft.by : reviewerInitials}
                          onChange={(event) => setFilingDraft({
                            ...(filingDraft.id === item.id ? filingDraft : { id: item.id, section: '', reason: '', by: reviewerInitials }),
                            id: item.id, by: event.target.value
                          })}
                        />
                      </label>
                      <button
                        disabled={filingDraft.id !== item.id || !filingDraft.section ||
                          !filingDraft.reason.trim() || !filingDraft.by.trim()}
                        onClick={() => onRecordFiling(
                          Number(item.id.slice('filing:'.length)), filingDraft.section,
                          filingDraft.reason, filingDraft.by
                        )}
                      >Record filing decision</button>
                      <p>The document-quality issue stays open.</p>
                    </div>
                  )}
                </article>
              ))}

              {openCount === 0 ? (
                <div className="review-empty">
                  <b>No flagged findings.</b>
                  <span>
                    {snapshot.statuses.unset
                      ? `${plural(snapshot.statuses.unset, 'page')} still ${snapshot.statuses.unset === 1 ? 'has' : 'have'} no review status.`
                      : 'Page statuses and agent work are recorded separately.'}
                    {' '}Open Coverage to see page statuses and remaining checks.
                  </span>
                </div>
              ) : (
                <div className="review-items">
                  {snapshot.active.map((page) => {
                    const notes = page.findings.filter((finding) => finding.kind === 'note')
                    const crosses = page.findings.filter((finding) => finding.kind === 'cross')
                    return (
                      <article className="review-item" key={page.pageId}>
                        <div className="review-item-head">
                          <button className="review-page-link" onClick={() => onJump(page.pageId)}>
                            p.{page.pageNumber}
                          </button>
                          <span title={page.sourceName}>{page.sourceName}</span>
                          {page.status && (
                            <span className="review-status">
                              <i style={{ background: SHAPE_COLORS[page.status.color] }} />
                              {page.status.label}{page.statusRecord?.agent ? ' · AI' : ''}
                            </span>
                          )}
                        </div>
                        {crosses.length > 0 && (
                          <p className="review-crosses">{plural(crosses.length, 'cross')} on this page</p>
                        )}
                        {notes.map((note) => (
                          <div className="review-note" key={note.id}>
                            <p>{note.note?.trim() || 'Review note'}</p>
                            <span>
                              {note.author || 'No initials'}{note.by === 'agent' ? ' · AI' : ''}
                            </span>
                          </div>
                        ))}
                        {!page.findings.length && (
                          <p className="review-no-note">
                            {page.statusRecord?.agent &&
                            (page.status?.id === 'reviewed' || page.status?.id === 'na')
                              ? 'AI set this status. A human reviewer must confirm it.'
                              : 'Flagged open without an explanatory note.'}
                          </p>
                        )}
                        <div className="review-actions">
                          <button onClick={() => onJump(page.pageId)}>Go to page</button>
                          <button onClick={() => onResolve(page.pageId, 'reviewed')}>Reviewed</button>
                          <button onClick={() => onResolve(page.pageId, 'na')}>N/A</button>
                        </div>
                      </article>
                    )
                  })}
                </div>
              )}

              {snapshot.resolved.length > 0 && (
                <details className="review-resolved">
                  <summary>{plural(snapshot.resolved.length, 'resolved page')}</summary>
                  {snapshot.resolved.map((page) => (
                    <button key={page.pageId} onClick={() => onJump(page.pageId)}>
                      p.{page.pageNumber} · {page.sourceName} · {page.status?.label}
                    </button>
                  ))}
                </details>
              )}
            </>
          )}

          {tab === 'handoff' && snapshot.handoff && (
            <section className="review-section">
              <h3>Compilation record</h3>
              <p>Agent preparation snapshot · {shortTime(snapshot.handoff.recordedAt)}. Outcomes are agent-reported; inspect the evidence. Human review is separate.</p>
              <h3>{snapshot.handoff.inputs.length} input dispositions</h3>
              {snapshot.handoff.inputs.map((input, index) => (
                <div className="review-item handoff-item" key={input.path}>
                  <b>{input.path.split(/[\\/]/).pop()} · {input.disposition}</b>
                  <p>{input.reason}</p>
                  {snapshot.handoff?.filingDecisions?.[String(index)] && (
                    <p>
                      Reviewer filed under <b>{snapshot.handoff.filingDecisions[String(index)].section}</b>:
                      {' '}{snapshot.handoff.filingDecisions[String(index)].reason}
                      {' · '}{snapshot.handoff.filingDecisions[String(index)].by}
                      {' · '}{shortTime(snapshot.handoff.filingDecisions[String(index)].at)}
                    </p>
                  )}
                  {input.filing ? <details>
                    <summary>Agent filing: {input.filing.section} · {input.filing.status === 'supported' ? 'source quote verified' : 'needed a decision'}</summary>
                    <p>{input.filing.reason}</p>
                    {input.filing.proposedSection && <p>Agent proposed: {input.filing.proposedSection}</p>}
                    {input.filing.evidence.map((e, j) => <div key={j}>
                      {snapshot.pageNumbers[e.pageId]
                        ? <button onClick={() => onJump(e.pageId)}>Evidence p.{snapshot.pageNumbers[e.pageId]}</button>
                        : <b>Evidence page removed</b>}
                      <p>{e.quote} · {e.method === 'ocr' ? 'OCR reading' : 'Source text'}</p>
                    </div>)}
                    <p>Quote provenance is verified. The filing interpretation still needs human review.</p>
                  </details> : input.pageIds.length > 0 && <p>Filing evidence was not recorded in this older handoff.</p>}
                  <details><summary>Source identity</summary><code className="handoff-hash">SHA-256 {input.sha256}</code></details>
                </div>
              ))}
              <h3>{snapshot.handoff.checks.length} recorded checks</h3>
              {snapshot.handoff.checks.map((check, i) => (
                <div className="review-item handoff-item" key={i}>
                  <b>{check.label} · {check.outcome}</b>
                  <p>{check.detail}</p>
                  {check.evidence.map((e, j) => (
                    <div key={j}>
                      {snapshot.pageNumbers[e.pageId]
                        ? <button onClick={() => onJump(e.pageId)}>p.{snapshot.pageNumbers[e.pageId]} · {e.sourceName} (source p.{e.sourcePage})</button>
                        : <b>Evidence page removed · {e.sourceName}</b>}
                      <p>{e.quote}{evidenceLocation(e) ? ` · ${evidenceLocation(e)}` : ''}</p>
                    </div>
                  ))}
                </div>
              ))}
              <p>{Object.keys(snapshot.handoff.resolutions).length + Object.keys(snapshot.handoff.filingDecisions ?? {}).length} compilation item(s) resolved by a human. The original record is retained.</p>
            </section>
          )}

          {tab === 'coverage' && (
            <>
              <section className="review-section">
                <h3>Source coverage</h3>
                {snapshot.sources.map((source) => (
                  <div className="review-source" key={source.sourceId}>
                    <div><b>{source.name}</b><span>{source.pageNumbers.length ? `p.${source.pageNumbers.join(', ')}` : 'No pages'}</span></div>
                    <span className={source.leftOut || source.extra ? 'is-warning' : ''}>
                      {source.includedPages} of {source.expectedPages}
                      {source.leftOut ? ` · ${source.leftOut} left out` : ''}
                      {source.extra ? ` · ${source.extra} extra` : ''}
                    </span>
                  </div>
                ))}
              </section>

              <section className="review-section">
                <h3>Page status</h3>
                <div className="review-status-list">
                  {snapshot.statusDefs.map((definition) => (
                    <div key={definition.id}>
                      <i style={{ background: SHAPE_COLORS[definition.color] }} />
                      <span>{definition.label}</span>
                      <b>{(snapshot.statuses.byId[definition.id] ?? 0) - (snapshot.agentStatuses[definition.id] ?? 0)}</b>
                    </div>
                  ))}
                  {snapshot.statusDefs.filter((definition) => snapshot.agentStatuses[definition.id]).map((definition) => (
                    <div key={`agent-${definition.id}`}>
                      <i style={{ background: SHAPE_COLORS[definition.color] }} />
                      <span>{definition.label} · AI proposed</span>
                      <b>{snapshot.agentStatuses[definition.id]}</b>
                    </div>
                  ))}
                  <div><i /><span>Without review status</span><b>{snapshot.statuses.unset}</b></div>
                </div>
              </section>

              <SectionSignoffPanel
                summary={snapshot.sectionSignoffs}
                initials={reviewerInitials}
                onJump={onJump}
                {...(onSignSection ? { onSign: onSignSection } : {})}
              />

              <section className="review-section">
                <h3>Checks</h3>
                {snapshot.readiness.length === 0 ? (
                  <p className="review-good">No review checks are outstanding.</p>
                ) : (
                  [...attentionChecks, ...advisoryChecks].map((finding) => (
                    <div className={`review-check ${finding.level}`} key={finding.kind}>
                      <span>{finding.level === 'attention' ? 'Attention' : 'Advisory'}</span>
                      <p>{finding.message}</p>
                    </div>
                  ))
                )}
              </section>
            </>
          )}

          {tab === 'ai' && (
            <section className="review-section review-runs">
              <h3>{plural(snapshot.agentCreatedItems, 'AI-created item')} in this binder</h3>
              {agentRuns.length === 0 ? (
                <p className="review-good">No agent work recorded.</p>
              ) : (
                agentRuns.map((run) => (
                  <article className="review-run" key={run.run}>
                    <div className="review-run-head">
                      <div>
                        <b>AI run</b>
                        <span>{shortTime(run.lastAt)} · {plural(run.pageIds.length, 'page')}</span>
                      </div>
                      <button
                        disabled={run.remainingItems === 0}
                        onClick={() => onRevert(run.run)}
                        title={
                          run.remainingItems
                            ? run.structural.length
                              ? 'Structural and page-status changes cannot be undone here.'
                              : ''
                            : run.structural.length
                              ? 'This run has only changes that cannot be undone here.'
                              : 'No removable items from this run remain.'
                        }
                      >
                        {run.remainingItems ? `Undo ${run.remainingItems}` : 'Nothing to undo'}
                      </button>
                    </div>
                    {run.entries.length ? run.entries.map((entry) => (
                      <p className="review-run-entry" key={entry.id}>
                        {entry.what}{entry.structural && !entry.undo ? <em> · not undoable</em> : null}
                      </p>
                    )) : (
                      <p className="review-run-entry">No action log; surviving items can still be removed.</p>
                    )}
                  </article>
                ))
              )}
            </section>
          )}
        </div>
      </aside>
    </div>
  )
}
