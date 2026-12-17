import assert from 'node:assert/strict'
import './verify-edit-copy-word-hit'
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

// Bounded interior word: one exact word inside the run, same advance, same length, whole run as replacement.
// "rate" appears twice, each after a visible prefix; the target means only the first copy (characters 4 to 8).
// Words: 1 "net" (0-3), 2 "rate" (4-8), 3 "and" (9-12), 4 "rate" (13-17), 5 "due" (18-21).
const run = 'net rate and rate due'
const offers = { a: ['e', 'o'], t: ['f'] }
const first = { start: 4, end: 8 }
const second = { start: 13, end: 17 }
assert.equal(run.length, 21)
assert.equal(run.slice(first.start, first.end), 'rate')
assert.equal(run.slice(second.start, second.end), 'rate')
assert.equal(wordBoundsMatch(run, first.start, first.end), true)
assert.equal(wordBoundsMatch(run, second.start, second.end), true)
assert.equal(wordBoundsMatch(run, 9, 12), true)
for (const [start, end, why] of [
  [4, 7, 'not the whole word'], [5, 8, 'starts inside a word'], [8, 8, 'empty'], [8, 4, 'reversed'],
  [18, 21, 'final word'], [18, 22, 'past the end'], [-1, 8, 'negative'], [4.5, 8, 'fractional'],
  [8, 12, 'starts on the space'], [4, 12, 'spans two words'], [Number.NaN, 8, 'not a number'],
  [0, 3, 'first word has no space before it'], [0, 8, 'first word through the next'], [4, 9, 'ends past the space']
] as const) assert.equal(wordBoundsMatch(run, start, end), false, why)
assert.equal(wordBoundsMatch('net Rate and', 4, 8), false, 'capitalized word')
assert.equal(wordBoundsMatch('net ra2e and', 4, 8), false, 'digit inside word')
assert.equal(wordBoundsMatch('net café au', 4, 8), false, 'non-ASCII run text')
assert.equal(wordBoundsMatch('net rate\tdue', 4, 8), false, 'tab is not printable ASCII')
assert.equal(wordBoundsMatch('net x-rate due', 6, 10), false, 'not a whole word')
assert.equal(wordBoundsMatch(undefined, 4, 8), false)
// Explicit boundaries: no space before or after, blank text, word length 32 and 33, run length 160 and 161.
assert.equal(wordBoundsMatch('rate and due', 0, 4), false, 'run starts with the word')
assert.equal(wordBoundsMatch('net-rate and', 4, 8), false, 'no space before')
assert.equal(wordBoundsMatch('net rate-and', 4, 8), false, 'no space after')
assert.equal(wordBoundsMatch('net rate', 4, 8), false, 'word ends the run')
assert.equal(wordBoundsMatch('   ', 1, 2), false, 'blank run')
assert.equal(wordBoundsMatch('  rate due', 2, 6), false, 'only padding precedes the word')
assert.equal(wordBoundsMatch('net rate  ', 4, 8), false, 'only padding follows the word')
assert.equal(wordBoundsMatch('', 0, 0), false, 'empty run')
const word32 = `net ${'a'.repeat(32)} due`
const word33 = `net ${'a'.repeat(33)} due`
assert.equal(wordBoundsMatch(word32, 4, 36), true, '32 letters')
assert.equal(wordBoundsMatch(word33, 4, 37), false, '33 letters')
const long160 = `net rate ${'x'.repeat(151)}`
const long161 = `${long160}x`
assert.equal(long160.length, 160)
assert.equal(long161.length, 161)
assert.equal(wordBoundsMatch(long160, first.start, first.end), true, '160-character run')
assert.equal(wordBoundsMatch(long161, first.start, first.end), false, '161-character run')

// Positive: only offered same-advance letters, only inside the bounds, the other "rate" untouched.
assert.equal(isBoundedWordReplacement(run, offers, 'net rete and rate due', first.start, first.end), true)
assert.equal(isBoundedWordReplacement(run, offers, 'net rofe and rate due', first.start, first.end), true)
assert.equal(isBoundedWordReplacement(run, offers, 'net rate and rete due', second.start, second.end), true)
for (const wrong of [
  'net rate and rate due', // unchanged
  'net rate and rete due', // the other occurrence
  'net rete and rete due', // both occurrences
  'net Rate and rate due', // capital
  'net rxte and rate due', // letter not offered for a
  'net rafe and rate due'.replace('f', 'e'), // e offered for a, not for t
  'net ret and rate due', 'net retes and rate due', // length change
  'net rete and rate dua', 'net rete  and rate due', 'net rete und rate due', // suffix change
  'nat rete and rate due', 'net  rete and rate due', 'netrete and rate due', // prefix change
  'net réte and rate due', 'net re1e and rate due', ''
]) assert.equal(isBoundedWordReplacement(run, offers, wrong, first.start, first.end), false, wrong)
// Invalid bounds or offers authorize nothing, even for an otherwise good respelling.
assert.equal(isBoundedWordReplacement(run, offers, 'net rete and rate due', 4, 7), false)
assert.equal(isBoundedWordReplacement(run, offers, 'net rete and rate due', 5, 8), false)
assert.equal(isBoundedWordReplacement(run, { e: ['a'] }, 'nat rate and rate due', 0, 3), false, 'first word is not interior')
assert.equal(isBoundedWordReplacement(run, undefined, 'net rete and rate due', first.start, first.end), false)
assert.equal(isBoundedWordReplacement(run, { a: ['E'] }, 'net rEte and rate due', first.start, first.end), false)
assert.equal(isBoundedWordReplacement(run, { a: ['a'] }, run, first.start, first.end), false)
assert.equal(isBoundedWordReplacement('net rate due', offers, 'net rate dee', 9, 12), false, 'final word is not bounded')
assert.equal(isBoundedWordReplacement(word32, { a: ['e'] }, `net e${'a'.repeat(31)} due`, 4, 36), true, '32 letters')
assert.equal(isBoundedWordReplacement(word33, { a: ['e'] }, `net e${'a'.repeat(32)} due`, 4, 37), false, '33 letters')
assert.equal(isBoundedWordReplacement(long160, offers, `net rete ${'x'.repeat(151)}`, first.start, first.end), true, '160')
assert.equal(isBoundedWordReplacement(long161, offers, `net rete ${'x'.repeat(152)}`, first.start, first.end), false, '161')

// The target-level check keeps legacy final-word behavior when bounds are absent, and refuses half a pair.
const legacyWord = { text, replacementLetters: same, fitQualified: true as const, initialCapital: 'R' }
assert.equal(isOriginalWordReplacement(legacyWord, 'Invoice Rate'), true)
assert.equal(isOriginalWordReplacement({ text, replacementLetters: same, fitQualified: true,
  lengthChange: length }, 'Invoice rated'), true)
assert.equal(isOriginalWordReplacement({ text, replacementLetters: same }, 'Invoice rete'), true)
const boundedWord = { text: run, replacementLetters: offers, wordStart: first.start, wordEnd: first.end }
assert.equal(isOriginalWordReplacement(boundedWord, 'net rete and rate due'), true)
assert.equal(isOriginalWordReplacement(boundedWord, run), false, 'unchanged')
assert.equal(isOriginalWordReplacement(boundedWord, 'net rate and rate dee'), false, 'bounded target cannot edit the final word')
assert.equal(isOriginalWordReplacement({ ...boundedWord, wordEnd: undefined }, 'net rete and rate due'), false)
assert.equal(isOriginalWordReplacement({ ...boundedWord, wordStart: undefined }, 'net rete and rate due'), false)
assert.equal(isOriginalWordReplacement({ ...boundedWord, initialCapital: 'R', fitQualified: true }, 'net Rate and rate due'), false)
assert.equal(isOriginalWordReplacement({ ...boundedWord, fitQualified: true, fitLetters: { a: ['m'] } }, 'net rmte and rate due'), false)
assert.equal(isOriginalWordReplacement({ ...boundedWord, fitQualified: true, lengthChange: length }, 'net rated and rate due'), false)
assert.equal(isOriginalWordReplacement({ ...boundedWord, text: long161 }, `net rete ${'x'.repeat(152)}`), false, '161')

// Duplicate words read as different occurrences.
assert.deepEqual(boundedWordOccurrence(run, first.start, first.end), { word: 'rate', wordNumber: 2, occurrence: 1, occurrences: 2 })
assert.deepEqual(boundedWordOccurrence(run, second.start, second.end), { word: 'rate', wordNumber: 4, occurrence: 2, occurrences: 2 })
assert.deepEqual(boundedWordOccurrence(run, 9, 12), { word: 'and', wordNumber: 3, occurrence: 1, occurrences: 1 })
assert.equal(boundedWordOccurrence(run, 18, 21), null)
assert.equal(boundedWordOccurrence(run, 0, 3), null, 'first word')
assert.equal(boundedWordOccurrence(long161, first.start, first.end), null, '161')

// Details: a bounded target needs both offsets, its text, offers, and no width, length or capital field.
type WordDetails = OriginalFontWordDetails & OriginalFontDigitDetails & OriginalFontWordContext
const boundedTarget = (extra: WordDetails = {}): WordDetails =>
  ({ originalFontWord: true, originalFont: font, text: run, replacementLetters: offers,
    wordStart: first.start, wordEnd: first.end, ...extra })
assert.equal(originalDigitDetailsMatch(boundedTarget()), true)
assert.equal(originalDigitDetailsMatch(boundedTarget({ wordStart: second.start, wordEnd: second.end })), true)
assert.equal(originalDigitDetailsMatch(boundedTarget({ text: long160 })), true, '160')
const badTargets: [WordDetails, string][] = [
  [{ wordEnd: undefined }, 'start only'], [{ wordStart: undefined }, 'end only'], [{ wordStart: 5 }, 'inside a word'],
  [{ wordStart: 18, wordEnd: 21 }, 'final word'], [{ wordEnd: 99 }, 'past the end'], [{ wordStart: 8, wordEnd: 4 }, 'reversed'],
  [{ wordStart: 0, wordEnd: 3 }, 'first word'], [{ text: long161 }, '161'],
  [{ text: 'net Rate and rate due' }, 'not lowercase'], [{ text: undefined }, 'no text to check'],
  [{ replacementLetters: undefined }, 'no offers'], [{ replacementLetters: { a: ['A'] } }, 'bad offer'],
  [{ fitQualified: true }, 'width flag'], [{ fitQualified: true, fitLetters: { a: ['m'] } }, 'width letters'],
  [{ fitQualified: true, initialCapital: 'R' }, 'capital'], [{ fitQualified: true, lengthChange: length }, 'length'],
  [{ lengthChanged: true, fitQualified: true }, 'length result'], [{ originalFontWord: undefined }, 'not a word target'],
  [{ originalFontWord: undefined, originalFontDigit: true }, 'digit target'], [{ before: run, after: run }, 'mixed shapes']
]
for (const [extra, why] of badTargets) assert.equal(originalDigitDetailsMatch(boundedTarget(extra)), false, why)
assert.equal(originalDigitDetailsMatch(boundedTarget(), 'substitute-vera'), false)
assert.equal(originalDigitDetailsMatch({ wordStart: 4, wordEnd: 8 }), false)
// Legacy details without bounds are untouched by the new rule.
assert.equal(originalDigitDetailsMatch(target({ replacementLetters: same })), true)
assert.equal(originalDigitDetailsMatch({ originalFontDigit: true, originalFont: font, replacementDigits: ['3'] }), true)

// A bounded preview or saved result must change only that word, to lowercase letters, at the same length.
const boundedResult = (after: string, extra: WordDetails = {}): WordDetails =>
  ({ originalFontWord: true, originalFont: font, before: run, after, wordStart: first.start, wordEnd: first.end, ...extra })
assert.equal(originalDigitDetailsMatch(boundedResult('net rete and rate due')), true)
assert.equal(originalDigitDetailsMatch(boundedResult('net rete and rate due', { replacementLetters: offers })), true)
for (const wrong of ['net rate and rete due', 'net Rete and rate due', 'net ret and rate due', 'net rete and rate dux',
  'nat rete and rate due', ''])
  assert.equal(originalDigitDetailsMatch(boundedResult(wrong)), false, wrong)
assert.equal(originalDigitDetailsMatch(boundedResult('net rxte and rate due', { replacementLetters: offers })), false)
assert.equal(originalDigitDetailsMatch(boundedResult('net rete and rate due', { fitQualified: true })), false)
assert.equal(originalDigitDetailsMatch(boundedResult('net rete and rate due', { lengthChanged: true, fitQualified: true })), false)
// Unchanged before and after is refused, with or without offers.
assert.equal(originalDigitDetailsMatch(boundedResult(run)), false, 'unchanged without offers')
assert.equal(originalDigitDetailsMatch(boundedResult(run, { replacementLetters: offers })), false, 'unchanged with offers')
assert.equal(originalDigitDetailsMatch(boundedResult(`net rete ${'x'.repeat(151)}`, { before: long160 })), true, '160')
assert.equal(originalDigitDetailsMatch(boundedResult(`net rete ${'x'.repeat(152)}`, { before: long161 })), false, '161')
assert.equal(originalDigitDetailsMatch(boundedResult('nat rate and rate due', { wordStart: 0, wordEnd: 3 })), false, 'first word')

// MCP: bounds survive listing with the exact word named; duplicates stay distinct; invalid pairs fail closed.
const page = (targets: unknown[]) => ({ sha256: 'a'.repeat(64), pageCount: 1, pageIndex: 0, targetCount: targets.length,
  capped: false, targets })
const boundedListing = (id: string, bounds: { start: number; end: number }, extra: Record<string, unknown> = {}) =>
  ({ id, text: run, rect: [0.1, 0.1, 0.2, 0.2], originalFontWord: true, originalFont: font, replaceOnly: true,
    replacementLetters: offers, wordStart: bounds.start, wordEnd: bounds.end, ...extra })
const both = publicTargets(page([boundedListing('a'.repeat(32), first), boundedListing('b'.repeat(32), second),
  { id: 'c'.repeat(32), text, rect: [0.1, 0.3, 0.4, 0.4], originalFontWord: true, originalFont: font,
    replaceOnly: true, replacementLetters: same, fitQualified: true, initialCapital: 'R' }]))
assert.equal(both.targets[0].wordStart, 4)
assert.equal(both.targets[0].wordEnd, 8)
assert.equal(both.targets[1].wordStart, 13)
assert.equal(both.targets[1].wordEnd, 17)
assert.deepEqual(both.targets[0].editableWord, { text: 'rate', wordNumber: 2, occurrence: 1, occurrences: 2 })
assert.deepEqual(both.targets[1].editableWord, { text: 'rate', wordNumber: 4, occurrence: 2, occurrences: 2 })
assert.match(both.targets[0].originalFontNotice ?? '', /wordStart/)
assert.doesNotMatch(both.targets[0].originalFontNotice ?? '', /final/)
// The legacy final-word target alongside keeps its own notice and capital offer.
assert.equal(both.targets[2].initialCapital, 'R')
assert.equal('editableWord' in both.targets[2], false)
assert.match(both.targets[2].originalFontNotice ?? '', /capital/)
assert.equal(publicTargets(page([boundedListing('a'.repeat(32), first, { text: long160 })])).targets[0].wordEnd, 8)
for (const extra of [{ wordEnd: undefined }, { wordStart: undefined }, { wordStart: 18, wordEnd: 21 }, { wordStart: 5 },
  { wordStart: -1 }, { wordStart: 4.5 }, { wordStart: 0, wordEnd: 3 }, { fitQualified: true },
  { fitQualified: true, initialCapital: 'R' }, { replacementLetters: undefined }, { text: 'net rate and réte due' },
  { text: long161 }])
  assert.throws(() => publicTargets(page([boundedListing('a'.repeat(32), first, extra)])), JSON.stringify(extra))
assert.throws(() => publicTargets(page([{ id: 'd'.repeat(32), text: run, rect: [0.1, 0.1, 0.2, 0.2],
  originalFontDigit: true, originalFont: font, wordStart: 4, wordEnd: 8 }])))
assert.throws(() => publicTargets(page([{ id: 'd'.repeat(32), text: run, rect: [0.1, 0.1, 0.2, 0.2],
  wordStart: 4, wordEnd: 8 }])))
const previewOf = (after: string, extra: Record<string, unknown> = {}) => ({
  sha256: 'a'.repeat(64), pageIndex: 0, targetId: 'a'.repeat(32), before: run, after,
  rect: [0.1, 0.1, 0.2, 0.2], previewId: 'p'.repeat(32), affectedLinks: 0, originalFontWord: true,
  originalFont: font, wordStart: first.start, wordEnd: first.end, ...extra })
const boundedPreview = publicPreview(previewOf('net rete and rate due'))
assert.equal(boundedPreview.wordStart, 4)
assert.equal(boundedPreview.wordEnd, 8)
assert.match(boundedPreview.originalFontNotice ?? '', /wordStart/)
const saved = publicApply({ ...previewOf('net rete and rate due'), output: '/tmp/x.pdf', outputSha256: 'b'.repeat(64) })
assert.equal(saved.wordStart, 4)
assert.equal(saved.wordEnd, 8)
for (const wrong of ['net rate and rete due', 'net Rate and rate due', 'net rates and rate due', ''])
  assert.throws(() => publicPreview(previewOf(wrong)), wrong)
// An unchanged preview is refused even when it carries no offers.
assert.throws(() => publicPreview(previewOf(run)), 'unchanged preview')
assert.throws(() => publicPreview(previewOf('net rete and rate due', { wordEnd: undefined })))
assert.throws(() => publicPreview(previewOf('net rete and rate due', { wordStart: undefined })))
assert.throws(() => publicPreview(previewOf('net rete and rate due', { fitQualified: true })))
assert.throws(() => publicApply({ ...previewOf('net rate and rete due'), output: '/tmp/x.pdf', outputSha256: 'b'.repeat(64) }))
assert.throws(() => publicApply({ ...previewOf(run), output: '/tmp/x.pdf', outputSha256: 'b'.repeat(64) }), 'unchanged save')

console.log('Edit copy initial capital and bounded word checks passed.')
