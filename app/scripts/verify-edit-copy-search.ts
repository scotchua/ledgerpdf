/**
 * Edit a copy text search: literal, case-insensitive, trimmed matching over loaded targets only.
 * Run: esbuild scripts/verify-edit-copy-search.ts --bundle --platform=node --format=cjs
 *   --outfile=out/verify-edit-copy-search.cjs --log-level=warning && node out/verify-edit-copy-search.cjs
 */
import assert from 'node:assert/strict'
import { editableText, findTextMatches, matchIndex, stepMatch, textSearchSummary, textSearchTerm,
  type SearchableTextTarget } from '../src/renderer/src/edit-copy-search'

// Synthetic text only.
type T = SearchableTextTarget & { text: string; rect: [number, number, number, number] }
const rect: [number, number, number, number] = [0.1, 0.1, 0.2, 0.12]
const run = (id: string, text: string, extra: Record<string, unknown> = {}): T => ({ id, text, rect, ...extra })
const word = (id: string, text: string, wordStart: number, wordEnd: number, extra: Record<string, unknown> = {}): T =>
  run(id, text, { originalFontWord: true, wordStart, wordEnd, ...extra })

const ids = (list: { target: { id: string } }[] | null): string[] | null => list?.map((item) => item.target.id) ?? null
const runs = (list: { run: number }[] | null): number[] | null => list?.map((item) => item.run) ?? null

// Blank and whitespace queries mean the ordinary list.
const targets: T[] = [
  run('a', 'Invoice Total'),
  run('b', 'Net 30 days'),
  word('c', 'Invoice note note draft', 8, 12),
  word('d', 'Invoice note note draft', 13, 17),
  run('e', 'invoice total'),
  run('a', 'Duplicate id kept as its own entry total')
]
const before = JSON.stringify(targets)
for (const blank of ['', ' ', '\t\n ', ' ']) assert.equal(findTextMatches(targets, blank), null, `blank ${JSON.stringify(blank)}`)
assert.equal(textSearchTerm('  ToTaL  '), 'total')

// Case-insensitive, trimmed, every occurrence, original ids, order and run numbers.
assert.deepEqual(ids(findTextMatches(targets, '  TOTAL ')), ['a', 'e', 'a'])
assert.deepEqual(runs(findTextMatches(targets, 'total')), [1, 5, 6])
const exact = findTextMatches(targets, 'total')
assert.equal(exact?.[0].target, targets[0], 'the exact target object is returned')
assert.equal(exact?.[2].target, targets[5], 'a repeated id keeps its own entry')
assert.deepEqual(findTextMatches(targets, 'zzz'), [])

// Bounded word targets match only their own word; run text outside it does not count.
assert.equal(editableText(targets[2]), 'note')
assert.deepEqual(ids(findTextMatches(targets, 'note')), ['c', 'd'])
assert.deepEqual(runs(findTextMatches(targets, 'NOTE')), [3, 4])
assert.deepEqual(ids(findTextMatches(targets, 'invoice')), ['a', 'e'], 'run text around a bounded word is not searched')
assert.deepEqual(ids(findTextMatches(targets, 'draft')), [])
assert.deepEqual(ids(findTextMatches(targets, 'ot')), ['a', 'c', 'd', 'e', 'a'])
assert.deepEqual(ids(findTextMatches(targets, 'note note')), [], 'a query spanning past the word does not match')

// Unusable bounds edit nothing, so they match nothing.
for (const [label, bad] of [
  ['not original font', word('x', 'Invoice note note draft', 13, 17, { originalFontWord: undefined })],
  ['string flag', word('x', 'Invoice note note draft', 13, 17, { originalFontWord: 'true' })],
  ['missing end', word('x', 'Invoice note note draft', 13, 17, { wordEnd: undefined })],
  ['null end', word('x', 'Invoice note note draft', 13, 17, { wordEnd: null })],
  ['string bounds', word('x', 'Invoice note note draft', 13, 17, { wordStart: '13', wordEnd: '17' })],
  ['bounds include a space', word('x', 'Invoice note note draft', 12, 17)],
  ['final word', word('x', 'Invoice note note draft', 18, 23)],
  ['reversed', word('x', 'Invoice note note draft', 17, 13)]
] as const) {
  assert.equal(editableText(bad), '', label)
  assert.deepEqual(findTextMatches([bad], 'note'), [], label)
  assert.deepEqual(findTextMatches([bad], 'invoice'), [], label)
}
// A final-word target (no bounds) searches its whole run.
assert.deepEqual(ids(findTextMatches([run('f', 'Invoice note', { originalFontWord: true })], 'invoice')), ['f'])

// Literal only: pattern characters are ordinary text.
const literal: T[] = [run('p', 'Fee (a.b) $5 * 2 + [x]?'), run('q', 'Fee ab 5 22 x'), run('r', 'a\\d')]
for (const query of ['(a.b)', '.', '$5', '*', '+', '[x]?', '\\d', '^Fee', 'x]?']) {
  const found = ids(findTextMatches(literal, query))
  const expected = literal.filter((item) => item.text.toLowerCase().includes(query.toLowerCase())).map((item) => item.id)
  assert.deepEqual(found, expected, `literal ${query}`)
}
assert.deepEqual(ids(findTextMatches(literal, '.')), ['p'])
assert.deepEqual(ids(findTextMatches(literal, '^Fee')), [])
// Internal spacing is kept literally; only the ends are trimmed.
assert.deepEqual(ids(findTextMatches([run('s', 'Net  30'), run('t', 'Net 30')], ' net 30 ')), ['t'])
// Non-ASCII run text folds case too.
assert.deepEqual(ids(findTextMatches([run('u', 'Résumé ÉTÉ')], 'été')), ['u'])
// Malformed text never throws and never matches.
assert.deepEqual(findTextMatches([{ id: 'm', text: undefined }, { id: 'n', text: 42 }], '4'), [])

// The underlying list is never changed.
assert.equal(JSON.stringify(targets), before)

// Loaded-only: searching an appended list keeps earlier run numbers and adds the new ones in order.
const more = [...targets, run('g', 'Grand total')]
assert.deepEqual(runs(findTextMatches(more, 'total')), [1, 5, 6, 7])

// Active match identity needs both run number and id.
const found = findTextMatches(targets, 'total')
assert.equal(matchIndex(found, { run: 6, id: 'a' }), 2)
assert.equal(matchIndex(found, { run: 1, id: 'a' }), 0)
assert.equal(matchIndex(found, { run: 6, id: 'e' }), -1)
assert.equal(matchIndex(found, null), -1)
assert.equal(matchIndex(null, { run: 1, id: 'a' }), -1)

// Stepping wraps both ways and starts at either end.
assert.equal(stepMatch(3, -1, 1), 0)
assert.equal(stepMatch(3, -1, -1), 2)
assert.equal(stepMatch(3, 0, 1), 1)
assert.equal(stepMatch(3, 2, 1), 0)
assert.equal(stepMatch(3, 0, -1), 2)
assert.equal(stepMatch(1, 0, 1), 0)
assert.equal(stepMatch(1, 0, -1), 0)
assert.equal(stepMatch(0, -1, 1), -1)
assert.equal(stepMatch(3, 7, 1), 0, 'an out-of-range start restarts')

// Count and scope wording.
assert.equal(textSearchSummary(2, 40, 40, false, false), '2 matches in 40 runs on this page.')
assert.equal(textSearchSummary(1, 1, 1, false, false), '1 match in 1 run on this page.')
assert.equal(textSearchSummary(0, 40, 100, true, true),
  '0 matches in the 40 loaded runs only. 60 of 100 runs on this page are not loaded and not searched. Load more text runs to search them.')
assert.equal(textSearchSummary(3, 99, 100, true, false),
  '3 matches in the 99 loaded runs only. 1 of 100 runs on this page is not loaded and not searched. The remaining runs are unavailable.')
assert.match(textSearchSummary(1, 40, 40, true, false), /^1 match in the 40 loaded runs only\. Some runs/)

console.log('Edit copy search checks passed.')
