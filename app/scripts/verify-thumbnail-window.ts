import assert from 'node:assert/strict'
import { thumbnailAt, thumbnailGeometry, thumbnailOffsets, thumbnailWindow } from '../src/renderer/src/components/thumbnail-window'
import type { BinderPage } from '../src/renderer/src/session'

const pages: BinderPage[] = Array.from({ length: 500 }, (_, index) => {
  const [w, h] = ([[612, 792], [792, 612], [400, 1000], [1000, 400], [60, 3000]] as const)[index % 5]
  return { id: `p${index}`, source: 's', index, rotate: index % 7 === 0 ? 90 : 0, w, h }
})
for (const railWidth of [150, 300, 550]) {
  const offsets = thumbnailOffsets(pages, railWidth)
  assert.equal(offsets.length, 501)
  for (let i = 0; i < pages.length; i++) {
    const geometry = thumbnailGeometry(pages[i], railWidth)
    assert.ok(geometry.sheetWidth <= 132 && geometry.sheetHeight <= 300)
    assert.ok(Math.abs(offsets[i + 1] - offsets[i] - geometry.slotHeight - 36) < 1e-8)
    assert.equal(thumbnailAt(offsets, (offsets[i] + offsets[i + 1]) / 2), i)
  }
  for (const index of [0, 1, 250, 499]) {
    const view = thumbnailWindow(offsets, offsets[index], 850)
    assert.ok(view.start <= index && index < view.end)
    assert.ok(view.end - view.start < 30, JSON.stringify(view))
    assert.ok(Math.abs(view.top + (offsets[view.end] - offsets[view.start]) + view.bottom - offsets[500]) < 1e-8)
  }
}
console.log('500 mixed-aspect thumbnail offsets and windows passed')
