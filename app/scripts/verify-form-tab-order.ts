import assert from 'node:assert/strict'
import { inTabOrder, type TabOrderItem } from '../src/shared/form-tab-order'
import { EMPTY_SIGNATURE_TEXT, fieldValueText } from '../src/shared/form-copy'

type Item = TabOrderItem & { name: string }
const item = (name: string, x: number, y: number, page_index = 0, tab_index?: number): Item =>
  ({ name, page_index, rect: [x, y, 0.25, 0.05], ...(tab_index === undefined ? {} : { tab_index }) })
const names = (rows: Item[]): string[] => rows.map(row => row.name)

// Created signature first and page two first; the author's numbers decide, page by page.
const reordered = [item('doubled_revenue', 0.1, 0.4, 1, 3), item('preparer_sig', 0.1, 0.8, 0, 1),
  item('reviewed', 0.1, 0.2, 1, 2), item('filing_status', 0.1, 0.1, 0, 0)]
assert.deepEqual(names(inTabOrder(reordered, 'explicit')),
  ['filing_status', 'preparer_sig', 'reviewed', 'doubled_revenue'])
assert.equal(reordered[0].name, 'doubled_revenue', 'the plan itself is not reordered')

// Two columns, with one right-hand field a little lower than its row neighbour.
const columns = [item('bottom_right', 0.6, 0.5), item('top_right', 0.6, 0.205),
  item('bottom_left', 0.1, 0.5), item('top_left', 0.1, 0.2)]
assert.deepEqual(names(inTabOrder(columns, 'row')), ['top_left', 'top_right', 'bottom_left', 'bottom_right'])
assert.deepEqual(names(inTabOrder(columns, 'column')), ['top_left', 'bottom_left', 'top_right', 'bottom_right'])
// Without tab numbers the plan order stands.
assert.deepEqual(names(inTabOrder(columns, 'explicit')), names(columns))

assert.equal(fieldValueText('signature', ''), EMPTY_SIGNATURE_TEXT)
assert.equal(fieldValueText('text', ''), '(blank)')
assert.equal(fieldValueText('checkbox', false), 'Unchecked')
assert.equal(fieldValueText('choice', 'S', [{ value: 'S', label: 'Single' }]), 'Single (S)')

console.log('form tab order: all checks passed')
