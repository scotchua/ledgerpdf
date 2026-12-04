import assert from 'node:assert/strict'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  addMark, addStamp, legendMarkdown, newSession, setLegend
} from '../src/renderer/src/session'
import {
  applyStampLibraryImport, exportStampLibrary, parseStampLibrary, previewStampLibraryImport
} from '../src/shared/stamp-library'
import { StampLibraryImportPreview } from '../src/renderer/src/components/StampMenu'

let binderA = addStamp(addStamp(newSession(), 'TB'), 'GL')
binderA = setLegend(setLegend(binderA, 'TB', 'Agrees to trial balance'), 'GL', 'Agrees to general ledger')
const library = parseStampLibrary(JSON.stringify(exportStampLibrary(binderA)))

const page = 'pg_1'
const binderB = {
  ...setLegend(addStamp(newSession(), 'TB'), 'TB', 'Prior binder meaning'),
  sources: [{ id: 'src_1', path: '/synthetic/b.pdf', name: 'b.pdf', kind: 'pdf', nPages: 1, outline: [] }],
  pages: [{ id: page, source: 'src_1', index: 0, rotate: 0 }]
}
const used = addMark(binderB, { page, kind: 'text', text: 'TB', nx: 0.2, ny: 0.2, size: 20 }).session
const usedPlan = { library, preview: previewStampLibraryImport(used, library) }
assert.equal(usedPlan.preview.conflicts.length, 1)
assert.equal(usedPlan.preview.conflicts[0].inUse, true)
assert.ok(usedPlan.preview.additions.some((item) => item.stamp === 'GL'))

const render = (plan, decisions) => renderToStaticMarkup(createElement(StampLibraryImportPreview, {
  plan, decisions, busy: false, existingAssets: {}, onDecision: () => {}, onCancel: () => {}, onApply: () => {}
}))
const blocked = render(usedPlan, {})
assert.ok(blocked.includes('Prior binder meaning') && blocked.includes('Agrees to trial balance'))
assert.ok(blocked.includes('already on a page'))
assert.ok(!blocked.includes('Use library meaning'), 'an in-use stamp cannot be redefined in the UI')
assert.match(blocked, /disabled=""[^>]*>Import library/)
const accepted = render(usedPlan, { TB: 'keep-existing' })
assert.doesNotMatch(accepted, /disabled=""[^>]*>Import library/)
const noChanges = render({ library, preview: {
  additions: [], unchanged: usedPlan.preview.unchanged,
  conflicts: usedPlan.preview.conflicts,
  graphicAdditions: [], graphicUnchanged: [], graphicConflicts: []
} }, { TB: 'keep-existing' })
assert.match(noChanges, /disabled=""[^>]*>Import library/)

const imported = applyStampLibraryImport(used, library, { TB: 'keep-existing' })
assert.equal(imported.legend.TB, 'Prior binder meaning')
assert.equal(imported.legend.GL, 'Agrees to general ledger')
assert.ok(imported.stamps.includes('GL'))
const placed = addMark(imported, { page, kind: 'text', text: 'GL', nx: 0.4, ny: 0.4, size: 20 }).session
assert.ok(legendMarkdown(placed).includes('Agrees to general ledger'),
  'binder B uses the imported meaning when a legend page is built')

const unusedPlan = { library, preview: previewStampLibraryImport(binderB, library) }
assert.equal(unusedPlan.preview.conflicts[0].inUse, false)
assert.ok(render(unusedPlan, {}).includes('Use library meaning'))
assert.equal(applyStampLibraryImport(binderB, library, { TB: 'use-imported' }).legend.TB,
  'Agrees to trial balance')

console.log('stamp library UI preview, conflict choices and binder-to-binder meaning passed')
