import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import {
  activeTapeKeyRoute, keypadButtonKeepsNativeKey, placementFieldKey, printedOperandMatchesOp, sourceHighlightForPage
} from '../src/renderer/src/tape-ui-routing.ts'

// The window-level handler used to preventDefault every plain key while a tape
// was active, Tab included, so the selected card kept focus on every Tab and
// the keypad (and its Position control) could not be reached from it.
assert.equal(activeTapeKeyRoute({ key: 'Tab' }), 'native', 'Tab moves focus natively')
assert.equal(activeTapeKeyRoute({ key: 'Tab', shiftKey: true }), 'native', 'Shift-Tab moves focus natively')
assert.equal(activeTapeKeyRoute({ key: '5' }), 'tape', 'digits still key the tape')
assert.equal(activeTapeKeyRoute({ key: 'Enter' }), 'tape', 'Enter still commits the line')
assert.equal(activeTapeKeyRoute({ key: 'Escape' }), 'tape', 'Escape still puts the tape down')
assert.equal(activeTapeKeyRoute({ key: 's', metaKey: true }), 'shortcut', 'modified keys are not the tape\'s')
assert.equal(activeTapeKeyRoute({ key: 'Tab', ctrlKey: true }), 'shortcut', 'Ctrl-Tab is not plain focus movement')
assert.equal(placementFieldKey('Enter'), 'apply', 'Enter applies the typed position')
assert.equal(placementFieldKey('Escape'), 'cancel', 'Escape cancels the typed position')
assert.equal(placementFieldKey('Tab'), 'native', 'Tab leaves the position field natively')
assert.equal(placementFieldKey('7'), 'native', 'typing stays in the field')

// The real handler must consult the route before it swallows keys, and the card
// must keep passing Tab through. Cwd is the app directory when run through npm.
const app = readFileSync(resolve(process.cwd(), 'src/renderer/src/App.tsx'), 'utf8')
const guard = app.indexOf("activeTape && activeTapeKeyRoute(e) === 'native'")
const swallow = app.indexOf('return tapeKey(e.key)')
assert.ok(guard > 0 && swallow > guard, 'App returns for Tab before the tape swallows keys')
assert.ok(!/key === 'Tab'[^\n]*(preventDefault|tapeKey)/.test(app), 'App never routes Tab into the tape')
const layer = readFileSync(resolve(process.cwd(), 'src/renderer/src/components/TapeLayer.tsx'), 'utf8')
assert.ok(/e\.key === 'Tab'\) return/.test(layer), 'the card leaves Tab unconsumed')
const keypad = readFileSync(resolve(process.cwd(), 'src/renderer/src/components/Keypad.tsx'), 'utf8')
assert.ok(keypad.includes('onPlace(expected'), 'the keypad applies placement through one move')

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
