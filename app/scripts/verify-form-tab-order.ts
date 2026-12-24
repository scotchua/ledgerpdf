import assert from 'node:assert/strict'
import { inTabOrder, type TabOrderItem } from '../src/shared/form-tab-order'
import { EMPTY_SIGNATURE_TEXT, fieldValueText } from '../src/shared/form-copy'
import { boxesOverlap, fieldBoxes, freeSpot, moveBox, overlapProblems, parseFieldList, type PlacedField } from '../src/shared/form-author-layout'
import type { FormAuthorRect } from '../src/shared/form-author'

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

// New fields land in free space until the page is full, and never on top of each other.
const gap: [number, number] = [12 / 612, 12 / 792]
const start: FormAuthorRect = [0.1, 0.1, 144 / 612, 24 / 792]
const placed: PlacedField[] = []
for (let i = 0; i < 60; i++) {
  const taken = placed.flatMap(fieldBoxes).map(box => box.rect)
  const rect = moveBox(start, freeSpot([start], taken, gap))
  assert.ok(!taken.some(other => boxesOverlap(rect, other)), `field ${i + 1} covers another field`)
  assert.ok(rect[0] >= 0 && rect[1] >= 0 && rect[0] + rect[2] <= 1 && rect[1] + rect[3] <= 1)
  placed.push({ name: `f${i}`, kind: 'text', page_index: 0, rect })
}
assert.deepEqual(overlapProblems(placed), [])
assert.deepEqual(freeSpot([start], [[0, 0, 1, 1]], gap), [0, 0], 'a full page leaves the field where it was')

// Overlaps are named; touching edges, other pages and a radio group's own outline are not overlaps.
const at = (name: string, rect: FormAuthorRect, page_index = 0): PlacedField => ({ name, kind: 'text', page_index, rect })
assert.deepEqual(overlapProblems([at('Name', [0.1, 0.1, 0.2, 0.05]), at('City', [0.2, 0.12, 0.2, 0.05])]),
  ['"Name" and "City" overlap on page 1. Move or resize one of them.'])
assert.deepEqual(overlapProblems([at('A', [0.1, 0.1, 0.2, 0.05]), at('B', [0.3, 0.1, 0.2, 0.05]),
  at('C', [0.1, 0.1, 0.2, 0.05], 1)]), [])
const radio: PlacedField = { name: 'Basis', kind: 'radio', page_index: 0, rect: [0.1, 0.5, 0.3, 0.03],
  options: [{ rect: [0.1, 0.5, 0.02, 0.02], page_number: 1 }, { rect: [0.2, 0.5, 0.02, 0.02], page_number: 1 }] }
assert.deepEqual(overlapProblems([radio, at('Between', [0.13, 0.5, 0.05, 0.02])]), [])
assert.match(overlapProblems([radio, at('On', [0.19, 0.5, 0.05, 0.02])])[0], /"Basis" and "On" overlap on page 1/)

assert.deepEqual(parseFieldList('Revenue, Other income,'), ['Revenue', 'Other income'])
assert.deepEqual(parseFieldList(' , '), [])

console.log('form tab order and layout: all checks passed')
