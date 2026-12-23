import assert from 'node:assert/strict'
import path from 'node:path'
import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)
const esbuild = require('esbuild')

// Bundle the page-box grouping and the desktop print check in memory, then
// render the check with synthetic reports. No window and no engine are needed.
const root = path.resolve(import.meta.dirname, '..')
const bundle = await esbuild.build({
  stdin: {
    contents: `
      export { groupPageBoxes, pageRanges } from './src/shared/print-page-boxes'
      export { PrintPreflightWorkspace } from './src/renderer/src/components/PrintPreflightWorkspace'
      export { createElement } from 'react'
      export { renderToStaticMarkup } from 'react-dom/server'
    `,
    resolveDir: root,
    loader: 'ts'
  },
  bundle: true,
  write: false,
  platform: 'node',
  format: 'cjs',
  jsx: 'automatic',
  logLevel: 'warning'
})
const loaded = { exports: {} }
new Function('module', 'exports', 'require', bundle.outputFiles[0].text)(loaded, loaded.exports, require)
const { groupPageBoxes, pageRanges, PrintPreflightWorkspace, createElement, renderToStaticMarkup } = loaded.exports

const LETTER = [0, 0, 612, 792]
function page(pageNumber, { boxes = {}, rotate = 0, userUnit = 1 } = {}) {
  return {
    pageIndex: pageNumber - 1,
    pageNumber,
    boxes: { mediaBox: LETTER, cropBox: LETTER, trimBox: null, bleedBox: null, artBox: null, ...boxes },
    rotate,
    userUnit,
    displaySizePt: [612, 792],
    fonts: [],
    colorSpaces: [],
    imageCount: 0,
    hasTransparency: false,
    hasTextOps: false,
    hasPathOps: false,
    clipOpCount: 0,
    clippingRisks: []
  }
}
function markup(pages) {
  const report = {
    source_sha256: '0'.repeat(64), pageCount: pages.length, mixedPageSizes: false, distinctSizesPt: [],
    colorSpaces: [], outputIntents: [], totalFonts: 0, unembeddedFonts: 0, errorCount: 0, warningCount: 0,
    vectorReady: true, pages, findings: []
  }
  return renderToStaticMarkup(createElement(PrintPreflightWorkspace, { report, onClose: () => {} }))
}

assert.equal(pageRanges([1, 2, 3, 5, 7, 8]), '1-3, 5, 7-8')

// 200 identical pages are one group with nothing to point out.
const same = Array.from({ length: 200 }, (_, index) => page(index + 1))
const one = groupPageBoxes(same)
assert.equal(one.length, 1)
assert.equal(one[0].pages, '1-200')
assert.deepEqual(one[0].differs, [])
assert.deepEqual(one[0].boxes.map((box) => box.text),
  ['8.50 × 11.00 in', '8.50 × 11.00 in', 'Not set', 'Not set', 'Not set'])
assert.match(markup(same), /All 200 pages have the same page boxes and rotation\./)

// A trim box, a rotated page, a shifted crop box and a large-unit page each stand apart.
const mixed = [
  page(1), page(2),
  page(3, { boxes: { trimBox: [9, 9, 603, 783] } }),
  page(4, { rotate: 90 }),
  page(5, { boxes: { cropBox: [36, 18, 576, 774] } }),
  page(6),
  page(7, { userUnit: 2 })
]
const groups = groupPageBoxes(mixed)
assert.deepEqual(groups.map((group) => group.pages), ['1-2, 6', '3', '4', '5', '7'])
assert.deepEqual(groups[0].differs, [])
assert.deepEqual(groups[1].differs, ['trim box'])
assert.equal(groups[1].boxes[2].text,
  '8.25 × 10.75 in, starts 0.13 in right and 0.13 in up from the media box corner')
assert.deepEqual(groups[2].differs, ['media box', 'crop box', 'rotation'])
assert.equal(groups[2].boxes[0].text, '11.00 × 8.50 in')
assert.deepEqual(groups[3].differs, ['crop box'])
assert.equal(groups[3].boxes[1].text,
  '7.50 × 10.50 in, starts 0.50 in right and 0.25 in up from the media box corner')
assert.equal(groups[4].boxes[0].text, '17.00 × 22.00 in')

// Differences under 0.01 inch are not reported as differences.
const nearly = [0, 0, 612.2, 792]
assert.equal(groupPageBoxes([page(1), page(2, { boxes: { mediaBox: nearly, cropBox: nearly } })]).length, 1)

const html = markup(mixed)
for (const expected of ['Page boxes', 'Pages 1-2, 6', 'Page 3', 'Differs from pages 1-2, 6: trim box',
  'Media box', 'Trim box', 'Not set', '8.50 × 11.00 in', 'do not show what a printer will produce']) {
  assert.ok(html.includes(expected), `print check is missing: ${expected}`)
}

console.log('print page boxes: all checks passed')
