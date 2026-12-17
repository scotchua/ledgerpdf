/** Edit a copy page clicks: an original-font word inside its own run is chosen without an ambiguity list. */
import assert from 'node:assert/strict'
import { targetAtPoint } from '../src/renderer/src/edit-copy-hit'

// Synthetic text and geometry only. A 1000 x 1000 page keeps fractions and pixels easy to read.
type Rect = [number, number, number, number]
type Hit = { id: string; rect: Rect; [key: string]: unknown }
const W = 1000, H = 1000
const text = 'Invoice note note draft'
const runRect: Rect = [0.1, 0.1, 0.5, 0.13]
const firstRect: Rect = [0.22, 0.1, 0.28, 0.13]
const secondRect: Rect = [0.3, 0.1, 0.36, 0.13]
const center = { x: 330, y: 115 }

const run = (extra: Record<string, unknown> = {}): Hit =>
  ({ id: 'run', text, rect: [...runRect] as Rect, originalFontWord: true, ...extra })
const word = (extra: Record<string, unknown> = {}): Hit =>
  ({ id: 'second', text, rect: [...secondRect] as Rect, originalFontWord: true, wordStart: 13, wordEnd: 17,
    runRect: [...runRect], ...extra })
const first = (extra: Record<string, unknown> = {}): Hit =>
  ({ id: 'first', text, rect: [...firstRect] as Rect, originalFontWord: true, wordStart: 8, wordEnd: 12,
    runRect: [...runRect], ...extra })

function hit(targets: Hit[], x = center.x, y = center.y): { target?: Hit; nearby?: Hit[] } {
  return targetAtPoint(targets, x, y, W, H)
}
function chosen(targets: Hit[], id: string, label: string, x?: number, y?: number): void {
  const result = hit(targets, x, y)
  assert.equal(result.target?.id, id, label)
  assert.equal(result.nearby, undefined, label)
}
function listed(targets: Hit[], ids: string[], label: string, x?: number, y?: number): void {
  const result = hit(targets, x, y)
  assert.equal(result.target, undefined, label)
  assert.deepEqual(result.nearby?.map((item) => item.id), ids, label)
}
/** A pair must resolve the same way in either order. */
function pairChosen(a: Hit, b: Hit, id: string, label: string): void {
  chosen([a, b], id, `${label} (forward)`)
  chosen([b, a], id, `${label} (reverse)`)
}
function pairListed(a: Hit, b: Hit, label: string): void {
  listed([a, b], [a.id, b.id], `${label} (forward)`)
  listed([b, a], [b.id, a.id], `${label} (reverse)`)
}

// The reported click: center of the second 'note' picks the word, in either order.
assert.equal(text.slice(13, 17), 'note')
pairChosen(run(), word(), 'second', 'second note inside its run')

// Adjacent repeated words: each resolves to itself, and a shared edge stays ambiguous.
chosen([run(), first(), word()], 'second', 'second note beside the first')
chosen([word(), first(), run()], 'second', 'second note beside the first, reversed')
chosen([run(), first(), word()], 'first', 'first note beside the second', 250, 115)
const touching = first({ rect: [0.22, 0.1, 0.3, 0.13] })
listed([run(), touching, word()], ['run', 'first', 'second'], 'shared edge between repeated words', 300, 115)

// runRect must exist, be well formed and equal the run rect exactly.
pairListed(run(), word({ runRect: undefined }), 'missing runRect')
pairListed(run(), word({ runRect: [0.1, 0.1, 0.5, 0.1300001] }), 'runRect off by a hair')
pairListed(run(), word({ runRect: [0.1, 0.1, 0.6, 0.13] }), 'runRect of a different run')
for (const [label, bad] of [
  ['three numbers', [0.1, 0.1, 0.5]], ['five numbers', [0.1, 0.1, 0.5, 0.13, 0]], ['NaN', [0.1, NaN, 0.5, 0.13]],
  ['strings', ['0.1', '0.1', '0.5', '0.13']], ['null', null], ['object', { left: 0.1 }], ['inverted', [0.5, 0.1, 0.1, 0.13]],
  ['infinite', [0.1, 0.1, Infinity, 0.13]]
] as const) pairListed(run(), word({ runRect: bad }), `malformed runRect: ${label}`)

// The word rect must sit properly inside the run rect.
pairListed(run(), word({ rect: [...runRect] }), 'word rect equal to the run rect')
pairListed(run(), word({ rect: [0.3, 0.09, 0.36, 0.13] }), 'word rect above the run')
pairListed(run(), word({ rect: [0.3, 0.1, 0.36, 0.14] }), 'word rect below the run')

// Three exact hits stay ambiguous even when one pair would qualify.
listed([run(), word(), run({ id: 'other' })], ['run', 'second', 'other'], 'three-way overlap')
listed([run(), word(), word({ id: 'twin' })], ['run', 'second', 'twin'], 'three-way with two words')

// Image targets keep the old behavior.
const image = (id: string, rect: Rect): Hit => ({ id, rect })
listed([image('img-a', runRect), image('img-b', secondRect)], ['img-a', 'img-b'], 'overlapping images')
chosen([image('img-a', runRect)], 'img-a', 'single image')
listed([image('img-a', runRect), { ...image('img-b', secondRect), wordStart: 13, wordEnd: 17, runRect: [...runRect] }],
  ['img-a', 'img-b'], 'image shaped like a word')

// Enlarged touch area is untouched: a near miss under both still lists them, and a lone small target still wins.
listed([run(), word()], ['run', 'second'], 'near miss below run and word', 330, 135)
chosen([image('dot', [0.6, 0.6, 0.605, 0.605])], 'dot', 'small target via enlarged area', 615, 602)
assert.deepEqual(hit([run(), word()], 900, 900), {}, 'far miss')

// Every other overlap stays ambiguous.
pairListed(run(), run({ id: 'other' }), 'two unbounded runs')
pairListed(first({ rect: [...secondRect] }), word(), 'two bounded words')
pairListed(run({ text: 'Invoice note note drafts' }), word(), 'different run text')
pairListed(run({ text: undefined }), word({ text: undefined }), 'no run text')
pairListed(run({ originalFontWord: false }), word(), 'run not original font')
pairListed(run(), word({ originalFontWord: undefined }), 'word not original font')
pairListed(run({ originalFontWord: 'true' }), word(), 'originalFontWord as a string')
pairListed(run({ id: 'second' }), word(), 'same id')
pairListed(run({ wordStart: 13 }), word(), 'run carries wordStart')
pairListed(run({ wordEnd: null }), word(), 'run carries a null wordEnd')
pairListed(run(), word({ wordEnd: undefined }), 'word missing wordEnd')
pairListed(run(), word({ wordStart: undefined }), 'word missing wordStart')
pairListed(run(), word({ wordStart: 13.5 }), 'fractional wordStart')
pairListed(run(), word({ wordStart: '13', wordEnd: '17' }), 'string bounds')
pairListed(run(), word({ wordStart: 0, wordEnd: 7 }), 'leading word')
pairListed(run(), word({ wordStart: 18, wordEnd: 23 }), 'final word')
pairListed(run(), word({ wordStart: 12, wordEnd: 17 }), 'bounds include a space')
pairListed(run(), word({ wordStart: 13, wordEnd: 16 }), 'bounds stop inside the word')
pairListed(run(), word({ wordStart: 13, wordEnd: 13 }), 'empty bounds')
pairListed(run(), word({ wordStart: 17, wordEnd: 13 }), 'reversed bounds')
const upper = 'Invoice note NOTE draft'
pairListed(run({ text: upper }), word({ text: upper }), 'uppercase word')
const digits = 'Invoice note n0te draft'
pairListed(run({ text: digits }), word({ text: digits }), 'word with a digit')
const accent = 'Invoice note nóte draft'
pairListed(run({ text: accent }), word({ text: accent }), 'non-ASCII word')
const tab = 'Invoice\tnote note draft'
pairListed(run({ text: tab }), word({ text: tab }), 'tab in run text')

// Length limits, with passing controls at the edge.
const long32 = `a ${'b'.repeat(32)} c`, long33 = `a ${'b'.repeat(33)} c`
pairChosen(run({ text: long32 }), word({ text: long32, wordStart: 2, wordEnd: 34 }), 'second', '32-letter word')
pairListed(run({ text: long33 }), word({ text: long33, wordStart: 2, wordEnd: 35 }), '33-letter word')
const text160 = `Invoice note note ${'x'.repeat(142)}`, text161 = `Invoice note note ${'x'.repeat(143)}`
assert.equal(text160.length, 160)
pairChosen(run({ text: text160 }), word({ text: text160 }), 'second', '160-character run')
pairListed(run({ text: text161 }), word({ text: text161 }), '161-character run')
const single = 'Plan a b'
pairChosen(run({ text: single }), word({ text: single, wordStart: 5, wordEnd: 6 }), 'second', 'single-letter word')

console.log('Edit copy word hit checks passed.')
