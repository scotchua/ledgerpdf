/** Which original PDF and physical page a binder page may offer to Edit a copy. */
import assert from 'node:assert/strict'
import { binderPageOriginal, chooseOriginalOutcome, reboundPageChoice } from '../src/renderer/src/edit-copy-original'
import { addSource, newSession, rebindToBinder, type ProbeWire, type Session } from '../src/renderer/src/session'

const shaA = 'a'.repeat(64)
const shaB = 'b'.repeat(64)

function probe(file: string, sha: string, pages = 3, kind = 'pdf'): ProbeWire {
  return {
    path: file, kind, n_pages: pages, outline: [],
    fingerprint: sha ? { sha256: sha, size: 100, mtime_ns: 1 } : undefined,
    pages: Array.from({ length: pages }, (_, index) => ({
      index, mediabox: [0, 0, 612, 792], cropbox: null, rotate: 0, source_label: String(index + 1)
    }))
  } as unknown as ProbeWire
}

// Two same-named, three-page PDFs from different folders: binder pages 1-3 and 4-6.
let session: Session = addSource(newSession(), probe('/clientA/Statement.pdf', shaA))
session = addSource(session, probe('/clientB/Statement.pdf', shaB))
assert.equal(session.pages.length, 6)

const fifth = binderPageOriginal(session, session.pages[4].id)
assert.ok(fifth?.available)
assert.equal(fifth.request.path, '/clientB/Statement.pdf', 'page five must come from the second same-named file')
assert.equal(fifth.request.sha256, shaB)
assert.equal(fifth.request.sourceIndex, 1, 'binder page five is the second source’s physical page two')
assert.equal(fifth.sourcePage, 2)
assert.equal(fifth.sourcePages, 3)
assert.equal(fifth.pageNumber, 5)
assert.equal(fifth.name, 'Statement.pdf')

const first = binderPageOriginal(session, session.pages[1].id)
assert.ok(first?.available)
assert.equal(first.request.path, '/clientA/Statement.pdf')
assert.equal(first.request.sha256, shaA)
assert.equal(first.request.sourceIndex, 1)

// Reordering moves the binder position, never the physical source page.
const moved = { ...session, pages: [session.pages[4], ...session.pages.filter((_, i) => i !== 4)] }
const movedFirst = binderPageOriginal(moved, session.pages[4].id)
assert.ok(movedFirst?.available)
assert.equal(movedFirst.pageNumber, 1)
assert.equal(movedFirst.request.path, '/clientB/Statement.pdf')
assert.equal(movedFirst.request.sourceIndex, 1)

// No binder, or an id the binder does not hold: nothing is offered and no note is shown.
assert.equal(binderPageOriginal(newSession(), undefined), null)
assert.equal(binderPageOriginal(session, 'pg_missing'), null)

const refused = (changed: Session, why: RegExp): void => {
  const result = binderPageOriginal(changed, session.pages[4].id)
  assert.ok(result && !result.available, 'altered or unsupported record must not offer an original')
  assert.match(result.reason, why)
}
const edit = (change: (value: Session) => void): Session => {
  const copy = JSON.parse(JSON.stringify(session)) as Session
  change(copy)
  return copy
}
const secondSource = (value: Session) => value.sources[1]

// Altered records fail closed.
refused(edit((v) => { delete secondSource(v).fingerprint }), /fingerprint/)
refused(edit((v) => { secondSource(v).fingerprint!.sha256 = 'not-a-digest' }), /fingerprint/)
refused(edit((v) => { secondSource(v).path = '' }), /fingerprint/)
refused(edit((v) => { v.pages[4].index = 3 }), /does not fit/)
refused(edit((v) => { v.pages[4].index = -1 }), /does not fit/)
refused(edit((v) => { v.pages[4].index = 1.5 }), /does not fit/)
refused(edit((v) => { secondSource(v).nPages = 0 }), /does not fit/)
refused(edit((v) => { v.pages[4].source = 'src_missing' }), /no recorded source/)
refused(edit((v) => { v.pages[4].evidenceOrigin = { fingerprint: shaA, sourceIndex: 1 } }), /disagrees/)
refused(edit((v) => { v.pages[4].evidenceOrigin = { fingerprint: shaB, sourceIndex: 2 } }), /disagrees/)

// Non-PDF sources never offer a PDF original.
for (const kind of ['image', 'sheet', 'document'] as const) {
  refused(edit((v) => { secondSource(v).kind = kind }), /does not come from a PDF/)
}

// A reopened binder keeps only its own working PDF and an origin fingerprint, never an original path.
const reopened = rebindToBinder(session, {
  ...probe('/binder/work.pdf', 'c'.repeat(64), 6), n_pages: 6
} as ProbeWire, '/binder/work.pdf', 'Binder.pdf').session
const fromReopened = binderPageOriginal(reopened, reopened.pages[4].id)
assert.ok(fromReopened && !fromReopened.available)
assert.match(fromReopened.reason, /reopened binder/)
assert.equal(reopened.pages[4].evidenceOrigin?.fingerprint, shaB, 'evidence origin remains a fingerprint only')

// The unavailable result names the binder page but exposes no request to send.
assert.equal('request' in fromReopened, false)

// Reopened binder: the saved origin offers a separate, path-free "choose original" check.
const shaC = 'c'.repeat(64)
const reboundFifth = reboundPageChoice(reopened, reopened.pages[4].id)
assert.ok(reboundFifth?.available)
assert.deepEqual(reboundFifth.recorded, { sha256: shaB, sourceIndex: 1 }, 'second same-named file, physical page two')
assert.equal(reboundFifth.sourcePage, 2)
assert.equal(reboundFifth.pageNumber, 5)
assert.equal('path' in reboundFifth.recorded, false, 'the saved record must never carry a path')
const reboundSecond = reboundPageChoice(reopened, reopened.pages[1].id)
assert.ok(reboundSecond?.available)
assert.deepEqual(reboundSecond.recorded, { sha256: shaA, sourceIndex: 1 }, 'first same-named file stays distinct')

// Binder order moves the number, never the recorded physical page.
const reorderedBinder = { ...reopened, pages: [reopened.pages[4], ...reopened.pages.filter((_, i) => i !== 4)] }
const reorderedChoice = reboundPageChoice(reorderedBinder, reopened.pages[4].id)
assert.ok(reorderedChoice?.available)
assert.equal(reorderedChoice.pageNumber, 1)
assert.deepEqual(reorderedChoice.recorded, { sha256: shaB, sourceIndex: 1 })

// Nothing to offer without a binder, an unknown page, or a page that still has its live source.
assert.equal(reboundPageChoice(reopened, undefined), null)
assert.equal(reboundPageChoice(reopened, 'pg_missing'), null)
assert.equal(reboundPageChoice(session, session.pages[4].id), null, 'live pages keep the existing shortcut')

// Missing or unusable origin explains that automatic page matching is unavailable.
const reboundEdit = (change: (value: Session) => void): Session => {
  const copy = JSON.parse(JSON.stringify(reopened)) as Session
  change(copy)
  return copy
}
const reboundRefused = (changed: Session, why: RegExp): void => {
  const result = reboundPageChoice(changed, reopened.pages[4].id)
  assert.ok(result && !result.available, 'unusable origin must not offer a choice')
  assert.match(result.reason, why)
  assert.equal('recorded' in result, false)
}
reboundRefused(reboundEdit((v) => { delete v.pages[4].evidenceOrigin }), /cannot be matched automatically/)
reboundRefused(reboundEdit((v) => { v.pages[4].evidenceOrigin = { fingerprint: 'nope', sourceIndex: 1 } }), /incomplete/)
reboundRefused(reboundEdit((v) => { v.pages[4].evidenceOrigin = { fingerprint: shaB, sourceIndex: -1 } }), /incomplete/)
reboundRefused(reboundEdit((v) => { v.pages[4].evidenceOrigin = { fingerprint: shaB, sourceIndex: 1.5 } }), /incomplete/)

// A page changed inside the binder points at the binder's own bytes, which is not an original.
const changedInBinder = rebindToBinder(session, probe('/binder/work.pdf', shaC, 6), '/binder/work.pdf', 'Binder.pdf',
  [session.pages[4].id]).session
assert.equal(changedInBinder.pages[4].evidenceOrigin?.fingerprint, shaC)
const changedChoice = reboundPageChoice(changedInBinder, changedInBinder.pages[4].id)
assert.ok(changedChoice && !changedChoice.available)
assert.match(changedChoice.reason, /changed inside the binder/)

// Choose original outcome: only a verified match may switch (and drop the preview).
// Cancel and every mismatch keep the active source, replacement, preview and Save.
const wanted = { sha256: shaB, sourceIndex: 1 }
const picked = (over: Partial<{ sha256: string; pageIndex: number; pageCount: number }> = {}) =>
  ({ sha256: shaB, pageIndex: 1, pageCount: 3, ...over })
assert.equal(chooseOriginalOutcome(null, wanted), 'keep', 'cancel must keep the preview')
assert.equal(chooseOriginalOutcome(undefined, wanted), 'keep')
assert.equal(chooseOriginalOutcome(picked({ sha256: shaA }), wanted), 'reject', 'different same-name PDF must be rejected')
assert.equal(chooseOriginalOutcome(picked({ pageIndex: 0 }), wanted), 'reject')
assert.equal(chooseOriginalOutcome(picked({ pageCount: 1 }), wanted), 'reject')
assert.equal(chooseOriginalOutcome(picked(), wanted), 'switch')

// Workspace wiring (preview retained on cancel or refusal, dropped on a switch) is
// covered by behavior in verify-edit-copy-original-hidden.py.

console.log('verify-edit-copy-original-model: ok')
