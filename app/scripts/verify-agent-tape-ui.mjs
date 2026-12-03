import assert from 'node:assert/strict'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { Keypad } from '../src/renderer/src/components/Keypad'
import { newSession } from '../src/renderer/src/session'

const tape = {
  id: 'tp_attribution', page: 'pg_1', nx: .5, ny: .5, title: 'Review',
  entries: [{ value: 250, op: '+' }, { value: 12, op: '+', addedBy: 'agent' }]
}
const render = (item) => renderToStaticMarkup(createElement(Keypad, {
  tape: item, session: { ...newSession(), tapes: [item] }, buffer: '', pendingOp: '+',
  onKey: () => {}, onEditEntry: () => {}, onRemoveEntry: () => {}, onClose: () => {},
  onNewTape: () => {}, onSize: () => {}, onPickSource: () => {}, onJumpSource: () => {},
  onCompareStated: () => {}, onBackToTape: () => {}, sourceShowing: false
}))
const editable = render(tape)
assert.equal((editable.match(/aria-label="Added by agent"/g) ?? []).length, 1)
assert.match(editable, /1 - 1/)
assert.match(editable, /1 - 2.*AI/)
const checked = render({ ...tape, footing: { expectedCents: 26200, toleranceCents: 0 } })
assert.equal((checked.match(/aria-label="Added by agent"/g) ?? []).length, 2,
  'the edit row and footed review row both show agent origin')
console.log('Keypad row attribution: passed')
