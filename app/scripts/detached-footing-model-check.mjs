import assert from 'node:assert/strict'
import {
  SESSION_FORMAT_VERSION, addSource, deletePages, movePages, newSession, parseSession, toSaved
} from '../src/renderer/src/session'
import {
  followUpFootingException, footingExceptions, recordFootingException
} from '../src/renderer/src/footing-exceptions'

const source = { id: 'src_1', path: '/synthetic/ordinary.pdf', name: 'ordinary.pdf',
  nPages: 3, kind: 'pdf', outline: [] }
const pages = [
  { id: 'pg_1', source: source.id, index: 0, rotate: 0, sourceLabel: '' },
  { id: 'pg_2', source: source.id, index: 1, rotate: 0, sourceLabel: 'A' },
  { id: 'pg_3', source: source.id, index: 2, rotate: 0, sourceLabel: 'A' }
]
let binder = { ...newSession(), sources: [source], pages, seq: 3 }
const first = recordFootingException(binder, { page: 'pg_2', detail: '$250 remains open', tapeId: 'tp_1' })
binder = first.session
const second = recordFootingException(binder, { page: 'pg_2', detail: 'Another independent discrepancy' })
binder = second.session
const followed = followUpFootingException(binder, first.id, 'Requested support', 'AB')
assert.ok('session' in followed)
binder = followed.session
const followedAgain = followUpFootingException(binder, first.id, 'Retested; still open', 'CD')
assert.ok('session' in followedAgain)
binder = followedAgain.session
const beforeHistory = binder.footingExceptions[0].followUps
assert.equal(toSaved(binder).formatVersion, 8, 'ordinary binders keep the text format')

let removed = deletePages(binder, ['pg_2'])
assert.equal(removed.formatVersion, 11)
assert.deepEqual(removed.footingExceptions.map((item) => item.removedPage), [
  { pageNumber: 2, label: 'A' }, { pageNumber: 2, label: 'A' }
])
assert.deepEqual(removed.footingExceptions[0].followUps, beforeHistory)
assert.equal(footingExceptions(removed).length, 2, 'deleted-page findings stay open')
const detachedFollowUp = followUpFootingException(removed, first.id, 'No replacement page yet', 'EF')
assert.ok('session' in detachedFollowUp)
removed = detachedFollowUp.session
assert.equal(removed.footingExceptions[0].followUps.length, 3,
  'a detached finding can retain new follow-up work without closing')
assert.equal(toSaved(removed).formatVersion, 11)
let reopened = parseSession(JSON.parse(JSON.stringify(toSaved(removed))))
assert.ok('session' in reopened)
assert.deepEqual(reopened.session.footingExceptions, removed.footingExceptions)

removed = movePages(removed, ['pg_3'], 0)
removed = { ...removed, pages: [...removed.pages,
  { id: 'pg_4', source: source.id, index: 1, rotate: 0, sourceLabel: 'A' }] }
assert.deepEqual(removed.footingExceptions.map((item) => item.removedPage), [
  { pageNumber: 2, label: 'A' }, { pageNumber: 2, label: 'A' }
], 'later reordering and a duplicate label cannot reattach the deleted page')
reopened = parseSession(JSON.parse(JSON.stringify(toSaved(removed))))
assert.ok('session' in reopened)
assert.equal(reopened.session.footingExceptions.length, 2)

const changed = (finding) => ({ ...removed, footingExceptions: [finding] })
assert.ok('error' in parseSession({ ...removed, formatVersion: 10 }), 'older format cannot claim detached findings')
assert.ok('error' in parseSession({ ...removed, formatVersion: SESSION_FORMAT_VERSION + 1 }), 'unknown future version fails closed')
assert.ok('error' in parseSession(changed({ ...removed.footingExceptions[0], removedPage: undefined })),
  'missing removal snapshot cannot silently discard a finding')
assert.ok('error' in parseSession(changed({ ...removed.footingExceptions[0],
  removedPage: { pageNumber: 0, label: 'A' } })))
assert.ok('error' in parseSession(changed({ ...removed.footingExceptions[0],
  removedPage: { pageNumber: 2, label: 42 } })))
assert.ok('error' in parseSession({ ...removed, pages: [...removed.pages,
  { id: 'pg_2', source: source.id, index: 1, rotate: 0 }] }),
  'reused stable ID is an identity conflict, not a restored physical page')

const onePage = deletePages(binder, ['pg_1', 'pg_3'])
const empty = deletePages(onePage, ['pg_2'])
assert.equal(empty.footingExceptions.length, 2)
assert.throws(() => toSaved(empty), /Add a page before saving/, 'empty PDF cannot carry the review record')
assert.ok('error' in parseSession(empty), 'an externally supplied empty binder cannot reopen with orphaned findings')
const blankLabel = deletePages({ ...binder, pages: [pages[0], pages[1], pages[2]],
  footingExceptions: [{ ...binder.footingExceptions[0], page: 'pg_1' }] }, ['pg_1'])
assert.deepEqual(blankLabel.footingExceptions[0].removedPage, { pageNumber: 1, label: '' })
assert.equal(toSaved({ ...binder, calculatorMemoryCents: 0 }).formatVersion, 10)

const movedBeforeRemoval = movePages(binder, ['pg_2'], 0)
const numbered = { ...movedBeforeRemoval, numbering: {
  enabled: true, style: 'bates', prefix: 'WP-', start: 7, digits: 3, corner: 'br', size: 9
} }
const numberedRemoval = deletePages(numbered, ['pg_2'])
assert.deepEqual(numberedRemoval.footingExceptions[0].removedPage,
  { pageNumber: 1, label: 'WP-007' }, 'capture the actual displayed PDF label and position at deletion')

const probe = { path: '/synthetic/new.pdf', n_pages: 1, outline: [],
  pages: [{ index: 0, rotate: 0, mediabox: [0, 0, 612, 792], cropbox: null }] }
const lowCounter = { ...binder, seq: 0,
  pages: binder.pages.map((item) => item.id === 'pg_2' ? { ...item, id: 'pg_900' } : item),
  footingExceptions: binder.footingExceptions.map((item) => ({ ...item, page: 'pg_900',
    tapeId: 'tp_901', markId: 'mk_902' })) }
const lowDeleted = deletePages(lowCounter, ['pg_900'])
assert.equal(lowDeleted.seq, 902, 'deletion repairs the high-water ID before the old page leaves')
const lowReimport = addSource(lowDeleted, probe)
assert.deepEqual(lowReimport.pages.map((item) => item.id), ['pg_1', 'pg_3', 'pg_904'])
assert.equal(lowReimport.sources.at(-1).id, 'src_903')
const reopenedLow = parseSession(JSON.parse(JSON.stringify({ ...lowDeleted, seq: 1 })))
assert.ok('session' in reopenedLow)
assert.equal(reopenedLow.session.seq, 902, 'reopen repairs a low stored counter from retained IDs')
const { seq: _oldSeq, ...missingCounter } = lowDeleted
const reopenedMissing = parseSession(JSON.parse(JSON.stringify(missingCounter)))
assert.ok('session' in reopenedMissing)
assert.equal(addSource(reopenedMissing.session, probe).pages.at(-1).id, 'pg_904',
  'legacy missing counter cannot reuse a removed page or mark ID')
assert.equal(toSaved({ ...lowDeleted, seq: 0 }).seq, 902, 'save persists repaired high-water')

const longLabel = '🌐'.repeat(1024)
const longLabeled = { ...binder, pages: binder.pages.map((item) =>
  item.id === 'pg_2' ? { ...item, sourceLabel: longLabel } : item) }
const longRemoved = deletePages(longLabeled, ['pg_2'])
assert.equal(longRemoved.footingExceptions[0].removedPage.label, longLabel)
assert.ok('session' in parseSession(JSON.parse(JSON.stringify(toSaved(longRemoved)))),
  'maximum valid imported Unicode label remains savable after deletion')
assert.ok('session' in parseSession({ ...removed, footingExceptions: removed.footingExceptions.map((item) =>
  ({ ...item, removedPage: { ...item.removedPage, pageNumber: 100_001 } })) }),
  'historical physical positions beyond the former cap remain readable')

console.log('Detached footing model: PASS')
