import assert from 'node:assert/strict'
import {
  boundedWordOccurrence, isBoundedWordReplacement, isFinalWordReplacement, isOriginalWordReplacement,
  originalDigitDetailsMatch, wordBoundsMatch, type OriginalFontDigitDetails, type OriginalFontWordContext,
  type OriginalFontWordDetails
} from '../src/shared/edit-copy'
import { publicApply, publicPreview, publicTargets } from '../src/mcp/edit-copy'

// Synthetic text only. The engine owns the glyph proof; this checks the desktop's own eligibility rules.
const text = 'Invoice rate'
const same = { a: ['e'] }

// Without an offered capital nothing about case is allowed.
assert.equal(isFinalWordReplacement(text, same, 'Invoice Rate'), false)
assert.equal(isFinalWordReplacement(text, same, 'Invoice Rate', undefined, undefined, undefined), false)
assert.equal(isFinalWordReplacement(text, same, 'Invoice rete'), true)

// Only the initial letter, only to the offered capital, with every other character untouched.
assert.equal(isFinalWordReplacement(text, same, 'Invoice Rate', undefined, undefined, 'R'), true)
assert.equal(isFinalWordReplacement(text, same, 'Invoice Rate', same, undefined, 'R'), true)
for (const wrong of [
  'Invoice RATE', 'Invoice RAte', 'Invoice raTe', 'Invoice rAte', 'Invoice Rete', 'Invoice Date', 'Invoice rate',
  'invoice Rate', 'Invoice  Rate', 'Invoice Rates', 'Invoice Rat', 'Invoice R', 'INVOICE Rate', 'Voice Rate'
]) assert.equal(isFinalWordReplacement(text, same, wrong, undefined, undefined, 'R'), false, wrong)
// A different offered capital does not authorize this one, and a malformed offer authorizes nothing.
assert.equal(isFinalWordReplacement(text, same, 'Invoice Rate', undefined, undefined, 'D'), false)
assert.equal(isFinalWordReplacement(text, same, 'Invoice Rate', undefined, undefined, 'r'), false)
assert.equal(isFinalWordReplacement(text, same, 'Invoice Rate', undefined, undefined, 'RR'), false)
// The capital is not a length change: a longer or shorter capitalized word needs its own offer of lowercase letters.
const length = { letters: ['d'], minLength: 1, maxLength: 8 }
assert.equal(isFinalWordReplacement(text, same, 'Invoice Rated', undefined, length, 'R'), false)
assert.equal(isFinalWordReplacement(text, same, 'Invoice Rat', undefined, length, 'R'), false)
// The word must be a lowercase final word to begin with.
assert.equal(isFinalWordReplacement('Invoice Rate', same, 'Invoice RAte', undefined, undefined, 'R'), false)
assert.equal(isFinalWordReplacement('Invoice rate2', same, 'Invoice Rate2', undefined, undefined, 'R'), false)
assert.equal(isFinalWordReplacement('Invoice-rate', same, 'Invoice-Rate', undefined, undefined, 'R'), false)
assert.equal(isFinalWordReplacement('', same, '', undefined, undefined, 'R'), false)
// A single-letter word can be capitalized.
assert.equal(isFinalWordReplacement('Plan a', undefined, 'Plan A', undefined, undefined, 'A'), true)

// Target details: the capital needs a fit-qualified word target and exactly one capital letter.
const font = 'ABCDEF+LiberationSans'
const target = (extra: OriginalFontWordDetails & OriginalFontDigitDetails): OriginalFontWordDetails & OriginalFontDigitDetails =>
  ({ originalFontWord: true, originalFont: font, ...extra })
assert.equal(originalDigitDetailsMatch(target({ fitQualified: true, initialCapital: 'R' })), true)
assert.equal(originalDigitDetailsMatch(target({ fitQualified: true, initialCapital: 'R', fitLetters: { r: ['d'] } })), true)
for (const bad of ['r', 'RR', '', '1', 'É']) {
  assert.equal(originalDigitDetailsMatch(target({ fitQualified: true, initialCapital: bad })), false, bad)
}
assert.equal(originalDigitDetailsMatch(target({ initialCapital: 'R' })), false)
assert.equal(originalDigitDetailsMatch(target({ fitQualified: true, lengthChanged: true, initialCapital: 'R' })), false)
assert.equal(originalDigitDetailsMatch(target({ fitQualified: true, initialCapital: 'R' }), 'substitute-vera'), false)
assert.equal(originalDigitDetailsMatch({ originalFontDigit: true, originalFont: font, initialCapital: 'R' }), false)
assert.equal(originalDigitDetailsMatch({ initialCapital: 'R' }), false)

// The MCP boundary keeps the offer on a target, says so, and a preview never carries it.
const listed = publicTargets({
  sha256: 'a'.repeat(64), pageCount: 1, pageIndex: 0, targetCount: 1, capped: false,
  targets: [{ id: 'x'.repeat(32), text, rect: [0.1, 0.1, 0.4, 0.2], originalFontWord: true, originalFont: font,
    replaceOnly: true, replacementLetters: same, fitQualified: true, initialCapital: 'R' }]
})
assert.equal(listed.targets[0].initialCapital, 'R')
assert.match(listed.targets[0].originalFontNotice ?? '', /capital/)
const preview = publicPreview({
  sha256: 'a'.repeat(64), pageIndex: 0, targetId: 'x'.repeat(32), before: text, after: 'Invoice Rate',
  rect: [0.1, 0.1, 0.4, 0.2], previewId: 'p'.repeat(32), affectedLinks: 0, originalFontWord: true,
  originalFont: font, fitQualified: true
})
assert.equal(preview.after, 'Invoice Rate')
assert.equal('initialCapital' in preview, false)
assert.throws(() => publicTargets({
  sha256: 'a'.repeat(64), pageCount: 1, pageIndex: 0, targetCount: 1, capped: false,
  targets: [{ id: 'x'.repeat(32), text, rect: [0.1, 0.1, 0.4, 0.2], originalFontWord: true, originalFont: font,
    initialCapital: 'R' }]
}))
assert.throws(() => publicTargets({
  sha256: 'a'.repeat(64), pageCount: 1, pageIndex: 0, targetCount: 1, capped: false,
  targets: [{ id: 'x'.repeat(32), text, rect: [0.1, 0.1, 0.4, 0.2], originalFontWord: true, originalFont: font,
    fitQualified: true, initialCapital: 'r' }]
}))

// Bounded nonfinal word: one exact word inside the run, same advance, same length, whole run as replacement.
// "rate" appears twice; the target means only the first copy (characters 0 to 4).
const run = 'rate and rate due'
const offers = { a: ['e', 'o'], t: ['f'] }
const first = { start: 0, end: 4 }
const second = { start: 9, end: 13 }
assert.equal(wordBoundsMatch(run, first.start, first.end), true)
assert.equal(wordBoundsMatch(run, second.start, second.end), true)
assert.equal(wordBoundsMatch(run, 5, 8), true)
for (const [start, end, why] of [
  [0, 3, 'not the whole word'], [1, 4, 'starts inside a word'], [4, 4, 'empty'], [4, 0, 'reversed'],
  [14, 17, 'final word'], [14, 18, 'past the end'], [-1, 4, 'negative'], [0.5, 4, 'fractional'],
  [4, 8, 'starts on the space'], [0, 8, 'spans two words'], [Number.NaN, 4, 'not a number']
] as const) assert.equal(wordBoundsMatch(run, start, end), false, why)
assert.equal(wordBoundsMatch('Rate and', 0, 4), false, 'capitalized word')
assert.equal(wordBoundsMatch('ra2e and', 0, 4), false, 'digit inside word')
assert.equal(wordBoundsMatch('café au', 0, 4), false, 'non-ASCII run text')
assert.equal(wordBoundsMatch('rate\tdue', 0, 4), false, 'tab is not printable ASCII')
assert.equal(wordBoundsMatch('x-rate due', 2, 6), false, 'not a whole word')
assert.equal(wordBoundsMatch(undefined, 0, 4), false)

// Positive: only offered same-advance letters, only inside the bounds, the other "rate" untouched.
assert.equal(isBoundedWordReplacement(run, offers, 'rete and rate due', first.start, first.end), true)
assert.equal(isBoundedWordReplacement(run, offers, 'rofe and rate due', first.start, first.end), true)
assert.equal(isBoundedWordReplacement(run, offers, 'rate and rete due', second.start, second.end), true)
for (const wrong of [
  'rate and rate due', // unchanged
  'rate and rete due', // the other occurrence
  'rete and rete due', // both occurrences
  'Rate and rate due', // capital
  'rxte and rate due', // letter not offered for a
  'rafe and rate due'.replace('f', 'e'), // e offered for a, not for t
  'ret and rate due', 'retes and rate due', // length change
  'rete and rate dua', 'rete  and rate due', 'rete und rate due', // prefix or suffix change
  'réte and rate due', 're1e and rate due', ''
]) assert.equal(isBoundedWordReplacement(run, offers, wrong, first.start, first.end), false, wrong)
// Invalid bounds or offers authorize nothing, even for an otherwise good respelling.
assert.equal(isBoundedWordReplacement(run, offers, 'rete and rate due', 0, 3), false)
assert.equal(isBoundedWordReplacement(run, offers, 'rete and rate due', 1, 4), false)
assert.equal(isBoundedWordReplacement(run, undefined, 'rete and rate due', first.start, first.end), false)
assert.equal(isBoundedWordReplacement(run, { a: ['E'] }, 'rEte and rate due', first.start, first.end), false)
assert.equal(isBoundedWordReplacement(run, { a: ['a'] }, run, first.start, first.end), false)
assert.equal(isBoundedWordReplacement('rate due', offers, 'rate dee', 5, 8), false, 'final word is not bounded')

// The target-level check keeps legacy final-word behavior when bounds are absent, and refuses half a pair.
const legacyWord = { text, replacementLetters: same, fitQualified: true as const, initialCapital: 'R' }
assert.equal(isOriginalWordReplacement(legacyWord, 'Invoice Rate'), true)
assert.equal(isOriginalWordReplacement({ text, replacementLetters: same, fitQualified: true,
  lengthChange: length }, 'Invoice rated'), true)
const boundedWord = { text: run, replacementLetters: offers, wordStart: first.start, wordEnd: first.end }
assert.equal(isOriginalWordReplacement(boundedWord, 'rete and rate due'), true)
assert.equal(isOriginalWordReplacement(boundedWord, 'rate and rate dee'), false, 'bounded target cannot edit the final word')
assert.equal(isOriginalWordReplacement({ ...boundedWord, wordEnd: undefined }, 'rete and rate due'), false)
assert.equal(isOriginalWordReplacement({ ...boundedWord, wordStart: undefined }, 'rete and rate due'), false)
assert.equal(isOriginalWordReplacement({ ...boundedWord, initialCapital: 'R', fitQualified: true }, 'Rate and rate due'), false)
assert.equal(isOriginalWordReplacement({ ...boundedWord, fitQualified: true, fitLetters: { a: ['m'] } }, 'rmte and rate due'), false)
assert.equal(isOriginalWordReplacement({ ...boundedWord, fitQualified: true, lengthChange: length }, 'rated and rate due'), false)

// Duplicate words read as different occurrences.
assert.deepEqual(boundedWordOccurrence(run, first.start, first.end), { word: 'rate', wordNumber: 1, occurrence: 1, occurrences: 2 })
assert.deepEqual(boundedWordOccurrence(run, second.start, second.end), { word: 'rate', wordNumber: 3, occurrence: 2, occurrences: 2 })
assert.deepEqual(boundedWordOccurrence(run, 5, 8), { word: 'and', wordNumber: 2, occurrence: 1, occurrences: 1 })
assert.equal(boundedWordOccurrence(run, 14, 17), null)

// Details: a bounded target needs both offsets, its text, offers, and no width, length or capital field.
type WordDetails = OriginalFontWordDetails & OriginalFontDigitDetails & OriginalFontWordContext
const boundedTarget = (extra: WordDetails = {}): WordDetails =>
  ({ originalFontWord: true, originalFont: font, text: run, replacementLetters: offers,
    wordStart: first.start, wordEnd: first.end, ...extra })
assert.equal(originalDigitDetailsMatch(boundedTarget()), true)
assert.equal(originalDigitDetailsMatch(boundedTarget({ wordStart: second.start, wordEnd: second.end })), true)
const badTargets: [WordDetails, string][] = [
  [{ wordEnd: undefined }, 'start only'], [{ wordStart: undefined }, 'end only'], [{ wordStart: 1 }, 'inside a word'],
  [{ wordStart: 14, wordEnd: 17 }, 'final word'], [{ wordEnd: 99 }, 'past the end'], [{ wordStart: 4, wordEnd: 0 }, 'reversed'],
  [{ text: 'Rate and rate due' }, 'not lowercase'], [{ text: undefined }, 'no text to check'],
  [{ replacementLetters: undefined }, 'no offers'], [{ replacementLetters: { a: ['A'] } }, 'bad offer'],
  [{ fitQualified: true }, 'width flag'], [{ fitQualified: true, fitLetters: { a: ['m'] } }, 'width letters'],
  [{ fitQualified: true, initialCapital: 'R' }, 'capital'], [{ fitQualified: true, lengthChange: length }, 'length'],
  [{ lengthChanged: true, fitQualified: true }, 'length result'], [{ originalFontWord: undefined }, 'not a word target'],
  [{ originalFontWord: undefined, originalFontDigit: true }, 'digit target'], [{ before: run, after: run }, 'mixed shapes']
]
for (const [extra, why] of badTargets) assert.equal(originalDigitDetailsMatch(boundedTarget(extra)), false, why)
assert.equal(originalDigitDetailsMatch(boundedTarget(), 'substitute-vera'), false)
assert.equal(originalDigitDetailsMatch({ wordStart: 0, wordEnd: 4 }), false)
// Legacy details without bounds are untouched by the new rule.
assert.equal(originalDigitDetailsMatch(target({ replacementLetters: same })), true)
assert.equal(originalDigitDetailsMatch({ originalFontDigit: true, originalFont: font, replacementDigits: ['3'] }), true)

// A bounded preview or saved result must change only that word, to lowercase letters, at the same length.
const boundedResult = (after: string, extra: WordDetails = {}): WordDetails =>
  ({ originalFontWord: true, originalFont: font, before: run, after, wordStart: first.start, wordEnd: first.end, ...extra })
assert.equal(originalDigitDetailsMatch(boundedResult('rete and rate due')), true)
assert.equal(originalDigitDetailsMatch(boundedResult('rete and rate due', { replacementLetters: offers })), true)
for (const wrong of ['rate and rete due', 'Rete and rate due', 'ret and rate due', 'rete and rate dux', ''])
  assert.equal(originalDigitDetailsMatch(boundedResult(wrong)), false, wrong)
assert.equal(originalDigitDetailsMatch(boundedResult('rxte and rate due', { replacementLetters: offers })), false)
assert.equal(originalDigitDetailsMatch(boundedResult('rete and rate due', { fitQualified: true })), false)
assert.equal(originalDigitDetailsMatch(boundedResult('rete and rate due', { lengthChanged: true, fitQualified: true })), false)

// MCP: bounds survive listing with the exact word named; duplicates stay distinct; invalid pairs fail closed.
const page = (targets: unknown[]) => ({ sha256: 'a'.repeat(64), pageCount: 1, pageIndex: 0, targetCount: targets.length,
  capped: false, targets })
const boundedListing = (id: string, bounds: { start: number; end: number }, extra: Record<string, unknown> = {}) =>
  ({ id, text: run, rect: [0.1, 0.1, 0.2, 0.2], originalFontWord: true, originalFont: font, replaceOnly: true,
    replacementLetters: offers, wordStart: bounds.start, wordEnd: bounds.end, ...extra })
const both = publicTargets(page([boundedListing('a'.repeat(32), first), boundedListing('b'.repeat(32), second),
  { id: 'c'.repeat(32), text, rect: [0.1, 0.3, 0.4, 0.4], originalFontWord: true, originalFont: font,
    replaceOnly: true, replacementLetters: same, fitQualified: true, initialCapital: 'R' }]))
assert.equal(both.targets[0].wordStart, 0)
assert.equal(both.targets[0].wordEnd, 4)
assert.deepEqual(both.targets[0].editableWord, { text: 'rate', wordNumber: 1, occurrence: 1, occurrences: 2 })
assert.deepEqual(both.targets[1].editableWord, { text: 'rate', wordNumber: 3, occurrence: 2, occurrences: 2 })
assert.match(both.targets[0].originalFontNotice ?? '', /wordStart/)
assert.doesNotMatch(both.targets[0].originalFontNotice ?? '', /final/)
// The legacy final-word target alongside keeps its own notice and capital offer.
assert.equal(both.targets[2].initialCapital, 'R')
assert.equal('editableWord' in both.targets[2], false)
assert.match(both.targets[2].originalFontNotice ?? '', /capital/)
for (const extra of [{ wordEnd: undefined }, { wordStart: undefined }, { wordStart: 14, wordEnd: 17 }, { wordStart: 1 },
  { wordStart: -1 }, { wordStart: 0.5 }, { fitQualified: true }, { fitQualified: true, initialCapital: 'R' },
  { replacementLetters: undefined }, { text: 'rate and réte due' }])
  assert.throws(() => publicTargets(page([boundedListing('a'.repeat(32), first, extra)])), JSON.stringify(extra))
assert.throws(() => publicTargets(page([{ id: 'd'.repeat(32), text: run, rect: [0.1, 0.1, 0.2, 0.2],
  originalFontDigit: true, originalFont: font, wordStart: 0, wordEnd: 4 }])))
assert.throws(() => publicTargets(page([{ id: 'd'.repeat(32), text: run, rect: [0.1, 0.1, 0.2, 0.2],
  wordStart: 0, wordEnd: 4 }])))
const previewOf = (after: string, extra: Record<string, unknown> = {}) => ({
  sha256: 'a'.repeat(64), pageIndex: 0, targetId: 'a'.repeat(32), before: run, after,
  rect: [0.1, 0.1, 0.2, 0.2], previewId: 'p'.repeat(32), affectedLinks: 0, originalFontWord: true,
  originalFont: font, wordStart: first.start, wordEnd: first.end, ...extra })
const boundedPreview = publicPreview(previewOf('rete and rate due'))
assert.equal(boundedPreview.wordStart, 0)
assert.equal(boundedPreview.wordEnd, 4)
assert.match(boundedPreview.originalFontNotice ?? '', /wordStart/)
const saved = publicApply({ ...previewOf('rete and rate due'), output: '/tmp/x.pdf', outputSha256: 'b'.repeat(64) })
assert.equal(saved.wordStart, 0)
assert.equal(saved.wordEnd, 4)
for (const wrong of ['rate and rete due', 'Rate and rate due', 'rates and rate due', ''])
  assert.throws(() => publicPreview(previewOf(wrong)), wrong)
assert.throws(() => publicPreview(previewOf('rete and rate due', { wordEnd: undefined })))
assert.throws(() => publicPreview(previewOf('rete and rate due', { fitQualified: true })))
assert.throws(() => publicApply({ ...previewOf('rate and rete due'), output: '/tmp/x.pdf', outputSha256: 'b'.repeat(64) }))

console.log('Edit copy initial capital and bounded word checks passed.')
