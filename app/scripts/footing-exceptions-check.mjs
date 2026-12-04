import assert from 'node:assert/strict'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  addMark, addTape, coverIsStale, deletePages, newSession, parseSession, removeMarks, removeTapes,
  setPageStatus, toSaved, revertRun, rebindToBinder, recoverBinderAutosave, tapeSourceAvailable,
  toExportSpec
} from '../src/renderer/src/session'
import {
  followUpFootingException, footingExceptionCoverSnapshot, recordFootingException
} from '../src/renderer/src/footing-exceptions'
import { footingPageRemoval, reviewSnapshot } from '../src/renderer/src/review'
import { ReviewCenter } from '../src/renderer/src/components/ReviewCenter'
import { SendOutPreflight } from '../src/renderer/src/components/SendOutPreflight'

const page = 'pg_1'
let session = {
  ...newSession(), reviewer: 'RV',
  sources: [{ id: 'src_1', path: '/synthetic/source.pdf', name: 'source.pdf', nPages: 1, kind: 'pdf', outline: [] }],
  pages: [{ id: page, source: 'src_1', index: 0, rotate: 0 }]
}

const firstTape = addTape(session, { page, nx: 0.3, ny: 0.3, entries: [{ value: 100, op: '+' }] })
session = firstTape.session
const firstMark = addMark(session, { page, kind: 'note', nx: 0.4, ny: 0.4, size: 20, note: 'First difference' })
session = firstMark.session
const first = recordFootingException(session, {
  page, detail: 'First footing difference', tapeId: firstTape.id, markId: firstMark.id
})
session = first.session

const secondTape = addTape(session, { page, nx: 0.6, ny: 0.6, entries: [{ value: 200, op: '+' }] })
session = secondTape.session
const secondMark = addMark(session, { page, kind: 'note', nx: 0.7, ny: 0.7, size: 20, note: 'Second difference' })
session = secondMark.session
const second = recordFootingException(session, {
  page, detail: 'Second footing difference', tapeId: secondTape.id, markId: secondMark.id
})
session = second.session

const ordinary = addMark(session, { page, kind: 'note', nx: 0.1, ny: 0.1, size: 20, note: 'Ordinary review note' })
session = ordinary.session
session = setPageStatus(session, [page], 'reviewed', 'RV')
session = {
  ...session,
  statuses: { ...session.statuses, [page]: { ...session.statuses[page], at: '2099-01-01T00:00:00.000Z' } }
}
let snapshot = reviewSnapshot(session)
assert.equal(snapshot.active.length, 0, 'ordinary note follows the existing Reviewed rule')
assert.equal(snapshot.resolved.length, 1)
assert.deepEqual(snapshot.resolved[0].findings.map((item) => item.id), [ordinary.id])
assert.deepEqual(snapshot.footingExceptions.map((item) => item.id), [first.id, second.id])
assert.equal(snapshot.readiness.find((item) => item.kind === 'footing-exceptions')?.count, 2)

session = removeMarks(removeTapes(session, [firstTape.id, secondTape.id]), [firstMark.id, secondMark.id])
snapshot = reviewSnapshot(session)
assert.equal(snapshot.footingExceptions.length, 2, 'removing visible evidence does not erase exceptions')
session = { ...session, cover: {
  path: '/synthetic/cover.md', pages: page,
  footingExceptions: footingExceptionCoverSnapshot(session)
} }
assert.equal(coverIsStale(session), false)

const followed = followUpFootingException(session, first.id, 'Recomputed and requested source support', 'AB')
assert.ok('session' in followed)
session = followed.session
const agentFollowed = followUpFootingException({ ...session, activeRun: 'run_1' }, second.id, 'Escalated', 'AI')
assert.ok('session' in agentFollowed)
session = agentFollowed.session
snapshot = reviewSnapshot(session)
assert.equal(coverIsStale(session), true, 'a new follow-up makes a printed cover stale')
assert.equal(snapshot.footingExceptions.length, 2, 'follow-up keeps each exception open')
assert.equal(snapshot.footingExceptions[0].followUps[0].actor, 'human')
assert.equal(snapshot.footingExceptions[1].followUps[0].actor, 'agent')
assert.equal(snapshot.footingExceptions[1].followUps[0].run, 'run_1')
assert.ok(snapshot.footingExceptions[0].followUps[0].at)
assert.equal(snapshot.footingExceptions[0].followUps.length, 1, 'follow-up belongs only to its exception')
assert.ok('error' in followUpFootingException(session, first.id, ' ', 'AB'))

const reviewHtml = renderToStaticMarkup(createElement(ReviewCenter, {
  snapshot, tab: 'attention', onTab: () => {}, onJump: () => {}, onResolve: () => {},
  onFollowUpFooting: () => {}, onRevert: () => {}, onResolveHandoff: () => {},
  filingSections: [], reviewerInitials: 'RV', onRecordFiling: () => {}, onClose: () => {}
}))
assert.ok(reviewHtml.includes(`Footing exception ${first.id}`) && reviewHtml.includes(`Footing exception ${second.id}`))
assert.ok(reviewHtml.includes('Recomputed and requested source support') && reviewHtml.includes('Escalated'))
assert.ok(reviewHtml.includes('The footing exception stays open.'))
const preflightHtml = renderToStaticMarkup(createElement(SendOutPreflight, {
  snapshot, confirmAnyway: false, onArmAnyway: () => {}, onReview: () => {},
  onContinue: () => {}, onClose: () => {}
}))
assert.ok(preflightHtml.includes(`${first.id}: First footing difference`))
assert.ok(preflightHtml.includes(`${second.id}: Second footing difference`))

session = { ...session, cover: {
  ...session.cover, footingExceptions: footingExceptionCoverSnapshot(session)
} }
assert.equal(coverIsStale(session), false)
const reopened = parseSession(JSON.parse(JSON.stringify(toSaved(session))))
assert.ok('session' in reopened)
assert.equal(reopened.session.footingExceptions?.length, 2)
assert.equal(reopened.session.footingExceptions?.[0].followUps.length, 1)
assert.equal(coverIsStale(reopened.session), false, 'saved cover remains fresh after session round trip')
assert.ok('error' in parseSession({ ...session, footingExceptions: [{ id: first.id }] }), 'damage must be rejected')
assert.ok('error' in parseSession({ ...session, footingExceptions: [session.footingExceptions[0], session.footingExceptions[0]] }), 'duplicate ids must be rejected')
assert.ok('error' in parseSession({ ...session, footingExceptions: [{
  ...session.footingExceptions[1], followUps: [{ ...session.footingExceptions[1].followUps[0], actor: 'human' }]
}] }), 'agent follow-up cannot be relabeled human while retaining its run')

assert.equal(footingPageRemoval(session, [page]).blocked, true, 'last-page deletion would leave findings unsavable')
const twoPages = { ...session, pages: [...session.pages, { ...session.pages[0], id: 'pg_other' }] }
assert.equal(footingPageRemoval(twoPages, [page]).blocked, false)
const deleted = deletePages(twoPages, [page])
const removedReview = reviewSnapshot(deleted)
assert.equal(removedReview.footingExceptions.length, 2)
assert.deepEqual(removedReview.footingExceptions.map(item => item.id), [first.id, second.id])
assert(removedReview.footingExceptions.every(item => item.pageNumber === null && item.page === page &&
  item.removedPage.pageNumber === 1 && item.followUps.length === 1))
assert.deepEqual(removedReview.readiness.find(item => item.kind === 'footing-exceptions').pageIds, [])
const subsequent = followUpFootingException(deleted, first.id, 'Requested an update', 'AB')
assert.equal(footingExceptionCoverSnapshot(subsequent.session), footingExceptionCoverSnapshot(deleted),
  'private follow-up leaves count-only printed cover current')
const removedHtml = renderToStaticMarkup(createElement(ReviewCenter, {
  snapshot: removedReview, tab: 'attention', onTab() {}, onJump() {}, onResolve() {},
  onFollowUpFooting() {}, onRevert() {}, onResolveHandoff() {}, filingSections: [],
  reviewerInitials: 'RV', onRecordFiling() {}, onClose() {}
}))
assert(removedHtml.includes('Source page removed (formerly p.1)') && removedHtml.includes('Recomputed and requested source support'))
assert(!removedHtml.includes('class="review-page-link"'), 'detached findings have no source jump')
assert(renderToStaticMarkup(createElement(SendOutPreflight, { snapshot: removedReview, onClose() {} }))
  .includes('Source page removed (formerly p.1)'))

// A v7 binder kept the generated note and structured foot journal, but page
// Reviewed used to hide the discrepancy. A copied phrase alone is insufficient.
const legacyDetail = 'Expenses — DOES NOT FOOT. The 2 lines add to 350.00, the page states 100.00. Difference 250.00.'
const legacy = {
  ...newSession(), formatVersion: 7, seq: 9,
  sources: session.sources, pages: session.pages,
  statuses: { [page]: { status: 'reviewed', by: 'RV', at: '2099-01-01T00:00:00.000Z' } },
  journal: [{
    id: 'je_3', at: '2026-08-13T10:00:00.000Z', by: 'agent', run: 'old_foot', action: 'foot',
    what: 'DID NOT foot Expenses: 2 line(s) = 350.00 against 100.00 stated (difference 250.00)'
  }],
  tapes: [{ id: 'tp_4', page, nx: 0.4, ny: 0.4, entries: [{ value: 350, op: '+' }],
    author: 'RV', created: '2026-08-13T10:00:01.000Z', by: 'agent', run: 'old_foot' }],
  marks: [
    { id: 'mk_5', page, kind: 'note', nx: 0.4, ny: 0.3, size: 20,
      note: legacyDetail, author: 'RV', created: '2026-08-13T10:00:02.000Z', by: 'agent', run: 'old_foot' },
    { id: 'mk_9', page, kind: 'note', nx: 0.1, ny: 0.1, size: 20,
      note: legacyDetail, author: 'RV', created: '2026-08-13T10:00:03.000Z' }
  ]
}
const migrated = parseSession(legacy)
assert.ok('session' in migrated)
assert.equal(migrated.session.footingExceptions?.length, 1)
assert.equal(migrated.session.footingExceptions[0].detail, legacyDetail)
assert.equal(migrated.session.footingExceptions[0].markId, 'mk_5')
assert.equal(reviewSnapshot(migrated.session).footingExceptions.length, 1, 'Reviewed does not hide migrated discrepancy')
assert.equal(coverIsStale({ ...migrated.session, cover: { path: '/synthetic/cover.md', pages: page } }), true,
  'a cover printed before exception migration is stale')
assert.deepEqual(reviewSnapshot(migrated.session).resolved[0].findings.map((finding) => finding.id), ['mk_9'])
assert.equal(parseSession({ ...legacy, journal: [] }).session?.footingExceptions, undefined,
  'a note with generated wording but no matching agent foot record stays ordinary')
const migratedAgain = parseSession(JSON.parse(JSON.stringify(toSaved(migrated.session))))
assert.ok('session' in migratedAgain)
assert.equal(migratedAgain.session.footingExceptions?.length, 1, 'migration is idempotent after save')
const rolledBack = revertRun(migrated.session, 'old_foot').session
assert.equal(rolledBack.marks.some((mark) => mark.id === 'mk_5'), false)
assert.equal(rolledBack.tapes.length, 0)
assert.equal(reviewSnapshot(rolledBack).footingExceptions.length, 1,
  'undo removes agent annotations but preserves the recorded discrepancy')

const originalSha = 'a'.repeat(64)
const changedSha = 'b'.repeat(64)
const linkedSource = { page, rect: [0.1, 0.1, 0.2, 0.2], text: '1.00', sourceIndex: 0, fingerprint: originalSha }
const linkedSession = {
  ...newSession(), sources: [{ ...session.sources[0], fingerprint: { sha256: originalSha, size: 100, mtime_ns: 1 } }],
  pages: session.pages,
  tapes: [{ id: 'tp_4', page, nx: 0.5, ny: 0.5, entries: [{ value: 1, op: '+', source: linkedSource }],
    author: 'RV', created: '2026-08-13T10:00:01.000Z' }]
}
const changedProbe = { path: '/synthetic/changed.pdf', n_pages: 1,
  pages: [{ index: 0, rotate: 0, mediabox: [0, 0, 612, 792], cropbox: null }], outline: [],
  fingerprint: { sha256: changedSha, size: 100, mtime_ns: 2 } }
const rebound = rebindToBinder(linkedSession, changedProbe, changedProbe.path, 'changed.pdf', [page])
assert.ok(!rebound.error)
const autosave = recoverBinderAutosave({ session: linkedSession }, linkedSession, rebound.session,
  changedProbe, changedProbe.path, 'changed.pdf', [page])
assert.ok('session' in autosave)
assert.deepEqual(autosave.session.tapes[0].entries[0].source, linkedSource)
assert.equal(tapeSourceAvailable(autosave.session, linkedSource), false)
assert.equal(toExportSpec(autosave.session, '/synthetic/out.pdf', { flatten: true }).annotations
  .find((item) => item.kind === 'tape').source_links.length, 0)
const afterSave = recoverBinderAutosave({ session: autosave.session }, linkedSession, rebound.session,
  changedProbe, changedProbe.path, 'changed.pdf')
assert.ok('session' in afterSave)
assert.equal(tapeSourceAvailable(afterSave.session, linkedSource), false,
  'autosave recovery and subsequent reopen retain disabled old source jumps')

console.log('footing exception review lifecycle passed')
