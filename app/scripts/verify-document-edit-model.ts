/**
 * Editing the open document in place, headless. Synthetic data only.
 *
 * Covers what an edited version may change in a session (and what it may not),
 * linked tape figures, saving over the original, and recovery after a crash.
 *
 *   npm run verify:document-edit
 */
import assert from 'node:assert/strict'
import {
  addMark, addSource, BINDER_SOURCE_ID, deletePages, lineage, newSession, originalHashes, originalPagesKept, originalPaths, parseSession, rebindToBinder, recoverBinderAutosave,
  recoverOriginalAutosave, replaceDocumentFiles, replaceSourceFile, repointSourceFile, sessionsReadFile, tapeSourceIdentity, toSaved, type ProbeWire, type Session
} from '../src/renderer/src/session'
import { binderPageOriginal, openDocumentPage } from '../src/renderer/src/edit-copy-original'
import { locatableSources } from '../src/renderer/src/locate-original'
import { appliedRecognitionCounts, documentFileName, firstSaveName, isPrivateDocumentFile, type RecognizedFile } from '../src/shared/document-edit'

const sha = (digit: string): string => digit.repeat(64)
const uuid = '01234567-89ab-4cde-8f01-23456789abcd'
const ORIGINAL = '/synthetic/Cash.pdf'
const E1 = `/synthetic/.Cash.${uuid}.wpt-working.pdf`
const E2 = `/synthetic/.Cash.${uuid.replace('0', 'f')}.wpt-working.pdf`

function probe(file: string, digit: string, pages = 3): ProbeWire {
  return {
    path: file, n_pages: pages, outline: [],
    pages: Array.from({ length: pages }, (_, index) => ({ index, rotate: 0, mediabox: [0, 0, 612, 792], cropbox: null })),
    fingerprint: { sha256: sha(digit), size: 1000, mtime_ns: 1 }
  }
}
const fresh0 = (): Session => addSource(newSession(), probe(ORIGINAL, 'a'))
const ids = (session: Session): string => session.pages.map((page) => page.id).join()

// ---- names
assert.equal(isPrivateDocumentFile(E1), true)
assert.equal(isPrivateDocumentFile(ORIGINAL), false)
assert.equal(documentFileName(E1), 'Cash.pdf')
assert.equal(documentFileName(ORIGINAL), 'Cash.pdf')

assert.equal(documentFileName('C:\\Clients\\.Cash.wpt-working.pdf'), 'Cash.pdf')
for (const file of [ORIGINAL, E1, 'C:\\Synthetic\\CASH.PDF']) {
  assert.equal(firstSaveName('Cash', [file]), 'Cash (edited).pdf', 'Save never offers the original’s own name')
}
assert.equal(firstSaveName('binder', ['/synthetic/Other.pdf']), 'binder.pdf')

// ---- one page changed
const opened = addSource(newSession(), probe(ORIGINAL, 'a'))
const source = opened.sources[0]
const marked = addMark(opened, { page: opened.pages[1].id, kind: 'tick', nx: 0.1, ny: 0.2, size: 24 }).session
const before = JSON.stringify(marked)
const edited = replaceSourceFile(marked, source.id, probe(E1, 'b'), [1])
assert.equal(JSON.stringify(marked), before, 'undo must still see the old document')
assert.equal(edited.sources[0].path, E1)
assert.equal(edited.sources[0].name, source.name, 'the document keeps its name')
assert.deepEqual(edited.sources[0].editedFrom, [sha('a')])
assert.equal(ids(edited), ids(marked))
assert.deepEqual(edited.marks, marked.marks)
assert.deepEqual(tapeSourceIdentity(edited, edited.pages[0]), { fingerprint: sha('a'), sourceIndex: 0 })
assert.deepEqual(tapeSourceIdentity(edited, edited.pages[1]), { fingerprint: sha('b'), sourceIndex: 1 })

// A second edit keeps the first one's identity on the page it changed.
const twice = replaceSourceFile(edited, source.id, probe(E2, 'c'), [2])
assert.deepEqual(twice.pages.map((page) => tapeSourceIdentity(twice, page).fingerprint), [sha('a'), sha('b'), sha('c')])
assert.deepEqual(twice.sources[0].editedFrom, [sha('a'), sha('b')])

// Recognized text changes nothing a person sees, so every link stays.
const read = replaceSourceFile(marked, source.id, probe(E1, 'b'), [])
assert.deepEqual(read.pages.map((page) => tapeSourceIdentity(read, page).fingerprint), [sha('a'), sha('a'), sha('a')])

// ---- refusals
assert.throws(() => replaceSourceFile(marked, source.id, probe(E1, 'b', 2), [1]), /does not match/)
assert.throws(() => replaceSourceFile(marked, source.id, probe(E1, 'a'), [1]), /does not match/)
assert.throws(() => replaceSourceFile(marked, 'missing', probe(E1, 'b'), [1]), /does not match/)

// ---- what the tools are offered
const page = openDocumentPage(edited, edited.pages[1].id)
assert.ok(page?.available && page.request.path === E1 && page.request.sha256 === sha('b') && page.request.sourceIndex === 1)
assert.equal(binderPageOriginal(marked, marked.pages[1].id)?.available, true)
const separate = binderPageOriginal(edited, edited.pages[1].id)
assert.ok(separate && !separate.available && /changed in this document/.test(separate.reason))
assert.equal(locatableSources(marked).length, 1)
assert.equal(locatableSources(edited).length, 0, 'a private file is never offered as an original')

// ---- saving over the original points the old bytes at the private copy
const moved = repointSourceFile(marked, ORIGINAL, sha('a'), E1)
assert.equal(moved.sources[0].path, E1)
assert.equal(moved.sources[0].fingerprint?.sha256, sha('a'))
assert.equal(repointSourceFile(edited, ORIGINAL, sha('a'), E2), edited, 'only the file that is replaced moves')
assert.equal(repointSourceFile(marked, ORIGINAL, sha('f'), E1), marked, 'a different version does not move')

// ED-23: know whether the document, undo, or redo adopted a save-over snapshot.
{
  const SNAP = '/synthetic/.Cash.99999999-9999-4999-8999-999999999999.wpt-working.pdf'
  const move = (entry: Session): Session => repointSourceFile(entry, ORIGINAL, sha('a'), SNAP)
  assert.equal(sessionsReadFile(SNAP, move(marked)), true, 'document reads snapshot')
  assert.equal(sessionsReadFile(SNAP, move(twice), move(marked)), true, 'undo entry reads snapshot')
  assert.equal(sessionsReadFile(SNAP, move(twice), ...[edited].map(move), move(marked)), true, 'redo entry reads snapshot')
  assert.equal(sessionsReadFile(SNAP, move(twice), move(edited)), false, 'neither document nor history reads snapshot')
  assert.equal(sessionsReadFile(SNAP, marked, edited), false, 'early return before move never adopted snapshot')
}

// ED-24: OCR across several PDFs skips stale files and puts current ones in as one step; Edit PDF still refuses.
{
  const DOC_B = '/synthetic/Receivables.pdf'
  const OCR_A = '/synthetic/.Cash.11111111-1111-4111-8111-111111111111.wpt-working.pdf'
  const OCR_B = '/synthetic/.Receivables.22222222-2222-4222-8222-222222222222.wpt-working.pdf'
  const two = addSource(addSource(newSession(), probe(ORIGINAL, 'a', 3)), probe(DOC_B, '7', 2))
  const editedA = replaceSourceFile(two, two.sources[0].id, probe(E1, 'b', 3), [0])
  const updates = [
    { from: { path: ORIGINAL, sha256: sha('a') }, probe: probe(OCR_A, '1', 3), changed: [] as number[] },
    { from: { path: DOC_B, sha256: sha('7') }, probe: probe(OCR_B, '2', 2), changed: [] as number[] }
  ]

  // Partial OCR: A changed while B was being read; B is applied and A is skipped.
  const partial = replaceDocumentFiles(editedA, updates, { skipStale: true })
  assert.ok('session' in partial, JSON.stringify(partial))
  assert.deepEqual(partial.applied, [OCR_B])
  assert.deepEqual(partial.skipped, [OCR_A])
  assert.equal(partial.session.sources[0].path, E1, 'edited A stays untouched')
  assert.equal(partial.session.sources[1].path, OCR_B, 'finished OCR for B lands in the document')

  // One result that does not fit its document does not cost the others theirs.
  const misfit = replaceDocumentFiles(two, [{ ...updates[0], probe: probe(OCR_A, '1', 9) }, updates[1]], { skipStale: true })
  assert.ok('session' in misfit, JSON.stringify(misfit))
  assert.deepEqual([misfit.applied, misfit.skipped], [[OCR_B], [OCR_A]])
  assert.equal(misfit.session.sources[0].path, ORIGINAL)

  // Counts cover only what was put in (not stale A's recognized, unread or outOfTime pages).
  const ocrResults: RecognizedFile[] = [
    { from: ORIGINAL, path: OCR_A, recognized: 3, alreadySearchable: 0, unread: 1, outOfTime: 1 },
    { from: DOC_B, path: OCR_B, recognized: 2, alreadySearchable: 0, unread: 0, outOfTime: 0 }
  ]
  assert.deepEqual(appliedRecognitionCounts(ocrResults, partial.applied), { recognized: 2, unread: 0, outOfTime: 0 })

  // All stale: keep today's refusal.
  const editedBoth = replaceSourceFile(editedA, editedA.sources[1].id, probe(E2, 'c', 2), [0])
  const allStale = replaceDocumentFiles(editedBoth, updates, { skipStale: true })
  assert.ok('error' in allStale && /document changed while this was being prepared/.test(allStale.error))

  // None stale: both land in one step.
  const bothCurrent = replaceDocumentFiles(two, updates, { skipStale: true })
  assert.ok('session' in bothCurrent)
  assert.deepEqual(bothCurrent.applied, [OCR_A, OCR_B])
  assert.deepEqual(bothCurrent.skipped, [])
  assert.equal(bothCurrent.session.sources[0].path, OCR_A)
  assert.equal(bothCurrent.session.sources[1].path, OCR_B)

  // Edit PDF (skipStale false / omitted) still refuses when any file is stale.
  const editRefused = replaceDocumentFiles(editedA, updates)
  assert.ok('error' in editRefused && /document changed while this was being prepared/.test(editRefused.error))
  const singleEditRefused = replaceDocumentFiles(editedA, [updates[0]])
  assert.ok('error' in singleEditRefused)
  const singleEditOk = replaceDocumentFiles(editedA, [updates[1]])
  assert.ok('session' in singleEditOk && singleEditOk.applied[0] === OCR_B && singleEditOk.skipped.length === 0)
}

// ---- saved and read again
const saved = toSaved(edited)
const parsed = parseSession(JSON.parse(JSON.stringify(saved)))
assert.ok('session' in parsed)
assert.deepEqual(parsed.session.sources[0].editedFrom, [sha('a')])
assert.deepEqual(parsed.session.pages[1].evidenceOrigin, { fingerprint: sha('b'), sourceIndex: 1 })

// ---- crash recovery: the binder was saved after the first edit, then edited again
const WORKING = '/synthetic/.Cash (edited).wpt-working.pdf'
const binderProbe = probe(WORKING, 'd')
const back = rebindToBinder(saved, binderProbe, WORKING, 'Cash (edited).pdf')
assert.equal(back.error, undefined)
const recover = (candidate: Session, availableEdits: unknown, embedded = saved): ReturnType<typeof recoverBinderAutosave> =>
  recoverBinderAutosave({ session: JSON.parse(JSON.stringify(toSaved(candidate))), binderMatches: true, availableEdits },
    embedded, back.session, binderProbe, WORKING, 'Cash (edited).pdf')

const lateMark = addMark(twice, { page: twice.pages[0].id, kind: 'cross', nx: 0.3, ny: 0.3, size: 24 }).session
const whole = recover(lateMark, [E2])
assert.ok('session' in whole && !whole.notRestored, JSON.stringify(whole))
assert.equal(whole.session.sources[0].path, E2)
assert.equal(whole.session.marks?.length, 2)

for (const available of [[], undefined, 'nonsense', [E1]]) {
  const partial = recover(lateMark, available)
  assert.ok('session' in partial, JSON.stringify(partial))
  assert.match(partial.notRestored ?? '', /text edits and recognized text since the last save/)
  assert.equal(partial.session.marks?.length, 2, 'marks survive even when the text edit cannot')
  assert.equal(partial.session.sources[0].id, BINDER_SOURCE_ID, 'pages come from the saved binder')
  assert.ok(!partial.session.sources.some((entry) => entry.path === E2))
  assert.equal(tapeSourceIdentity(partial.session, partial.session.pages[2]).fingerprint, sha('a'),
    'the page is back to what was saved, and so is its identity')
}

// Nothing edited since the save: an ordinary recovery, with nothing to report.
const plain = recover(addMark(edited, { page: edited.pages[0].id, kind: 'cross', nx: 0.3, ny: 0.3, size: 24 }).session, [])
assert.ok('session' in plain && !plain.notRestored, JSON.stringify(plain))
assert.equal(plain.session.sources[0].id, BINDER_SOURCE_ID)

// The reopened binder itself was edited.
const reopened = replaceSourceFile(back.session, BINDER_SOURCE_ID, probe(E2, 'e'), [0])
const again = recover(reopened, [E2])
assert.ok('session' in again && !again.notRestored, JSON.stringify(again))
assert.equal(again.session.sources[0].path, E2)
const lost = recover(reopened, [])
assert.ok('session' in lost && lost.notRestored, JSON.stringify(lost))
assert.equal(lost.session.sources[0].path, WORKING)
assert.equal(tapeSourceIdentity(lost.session, lost.session.pages[0]).fingerprint, sha('a'))

// An edited file from an unrelated document is refused, not guessed at.
const foreign = { ...lateMark, sources: lateMark.sources.map((entry) => ({ ...entry, editedFrom: [sha('9')] })) }
assert.ok('error' in recover(foreign, []))

// ---- Edit, Save a copy, then Undo back past that save
const undoneLost = recover(marked, [])
assert.ok('session' in undoneLost, JSON.stringify(undoneLost))
assert.match(undoneLost.notRestored ?? '', /an Undo or edit to the page text since the last save/)
assert.equal(undoneLost.session.sources[0].id, BINDER_SOURCE_ID)
assert.equal(tapeSourceIdentity(undoneLost.session, undoneLost.session.pages[1]).fingerprint, sha('b'),
  'the page shown is the edited one, so a figure linked to the old page needs linking again')
// The version undone to can still be there, when it was itself an edit.
const savedTwice = toSaved(twice)
const backTwice = rebindToBinder(savedTwice, binderProbe, WORKING, 'Cash (edited).pdf')
const undoneKept = recoverBinderAutosave(
  { session: JSON.parse(JSON.stringify(toSaved(edited))), binderMatches: true, availableEdits: [E1] },
  savedTwice, backTwice.session, binderProbe, WORKING, 'Cash (edited).pdf')
assert.ok('session' in undoneKept && !undoneKept.notRestored, JSON.stringify(undoneKept))
assert.equal(undoneKept.session.sources[0].path, E1)

// ---- one file of the binder edited or undone past the save, the other unchanged
const OTHER = '/synthetic/Other.pdf'
const both = addSource(edited, probe(OTHER, '7', 2))
const savedBoth = toSaved(both)
const bothProbe = probe(WORKING, 'd', 5)
const backBoth = rebindToBinder(savedBoth, bothProbe, WORKING, 'Cash (edited).pdf')
assert.equal(backBoth.error, undefined)
const recoverBoth = (candidate: Session, availableEdits: string[], embedded = savedBoth, reopened = backBoth.session) =>
  recoverBinderAutosave({ session: JSON.parse(JSON.stringify(toSaved(candidate))), binderMatches: true, availableEdits },
    embedded, reopened, bothProbe, WORKING, 'Cash (edited).pdf')
const mixed = (result: ReturnType<typeof recoverBinderAutosave>, file: string, own: string): void => {
  assert.ok('session' in result && !result.notRestored, JSON.stringify(result))
  const { session } = result
  assert.equal(ids(session), ids(both), 'every page is back in its place')
  assert.deepEqual(session.pages.map((entry) => session.sources.find((one) => one.id === entry.source)?.path),
    [file, file, file, WORKING, WORKING], 'edited pages from their own file, the others from the saved binder')
  assert.deepEqual(session.pages.map((entry) => entry.index), [0, 1, 2, 3, 4])
  assert.equal(session.marks?.length, 2)
  assert.equal(tapeSourceIdentity(session, session.pages[1]).fingerprint, sha(own))
  assert.equal(tapeSourceIdentity(session, session.pages[3]).fingerprint, sha('7'))
  assert.ok('session' in parseSession(JSON.parse(JSON.stringify(toSaved(session)))))
}
const onOther = (session: Session): Session =>
  addMark(session, { page: session.pages[3].id, kind: 'cross', nx: 0.3, ny: 0.3, size: 24 }).session
const editedAgain = replaceSourceFile(both, both.sources[0].id, probe(E2, 'c'), [1])
mixed(recoverBoth(onOther(editedAgain), [E2]), E2, 'c')
// Undo back to the first edit, after the second one was saved.
const savedAgain = toSaved(editedAgain)
mixed(recoverBoth(onOther(both), [E1], savedAgain,
  rebindToBinder(savedAgain, bothProbe, WORKING, 'Cash (edited).pdf').session), E1, 'b')
// The edited file is gone: its pages are as they were saved, and that is said.
const bothLost = recoverBoth(onOther(editedAgain), [])
assert.ok('session' in bothLost && /text edits/.test(bothLost.notRestored ?? ''), JSON.stringify(bothLost))
assert.ok(bothLost.session.sources.every((entry) => entry.path === WORKING))

// The first edit was saved and undone, and a different one was made from the same earlier page.
const branched = replaceSourceFile(addSource(marked, probe(OTHER, '7', 2)), marked.sources[0].id, probe(E2, 'c'), [1])
assert.ok(!branched.sources[0].editedFrom?.includes(sha('b')), 'it does not come from the edit that was saved')
mixed(recoverBoth(onOther(branched), [E2]), E2, 'c')
const branchedLost = recoverBoth(onOther(branched), [])
assert.ok('session' in branchedLost && /text edits/.test(branchedLost.notRestored ?? ''), JSON.stringify(branchedLost))
assert.equal(branchedLost.session.marks?.length, 2, 'the mark on the other file comes back either way')

// ---- a PDF added since the save, edited, and lost in the crash does not take the binder's own edit with it
{
  const oneFile = toSaved(edited)
  const oneProbe = probe(WORKING, 'd', 3)
  const oneBack = rebindToBinder(oneFile, oneProbe, WORKING, 'Cash (edited).pdf').session
  // The binder was reopened and one of its pages edited, then the other file was added and edited.
  const E4 = '/synthetic/.Other.44444444-4444-4444-8444-444444444444.wpt-working.pdf'
  const reopenedEdit = replaceSourceFile(oneBack, oneBack.sources[0].id, probe(E2, 'c'), [1])
  const withAdded = addSource(reopenedEdit, probe(OTHER, '7', 2))
  const addedEdit = replaceSourceFile(withAdded, withAdded.sources[1].id, probe(E4, '8', 2), [0])
  const marksToo = addMark(addMark(addedEdit, { page: addedEdit.pages[0].id, kind: 'cross', nx: 0.3, ny: 0.3, size: 24 }).session,
    { page: addedEdit.pages[3].id, kind: 'cross', nx: 0.3, ny: 0.3, size: 24 }).session
  const recovered = recoverBinderAutosave(
    { session: JSON.parse(JSON.stringify(toSaved(marksToo))), binderMatches: true, availableEdits: [E2] },
    oneFile, oneBack, oneProbe, WORKING, 'Cash (edited).pdf')
  assert.ok('session' in recovered, JSON.stringify(recovered))
  assert.equal(recovered.notRestored, '2 added pages')
  assert.equal(ids(recovered.session), ids(oneBack))
  assert.ok(recovered.session.pages.every((entry) =>
    recovered.session.sources.find((one) => one.id === entry.source)?.path === E2), 'the edited binder pages are back')
  assert.equal(recovered.session.marks?.length, (addedEdit.marks?.length ?? 0) + 1, 'with the marks on them')
  assert.ok('session' in parseSession(JSON.parse(JSON.stringify(toSaved(recovered.session)))))
  // Nothing of the binder's own is left either: its pages are as they were saved, and both losses are named.
  const neither = recoverBinderAutosave(
    { session: JSON.parse(JSON.stringify(toSaved(marksToo))), binderMatches: true, availableEdits: [] },
    oneFile, oneBack, oneProbe, WORKING, 'Cash (edited).pdf')
  assert.ok('session' in neither && /text edits/.test(neither.notRestored ?? '') && /2 added pages/.test(neither.notRestored ?? ''),
    JSON.stringify(neither))
  // An edited file nobody can tie to the saved binder still does not bring anything back.
  const elsewhere = addSource(addSource(newSession(), probe('/synthetic/Else.pdf', '9')), probe(OTHER, '7', 2))
  const stranger = replaceSourceFile(replaceSourceFile(elsewhere, elsewhere.sources[0].id, probe(E2, 'c'), [1]),
    elsewhere.sources[1].id, probe(E4, '8', 2), [0])
  assert.ok('error' in recoverBinderAutosave(
    { session: JSON.parse(JSON.stringify(toSaved(stranger))), binderMatches: true, availableEdits: [E2] },
    oneFile, oneBack, oneProbe, WORKING, 'Cash (edited).pdf'))
}

// ---- where the originals were is remembered too, and never a private file
const madeOf = [ORIGINAL, OTHER]
const recalled = { ...savedBoth, ...lineage(savedBoth, fresh0(), both) }
assert.deepEqual([...originalPaths(recalled)].sort(), madeOf)
let kept = recalled
for (let round = 0; round < 3; round++) {
  const stored = parseSession(JSON.parse(JSON.stringify(toSaved(kept))))
  assert.ok('session' in stored)
  kept = rebindToBinder(stored.session, probe(WORKING, 'e', 5), WORKING, 'Second.pdf').session
  assert.deepEqual([...(kept.originalPaths ?? [])].sort(), madeOf, 'after every save and reopen')
}
assert.deepEqual(originalPaths({ ...newSession(), originalPaths: ['', 7, E1, WORKING, ORIGINAL] as string[] }), [ORIGINAL])
assert.deepEqual(lineage(newSession()), {})

// ---- a saved copy still knows its originals, however often it is saved and reopened
for (const hash of [sha('a'), sha('b'), sha('7')]) {
  assert.ok(originalHashes(savedBoth).includes(hash) && originalHashes(backBoth.session).includes(hash))
  const stored = parseSession(JSON.parse(JSON.stringify(toSaved(backBoth.session))))
  assert.ok('session' in stored)
  const second = rebindToBinder(stored.session, probe(WORKING, 'e', 5), WORKING, 'Second.pdf').session
  assert.ok(originalHashes(second).includes(hash), 'after a second save and reopen')
  const recovered = recoverBoth(onOther(editedAgain), [E2])
  assert.ok('session' in recovered && originalHashes(recovered.session).includes(hash), 'after recovery')
}
assert.deepEqual(originalHashes({ ...newSession(), originals: ['x', 7, sha('a')] as string[] }), [sha('a')], 'a damaged list is not trusted')
assert.equal(firstSaveName('Rent', ['/synthetic/Rent.pdf']), 'Rent (edited).pdf')

// ---- which of the original's pages are still in the document
assert.deepEqual(originalPagesKept(both, sha('a')), [0, 1, 2], 'an edited page is still the original’s')
assert.deepEqual(originalPagesKept(deletePages(both, [both.pages[1].id]), sha('a')), [0, 2])
assert.deepEqual(originalPagesKept(both, sha('7')), [0, 1])
assert.deepEqual(originalPagesKept(both, sha('9')), [])

// ---- crash before the first Save
const fresh = addSource(newSession(), probe(ORIGINAL, 'a'))
const unsaved = (candidate: Session, extra: Record<string, unknown> = {}): ReturnType<typeof recoverOriginalAutosave> =>
  recoverOriginalAutosave({ session: JSON.parse(JSON.stringify(toSaved(candidate))), binderMatches: true,
    savedAt: '2026-01-01T00:00:00Z', ...extra }, fresh)
const all = unsaved(lateMark, { availableEdits: [E2] })
assert.ok('session' in all && !all.notRestored, JSON.stringify(all))
assert.equal(all.session.sources[0].path, E2)
assert.equal(all.session.marks?.length, 2)
const marksOnly = unsaved(marked)
assert.ok('session' in marksOnly && !marksOnly.notRestored && marksOnly.session.marks?.length === 1, JSON.stringify(marksOnly))
const gone = unsaved(lateMark)
assert.ok('session' in gone, JSON.stringify(gone))
assert.equal(gone.notRestored, 'text edits and recognized text')
assert.equal(gone.session.sources[0].path, ORIGINAL)
assert.equal(gone.session.marks?.length, 2)
assert.equal(tapeSourceIdentity(gone.session, gone.session.pages[1]).fingerprint, sha('a'))
const joined = unsaved(addSource(lateMark, probe('/synthetic/Other.pdf', '7', 2)), { availableEdits: [E2] })
assert.ok('session' in joined, JSON.stringify(joined))
assert.equal(joined.notRestored, '2 added pages')
assert.ok(joined.session.sources.every((entry) => entry.path === E2), 'recovery never reads a file nobody opened')
assert.ok('error' in unsaved(lateMark, { binderMatches: false, availableEdits: [E2] }), 'another version of the PDF')
assert.ok('error' in unsaved(foreign), 'work from another document')
assert.ok('error' in recoverOriginalAutosave({ error: 'x' }, fresh))

console.log('verify-document-edit-model: PASS')
