// Section sign-off: identity, independence, human-only, persistence and review surfaces.
// Synthetic input only. No GUI, network or engine process.
import assert from 'node:assert/strict'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  SESSION_FORMAT_VERSION, addMark, deletePages, moveBookmarkSection, movePages, newSession, parseSession,
  rebindToBinder, rotatePages, setBookmarkTitle, setPageStatus, toSaved, addTape, compareTapeToStated
} from '../src/renderer/src/session'
import {
  commitHumanSectionSignoff, liveSignoffChange, sectionSignoffSummary, signSection, signoffSections
} from '../src/renderer/src/section-signoff'
import { dispositionFootingException } from '../src/renderer/src/footing-exceptions'
import { reviewSnapshot } from '../src/renderer/src/review'
import { ReviewCenter } from '../src/renderer/src/components/ReviewCenter'
import { SendOutPreflight } from '../src/renderer/src/components/SendOutPreflight'

const A = 'a'.repeat(64)
const B = 'b'.repeat(64)
const BINDER = 'c'.repeat(64)
const TODAY = '2026-12-17'

const base = {
  ...newSession(),
  reviewer: 'RV',
  seq: 4,
  sources: [
    { id: 'src_1', path: '/synthetic/lead.pdf', name: 'lead.pdf', nPages: 2, kind: 'pdf', outline: [],
      fingerprint: { sha256: A, size: 10, mtime_ns: 1 } },
    { id: 'src_2', path: '/synthetic/schedule.pdf', name: 'schedule.pdf', nPages: 2, kind: 'pdf', outline: [],
      fingerprint: { sha256: B, size: 10, mtime_ns: 1 } }
  ],
  pages: [
    { id: 'pg_1', source: 'src_1', index: 0, rotate: 0 },
    { id: 'pg_2', source: 'src_1', index: 1, rotate: 0 },
    { id: 'pg_3', source: 'src_2', index: 0, rotate: 0 },
    { id: 'pg_4', source: 'src_2', index: 1, rotate: 0 }
  ]
}

const sectionNamed = (session, title) => signoffSections(session).find((section) => section.title === title)
const sign = (session, title, role, initials, extra = {}) => {
  const section = sectionNamed(session, title)
  return signSection(session, { sectionKey: section.key, role, initials, date: '2026-12-15',
    seenToken: section.token, today: TODAY, ...extra })
}
const stateOf = (session, id) => sectionSignoffSummary(session).views.find((view) => view.record.id === id)?.state
const signed = (result) => { assert.ok('session' in result, result.error); return result }

// ---------------------------------------------------------------- identity
{
  const sections = signoffSections(base)
  assert.deepEqual(sections.map((section) => [section.key, section.title, section.pageIds]),
    [['f:src_1', 'lead', ['pg_1', 'pg_2']], ['f:src_2', 'schedule', ['pg_3', 'pg_4']]])
  assert.ok(sections.every((section) => section.token && !section.ambiguous))
  const unproven = { ...base, sources: base.sources.map((source) => source.id === 'src_2'
    ? { ...source, fingerprint: undefined } : source) }
  assert.equal(sectionNamed(unproven, 'schedule').token, null, 'a page without source evidence cannot be bound')
  assert.match(sign(unproven, 'schedule', 'preparer', 'PR').error, /no recorded source evidence|changed after/)
}

// -------------------------------------------------------- human sign-off
let session = base
const prepared = signed(sign(session, 'lead', 'preparer', ' PR '))
session = prepared.session
const first = session.sectionSignoffs[0]
assert.deepEqual({ id: first.id, role: first.role, initials: first.initials, date: first.date, actor: first.actor, title: first.title },
  { id: 'so_5', role: 'preparer', initials: 'PR', date: '2026-12-15', actor: 'human', title: 'lead' })
assert.deepEqual(first.pages, [{ id: 'pg_1', fingerprint: A, sourceIndex: 0 }, { id: 'pg_2', fingerprint: A, sourceIndex: 1 }])
assert.equal(first.run, undefined)
assert.ok(!Number.isNaN(Date.parse(first.at)))
assert.equal(session.seq, 5)

const retry = sign(session, 'lead', 'preparer', 'PR')
assert.ok(retry.unchanged && retry.session === session, 'the identical sign-off again is a no-op')
assert.match(sign(session, 'lead', 'preparer', 'XX').error, /already has a current preparer sign-off by PR/)
session = signed(sign(session, 'lead', 'reviewer', 'RV')).session
const reviewerId = session.sectionSignoffs[1].id

// Input refusals leave the binder untouched.
for (const [label, extra, pattern] of [
  ['role', { role: 'partner' }, /Preparer or Reviewer/],
  ['empty initials', { initials: '  ' }, /initials/],
  ['digit first', { initials: '1AB' }, /initials/],
  ['too long', { initials: 'ABCDEFGHIJKLM' }, /initials/],
  ['bad date', { date: '2026-02-30' }, /YYYY-MM-DD/],
  ['future date', { date: '2026-12-18' }, /future/],
  ['stale draft', { seenToken: 'old' }, /changed after you opened it/],
  ['unknown section', { sectionKey: 'f:src_9' }, /no longer in this binder/]
]) {
  const result = sign(session, 'schedule', 'preparer', 'PR', extra)
  assert.match(result.error ?? '', pattern, label)
}

// ------------------------------------------------- agents cannot sign or erase
{
  const agent = { ...session, activeRun: 'run_9' }
  for (const initials of ['RV', 'PR', 'rv']) {
    const result = sign(agent, 'schedule', 'reviewer', initials)
    assert.match(result.error, /AI run is attached.*Only a person/, `agent as ${initials} is refused`)
  }
  assert.equal(agent.sectionSignoffs.length, 2)

  const store = { state: agent, writes: 0, read: () => store.state,
    commit: (prior, next) => { if (store.state !== prior) return false; store.state = next; store.writes += 1; return true } }
  const outcome = commitHumanSectionSignoff(store, { sectionKey: 'f:src_2', role: 'reviewer', initials: 'RV',
    date: '2026-12-15', seenToken: sectionNamed(agent, 'schedule').token, today: TODAY })
  assert.ok(!outcome.ok && store.writes === 0 && store.state === agent)

  // Live updates: an agent update must carry sign-offs through exactly.
  assert.equal(liveSignoffChange(session, JSON.parse(JSON.stringify(toSaved(session)))), undefined,
    'an ordinary agent update that keeps the sign-offs is accepted')
  const reordered = { ...session, sectionSignoffs: session.sectionSignoffs.map((record) =>
    Object.fromEntries(Object.entries(record).reverse())) }
  assert.equal(liveSignoffChange(session, reordered), undefined, 'key order alone is not a change')
  const { sectionSignoffs: _gone, ...erased } = session
  assert.match(liveSignoffChange(session, erased), /cannot add, change or remove/, 'an agent cannot erase a sign-off')
  assert.match(liveSignoffChange(session, { ...session, sectionSignoffs: [] }), /cannot add, change or remove/)
  assert.match(liveSignoffChange(session, { ...session, sectionSignoffs: session.sectionSignoffs.map((record) =>
    ({ ...record, initials: 'AI' })) }), /cannot add, change or remove/, 'an agent cannot alter initials')
  const forged = { ...first, id: 'so_99', role: 'reviewer', initials: 'RV', title: 'schedule',
    pages: [{ id: 'pg_3', fingerprint: B, sourceIndex: 0 }, { id: 'pg_4', fingerprint: B, sourceIndex: 1 }] }
  assert.match(liveSignoffChange(session, { ...session, sectionSignoffs: [...session.sectionSignoffs, forged] }),
    /cannot add, change or remove/, 'an agent cannot add a human-looking sign-off')
  assert.match(liveSignoffChange(session, { ...session, sectionSignoffs: {} }), /damaged/)
  assert.equal(liveSignoffChange({ ...base, sectionSignoffs: [] }, base), undefined, 'no list and an empty list agree')
  // A stale update computed before the person signed cannot erase the new signature.
  assert.match(liveSignoffChange(session, toSaved(base)), /cannot add, change or remove/)
  assert.match(liveSignoffChange(base, toSaved(session)), /cannot add, change or remove/,
    'an update carrying a sign-off the app does not hold is refused')
}

// ------------------------------------------------------- commit boundary
{
  const makeStore = (initial) => {
    const store = { state: initial, writes: 0, read: () => store.state,
      commit: (prior, next) => { if (store.state !== prior) return false; store.state = next; store.writes += 1; return true } }
    return store
  }
  const input = () => ({ sectionKey: 'f:src_2', role: 'preparer', initials: 'PR', date: '2026-12-15',
    seenToken: sectionNamed(session, 'schedule').token, today: TODAY })
  const store = makeStore(session)
  const committed = commitHumanSectionSignoff(store, input())
  assert.ok(committed.ok && committed.committed && store.writes === 1 && /Preparer sign-off recorded on schedule by PR/.test(committed.message))
  const again = commitHumanSectionSignoff(store, input())
  assert.ok(again.ok && !again.committed && store.writes === 1)

  const racing = makeStore(session)
  const landing = setPageStatus(session, ['pg_3'], 'open', 'AB')
  const write = racing.commit
  racing.commit = (prior, next) => { racing.state = landing; return write(prior, next) }
  const raced = commitHumanSectionSignoff(racing, input())
  assert.ok(!raced.ok && /changed while/.test(raced.error) && racing.writes === 0 && racing.state === landing)
}

// ----------------------------------------------------------- independence
{
  const withWork = (() => {
    let next = setPageStatus(base, ['pg_1', 'pg_2'], 'reviewed', 'RV')
    next = addMark(next, { page: 'pg_1', kind: 'note', nx: 0.2, ny: 0.2, size: 24, note: 'Agree to TB' }).session
    const tape = addTape(next, { page: 'pg_2', nx: 0.5, ny: 0.5, entries: [{ value: 350, op: '+' }] })
    const compared = compareTapeToStated(tape.session, tape.id, '100.00')
    assert.ok('session' in compared, compared.error)
    next = dispositionFootingException(compared.session, compared.id, { decision: 'waived', reason: 'Immaterial', by: 'RV' }).session
    const open = addTape(next, { page: 'pg_1', nx: 0.4, ny: 0.4, entries: [{ value: 5, op: '+' }] })
    const openCompared = compareTapeToStated(open.session, open.id, '1.00')
    assert.ok('session' in openCompared, openCompared.error)
    return openCompared.session
  })()
  const before = reviewSnapshot(withWork)
  const after = signed(sign(withWork, 'lead', 'reviewer', 'RV')).session
  const { sectionSignoffs: _s, seq: _q, ...rest } = after
  const { seq: _p, ...restBefore } = withWork
  assert.deepEqual(rest, restBefore, 'signing changes only the sign-off list and the ID counter')
  const snap = reviewSnapshot(after)
  for (const key of ['active', 'resolved', 'footingExceptions', 'dispositionedFootingExceptions', 'statuses', 'agentStatuses']) {
    assert.deepEqual(snap[key], before[key], `${key} is independent of sign-off`)
  }
  assert.equal(snap.footingExceptions.length, 1, 'the open exception stays open')
  assert.equal(snap.dispositionedFootingExceptions.length, 1, 'the prior disposition stays as decided')
  const signedId = after.sectionSignoffs.at(-1).id
  // And the other way round: status, marks and decisions never change a sign-off.
  let changed = setPageStatus(after, ['pg_1'], 'open', 'AB')
  changed = addMark(changed, { page: 'pg_2', kind: 'cross', nx: 0.3, ny: 0.3, size: 24 }).session
  assert.equal(stateOf(changed, signedId), 'current')
  assert.deepEqual(changed.sectionSignoffs, after.sectionSignoffs)
  // A Reviewed page status is not a section sign-off.
  assert.equal(sectionSignoffSummary(withWork).sections.find((s) => s.title === 'lead').reviewer, undefined)
}

// ------------------------------- changed evidence or sections: explicit, never transferred
{
  // Title and position are not identity.
  const renamed = setBookmarkTitle(session, 'f:src_1', 'Cash lead')
  assert.equal(stateOf(renamed, first.id), 'current')
  assert.equal(sectionSignoffSummary(renamed).sections[0].title, 'Cash lead')
  assert.equal(renamed.sectionSignoffs[0].title, 'lead', 'the record keeps the title that was signed')
  const swapped = moveBookmarkSection(session, 'f:src_2', 'f:src_1')
  assert.deepEqual(signoffSections(swapped).map((s) => s.title), ['schedule', 'lead'])
  assert.equal(stateOf(swapped, first.id), 'current', 'a whole section moving keeps its sign-off')
  assert.equal(stateOf(rotatePages(session, ['pg_1'], 90), first.id), 'current', 'rotation is not evidence')

  // Same title, same ordinal, same source bytes, different pages: never attached.
  const lookalike = { ...base, sectionSignoffs: session.sectionSignoffs, seq: 30,
    pages: base.pages.map((page) => ({ ...page, id: page.id.replace('pg_', 'pg_2') })) }
  const lookalikeSummary = sectionSignoffSummary(lookalike)
  assert.deepEqual(lookalikeSummary.views.map((view) => view.state), ['section-changed', 'section-changed'])
  assert.ok(lookalikeSummary.sections.every((section) => !section.preparer && !section.reviewer))

  // Reorder inside a section, or a page removed: the section changed.
  assert.equal(stateOf(movePages(session, ['pg_2'], 0), first.id), 'section-changed')
  const removed = deletePages(session, ['pg_2'])
  const removedView = sectionSignoffSummary(removed).views.find((view) => view.record.id === first.id)
  assert.equal(removedView.state, 'section-changed')
  assert.deepEqual(removedView.changedPageIds, ['pg_2'])
  assert.deepEqual(removed.sectionSignoffs, session.sectionSignoffs, 'deleting a page never erases a signature')
  const leadNow = sectionSignoffSummary(removed).sections.find((section) => section.title === 'lead')
  assert.equal(leadNow.preparer, undefined, 'no silent transfer to the changed section')
  assert.deepEqual(leadNow.staleOverlap, { preparer: [first.id], reviewer: [reviewerId] })
  const readiness = reviewSnapshot(removed).readiness.find((item) => item.kind === 'section-signoffs-changed')
  assert.equal(readiness.level, 'attention')
  assert.equal(readiness.count, 2)

  // Signing the changed section names the earlier sign-off explicitly; it is kept as superseded.
  assert.match(sign(removed, 'lead', 'preparer', 'PR').error, /Earlier preparer sign-off so_5/)
  assert.match(sign(removed, 'lead', 'preparer', 'PR', { supersedes: ['so_6'] }).error, /Earlier preparer sign-off/)
  const resigned = signed(sign(removed, 'lead', 'preparer', 'PR', { supersedes: [first.id] })).session
  const newest = resigned.sectionSignoffs.at(-1)
  assert.deepEqual(newest.supersedes, [first.id])
  assert.deepEqual(newest.pages.map((page) => page.id), ['pg_1'])
  assert.equal(stateOf(resigned, first.id), 'superseded')
  assert.equal(stateOf(resigned, newest.id), 'current')
  assert.equal(resigned.sectionSignoffs[0], removed.sectionSignoffs[0], 'the old record is kept unchanged')
  assert.equal(reviewSnapshot(resigned).readiness.find((item) => item.kind === 'section-signoffs-changed').count, 1,
    'the reviewer sign-off on the old pages still needs attention')
  assert.match(sign(session, 'schedule', 'reviewer', 'RV', { supersedes: [first.id] }).error, /Only an earlier sign-off/)

  // A never-signed section added later carries nothing.
  const grown = { ...session, sources: [...session.sources, { id: 'src_3', path: '/synthetic/new.pdf', name: 'new.pdf',
    nPages: 1, kind: 'pdf', outline: [], fingerprint: { sha256: 'd'.repeat(64), size: 1, mtime_ns: 1 } }],
  pages: [...session.pages, { id: 'pg_9', source: 'src_3', index: 0, rotate: 0 }], seq: 9 }
  const newSection = sectionSignoffSummary(grown).sections.find((section) => section.title === 'new')
  assert.ok(newSection && !newSection.preparer && !newSection.reviewer)
  assert.equal(stateOf(grown, first.id), 'current')
}

// ------------------------------------------------------ save and reopen
{
  const saved = toSaved({ ...session, activeRun: undefined })
  assert.equal(saved.formatVersion, 15)
  assert.equal(SESSION_FORMAT_VERSION, 15)
  assert.equal(toSaved(base).formatVersion, 8, 'an unsigned binder keeps its earlier format')
  assert.equal(toSaved({ ...base, sectionSignoffs: [] }).sectionSignoffs, undefined, 'an empty list is not written')
  const wire = JSON.parse(JSON.stringify(saved))
  const reopened = parseSession(wire)
  assert.ok('session' in reopened, reopened.error)
  assert.deepEqual(reopened.session.sectionSignoffs, session.sectionSignoffs)
  assert.equal(reopened.session.formatVersion, 15)
  assert.ok(reopened.session.seq >= 6, 'IDs are never reissued')
  assert.ok(parseSession({ ...wire, seq: 0 }).session.seq >= 6)
  assert.match(parseSession({ ...wire, formatVersion: 14 }).error, /format 15/, 'an older label fails closed')
  assert.ok('error' in parseSession({ ...wire, formatVersion: SESSION_FORMAT_VERSION + 1 }), 'a newer file fails closed')

  const tamper = (change) => parseSession({ ...wire, sectionSignoffs: wire.sectionSignoffs.map((record, index) =>
    index === 0 ? change(structuredClone(record)) : record) })
  for (const [label, change] of [
    ['agent actor', (r) => ({ ...r, actor: 'agent' })],
    ['run attached', (r) => ({ ...r, run: 'run_3' })],
    ['extra field', (r) => ({ ...r, note: 'x' })],
    ['missing date', ({ date: _d, ...r }) => r],
    ['bad initials', (r) => ({ ...r, initials: '' })],
    ['bad role', (r) => ({ ...r, role: 'partner' })],
    ['bad date', (r) => ({ ...r, date: '2026-13-01' })],
    ['bad time', (r) => ({ ...r, at: '2026-12-15T00:00:00+00:00' })],
    ['bad fingerprint', (r) => ({ ...r, pages: [{ ...r.pages[0], fingerprint: 'XYZ' }] })],
    ['fractional index', (r) => ({ ...r, pages: [{ ...r.pages[0], sourceIndex: 0.5 }] })],
    ['duplicate page', (r) => ({ ...r, pages: [r.pages[0], r.pages[0]] })],
    ['no pages', (r) => ({ ...r, pages: [] })],
    ['bad id', (r) => ({ ...r, id: 'sig_1' })],
    ['self supersede', (r) => ({ ...r, supersedes: [r.id] })]
  ]) {
    assert.match(tamper(change).error ?? '', /section sign-offs are damaged/, label)
  }
  assert.ok('error' in parseSession({ ...wire, sectionSignoffs: [wire.sectionSignoffs[0], wire.sectionSignoffs[0]] }), 'duplicate id')
  assert.ok('error' in parseSession({ ...wire, sectionSignoffs: [wire.sectionSignoffs[0],
    { ...wire.sectionSignoffs[1], supersedes: [wire.sectionSignoffs[0].id] }] }), 'a reviewer cannot supersede a preparer')
  assert.ok('error' in parseSession({ ...wire, sectionSignoffs: {} }))
  assert.throws(() => toSaved({ ...session, sectionSignoffs: [{ ...first, actor: 'agent', run: 'run_1' }] }), /sign-offs are damaged/)

  // Reopen rebuilds bookmark keys from the PDF outline. Sign-offs follow page identity, not keys.
  const probe = {
    path: '/synthetic/binder.pdf', n_pages: 4,
    pages: [0, 1, 2, 3].map((index) => ({ index, rotate: 0, mediabox: [0, 0, 612, 792], cropbox: null })),
    outline: [{ title: 'lead', dest_page: 0, children: [] }, { title: 'schedule', dest_page: 2, children: [] }],
    fingerprint: { sha256: BINDER, size: 100, mtime_ns: 2 }
  }
  const rebound = rebindToBinder(reopened.session, probe, '/synthetic/binder.pdf', 'binder.pdf')
  assert.equal(rebound.error, undefined)
  const reboundSummary = sectionSignoffSummary(rebound.session)
  assert.deepEqual(reboundSummary.sections.map((section) => section.key), ['o:binder:0', 'o:binder:1'])
  assert.deepEqual(reboundSummary.views.map((view) => [view.record.id, view.state, view.sectionKey]),
    [[first.id, 'current', 'o:binder:0'], [reviewerId, 'current', 'o:binder:0']])
  assert.deepEqual(reviewSnapshot(rebound.session).readiness.filter((item) => item.kind === 'section-signoffs-changed'), [])

  // The engine reports changed evidence on a page: the signature is shown as changed, not moved.
  const changedEvidence = rebindToBinder(reopened.session, probe, '/synthetic/binder.pdf', 'binder.pdf', ['pg_2'])
  const changedView = sectionSignoffSummary(changedEvidence.session).views[0]
  assert.equal(changedView.state, 'evidence-changed')
  assert.deepEqual(changedView.changedPageIds, ['pg_2'])
  assert.equal(sectionSignoffSummary(changedEvidence.session).sections[0].preparer, undefined)

  // A second save and reopen keeps the record byte-for-byte.
  const second = parseSession(JSON.parse(JSON.stringify(toSaved(rebound.session))))
  assert.deepEqual(second.session.sectionSignoffs, session.sectionSignoffs)
}

// -------------------------------------------------- review and send-out
{
  const changed = deletePages(session, ['pg_2'])
  const snapshot = reviewSnapshot(changed)
  const preflight = renderToStaticMarkup(createElement(SendOutPreflight, {
    snapshot, confirmAnyway: false, onArmAnyway() {}, onReview() {}, onContinue() {}, onClose() {},
    indexPreview: null, indexBusy: false, indexError: null, includeIndex: false, onPreviewIndex() {}, onIncludeIndex() {}
  }))
  assert.ok(preflight.includes('Section sign-offs'))
  assert.ok(preflight.includes('Section pages changed after sign-off') && preflight.includes('Not counted as signed'))
  assert.ok(preflight.includes('no longer match the pages that were signed'))
  assert.ok(preflight.includes('Review before sending'), 'a changed sign-off needs attention before send-out')

  const current = reviewSnapshot(session)
  const clean = renderToStaticMarkup(createElement(SendOutPreflight, {
    snapshot: current, confirmAnyway: false, onArmAnyway() {}, onReview() {}, onContinue() {}, onClose() {},
    indexPreview: null, indexBusy: false, indexError: null, includeIndex: false, onPreviewIndex() {}, onIncludeIndex() {}
  }))
  assert.ok(clean.includes('Preparer PR · 2026-12-15') && clean.includes('Reviewer RV · 2026-12-15'))
  assert.ok(clean.includes('section without a current reviewer sign-off'), 'the unsigned schedule is an advisory')
  const unsigned = renderToStaticMarkup(createElement(SendOutPreflight, {
    snapshot: reviewSnapshot(base), confirmAnyway: false, onArmAnyway() {}, onReview() {}, onContinue() {}, onClose() {},
    indexPreview: null, indexBusy: false, indexError: null, includeIndex: false, onPreviewIndex() {}, onIncludeIndex() {}
  }))
  assert.ok(!unsigned.includes('Section sign-offs') && !unsigned.includes('reviewer sign-off'),
    'a binder that was never signed reads exactly as before')

  const props = {
    snapshot: current, tab: 'coverage', onTab() {}, onJump() {}, onResolve() {}, onFollowUpFooting() {},
    onOpenRegister() {}, registerError: '', onRevert() {}, onResolveHandoff() {}, filingSections: [],
    reviewerInitials: 'RV', onRecordFiling() {}, onClose() {}
  }
  const readOnly = renderToStaticMarkup(createElement(ReviewCenter, props))
  assert.ok(readOnly.includes('Section sign-offs') && !readOnly.includes('Reviewer sign-off…'), 'no sign control without a handler')
  const live = renderToStaticMarkup(createElement(ReviewCenter, { ...props, onSignSection: () => undefined }))
  assert.ok(live.includes('aria-label="Sign schedule as reviewer"') && live.includes('aria-label="Sign schedule as preparer"'))
  assert.ok(!live.includes('aria-label="Sign lead as reviewer"') && !live.includes('aria-label="Sign lead as preparer"'),
    'a section with a current sign-off offers no second one in that role')
  const changedCenter = renderToStaticMarkup(createElement(ReviewCenter, { ...props, snapshot, onSignSection: () => undefined }))
  assert.ok(changedCenter.includes('earlier sign-offs not counted as current'))
}

console.log('section sign-off: identity, independence, human-only, persistence and review surfaces passed')
