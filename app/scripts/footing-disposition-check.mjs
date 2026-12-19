import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  addTape, compareTapeToStated, coverIsStale, deletePages, newSession, parseSession, popTapeEntry,
  pushTapeEntry, removeTapeEntry, setPageStatus, toSaved, updateTape, updateTapeEntry, SESSION_FORMAT_VERSION
} from '../src/renderer/src/session'
import {
  commitHumanFootingDecision, dispositionFootingException, followUpFootingException, footingExceptionCoverSnapshot
} from '../src/renderer/src/footing-exceptions'
import { reviewSnapshot } from '../src/renderer/src/review'
import { exceptionRegister } from '../src/renderer/src/exception-register'
import { grandTotal } from '../src/renderer/src/tape-grand-total'
import { ReviewCenter } from '../src/renderer/src/components/ReviewCenter'
import { SendOutPreflight } from '../src/renderer/src/components/SendOutPreflight'

const page = 'pg_1'
const sha = 'a'.repeat(64)
const anchor = (text, rect) => ({ page, rect, text, sourceIndex: 0, fingerprint: sha })
const REASON = 'Stated total was mistyped as 135.00; the printed total is 1,350.00'
const PRIVATE_NOTE = 'PRIVATE-DISPOSITION-NOTE'

let session = {
  ...newSession(), reviewer: 'RV',
  sources: [{ id: 'src_1', path: '/synthetic/source.pdf', name: 'source.pdf', nPages: 1, kind: 'pdf', outline: [],
    fingerprint: { sha256: sha, size: 100, mtime_ns: 1 } }],
  pages: [{ id: page, source: 'src_1', index: 0, rotate: 0 }]
}

// Two verified source amounts total 1,350.00; the stated total was typed as 135.00.
const mistaken = addTape(session, { page, nx: 0.3, ny: 0.3, title: 'Receipts', entries: [
  { value: 1000, op: '+', source: anchor('1000.00', [0.1, 0.1, 0.2, 0.2]) },
  { value: 350, op: '+', source: anchor('350.00', [0.1, 0.3, 0.2, 0.4]) }
] })
session = mistaken.session
const comparedMistaken = compareTapeToStated(session, mistaken.id, '135.00')
assert.ok('session' in comparedMistaken, comparedMistaken.error)
session = comparedMistaken.session
const mistakenId = comparedMistaken.id

// An unrelated outstanding 250.00 discrepancy that must stay open throughout.
const other = addTape(session, { page, nx: 0.6, ny: 0.6, entries: [{ value: 350, op: '+' }] })
session = other.session
const comparedOther = compareTapeToStated(session, other.id, '100.00')
assert.ok('session' in comparedOther, comparedOther.error)
session = comparedOther.session
const outstandingId = comparedOther.id
assert.match(session.footingExceptions.find((item) => item.id === mistakenId).detail, /1,?215\.00/)
assert.match(session.footingExceptions.find((item) => item.id === outstandingId).detail, /250\.00/)

const followed = followUpFootingException(session, mistakenId, 'Compared to the printed statement', 'AB')
assert.ok('session' in followed)
session = setPageStatus(followed.session, [page], 'reviewed', 'RV')
session = { ...session, statuses: { ...session.statuses, [page]: { ...session.statuses[page], at: '2099-01-01T00:00:00.000Z' } } }
const reopenedBefore = parseSession(JSON.parse(JSON.stringify(toSaved(session))))
assert.ok('session' in reopenedBefore)
let before = reviewSnapshot(reopenedBefore.session)
assert.deepEqual(before.footingExceptions.map((item) => item.id), [mistakenId, outstandingId],
  'before a decision both findings are open, even after Reviewed and reopen')
assert.equal(before.dispositionedFootingExceptions.length, 0)
assert.equal(toSaved(session).formatVersion, 8, 'a binder without decisions keeps its earlier format')

const originalFinding = JSON.parse(JSON.stringify(session.footingExceptions.find((item) => item.id === mistakenId)))
const originalTapes = JSON.stringify(session.tapes)
const decide = (target, id, input) => dispositionFootingException(target, id, input)

// Refusals leave the session untouched.
assert.match(decide(session, 'fx_missing', { decision: 'resolved', reason: 'x', by: 'RV' }).error, /unknown footing exception/)
assert.ok('error' in decide(session, mistakenId, { decision: 'dismissed', reason: 'x', by: 'RV' }))
assert.ok('error' in decide(session, mistakenId, { decision: 'resolved', reason: '   ', by: 'RV' }))
assert.ok('error' in decide(session, mistakenId, { decision: 'waived', reason: 'x', by: ' ' }))
assert.match(decide(session, mistakenId, { decision: 'resolved', reason: 'x', by: 'RV', seenFollowUps: 0 }).error, /changed since/,
  'a decision made against an outdated follow-up history is stale')

// Human Resolve: explicit decision, retained time and attribution.
const resolved = decide(session, mistakenId, { decision: 'resolved', reason: `  ${REASON}  `, by: ' RV ', seenFollowUps: 1 })
assert.ok('session' in resolved && !resolved.unchanged)
const decided = resolved.session
const closed = decided.footingExceptions.find((item) => item.id === mistakenId)
assert.deepEqual(
  { decision: closed.disposition.decision, reason: closed.disposition.reason, by: closed.disposition.by, actor: closed.disposition.actor },
  { decision: 'resolved', reason: REASON, by: 'RV', actor: 'human' })
assert.equal(closed.disposition.run, undefined)
assert.ok(!Number.isNaN(Date.parse(closed.disposition.at)))

// The original variance, tape operands, anchors, ID and follow-ups are unchanged.
const { disposition: _disposition, ...rest } = closed
assert.deepEqual(rest, originalFinding)
assert.equal(JSON.stringify(decided.tapes), originalTapes, 'tape operands and source anchors are untouched')
assert.equal(decided.footingExceptions.find((item) => item.id === outstandingId),
  session.footingExceptions.find((item) => item.id === outstandingId), 'the 250.00 case is not touched')

// Retry is a no-op; a conflicting or late decision is refused; history stays closed.
const retry = decide(decided, mistakenId, { decision: 'resolved', reason: REASON, by: 'RV', seenFollowUps: 1 })
assert.ok(retry.unchanged && retry.session === decided)
assert.match(decide(decided, mistakenId, { decision: 'waived', reason: 'Changed my mind', by: 'RV' }).error, /already resolved/)
assert.match(decide(decided, mistakenId, { decision: 'resolved', reason: 'A different reason', by: 'RV' }).error, /refused/)
assert.ok('error' in followUpFootingException(decided, mistakenId, 'Late follow-up', 'RV'))

// Open and dispositioned records are separate in review counts and public reads.
const after = reviewSnapshot(decided)
assert.deepEqual(after.footingExceptions.map((item) => item.id), [outstandingId])
assert.deepEqual(after.dispositionedFootingExceptions.map((item) => item.id), [mistakenId])
assert.equal(after.readiness.find((item) => item.kind === 'footing-exceptions').count, 1)
assert.deepEqual(exceptionRegister(decided).exceptions.map((item) => item.id), [outstandingId],
  'the internal workbook lists open findings only')
const totals = grandTotal(decided, [mistaken.id, other.id])
assert.deepEqual(totals.rows[0].openFindings, [])
assert.deepEqual(totals.rows[0].dispositionedFindings.map((item) => [item.id, item.decision]), [[mistakenId, 'resolved']])
assert.deepEqual(totals.rows[1].openFindings.map((item) => item.id), [outstandingId])
assert.equal(totals.rows[1].dispositionedFindings, undefined)

// An agent cannot impersonate a reviewer or close the finding: it can only propose.
const agent = { ...decided, activeRun: 'run_9' }
assert.match(decide(agent, mistakenId, { decision: 'waived', reason: 'Agent attempt', by: 'RV' }).error, /human decision/)
const proposal = decide(agent, outstandingId, { decision: 'waived', reason: 'Difference looks immaterial', by: 'AI', seenFollowUps: 0 })
assert.ok('session' in proposal)
const proposed = proposal.session
const pending = proposed.footingExceptions.find((item) => item.id === outstandingId)
assert.equal(pending.disposition, undefined)
assert.deepEqual([pending.proposals[0].actor, pending.proposals[0].run, pending.proposals[0].decision], ['agent', 'run_9', 'waived'])
assert.deepEqual(reviewSnapshot(proposed).footingExceptions.map((item) => item.id), [outstandingId],
  'an AI proposal leaves the finding open')
assert.match(reviewSnapshot(proposed).readiness.find((item) => item.kind === 'footing-exceptions').message, /AI proposal/)
const proposalRetry = decide({ ...proposed, activeRun: 'run_9' }, outstandingId,
  { decision: 'waived', reason: 'Difference looks immaterial', by: 'AI' })
assert.ok(proposalRetry.unchanged)
assert.match(decide(agent, 'fx_missing', { decision: 'waived', reason: 'x', by: 'AI' }).error, /unknown footing exception/)

// A human draft opened before an AI proposal arrived must not commit over it.
const draftOpen = { seenFollowUps: 0, seenProposals: 0 }
const humanView = { ...proposed, activeRun: undefined }
assert.ok('session' in decide(session, outstandingId,
  { decision: 'waived', reason: 'No proposal yet', by: 'RV', seenFollowUps: 0, seenProposals: 0 }),
  'a draft whose reviewed history still matches can commit')
assert.match(decide(humanView, outstandingId, { decision: 'resolved', reason: 'Human draft', by: 'RV', ...draftOpen }).error,
  /changed since.*AI proposal/, 'a proposal that arrived during a human draft makes the confirmation stale')
const reviewed = decide(humanView, outstandingId, { decision: 'resolved', reason: 'Human draft', by: 'RV', seenFollowUps: 0, seenProposals: 1 })
assert.ok('session' in reviewed && reviewed.session.footingExceptions.find((item) => item.id === outstandingId).disposition?.actor === 'human',
  'a draft that reviewed the proposal can commit')
assert.equal(proposed.footingExceptions.find((item) => item.id === outstandingId).disposition, undefined,
  'the refused stale decision left the finding open')
assert.ok('session' in decide(humanView, outstandingId, { decision: 'resolved', reason: 'No guard supplied', by: 'RV' }),
  'callers that supply no reviewed history keep working')

// Persistence: format 14, exact round trip, no activeRun, and older readers fail closed.
const saved = toSaved(proposed)
assert.equal(saved.formatVersion, 14)
assert.equal(SESSION_FORMAT_VERSION, 15, 'format 15 (section sign-offs) is the newest this build reads')
assert.equal(saved.activeRun, undefined)
const wire = JSON.parse(JSON.stringify(saved))
const reopened = parseSession(wire)
assert.ok('session' in reopened)
assert.deepEqual(reopened.session.footingExceptions, proposed.footingExceptions)
assert.equal(reopened.session.formatVersion, 14)
assert.deepEqual(reviewSnapshot(reopened.session).footingExceptions.map((item) => item.id), [outstandingId])
assert.deepEqual(reviewSnapshot(reopened.session).dispositionedFootingExceptions.map((item) => item.id), [mistakenId])
assert.ok('error' in parseSession({ ...wire, formatVersion: 13 }), 'a decision cannot claim an older format')
assert.ok('error' in parseSession({ ...wire, formatVersion: SESSION_FORMAT_VERSION + 1 }), 'a newer file fails closed')
const tamper = (change) => parseSession({ ...wire, footingExceptions: wire.footingExceptions.map((item) =>
  item.id === mistakenId ? change(item) : item) })
assert.ok('error' in tamper((item) => ({ ...item, disposition: { ...item.disposition, actor: 'agent', run: 'run_1' } })),
  'an agent cannot be recorded as the closing reviewer')
assert.ok('error' in tamper((item) => ({ ...item, disposition: { ...item.disposition, reason: '  ' } })))
assert.ok('error' in tamper((item) => ({ ...item, disposition: { ...item.disposition, decision: 'dismissed' } })))
assert.ok('error' in tamper((item) => ({ ...item, disposition: { ...item.disposition, extra: true } })))
assert.ok('error' in parseSession({ ...wire, footingExceptions: wire.footingExceptions.map((item) =>
  item.id === outstandingId ? { ...item, proposals: [{ ...item.proposals[0], actor: 'human', run: undefined }] } : item) }),
  'a proposal cannot be relabeled as a human decision')
const legacy = parseSession(JSON.parse(JSON.stringify(toSaved(session))))
assert.ok('session' in legacy)
assert.equal(legacy.session.footingExceptions[0].disposition, undefined, 'legacy findings stay open')
assert.equal(legacy.session.footingExceptions[0].followUps.length, 1)

// Page removal keeps the decision and the retained original page identity.
const twoPages = { ...decided, pages: [...decided.pages, { id: 'pg_other', source: 'src_1', index: 0, rotate: 0 }] }
const detached = deletePages(twoPages, [page])
const detachedClosed = detached.footingExceptions.find((item) => item.id === mistakenId)
assert.equal(detachedClosed.disposition.decision, 'resolved')
assert.equal(detachedClosed.removedPage.pageNumber, 1)
assert.equal(parseSession(JSON.parse(JSON.stringify(toSaved(detached)))).session.footingExceptions
  .find((item) => item.id === mistakenId).disposition.reason, REASON)

// Client-facing output never carries a decision note; the cover key follows only open findings.
const privateSession = decide(session, mistakenId, { decision: 'waived', reason: PRIVATE_NOTE, by: 'RV' }).session
const legacyKey = footingExceptionCoverSnapshot(session)
assert.ok(legacyKey.startsWith('['), 'sessions without decisions keep the earlier cover key')
const privateKey = footingExceptionCoverSnapshot(privateSession)
assert.ok(!privateKey.includes(PRIVATE_NOTE) && privateKey.includes('dispositionedCount'))
const printed = { ...session, cover: { path: '/synthetic/cover.md', pages: page, footingExceptions: legacyKey } }
assert.equal(coverIsStale(printed), false)
assert.equal(coverIsStale({ ...printed, footingExceptions: privateSession.footingExceptions }), true,
  'a printed cover listing the finding as open is stale once it is decided')

const snapshot = reviewSnapshot(privateSession)
const reviewHtml = renderToStaticMarkup(createElement(ReviewCenter, {
  snapshot, tab: 'attention', onTab() {}, onJump() {}, onResolve() {}, onFollowUpFooting() {},
  onDispositionFooting() { return undefined }, onRevert() {}, onResolveHandoff() {}, filingSections: [],
  reviewerInitials: 'RV', onRecordFiling() {}, onClose() {}
}))
assert.ok(reviewHtml.includes(`aria-label="Resolve ${outstandingId}"`) && reviewHtml.includes(`aria-label="Waive ${outstandingId}"`),
  'each open finding offers its own Resolve and Waive')
assert.ok(!reviewHtml.includes(`aria-label="Resolve ${mistakenId}"`) && !reviewHtml.includes(`aria-label="Waive ${mistakenId}"`),
  'a decided finding offers no further decision')
assert.ok(reviewHtml.includes('Resolved and waived footing exceptions') && reviewHtml.includes(PRIVATE_NOTE) &&
  reviewHtml.includes('Compared to the printed statement') && reviewHtml.includes('footing decided'),
  'the reviewer sees the decided record with its history')
const preflightHtml = renderToStaticMarkup(createElement(SendOutPreflight, {
  snapshot, confirmAnyway: false, onArmAnyway() {}, onReview() {}, onContinue() {}, onClose() {}
}))
assert.ok(preflightHtml.includes(`${outstandingId}: `) && preflightHtml.includes('resolved or waived by a reviewer'))
assert.ok(!preflightHtml.includes(PRIVATE_NOTE), 'send-out preview never prints a decision note')

// Commit boundary: the real decision code against a compare-and-set store. Success is
// reported only when the write landed; every refusal leaves the finding open.
const makeStore = (initial) => {
  const store = {
    state: initial, writes: 0,
    read: () => store.state,
    commit: (base, next) => {
      if (store.state !== base) return false
      store.state = next
      store.writes += 1
      return true
    }
  }
  return store
}
const draftInput = { decision: 'resolved', reason: 'Immaterial after review', by: 'RV', seenFollowUps: 0, seenProposals: 0 }
const outstandingOf = (target) => target.footingExceptions.find((item) => item.id === outstandingId)
{
  const store = makeStore(session)
  const committed = commitHumanFootingDecision(store, outstandingId, draftInput)
  assert.ok(committed.ok && committed.committed && /resolved/.test(committed.message))
  assert.equal(store.writes, 1)
  assert.equal(outstandingOf(store.state).disposition.actor, 'human')

  // The lookup was current but the binder moved before the write landed (a follow-up arrived):
  // no success, no write, the finding keeps the newer state and stays open.
  const landing = followUpFootingException(session, outstandingId, 'Late follow-up', 'AB').session
  const racing = makeStore(session)
  const write = racing.commit
  racing.commit = (base, next) => { racing.state = landing; return write(base, next) }
  const raced = commitHumanFootingDecision(racing, outstandingId, draftInput)
  assert.ok(!raced.ok && /changed while/.test(raced.error), 'a write that did not land is not reported as resolved')
  assert.equal(racing.state, landing)
  assert.equal(outstandingOf(racing.state).disposition, undefined)
  assert.equal(racing.writes, 0)

  // A late follow-up that landed before the confirm invalidates the draft; seeing it makes it confirmable.
  const late = makeStore(landing)
  const stale = commitHumanFootingDecision(late, outstandingId, draftInput)
  assert.ok(!stale.ok && /changed since.*follow-up/.test(stale.error) && late.writes === 0 && late.state === landing)
  const reviewedLate = commitHumanFootingDecision(late, outstandingId, { ...draftInput, seenFollowUps: 1 })
  assert.ok(reviewedLate.ok && reviewedLate.committed && late.writes === 1)
  assert.equal(outstandingOf(late.state).followUps.length, 1, 'the late follow-up is retained under the decision')

  // A repeat is reported as already decided, not as a new commit.
  const repeat = commitHumanFootingDecision(store, outstandingId, draftInput)
  assert.ok(repeat.ok && !repeat.committed && /already has this decision/.test(repeat.message) && store.writes === 1)
  assert.ok(!commitHumanFootingDecision(store, outstandingId, { ...draftInput, decision: 'waived' }).ok)

  // A person's decision is never saved as an AI proposal.
  const attached = makeStore({ ...session, activeRun: 'run_3' })
  assert.ok(!commitHumanFootingDecision(attached, outstandingId, draftInput).ok && attached.writes === 0)
}

// Attribution: an agent run that signs an OPEN finding with a person's initials can only leave an
// explicitly agent-attributed proposal (or follow-up). It never records a human decision.
{
  const agentRun = { ...session, activeRun: 'run_7' }
  for (const by of ['RV', ' rv ', 'AB']) {
    const proposed = decide(agentRun, outstandingId, { decision: 'waived', reason: 'Agent attempt', by })
    assert.ok('session' in proposed, `agent proposal as "${by.trim()}" is recorded as agent work`)
    const item = outstandingOf(proposed.session)
    assert.equal(item.disposition, undefined, 'the finding stays open')
    assert.deepEqual([item.proposals.length, item.proposals[0].actor, item.proposals[0].run, item.proposals[0].by],
      [1, 'agent', 'run_7', by.trim()])
    assert.equal(proposed.session.footingExceptions.length, session.footingExceptions.length)
    assert.deepEqual(reviewSnapshot(proposed.session).footingExceptions.map((entry) => entry.id), [mistakenId, outstandingId])

    const followed = followUpFootingException(agentRun, outstandingId, 'Agent follow-up', by)
    assert.ok('session' in followed, `agent follow-up as "${by.trim()}" is recorded as agent work`)
    const last = outstandingOf(followed.session).followUps.at(-1)
    assert.deepEqual([last.actor, last.run, last.by], ['agent', 'run_7', by.trim()])
    assert.equal(outstandingOf(followed.session).disposition, undefined)
  }
  assert.equal(outstandingOf(session).proposals, undefined, 'the human session is not changed by a proposal')
  // A person's initials never let an agent change a finding a human already closed.
  assert.match(decide({ ...decided, activeRun: 'run_7' }, mistakenId,
    { decision: 'waived', reason: 'Agent attempt', by: 'RV' }).error, /human decision/)
}

// A page a person already marked Reviewed keeps its status through every footing action.
{
  const reviewedStatus = JSON.parse(JSON.stringify(session.statuses))
  assert.equal(reviewedStatus[page].status, 'reviewed')
  for (const after of [decided, proposed, privateSession]) assert.deepEqual(after.statuses, reviewedStatus)
  assert.deepEqual(reopened.session.statuses, reopenedBefore.session.statuses)
}

// An AI proposal alone is a format 14 binder, without any human decision written.
{
  const proposalOnly = decide({ ...session, activeRun: 'run_9' }, outstandingId,
    { decision: 'waived', reason: 'Difference looks immaterial', by: 'AI' }).session
  assert.ok(proposalOnly.footingExceptions.every((item) => item.disposition === undefined))
  const savedProposal = toSaved(proposalOnly)
  assert.equal(toSaved(session).formatVersion, 8)
  assert.equal(savedProposal.formatVersion, 14)
  const proposalWire = JSON.parse(JSON.stringify(savedProposal))
  assert.ok('error' in parseSession({ ...proposalWire, formatVersion: 13 }), 'a proposal cannot claim an older format')
  const proposalReopened = parseSession(proposalWire)
  assert.ok('session' in proposalReopened && proposalReopened.session.formatVersion === 14)
  assert.deepEqual(reviewSnapshot(proposalReopened.session).footingExceptions.map((item) => item.id), [mistakenId, outstandingId])
  assert.equal(reviewSnapshot(proposalReopened.session).dispositionedFootingExceptions.length, 0)
}

// An empty proposal list and non-UTC or impossible dates are damage, as in the native writer.
assert.ok('error' in parseSession({ ...wire, footingExceptions: wire.footingExceptions.map((item) =>
  item.id === outstandingId ? { ...item, proposals: [] } : item) }), 'an empty proposal list is damaged')
assert.throws(() => toSaved({ ...session, footingExceptions: session.footingExceptions.map((item) =>
  item.id === outstandingId ? { ...item, proposals: [] } : item) }))
for (const at of ['yesterday', '2026-02-30T00:00:00Z', '2026-12-05T15:00:00+00:00', '2026-12-05T15:00:00', '2026-12-05 15:00:00Z']) {
  assert.ok('error' in tamper((item) => ({ ...item, disposition: { ...item.disposition, at } })), `decision date ${at} is refused`)
}
assert.ok('session' in tamper((item) => ({ ...item, disposition: { ...item.disposition, at: '2026-12-05T15:00:00.123Z' } })))

// A disposed tape cannot be edited or refooted in place, and a new variance never inherits the old decision.
{
  const disposedTape = decided.tapes.find((item) => item.id === mistaken.id)
  assert.ok(disposedTape.footing)
  assert.equal(updateTape(decided, mistaken.id, { entries: [...disposedTape.entries, { value: 5, op: '+' }] }), decided)
  assert.equal(pushTapeEntry(decided, mistaken.id, 5), decided)
  assert.equal(popTapeEntry(decided, mistaken.id), decided)
  assert.equal(removeTapeEntry(decided, mistaken.id, 0), decided)
  assert.equal(updateTapeEntry(decided, mistaken.id, 0, { value: 999 }), decided)
  assert.equal(updateTape(decided, mistaken.id, { footing: { expectedCents: 135000, toleranceCents: 0 } }), decided)
  assert.ok('error' in compareTapeToStated(decided, mistaken.id, '1,350.00'))

  // Even if the recorded comparison were somehow cleared, the old decision and evidence stay as written
  // and the new variance is its own finding, visibly open.
  const { footing: _cleared, ...unfooted } = disposedTape
  const reopenedTape = { ...decided, tapes: decided.tapes.map((item) => item.id === mistaken.id ? unfooted : item) }
  const refooted = compareTapeToStated(reopenedTape, mistaken.id, '1,300.00')
  assert.ok('session' in refooted, refooted.error)
  assert.notEqual(refooted.id, mistakenId)
  const fresh = refooted.session.footingExceptions.find((item) => item.id === refooted.id)
  assert.equal(fresh.disposition, undefined)
  assert.match(fresh.detail, /Difference 50\.00/)
  assert.deepEqual(refooted.session.footingExceptions.find((item) => item.id === mistakenId), closed,
    'the earlier decision and its evidence are retained unchanged')
  const refootedReview = reviewSnapshot(refooted.session)
  assert.ok(refootedReview.footingExceptions.some((item) => item.id === refooted.id), 'the new variance is open in the review')
  assert.deepEqual(refootedReview.dispositionedFootingExceptions.map((item) => item.id), [mistakenId])
  assert.deepEqual(refooted.session.statuses, session.statuses)
  const row = grandTotal(refooted.session, [mistaken.id]).rows[0]
  assert.deepEqual(row.openFindings.map((item) => item.id), [refooted.id])
  assert.deepEqual(row.dispositionedFindings.map((item) => item.id), [mistakenId])
}

// Keyboard access: Escape cancels, focus moves into and out of the confirmation, and
// confirming is a real button with required fields.
const source = readFileSync('src/renderer/src/components/ReviewCenter.tsx', 'utf8') // npm scripts run from app/
for (const needle of ["event.key !== 'Escape'", 'decisionReason.current?.focus()', 'aria-required="true"', 'Confirm {decisionDraft.decision']) {
  assert.ok(source.includes(needle), `ReviewCenter keeps ${needle}`)
}

// Focus returns to the currently mounted trigger by exact finding and decision, never to
// an element reference captured before the confirmation replaced it.
for (const needle of ['data-footing-decision="resolved"', 'data-footing-decision="waived"',
  'button.dataset.footingId === id', 'button.dataset.footingDecision === decision',
  'seenProposals: item.proposals?.length ?? 0']) {
  assert.ok(source.includes(needle), `ReviewCenter keeps ${needle}`)
}
assert.ok(!source.includes('decisionTrigger'), 'no stale trigger element reference is kept')
assert.ok(reviewHtml.includes(`data-footing-id="${outstandingId}" data-footing-decision="resolved"`) &&
  reviewHtml.includes(`data-footing-id="${outstandingId}" data-footing-decision="waived"`),
  'each open finding renders its own addressable Resolve and Waive triggers')
const appSource = readFileSync('src/renderer/src/App.tsx', 'utf8')
assert.ok(appSource.includes('commitHumanFootingDecision(footingStore, id,') &&
  appSource.includes('setSession((prev) => (prev === base ? next : prev))') &&
  appSource.includes('if (liveRefs.current.session !== next) return false'),
  'the App decides once at the commit boundary and confirms the write landed')
const callbackStart = appSource.indexOf('onDispositionFooting={')
const callbackEnd = appSource.indexOf('onResolveHandoff={', callbackStart)
assert.ok(callbackStart >= 0 && callbackEnd > callbackStart)
const dispositionCallback = appSource.slice(callbackStart, callbackEnd)
assert.ok(!dispositionCallback.includes('dispositionFootingException') && !dispositionCallback.includes('const committed ='),
  'no decision is computed inside a state updater')
for (const needle of ['draftStale', 'I have reviewed the update', 'disabled={!decisionDraft.reason.trim() || !decisionDraft.by.trim() || draftStale}']) {
  assert.ok(source.includes(needle), `ReviewCenter keeps ${needle}`)
}

console.log('footing exception disposition lifecycle passed')
