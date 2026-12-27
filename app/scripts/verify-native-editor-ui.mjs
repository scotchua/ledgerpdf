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
      stdin: {
        contents: `
          export {
            NativeEditorWorkspace, nativeEditorChangeErrorText, queueNativeEditorOperation, isNativeEditorPreviewMismatch,
            NATIVE_EDITOR_PREVIEW_MISMATCH
          } from './NativeEditorWorkspace'
          export { NativeEditorInspector } from './NativeEditorInspector'
        `,
        resolveDir: fileURLToPath(new URL('../src/renderer/src/components/NativeEditor/', import.meta.url))
      },
      bundle: true,
      platform: 'node',
      format: 'cjs',
      jsx: 'automatic',
      external: ['react', 'react-dom'],
      outfile: uiBundle,
      logLevel: 'silent'
    })
  ])

  const {
    NativeEditorUndoStack, visualPtToScreenPx, screenPxToVisualPt, nativeEditorFontQuestion, nativeEditorFontQuestionText
  } = require(sharedBundle)
  assert.equal(visualPtToScreenPx(100, 1.5), 150)
  assert.equal(screenPxToVisualPt(150, 1.5), 100)
  assert.throws(() => screenPxToVisualPt(100, 0), RangeError)
  assert.throws(() => screenPxToVisualPt(100, Number.NaN), RangeError)

  // A font question names the characters and the font, and only for an edit a font can settle.
  const replaceOp = { kind: 'replace_paragraph', paragraphId: 'p', text: 'Total 129' }
  const refusalDetails = {
    canSubstitute: true,
    operationIndex: 0,
    substituteCandidates: ['Liberation Sans', 'Bitstream Vera Sans'],
    substitutions: [{ fontBase: 'ABCDEF+Avenir-Book', characters: ['9'], scope: 'missing' }]
  }
  const question = nativeEditorFontQuestion(refusalDetails, [replaceOp])
  assert.deepEqual(question, {
    operationIndex: 0,
    parts: [{ fontName: 'Avenir-Book', characters: ['9'], wholeText: false }],
    candidates: ['Liberation Sans', 'Bitstream Vera Sans']
  })
  assert.equal(
    nativeEditorFontQuestionText(question),
    "LedgerPDF can't add “9” in Avenir-Book, the font this text uses. " +
      'Use Liberation Sans or Bitstream Vera Sans there instead? It may look slightly different.'
  )
  const wholeText = nativeEditorFontQuestion(
    { ...refusalDetails, substitutions: [{ fontBase: 'Locked', characters: ['9', '€'], scope: 'all' }] }, [replaceOp]
  )
  const many = Array.from('абвгдежзийклмноп')
  const long = nativeEditorFontQuestion(
    { ...refusalDetails, substitutions: [{ fontBase: 'Locked', characters: many, scope: 'missing' }] }, [replaceOp]
  )
  for (const ch of many) assert.ok(nativeEditorFontQuestionText(long).includes(`“${ch}”`), 'every character is named')
  assert.match(nativeEditorFontQuestionText(wholeText), /all of that text would change font/)
  assert.match(nativeEditorFontQuestionText(wholeText), /can't add “9”, “€” in Locked/)
  for (const [details, ops] of [
    [undefined, [replaceOp]],
    [{ ...refusalDetails, canSubstitute: false }, [replaceOp]],
    [{ ...refusalDetails, substituteCandidates: [] }, [replaceOp]],
    [{ ...refusalDetails, operationIndex: 4 }, [replaceOp]],
    [refusalDetails, [{ ...replaceOp, approvedSubstitution: 'Liberation Sans' }]],
    [refusalDetails, [{ kind: 'delete_textbox', objectId: 'x' }]]
  ]) assert.equal(nativeEditorFontQuestion(details, ops), null)

  const stack = new NativeEditorUndoStack()
  assert.equal(stack.canUndo, false)
  stack.push({ kind: 'a' })
  stack.push({ kind: 'b' })
  const snapshot = stack.items
  snapshot.pop()
  assert.equal(stack.items.length, 2, 'items getter must return a defensive copy')
  assert.equal(stack.canUndo, true)
  stack.replaceAt(1, { kind: 'b', approved: true })
  stack.replaceAt(9, { kind: 'z' })
  assert.deepEqual(stack.items, [{ kind: 'a' }, { kind: 'b', approved: true }])
  assert.equal(stack.undo().kind, 'b')
  assert.equal(stack.canRedo, true)
  assert.equal(stack.redo().kind, 'b')

  // Minimal DOM stub for SSR check
  globalThis.document = { activeElement: null }
  const React = require('react')
  const { renderToStaticMarkup } = require('react-dom/server')
  const {
    NativeEditorWorkspace, NativeEditorInspector, nativeEditorChangeErrorText, queueNativeEditorOperation, isNativeEditorPreviewMismatch,
    NATIVE_EDITOR_PREVIEW_MISMATCH
  } = require(uiBundle)

  // Only the exact preview-mismatch refusal, bare or with the apply channel prefix, forces a new preview.
  const mismatchText = 'The saved PDF would not match the preview you reviewed (for example, installed fonts changed). ' +
    'Nothing was saved. Preview again, review the result, then save.'
  assert.equal(NATIVE_EDITOR_PREVIEW_MISMATCH, mismatchText)
  const applyPrefix = "Error invoking remote method 'nativeEditor:apply': Error: "
  assert.equal(isNativeEditorPreviewMismatch(new Error(mismatchText)), true)
  assert.equal(isNativeEditorPreviewMismatch(new Error(`${applyPrefix}${mismatchText}`)), true)
  for (const other of [
    `Error invoking remote method 'nativeEditor:preview': Error: ${mismatchText}`,
    `Error invoking remote method 'nativeEditor:inspect': Error: ${mismatchText}`,
    `${applyPrefix}Received: ${mismatchText}`,
    `${applyPrefix}${mismatchText} Extra detail.`,
    `Note: ${mismatchText}`,
    `${mismatchText}\n`,
    mismatchText.toLowerCase(),
    'The saved PDF would not match the preview you reviewed.',
    'Save cancelled.',
    `${applyPrefix}EACCES: permission denied, open '/tmp/out.pdf'`,
    ''
  ]) assert.equal(isNativeEditorPreviewMismatch(new Error(other)), false, other)
  assert.equal(isNativeEditorPreviewMismatch(mismatchText), false, 'not an Error')
  assert.equal(isNativeEditorPreviewMismatch(null), false)

  const first = { kind: 'replace_paragraph', paragraphId: 'other', text: 'An earlier edit' }
  const last = { kind: 'delete_textbox', objectId: 'tb' }
  const corrected = { ...replaceOp, text: 'Total 12' }
  const edits = new NativeEditorUndoStack([first, replaceOp, last])
  const declined = new WeakSet([replaceOp])
  queueNativeEditorOperation(edits, corrected, declined)
  assert.deepEqual(edits.items, [first, corrected, last])
  assert.equal(edits.undo(), last)
  assert.equal(edits.undo(), corrected)
  assert.deepEqual(edits.items, [first])
  assert.equal(edits.redo(), corrected)
  assert.equal(edits.redo(), last)
  assert.deepEqual(edits.items, [first, corrected, last])
  const next = { ...corrected, text: 'Total 21' }
  queueNativeEditorOperation(edits, next, declined)
  assert.deepEqual(edits.items, [first, corrected, last, next])

  const languageCode = 'TAGGED_LANGUAGE_CONFLICT'
  const languageExplanation = 'The paragraph was left unchanged because its language settings are mixed, invalid, or unclear.'
  const structureExplanation = 'The edit was stopped because it could change how screen readers interpret the document. The original is unchanged.'
  const conflicts = [
    ['TAGGED_ACTUAL_TEXT_CONFLICT: Marked content for the paragraph or an enclosing sequence carries /ActualText, /Alt, or /E.',
      'The paragraph was left unchanged because its screen-reader text conflicts with the edit.'],
    ['TAGGED_STRUCTURE_UNSAFE', structureExplanation],
    ['TAGGED_STRUCTURE_UNSAFE: Any detail text.', structureExplanation],
    [languageCode, languageExplanation],
    [`${languageCode}: The paragraph uses more than one marked-content language.`, languageExplanation],
    [`${languageCode}: The paragraph has an invalid marked-content language override.`, languageExplanation],
    [`${languageCode}: The paragraph's marked-content properties could not be resolved.`, languageExplanation],
    [`${languageCode}: The reflow would inherit a different marked-content language.`, languageExplanation]
  ]
  for (const [refusal, explanation] of conflicts) {
    assert.equal(nativeEditorChangeErrorText(new Error(refusal)), explanation)
    assert.equal(nativeEditorChangeErrorText(refusal), refusal)
    const otherChannel = `Error invoking remote method 'nativeEditor:inspect': Error: ${refusal}`
    assert.equal(nativeEditorChangeErrorText(new Error(otherChannel)), otherChannel)
    for (const method of ['nativeEditor:preview', 'nativeEditor:apply']) {
      const wrapped = (message) => `Error invoking remote method '${method}': Error: ${message}`
      assert.equal(nativeEditorChangeErrorText(new Error(wrapped(refusal))), explanation)
      const other = wrapped(`INVALID_OPERATIONS: Received ${refusal}`)
      assert.equal(nativeEditorChangeErrorText(new Error(other)), other)
    }
  }
  const similarCode = `${languageCode}_DETAILS: Unrecognized error.`
  assert.equal(nativeEditorChangeErrorText(new Error(similarCode)), similarCode)
  for (const similar of [
    'TAGGED_STRUCTURE_UNSAFE_DETAILS: Unrecognized error.',
    'TAGGED_STRUCTURE_UNSAFE:no space',
    'PREFIX_TAGGED_STRUCTURE_UNSAFE',
    'Received TAGGED_STRUCTURE_UNSAFE: detail'
  ]) {
    assert.equal(nativeEditorChangeErrorText(new Error(similar)), similar)
    const wrappedSimilar = `Error invoking remote method 'nativeEditor:apply': Error: ${similar}`
    assert.equal(nativeEditorChangeErrorText(new Error(wrappedSimilar)), wrappedSimilar)
  }

  const html = renderToStaticMarkup(React.createElement(NativeEditorWorkspace, { onClose: () => {} }))

  assert.ok(html.includes('role="dialog"'))
  assert.ok(html.includes('aria-label="Edit PDF"'))
  assert.ok(html.includes('role="toolbar"'))
  assert.ok(html.includes('Choose PDF'))
  assert.match(html, /use OCR copy on an eligible original before editing.*open the searchable copy in Edit PDF/)
  assert.ok(html.includes('Preview Changes'))
  assert.ok(html.includes('Save Copy'))
  assert.ok(html.includes('Liberation Sans'))
  assert.ok(html.includes('Bitstream Vera Sans'))
  assert.ok(html.includes('Accessibility'))

  const paragraph = {
    id: 'paragraph-1',
    text: 'Original paragraph text',
    alignment: 'left',
    fontBase: 'Helvetica',
    fontSizePt: 12,
    leadingPt: 14,
    lineCount: 1,
    mcids: []
  }
  const refusal = 'This paragraph uses an unsupported font.'
  const inspectorHtml = (editable, props = {}) => renderToStaticMarkup(React.createElement(NativeEditorInspector, {
    selectedCount: 1,
    selectedParagraph: { ...paragraph, editable, refusalReason: editable ? null : refusal },
    paragraphDraft: 'Edited paragraph text',
    onChangeParagraphDraft: () => {},
    allowExpand: false,
    onToggleAllowExpand: () => {},
    ...props
  }))
  const readOnlyInspector = inspectorHtml(false)
  const readOnlyTextArea = readOnlyInspector.match(/<textarea[^>]+>/)?.[0] ?? ''
  assert.match(readOnlyTextArea, /\breadonly=""/i)
  assert.doesNotMatch(readOnlyTextArea, /\bdisabled=/)
  const warningId = readOnlyTextArea.match(/aria-describedby="([^"]+)"/)?.[1]
  assert.ok(warningId, 'read-only paragraph text should reference its refusal warning')
  assert.ok(readOnlyInspector.includes(`id="${warningId}" class="ne-warning-box" role="alert">${refusal}`))
  assert.match(readOnlyInspector, /textarea[^>]*>Original paragraph text<\/textarea>/)
  assert.match(readOnlyInspector, /<input[^>]*disabled=""/)
  assert.ok(!readOnlyInspector.includes('ne-sub-font'), 'no font may be approved before an edit needs one')
  assert.match(readOnlyInspector, /<button[^>]*disabled=""[^>]*>Queue Reflow Edit/)
  assert.match(readOnlyInspector, /<button[^>]*disabled=""[^>]*>Split Paragraph/)

  const editableInspector = inspectorHtml(true)
  assert.doesNotMatch(editableInspector, /\b(?:readonly|disabled|aria-describedby)=/i)
  assert.match(editableInspector, /textarea[^>]*>Edited paragraph text<\/textarea>/)
  assert.ok(!editableInspector.includes(refusal))
  const originalDraft = { paragraphDraft: paragraph.text }
  assert.match(inspectorHtml(true, originalDraft), /<button[^>]*disabled=""[^>]*>Queue Reflow Edit/)
  assert.doesNotMatch(inspectorHtml(true, { ...originalDraft, correctingDeclinedEdit: true }),
    /<button[^>]*disabled=""[^>]*>Queue Reflow Edit/)
  console.log('verify-native-editor-ui: PASS')
} finally {
  await Promise.all([rm(sharedBundle, { force: true }), rm(uiBundle, { force: true })])
}
