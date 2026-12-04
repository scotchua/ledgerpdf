import assert from 'node:assert/strict'
import {
  addMark, addSource, beginRun, deletePages, endRun, legendEntries, newSession, parseSession,
  removeMarks, rotatePages, toExportSpec, toSaved, updateMark
} from '../src/renderer/src/session'
import { addGraphicStamp, ensureGraphicAsset, placedGraphic, removeGraphicStamp, type GraphicAsset } from '../src/shared/graphic-stamps'
import { markLocations } from '../src/renderer/src/mark-navigation'

// Structural model test. Real PNG decoding and PDF appearances have separate engine coverage.
const asset = (id: string): GraphicAsset => ({ id: id.repeat(64), width: 80, height: 40, pngBase64: 'iVBORw0KGgo=' })
const first = asset('a')
const second = asset('b')
const unused = asset('c')
const orphan = asset('d')
const firstStamp = { label: 'RC', assetId: first.id, meaning: 'First review definition' }
const secondStamp = { label: 'RC', assetId: second.id, meaning: 'Second review definition' }
const sourceProbe = { path: 'sample.pdf', n_pages: 2,
  pages: [0, 1].map(index => ({ index, mediabox: [0, 0, 612, 792] as [number, number, number, number],
    cropbox: null, rotate: 90 })), outline: [] }
let session = addSource(newSession(), sourceProbe)
let reversed = addGraphicStamp(session, firstStamp, first)
for (const p of [...session.pages].reverse()) {
  reversed = addMark(reversed, { ...placedGraphic(firstStamp), page: p.id, nx: .5, ny: .5, size: 24 }).session
}
legendEntries(reversed)
const reorderedSpec = toExportSpec(reversed, 'editable.pdf', { embedSession: true })
assert.deepEqual(reorderedSpec.annotations.filter(row => row.kind === 'graphic').map(row => row.page),
  reorderedSpec.session?.marks?.map(mark => mark.page))
assert.deepEqual(reorderedSpec.session?.marks?.map(mark => mark.page), session.pages.map(p => p.id).reverse())
const page = session.pages[0].id
assert.equal(toSaved(session).formatVersion, 8)
let capacity = session
for (let index = 0; index < 32; index++) {
  const id = index.toString(16).padStart(2, '0').repeat(32)
  capacity = addGraphicStamp(capacity, { label: `Graphic ${index}`, meaning: `Meaning ${index}`, assetId: id },
    { id, width: 80, height: 40, pngBase64: 'iVBORw0KGgo=' })
}
assert.equal(Object.keys(capacity.graphicAssets ?? {}).length, 32)
assert.equal(toSaved(capacity).formatVersion, 9)
const fullBefore = JSON.stringify(capacity)
assert.throws(() => addGraphicStamp(capacity, { label: 'Graphic 33', meaning: 'Overflow', assetId: 'f'.repeat(64) },
  asset('f')), /limits/)
assert.equal(JSON.stringify(capacity), fullBefore, 'failed 33rd import leaves all existing assets intact')
assert.equal(Object.keys(toSaved(capacity).graphicAssets ?? {}).length, 32)
session = addGraphicStamp(session, firstStamp, first)
const armed = { stamp: { ...firstStamp }, asset: session.graphicAssets![first.id] }
const paletteRemoved = removeGraphicStamp(session, firstStamp.label)
assert.ok(!paletteRemoved.graphicAssets?.[first.id])
const restored = ensureGraphicAsset(paletteRemoved, armed.asset)
assert.strictEqual(restored.graphicAssets?.[first.id], armed.asset)
const snapshotPlaced = addMark(restored, { page: restored.pages[0].id, nx: .4, ny: .6,
  size: 30, ...placedGraphic(armed.stamp) }).session
assert.equal(toSaved(snapshotPlaced).marks?.[0].meaning, firstStamp.meaning)
assert.equal(toSaved(snapshotPlaced).graphicAssets?.[first.id], armed.asset)
const placement = { page, nx: .5, ny: .7, size: 36 }
const original = addMark(session, { ...placement, ...placedGraphic(firstStamp) })
assert.throws(() => addGraphicStamp(original.session, secondStamp, second), /Choose/)
assert.equal(addGraphicStamp(original.session, secondStamp, second, 'keep-existing'), original.session)
session = addGraphicStamp(original.session, secondStamp, second, 'use-imported')
session = addGraphicStamp(session, { label: 'Spare', meaning: 'Another check', assetId: unused.id }, unused)
const pinnedAsset = session.graphicAssets![first.id]
const sameIdImport = addGraphicStamp(session, { label: 'Second use', meaning: 'Pinned image', assetId: first.id },
  { ...first, pngBase64: 'iVBORw0KGgo=DIFFERENT' })
assert.strictEqual(sameIdImport.graphicAssets?.[first.id], pinnedAsset,
  'a same-ID import keeps the exact existing asset object and bytes')
const agent = addMark(beginRun(session).session, { ...placement, ...placedGraphic(secondStamp) })
session = agent.session
assert.equal(session.marks?.at(-1)?.by, 'agent')
session = updateMark(session, original.id, { assetId: second.id, text: 'Wrong', meaning: 'Changed', note: 'Comment' })
assert.equal(session.marks?.[0].assetId, first.id)
assert.equal(session.marks?.[0].meaning, firstStamp.meaning)
assert.equal(session.marks?.[0].text, 'RC')
assert.equal(session.marks?.[0].note, 'Comment')
let edited = updateMark(session, original.id, { nx: 1.02, ny: -0.1, size: 5 })
assert.deepEqual([edited.marks?.[0].nx, edited.marks?.[0].ny, edited.marks?.[0].size], [1, 0, 10])
edited = updateMark(edited, original.id, { nx: .28, ny: .46, size: 100 })
assert.deepEqual([edited.marks?.[0].nx, edited.marks?.[0].ny, edited.marks?.[0].size], [.28, .46, 72])
edited = updateMark(edited, original.id, { nx: NaN, ny: Infinity, size: -Infinity })
assert.deepEqual([edited.marks?.[0].nx, edited.marks?.[0].ny, edited.marks?.[0].size], [.28, .46, 72],
  'nonfinite edits leave a valid mark unchanged')
assert.equal(toSaved(edited).formatVersion, 9)
assert.ok(toExportSpec(edited, 'edited.pdf', { flatten: true }).graphicAssets?.[first.id])
const turned = rotatePages(edited, [page], 90)
assert.equal(toSaved(turned).formatVersion, 9)
assert.ok(toExportSpec(turned, 'turned.pdf').graphicAssets?.[first.id])
const deletedPage = deletePages(turned, [page])
assert.ok(!deletedPage.marks?.some(mark => mark.kind === 'graphic'))
assert.equal(toSaved(deletedPage).formatVersion, 9, 'palette still exists after page deletion')
assert.ok(!toExportSpec(deletedPage, 'deleted.pdf', { flatten: true }).graphicAssets)
assert.equal(removeMarks(edited, [original.id]).marks?.some(mark => mark.id === original.id), false)
session = addMark(session, { ...placement, kind: 'text', text: 'RC' }).session
assert.deepEqual(legendEntries(session).map(r => [r.glyph, r.meaning, r.count]), [
  ['Graphic stamp · RC', firstStamp.meaning, 1], ['Graphic stamp · RC', secondStamp.meaning, 1], ['RC', '', 1]
])
assert.equal(markLocations(session, 'Graphic stamp · RC').length, 2)
assert.deepEqual(markLocations(session, 'Graphic stamp · RC',
  { assetId: first.id, meaning: firstStamp.meaning }).map(mark => mark.id), [original.id])
assert.deepEqual(markLocations(session, 'Graphic stamp · RC',
  { assetId: second.id, meaning: secondStamp.meaning }).map(mark => mark.id), [agent.id])
assert.equal(markLocations(session, 'Graphic stamp · RC', { assetId: first.id, meaning: secondStamp.meaning }).length, 0)
assert.equal(markLocations(session, undefined, { meaning: firstStamp.meaning }).length, 1)
assert.equal(markLocations(session, undefined, { assetId: first.id })[0].assetId, first.id)
const outgoing = toExportSpec(session, 'share.pdf', { flatten: true })
assert.deepEqual(Object.keys(outgoing.graphicAssets ?? {}).sort(), [first.id, second.id])
assert.ok(!outgoing.session)
const saved = toSaved(session)
assert.equal(saved.formatVersion, 9)
assert.ok(!saved.activeRun)
const parsed = parseSession(JSON.parse(JSON.stringify(saved)))
assert.ok('session' in parsed)
assert.deepEqual(parsed.session.graphicAssets, saved.graphicAssets)
assert.deepEqual(parsed.session.marks, saved.marks)
const frozen = Object.freeze({ ...endRun(session), graphicAssets: Object.freeze({ ...session.graphicAssets,
  [orphan.id]: orphan }) }) as typeof session
assert.ok(frozen.graphicAssets?.[orphan.id])
assert.ok(!toSaved(frozen).graphicAssets?.[orphan.id], 'save prunes an unreferenced asset')
assert.ok(frozen.graphicAssets?.[orphan.id], 'save leaves a frozen live input untouched')
for (const invalid of [
  { ...saved, formatVersion: 8 }, { ...saved, graphicAssets: {} },
  { ...saved, pages: [] }, { ...saved, graphicStamps: [firstStamp, firstStamp] },
  { ...saved, marks: [{ ...saved.marks![0], size: 0 }] }
]) assert.ok('error' in parseSession(invalid))
session = removeGraphicStamp(session, 'RC')
assert.ok(session.graphicAssets?.[second.id], 'palette removal preserves placed marks')
session = removeGraphicStamp(session, 'Spare')
assert.ok(!session.graphicAssets?.[unused.id])
assert.equal(removeGraphicStamp(session, 'absent'), session)
const removed = toSaved(removeMarks(session, [original.id, agent.id]))
assert.equal(removed.marks?.length, 1)
assert.ok(!Object.hasOwn(removed, 'graphicAssets'))
assert.ok(!Object.hasOwn(removed, 'graphicStamps'))
assert.equal(removed.formatVersion, 8)
const { graphicAssets: _assets, graphicStamps: _stamps, ...legacyTextSession } =
  removeMarks(session, [original.id, agent.id])
assert.deepEqual(removed, toSaved(legacyTextSession), 'text-only v8 matches the legacy shape')
const mixedCaseStamp = { label: 'Spare check (initial)', meaning: 'Exact mixed case', assetId: unused.id }
let mixedCase = addGraphicStamp(addSource(newSession(), sourceProbe), mixedCaseStamp, unused)
mixedCase = addMark(mixedCase, { ...placement, page: mixedCase.pages[1].id,
  ...placedGraphic(mixedCaseStamp) }).session
const mixedCaseSaved = toSaved(mixedCase)
assert.equal(mixedCaseSaved.marks?.[0].text, mixedCaseStamp.label)
assert.equal(legendEntries(mixedCaseSaved)[0].token, `Graphic stamp · ${mixedCaseStamp.label}`)
assert.ok('session' in parseSession(JSON.parse(JSON.stringify(mixedCaseSaved))))
console.log('Graphic session compatibility, pinned placements, agent attribution, legend and sharing checks passed.')
