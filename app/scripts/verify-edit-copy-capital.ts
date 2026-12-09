import assert from 'node:assert/strict'
import {
  isFinalWordReplacement, originalDigitDetailsMatch, type OriginalFontDigitDetails, type OriginalFontWordDetails
} from '../src/shared/edit-copy'
import { publicPreview, publicTargets } from '../src/mcp/edit-copy'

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

console.log('Edit copy initial capital checks passed.')
