import assert from 'node:assert/strict'
import { keypadButtonKeepsNativeKey, printedOperandMatchesOp, sourceHighlightForPage } from '../src/renderer/src/tape-ui-routing.ts'

assert.equal(keypadButtonKeepsNativeKey('Enter', true), false, 'Enter on calculator key commits the buffer')
assert.equal(keypadButtonKeepsNativeKey(' ', true), true, 'Space can press a calculator button')
assert.equal(keypadButtonKeepsNativeKey('Enter', false), true, 'Enter activates picker and other action buttons')
assert.equal(keypadButtonKeepsNativeKey(' ', false), true, 'Space activates picker and other action buttons')
assert.equal(keypadButtonKeepsNativeKey('5', true), false, 'digit keys still reach the tape after keypad click')

assert.equal(printedOperandMatchesOp('+', true), false, 'printed negative cannot add positively')
assert.equal(printedOperandMatchesOp('-', true), true, 'printed negative can be deducted')
assert.equal(printedOperandMatchesOp('-', false), true, 'unsigned printed amount can be deducted')
assert.equal(printedOperandMatchesOp('×', true), false, 'negative multiplication needs explicit handling')

const source = { page: 'february', rect: [0.1, 0.2, 0.3, 0.4] }
assert.equal(sourceHighlightForPage(source, 'february'), source, 'same-page scroll keeps highlight')
assert.equal(sourceHighlightForPage(source, 'summary'), null, 'other-page navigation hides old highlight')
assert.equal(sourceHighlightForPage(source, null), null, 'closed binder hides old highlight')
console.log('tape UI routing: passed')
