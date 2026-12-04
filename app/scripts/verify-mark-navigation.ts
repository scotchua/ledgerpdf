import assert from 'node:assert/strict'
import { newSession, type Session } from '../src/renderer/src/session'
import { adjacentMark, markLocations, markRevealTarget } from '../src/renderer/src/mark-navigation'

const session: Session = {
  ...newSession(),
  pages: [
    { id: 'p2', source: 'second', index: 0, rotate: 0, w: 612, h: 792 },
    { id: 'p1', source: 'first', index: 0, rotate: 90, w: 612, h: 792 }
  ],
  marks: [
    { id: 'm1', page: 'p1', kind: 'text', text: 'GL', nx: 0.8, ny: 0.8, size: 24, note: 'Agrees to ledger' },
    { id: 'm2', page: 'p2', kind: 'tick', nx: 0.9, ny: 0.4, size: 24 },
    { id: 'm3', page: 'p2', kind: 'text', text: 'GL', nx: 0.2, ny: 0.4, size: 24 },
    { id: 'm4', page: 'p2', kind: 'date', nx: 0.1, ny: 0.1, size: 24 },
    { id: 'detached', page: 'gone', kind: 'cross', nx: 0.5, ny: 0.5, size: 24 }
  ]
}
const before = JSON.stringify(session)
const all = markLocations(session)
assert.deepEqual(all.map((mark) => mark.id), ['m4', 'm3', 'm2', 'm1'])
assert.deepEqual(markLocations(session, 'GL').map((mark) => mark.id), ['m3', 'm1'])
assert.equal(all[3].pageNumber, 2)
assert.equal(all[3].pageId, 'p1')
assert.deepEqual([all[3].nx, all[3].ny], [0.8, 0.8])
assert.match(all[3].context, /Agrees to ledger/)
assert.equal(adjacentMark(all, 'm1', 1)?.id, 'm4')
assert.equal(adjacentMark(all, 'm4', -1)?.id, 'm1')
assert.equal(adjacentMark(markLocations(session, 'GL'), null, 1)?.id, 'm3')
assert.equal(adjacentMark(markLocations(session, 'GL'), null, -1)?.id, 'm1')
assert.equal(JSON.stringify(session), before, 'navigation queries leave the binder, journal and status untouched')
const distant = markRevealTarget({ pageTop: 10000, pageHeight: 6000, pageLeft: 0, pageWidth: 4800,
  nx: 0.95, ny: 0.8, viewportWidth: 800, viewportHeight: 600,
  contentWidth: 4800, contentHeight: 18000 })
assert.deepEqual(distant, { top: 14512, left: 4000 }, 'high zoom reveals the exact far-edge mark')
const first = markRevealTarget({ pageTop: 0, pageHeight: 792, pageLeft: 0, pageWidth: 612,
  nx: 0.05, ny: 0.05, viewportWidth: 800, viewportHeight: 600,
  contentWidth: 612, contentHeight: 792 })
assert.deepEqual(first, { top: 0, left: 0 }, 'reveal clamps safely near a page edge')
console.log('Mark navigation order, filtering, stable location, wrap and read-only model passed.')
