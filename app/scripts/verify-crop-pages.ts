/**
 * Cropping pages of the open binder: the arithmetic, the refusals, undo and the
 * saved session. Headless, synthetic data. The engine's half is in
 * engine/tests/test_page_crop_in_binder.py.
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import {
  cropFromMargins, isPageCrop, marginsFromCrop, pageToSource, sourceRectToPage, sourceToPage, turnRect,
  uncroppedPages, type PageCrop
} from '../src/shared/page-crop'
import {
  draftFromMargins, dragFrame, drawFrame, MIN_FRAME_POINTS, readDraft
} from '../src/renderer/src/crop-frame'
import {
  addMark, addShape, cropPages, cropsFromMargins, cropUndo, newSession, parseSession, rebindToBinder, revertRun, rotatePages,
  samePrintedOccurrence, toSaved, type ProbeWire, type Session, type TapeSource
} from '../src/renderer/src/session'
import { reviewSnapshot } from '../src/renderer/src/review'
import { APP_MENU_ACTIONS } from '../src/shared/menu-actions'

const near = (actual: readonly number[], wanted: readonly number[], label: string): void => {
  assert.equal(actual.length, wanted.length, label)
  actual.forEach((value, index) => assert.ok(Math.abs(value - wanted[index]) < 1e-9,
    `${label}: ${actual.join(', ')} vs ${wanted.join(', ')}`))
}
const sha = 'a'.repeat(64)
function binder(pages = 2): Session {
  return {
    ...newSession(),
    sources: [{ id: 'src_1', path: '/synthetic/a.pdf', name: 'a.pdf', nPages: pages, kind: 'pdf',
      fingerprint: { sha256: sha, size: 100, mtime_ns: 1 }, outline: [] }],
    pages: Array.from({ length: pages }, (_, index) => ({
      id: `pg_${index + 1}`, source: 'src_1', index, rotate: 0, w: 600, h: 800
    }))
  }
}
function done(result: { session: Session } | { error: string }): Session {
  assert.ok('session' in result, 'error' in result ? result.error : '')
  return result.session
}
function refused(result: object): string {
  assert.ok('error' in result, 'expected a refusal')
  return (result as { error: string }).error
}

// ---- the three spaces agree at every turn
const crop: PageCrop = [0.1, 0.05, 0.8, 0.9]
for (const rotate of [0, 90, 180, 270]) {
  const page = { rotate, crop }
  for (const [x, y] of [[0.1, 0.05], [0.8, 0.9], [0.3, 0.6], [0, 1]]) {
    near(pageToSource(...sourceToPage(x, y, page), page), [x, y], `there and back at ${rotate}`)
  }
  near(sourceRectToPage(crop, page), [0, 0, 1, 1], `the kept part fills the page at ${rotate}`)
  const margins = marginsFromCrop(crop, { w: 600, h: 800 }, rotate)
  near(cropFromMargins(margins, { w: 600, h: 800 }, rotate), crop, `margins there and back at ${rotate}`)
}
assert.deepEqual(marginsFromCrop(crop, { w: 600, h: 800 }, 0), { left: 60, top: 40, right: 120, bottom: 80 })
assert.deepEqual(marginsFromCrop(crop, { w: 600, h: 800 }, 90), { left: 80, top: 60, right: 40, bottom: 120 },
  'margins are the ones the person sees on the turned page')
for (const bad of [null, [0, 0, 1], [0, 0, 1, 1.1], [0.5, 0, 0.5, 1], [0, 0, NaN, 1], [0, 0, '1', 1], {}]) {
  assert.equal(isPageCrop(bad), false, JSON.stringify(bad))
}
assert.deepEqual(uncroppedPages({ uncropped_pages: [0, 2, -1, 1.5, '3'] }), [0, 2])
assert.deepEqual(uncroppedPages(undefined), [])

// ---- marks stay on the same spot of the paper, and come back when the crop goes
let session = addMark(binder(), { page: 'pg_1', kind: 'tick', nx: 0.4, ny: 0.5, size: 16 }).session
const plan = cropsFromMargins(session, ['pg_1', 'pg_2'], { left: 60, top: 40, right: 120, bottom: 80 })
assert.ok('changes' in plan)
const cropped = done(cropPages(session, plan.changes))
near(cropped.pages[0].crop!, crop, 'the crop is stored on the page')
near([cropped.marks![0].nx, cropped.marks![0].ny], [(0.4 - 0.1) / 0.7, (0.5 - 0.05) / 0.85], 'the mark keeps its place')
assert.equal(session.pages[0].crop, undefined, 'the binder before is untouched, so Undo is one step')
const whole = done(cropPages(cropped, [{ id: 'pg_1' }, { id: 'pg_2' }]))
near([whole.marks![0].nx, whole.marks![0].ny], [0.4, 0.5], 'the mark returns')
assert.ok(whole.pages.every((page) => !('crop' in page)))
const again = done(cropPages(cropped, [{ id: 'pg_1', crop: [0.2, 0.2, 0.9, 0.9] }]))
near([again.marks![0].nx, again.marks![0].ny], [(0.4 - 0.2) / 0.7, (0.5 - 0.2) / 0.7],
  'a second crop is measured from the whole page, not the cropped one')
assert.equal(done(cropPages(session, [{ id: 'pg_1', crop: [0, 0, 1, 1] }])), session, 'keeping everything changes nothing')

// A page turned after a crop shows the same part of the paper.
const turned = rotatePages(cropped, ['pg_1'], 90)
assert.deepEqual(turned.pages[0].crop, cropped.pages[0].crop)
const unturned = done(cropPages(turned, [{ id: 'pg_1' }]))
near([unturned.marks![0].nx, unturned.marks![0].ny], [0.5, 0.4], 'turn, then remove the crop: the mark is on the same spot')

// ---- nothing on the page is cut off or hidden without the person knowing
const arrowPage = { ...binder(1).pages[0], w: 612, h: 792 }
const arrowBinder = addShape({ ...binder(1), pages: [arrowPage] }, {
  kind: 'arrow', page: arrowPage.id, nx: 72 / 612, ny: 200 / 792,
  nx2: 72 / 612, ny2: 300 / 792, width: 4, color: 'black'
}).session
assert.match(refused(cropPages(arrowBinder, [{ id: arrowPage.id, crop: [69 / 612, 0, 1, 1] }])), /drawing.*cut off/)
done(cropPages(arrowBinder, [{ id: arrowPage.id, crop: [65 / 612, 0, 1, 1] }]))

const cut = refused(cropPages(session, [{ id: 'pg_1', crop: [0.4, 0, 1, 1] }]))
assert.match(cut, /^Nothing was cropped\. 1 mark on page 1 would be cut off or hidden\./)
const figure = (page: string, rect: TapeSource['rect']): TapeSource =>
  ({ page, rect, text: '125.00', context: 'Cash 125.00', fingerprint: sha, sourceIndex: 0 })
const withTape: Session = { ...binder(), tapes: [{ id: 'tp_1', page: 'pg_2', nx: 0.5, ny: 0.5,
  entries: [{ value: 125, op: '+', source: figure('pg_1', [0.7, 0.1, 0.8, 0.12]) }] }] }
assert.match(refused(cropPages(withTape, [{ id: 'pg_1', crop: [0, 0, 0.75, 1] }])), /1 printed figure used on a tape on page 1/)
assert.match(refused(cropPages(withTape, [{ id: 'pg_1', crop: [0, 0, 0.5, 1] }, { id: 'pg_2', crop: [0, 0, 0.3, 1] }])),
  /1 calculator tape and 1 printed figure used on a tape on pages 1, 2|1 printed figure used on a tape and 1 calculator tape on pages 1, 2/)
assert.match(refused(cropsFromMargins(session, ['pg_1'], { left: 300, top: 0, right: 300, bottom: 0 })), /leave nothing to see on page 1/)
for (const rotate of [0, 90, 180, 270]) {
  const sideways = rotatePages(session, ['pg_1'], rotate)
  assert.match(refused(cropsFromMargins(sideways, ['pg_1'], { left: 450, top: 0, right: 450, bottom: 0 })),
    /leave nothing to see on page 1/, `crossed margins never become a crop at ${rotate}`)
}
assert.match(refused(cropsFromMargins(session, ['pg_1'], { left: -1, top: 0, right: 0, bottom: 0 })), /zero or more/)
assert.match(refused(cropPages(session, [{ id: 'pg_9', crop }])), /no longer in the binder/)

// ---- one printed figure is still itself on differently cropped copies
const copies: Session = { ...binder(), pages: [
  { id: 'pg_1', source: 'src_1', index: 0, rotate: 0, w: 600, h: 800, crop: [0, 0, 1, 0.5] },
  { id: 'pg_2', source: 'src_1', index: 0, rotate: 90, w: 600, h: 800, crop: [0, 0, 0.5, 1] }] }
const onFirst = figure('pg_1', [0.2, 0.2, 0.3, 0.24])
assert.equal(samePrintedOccurrence(onFirst, figure('pg_2', [0.88, 0.4, 0.9, 0.6]), copies.pages), true)
assert.equal(samePrintedOccurrence(onFirst, figure('pg_2', [0.78, 0.4, 0.8, 0.6]), copies.pages), false)

// ---- the saved session, and a crop that stays removable after a reopen
const saved = toSaved(cropped)
assert.equal(saved.formatVersion, 16)
const reread = parseSession(JSON.parse(JSON.stringify(saved)))
assert.ok('session' in reread)
assert.deepEqual(reread.session.pages[0].crop, cropped.pages[0].crop)
assert.ok(toSaved(session).formatVersion < 16, 'a binder without a crop still opens in older versions')
assert.match(refused(parseSession({ ...JSON.parse(JSON.stringify(saved)), formatVersion: 15 })), /format 16/)
const damaged = JSON.parse(JSON.stringify(saved))
damaged.pages[0].crop = [0, 0, 2, 1]
assert.match(refused(parseSession(damaged)), /crop/i)

const probe = (boxes: number[][], rotates: number[]): ProbeWire => ({
  n_pages: boxes.length, fingerprint: { sha256: 'b'.repeat(64), size: 1, mtime_ns: 1 }, outline: [],
  pages: boxes.map((box, index) => ({ index, mediabox: box, cropbox: box, rotate: rotates[index] }))
} as unknown as ProbeWire)
for (const rotate of [0, 90, 180, 270]) {
  const before = rotatePages(cropped, ['pg_1'], rotate)
  const { session: open, error } = rebindToBinder(before,
    probe([[0, 0, 600, 800], [0, 0, 600, 800]], [rotate, 0]), '/tmp/clean.pdf', 'b.pdf', [], [0, 1])
  assert.equal(error, undefined)
  near(open.pages[0].crop!, turnRect(crop, rotate), `the crop turns with its page at ${rotate}`)
  assert.equal(open.pages[0].rotate, 0)
  assert.deepEqual([open.pages[0].w, open.pages[0].h], rotate % 180 ? [800, 600] : [600, 800], 'the page is whole again underneath')
  assert.equal(open.pages[0].evidenceOrigin?.kept, undefined)
  const freed = done(cropPages(open, [{ id: 'pg_1' }]))
  const direct = done(cropPages(before, [{ id: 'pg_1' }]))
  near([freed.marks![0].nx, freed.marks![0].ny], [direct.marks![0].nx, direct.marks![0].ny],
    `removing the crop after a reopen puts the mark back at ${rotate}`)
}
// Another program changed the pages: the crop is part of the file now, and figures still match.
const fixed = rebindToBinder(cropped, probe([[60, 80, 480, 760], [60, 80, 480, 760]], [0, 0]), '/tmp/c.pdf', 'b.pdf', [], []).session
assert.equal(fixed.pages[0].crop, undefined)
near(fixed.pages[0].evidenceOrigin!.kept!, crop, 'what is left of the original is remembered')
assert.equal(toSaved(fixed).formatVersion, 16)

// ---- an agent's crop can be reverted, unless a person has cropped the page since
const undo = cropUndo(session, plan.changes)
const byAgent: Session = { ...cropped, journal: [{ id: 'je_1', at: '2026-01-01T00:00:00Z', by: 'agent', run: 'run_1',
  action: 'crop_pages', what: 'Cropped 2 page(s)', structural: true, undo }] } as Session
const back = revertRun(byAgent, 'run_1')
assert.equal(back.reversed, 1)
assert.ok(back.session.pages.every((page) => !page.crop))
near([back.session.marks![0].nx, back.session.marks![0].ny], [0.4, 0.5], 'revert puts the mark back')
const since = done(cropPages(byAgent, [{ id: 'pg_1', crop: [0, 0, 0.95, 0.95] }]))
const kept = revertRun(since, 'run_1')
assert.equal(kept.reversed, 0)
assert.deepEqual(kept.session.pages[0].crop, [0, 0, 0.95, 0.95], 'the later crop wins')

// ---- the send-a-copy check says what a crop does not do
const finding = reviewSnapshot(cropped).readiness.find((item) => item.kind === 'cropped-pages')
assert.equal(finding?.count, 2)
assert.equal(finding?.level, 'advisory')
assert.match(finding!.message, /2 pages cropped\. The hidden part is still inside the file .*not redaction/)
assert.equal(reviewSnapshot(session).readiness.some((item) => item.kind === 'cropped-pages'), false)

// ---- the frame and the four fields are the same numbers
const page = { w: 600, h: 800 }
const start = { left: 60, top: 40, right: 120, bottom: 80 }
assert.deepEqual(dragFrame(start, 'move', 1000, -1000, page), { left: 180, top: 0, right: 0, bottom: 120 }, 'moving stops at the page edge')
assert.deepEqual(dragFrame(start, 'se', -20, 10, page), { left: 60, top: 40, right: 140, bottom: 70 })
assert.deepEqual(dragFrame(start, 'w', 5000, 0, page), { ...start, left: 600 - 120 - MIN_FRAME_POINTS }, 'an edge cannot cross the other')
assert.deepEqual(dragFrame(start, 'n', 0, -5000, page), { ...start, top: 0 })
assert.deepEqual(drawFrame({ x: 500, y: 700 }, { x: 100, y: -50 }, page), { left: 100, top: 0, right: 100, bottom: 100 })
assert.equal(drawFrame({ x: 100, y: 100 }, { x: 104, y: 300 }, page), null, 'a click is not a crop')
assert.deepEqual(readDraft(draftFromMargins(start), page), { margins: start })
for (const bad of ['', '-1', '1.2345', 'x', '1e3']) assert.ok('error' in readDraft({ ...draftFromMargins(start), left: bad }, page), bad)
assert.match(refused(readDraft({ left: '300', top: '0', right: '299.5', bottom: '0' }, page)), /nothing to see/)

// ---- the ways in, and the words on the window
const source = (file: string): string => readFileSync(path.join(__dirname, '../src', file), 'utf8')
const app = source('renderer/src/App.tsx')
assert.ok(APP_MENU_ACTIONS.includes('crop-pages'))
assert.match(source('main/app-menu.ts'), /item\('Crop Page…', 'crop-pages'\)/)
assert.match(app, /action === 'crop-pages'\) openCrop\(\)/)
assert.match(app, /onCrop=\{openCrop\}/)
assert.match(app, /className="touch-crop-pages-menu"/)
assert.equal((app.match(/<CropPagesWorkspace\b/g) ?? []).length, 1)
const view = source('renderer/src/components/CropPagesWorkspace.tsx')
assert.match(view, /The hidden part stays in the file\. Cropping is not redaction\./)
assert.match(view, /Save a cropped copy instead…/)

console.log('PASS: crop pages in the binder')
