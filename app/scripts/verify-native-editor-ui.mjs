/**
 * Headless UI, undo/redo stack, coordinate conversion, and ARIA markup check
 * for NativeEditorWorkspace, NativeEditorToolbar, and NativeEditorInspector.
 */
import assert from 'node:assert/strict'
import { mkdtemp, rm } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const require = createRequire(import.meta.url)
const outDir = fileURLToPath(new URL('../out', import.meta.url))
const sharedBundle = path.join(outDir, 'verify-shared-ne.cjs')
const uiBundle = path.join(outDir, 'verify-ui-ne.cjs')

try {
  await Promise.all([
    build({
      entryPoints: [fileURLToPath(new URL('../src/shared/native-editor.ts', import.meta.url))],
      bundle: true,
      platform: 'node',
      format: 'cjs',
      outfile: sharedBundle,
      logLevel: 'silent'
    }),
    build({
      entryPoints: [fileURLToPath(new URL('../src/renderer/src/components/NativeEditor/NativeEditorWorkspace.tsx', import.meta.url))],
      bundle: true,
      platform: 'node',
      format: 'cjs',
      jsx: 'automatic',
      external: ['react', 'react-dom'],
      outfile: uiBundle,
      logLevel: 'silent'
    })
  ])

  const { NativeEditorUndoStack, visualPtToScreenPx, screenPxToVisualPt } = require(sharedBundle)
  assert.equal(visualPtToScreenPx(100, 1.5), 150)
  assert.equal(screenPxToVisualPt(150, 1.5), 100)

  const stack = new NativeEditorUndoStack()
  assert.equal(stack.canUndo, false)
  stack.push({ kind: 'a' })
  stack.push({ kind: 'b' })
  assert.equal(stack.canUndo, true)
  assert.equal(stack.undo().kind, 'b')
  assert.equal(stack.canRedo, true)
  assert.equal(stack.redo().kind, 'b')

  // Minimal DOM stub for SSR check
  globalThis.document = { activeElement: null }
  const React = require('react')
  const { renderToStaticMarkup } = require('react-dom/server')
  const { NativeEditorWorkspace } = require(uiBundle)
  const html = renderToStaticMarkup(React.createElement(NativeEditorWorkspace, { onClose: () => {} }))

  assert.ok(html.includes('role="dialog"'))
  assert.ok(html.includes('aria-label="Edit PDF"'))
  assert.ok(html.includes('role="toolbar"'))
  assert.ok(html.includes('Choose PDF'))
  assert.ok(html.includes('Preview Changes'))
  assert.ok(html.includes('Save Copy'))
  assert.ok(html.includes('Liberation Sans'))
  assert.ok(html.includes('Bitstream Vera Sans'))
  assert.ok(html.includes('Accessibility'))
  console.log('verify-native-editor-ui: PASS')
} finally {
  await Promise.all([rm(sharedBundle, { force: true }), rm(uiBundle, { force: true })])
}
