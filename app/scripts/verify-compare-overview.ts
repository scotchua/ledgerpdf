import assert from 'node:assert/strict'
import { overviewCategory, overviewFlags } from '../src/renderer/src/components/compare-document-categories'
import type { CompareRangeRow } from '../src/shared/compare-pages'

const base: CompareRangeRow = { page: 0, kind: 'pair', appearanceChanged: false,
  transparencyChanged: false, geometryChanged: false, textChanged: false, textTruncated: false }
assert.equal(overviewCategory(base), 'No sampled change found')
assert.equal(overviewCategory({ ...base, textChanged: null }), 'Partial text evidence')
assert.equal(overviewCategory({ ...base, textTruncated: true }), 'Partial text evidence')
assert.equal(overviewCategory({ ...base, textChanged: null, appearanceChanged: true }), 'Change found')
assert.deepEqual(overviewFlags({ ...base, textChanged: null, appearanceChanged: true }),
  ['Native text unavailable', 'Sampled appearance changed'])
assert.equal(overviewCategory({ page: 1, kind: 'beforeOnly' }), 'Before only')
assert.equal(overviewCategory({ page: 2, kind: 'afterOnly' }), 'After only')
assert.equal(overviewCategory({ page: 3, kind: 'unavailable' }), 'Comparison unavailable')
console.log('Compare document row categories passed')
