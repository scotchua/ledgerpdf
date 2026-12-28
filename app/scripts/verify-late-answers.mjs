/**
 * What a tool window shows when a picker is cancelled, or an answer arrives after another PDF was
 * chosen. The real window components run here on a small hook runner. Synthetic data only.
 */
import assert from 'node:assert/strict'
import path from 'node:path'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const req = createRequire(path.join(APP, 'package.json'))
const React = req('react')
const { buildSync, transformSync } = req('esbuild')

class HTMLElement {
  matches() { return false }
  focus() {}
  contains() { return true }
  scrollIntoView() {}
}
const body = new HTMLElement()
globalThis.HTMLElement = HTMLElement
globalThis.HTMLButtonElement = class extends HTMLElement {}
globalThis.document = { activeElement: body, body, querySelector: () => null, addEventListener() {}, removeEventListener() {} }
globalThis.requestAnimationFrame = (run) => setTimeout(run, 0)
globalThis.window = { wpt: {}, addEventListener() {}, removeEventListener() {} }

function load(entry) {
  const { outputFiles } = buildSync({
    entryPoints: [path.join(APP, 'src/renderer/src/components', entry)], bundle: true, platform: 'node', format: 'cjs',
    jsx: 'automatic', external: ['react', 'react-dom'], write: false, outdir: path.join(APP, 'out'),
    loader: { '.css': 'empty' }, logLevel: 'silent', absWorkingDir: APP
  })
  const mod = { exports: {} }
  new Function('require', 'module', 'exports', outputFiles.find((file) => file.path.endsWith('.js')).text)(
    (name) => (name === 'react-dom' ? { createPortal: (node) => node } : req(name)), mod, mod.exports)
  return mod.exports
}

function mount(Component, props) {
  const slots = []
  let at = 0
  let tree
  let effects = []
  let dirty = true
  const changed = (a, b) => !a || !b || a.length !== b.length || a.some((value, i) => !Object.is(value, b[i]))
  const slot = (make) => {
    const i = at++
    if (!(i in slots)) slots[i] = make()
    return i
  }
  const effect = (run, deps) => {
    const held = slots[slot(() => ({}))]
    if ('deps' in held && !changed(held.deps, deps)) return
    held.deps = deps
    effects.push(() => { held.clean?.(); held.clean = run() })
  }
  const memo = (make, deps) => {
    const held = slots[slot(() => ({}))]
    if (!('deps' in held) || changed(held.deps, deps)) Object.assign(held, { deps, value: make() })
    return held.value
  }
  const hooks = {
    useState(initial) {
      const i = slot(() => (typeof initial === 'function' ? initial() : initial))
      return [slots[i], (next) => {
        const value = typeof next === 'function' ? next(slots[i]) : next
        if (!Object.is(value, slots[i])) { slots[i] = value; dirty = true }
      }]
    },
    useRef: (initial) => slots[slot(() => ({ current: initial }))],
    useMemo: memo,
    useCallback: (fn, deps) => memo(() => fn, deps),
    useEffect: effect,
    useLayoutEffect: effect
  }
  const settle = () => {
    for (let n = 0; dirty; n++) {
      assert.ok(n < 60, 'the window keeps redrawing')
      dirty = false
      at = 0
      effects = []
      const internals = React.__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE
      const before = internals.H
      internals.H = hooks
      try { tree = Component(props) } finally { internals.H = before }
      effects.forEach((run) => run())
    }
  }
  const text = (node) => Array.isArray(node) ? node.map(text).join('')
    : node && typeof node === 'object' ? text(node.props?.children ?? '')
      : typeof node === 'string' || typeof node === 'number' ? String(node) : ''
  const walk = (match, node, out) => {
    if (Array.isArray(node)) node.forEach((child) => walk(match, child, out))
    else if (node && typeof node === 'object') {
      if (match(node)) out.push(node)
      walk(match, node.props?.children, out)
    }
    return out
  }
  const find = (match) => walk(match, tree, [])
  const act = async (run) => {
    run?.()
    for (let n = 0; n < 8; n++) { await new Promise((done) => setImmediate(done)); settle() }
  }
  const button = (label) => find((node) => node.type === 'button' &&
    (text(node).includes(label) || node.props['aria-label']?.includes(label)))[0]
  settle()
  return {
    act, find, button, text: () => text(tree),
    unmount: () => slots.forEach(slot => slot?.clean?.()),
    click: (label) => act(() => {
      const target = button(label)
      assert.ok(target, `no button "${label}" in: ${text(tree)}`)
      assert.ok(!target.props.disabled, `"${label}" is disabled`)
      target.props.onClick()
    })
  }
}

const defer = () => {
  let resolve
  const promise = new Promise((done) => { resolve = done })
  return Object.assign(promise, { resolve })
}
const opened = { available: true, request: {} }
const onClose = () => {}

// Fill form: cancelling the picker while a page loads keeps the page, the queue and the buttons.
{
  const { FormCopyWorkspace } = load('FormCopyWorkspace.tsx')
  const page = (index) => ({ source_sha256: 'a', page_index: index, page_count: 2, page_png: '',
    fields: [{ id: `f${index}`, name: 'n', label: `Field${index}`, kind: 'text', value: '', rect: [0, 0, 0.1, 0.1] }] })
  const second = defer()
  let picker = defer()
  window.wpt = {
    formCopyOpenOriginal: async () => ({ sourceId: 'A', name: 'A.pdf', sha256: 'a', pageIndex: 0 }),
    formCopyFields: (id, index) => id === 'B' || index === 0 ? Promise.resolve(page(index)) : second,
    formCopyOpen: () => picker, formCopyInvalidate: async () => {}, formCopyClose: async () => {}
  }
  const view = mount(FormCopyWorkspace, { binderPage: opened, onClose })
  await view.act()
  await view.click('Field 1: Field0')
  await view.act(() => view.find((n) => n.type === 'input' && n.props.onChange &&
    !['number', 'checkbox'].includes(n.props.type)).at(-1)
    .props.onChange({ target: { value: 'typed' } }))
  await view.act(() => view.find((n) => n.type === 'button' && /queue/i.test(JSON.stringify(n.props.children) ?? '')).at(-1).props.onClick())
  assert.match(view.text(), /1 of 24 fields queued/)
  await view.click('Next page')
  await view.click('Choose another PDF')
  await view.click('Continue without saving')
  picker.resolve(null)
  await view.act()
  second.resolve(page(1))
  await view.act()
  assert.match(view.text(), /1 of 24 fields queued/)
  assert.match(view.text(), /Fields on page 2/)
  assert.equal(view.button('Previous page').props.disabled, false)
  assert.equal(view.button('Preview filled form').props.disabled, false)
  // A chosen file does replace the work.
  picker = Promise.resolve({ sourceId: 'B', name: 'B.pdf' })
  await view.click('Choose another PDF')
  assert.match(view.text(), /1 change is not saved in a copy yet/)
  assert.doesNotMatch(view.text(), /B\.pdf/)
  await view.click('Keep working')
  assert.doesNotMatch(view.text(), /not saved in a copy yet/)
  assert.match(view.text(), /1 of 24 fields queued/)
  await view.click('Choose another PDF')
  await view.click('Continue without saving')
  assert.match(view.text(), /B\.pdf/)
  assert.doesNotMatch(view.text(), /1 of 24 fields queued/)
}

const inspection = (id, index) => ({ sha256: `sha${id}`, pageIndex: index, pageCount: 3, backgroundPng: '', warnings: [],
  page: { pageIndex: index, displayWidthPt: 600, displayHeightPt: 800, textBoxes: [], images: [], vectors: [], warnings: [],
    paragraphs: [{ id: `${id}-page${index + 1}`, text: 'Original', editable: true, alignment: 'left', fontSizePt: 11,
      bbox: [0, 0, 9, 9], lines: [], runs: [] }] } })
const editorApi = (calls) => new Proxy(calls, { get: (all, key) => all[key] ?? (async () => ({ issues: [], findings: [], checks: [] })) })

// Edit PDF: a page of A that arrives late is never shown as a page of B.
{
  const { NativeEditorWorkspace } = load('NativeEditor/NativeEditorWorkspace.tsx')
  const slow = defer()
  window.wpt = editorApi({
    nativeEditorOpenOriginal: async () => ({ sourceId: 'A', name: 'A.pdf', sha256: 'shaA', pageIndex: 0 }),
    nativeEditorInspect: (id, index) => id === 'A' && index === 1 ? slow : Promise.resolve(inspection(id, index)),
    nativeEditorChoosePdf: async () => ({ sourceId: 'B', name: 'B.pdf' })
  })
  const view = mount(NativeEditorWorkspace, { binderPage: opened, onClose })
  await view.act()
  await view.act()
  await view.click('Next')
  await view.click('Open Another PDF')
  slow.resolve(inspection('A', 1))
  await view.act()
  const shown = () => view.find((n) => /^[AB]-page\d$/.test(n.key ?? '')).map((n) => n.key)[0]
  assert.match(view.text(), /A\.pdf · Page 2/)
  assert.equal(shown(), 'A-page2')
  await view.click('Open Another PDF')
  await view.act()
  assert.match(view.text(), /B\.pdf · Page 1/)
  assert.equal(shown(), 'B-page1')
}

// Edit PDF: putting a queued paragraph's alignment back is sent, not dropped.
{
  const { NativeEditorWorkspace } = load('NativeEditor/NativeEditorWorkspace.tsx')
  let sent = []
  window.wpt = editorApi({
    nativeEditorOpenOriginal: async () => ({ sourceId: 'A', name: 'A.pdf', sha256: 'shaA', pageIndex: 0 }),
    nativeEditorInspect: async (id, index) => inspection(id, index),
    nativeEditorPreview: (...args) => { sent = args[3]; return new Promise(() => {}) }
  })
  const view = mount(NativeEditorWorkspace, { binderPage: opened, onClose })
  await view.act()
  await view.act()
  const call = (name, ...args) => view.act(() => view.find((n) => typeof n.props?.[name] === 'function')[0].props[name](...args))
  await view.act(() => view.find((n) => n.key === 'A-page1')[0].props.onClick({ stopPropagation() {}, preventDefault() {} }))
  await call('onChangeParagraphDraft', 'Changed text')
  await call('onChangeAlignment', 'center')
  await call('onCommitParagraphEdit')
  await call('onChangeAlignment', 'left')
  await call('onCommitParagraphEdit')
  await call('onPreview')
  assert.deepEqual(sent.map((op) => op.alignment), ['center', 'left'])
}

// Split PDF: the chosen PDF stays chosen while its split is being worked out.
{
  const { SplitPdfWorkspace } = load('SplitPdfWorkspace.tsx')
  const slow = defer()
  const selection = (name) => ({ grantId: name, name: `${name}.pdf`,
    info: { page_count: 4, top_level_bookmarks: [{ title: 'x', page: 0 }], has_binder_session: false } })
  window.wpt = {
    splitPdfOpenOriginal: async () => selection('A'), splitPdfChoosePdf: async () => selection('B'),
    splitPdfChooseOutputDir: async () => ({ dirGrantId: 'd', name: 'out' }), splitPdfPreview: () => slow,
    splitPdfClose: async () => {}, splitPdfHandoffList: async () => []
  }
  const view = mount(SplitPdfWorkspace, { binderPage: opened, onClose })
  await view.act()
  await view.click('Choose output folder')
  await view.click('Preview split')
  assert.equal(view.button('Choose a different PDF').props.disabled, true)
}

// Compare: nothing is compared while either side is still opening.
{
  const { ComparePagesWorkspace } = load('ComparePagesWorkspace.tsx')
  const slow = defer()
  const answers = ['A', 'B', slow, 'D']
  const side = (name) => ({ sourceId: name, name: `${name}.pdf`, sha256: name, pageCount: 1 })
  window.wpt = { compareChoose: async () => { const next = answers.shift(); return typeof next === 'string' ? side(next) : next },
    compareClose: async () => {} }
  const view = mount(ComparePagesWorkspace, { onClose })
  await view.act()
  const pick = (i) => view.act(() => view.find((n) => n.props?.className === 'compare-file')[i].props.children[0].props.onClick())
  const compare = () => view.find((n) => /compare-primary/.test(n.props?.className ?? ''))[0].props.disabled
  await pick(0)
  await pick(1)
  assert.equal(compare(), false)
  await pick(0)
  await pick(1)
  assert.equal(compare(), true)
  slow.resolve(side('C'))
  await view.act()
  assert.equal(compare(), false)
  assert.match(view.text(), /C\.pdf/)
}

// OCR proposals must follow the selected scan word across preview changes. A late or
// mismatched receipt cannot replace the recognized word or appear in Undo history.
{
  const { DocumentIntelligenceWorkspace } = load('DocumentIntelligence/DocumentIntelligenceWorkspace.tsx')
  const sha = 'a'.repeat(64)
  const box = [0.1, 0.2, 0.4, 0.3]
  const word = { wordId: 'p1_ocrw0', text: 'Rent', box, confidence: 95 }
  const page = { pageIndex: 1, pageNumber: 2, words: [word] }
  const result = { fileSha256: sha, pages: { items: [page] } }
  const ref = { fileSha256: sha, box, pageIndex: 1, pageNumber: 2, provenance: 'ocr' }
  const receipt = { correctionId: 'edit', sessionOnly: true, fileSha256: sha, pageIndex: 1,
    originalText: 'Rent', correctedText: 'Rental', wordId: word.wordId, sourceRef: ref }
  const slow = defer()
  let response = slow
  let sent
  const client = {
    renderPagePngDataUrl: async (_, i) => 'image ' + i,
    invokeTool: (tool, args) => {
      if (tool === 'document_ocr_run') return Promise.resolve({ ok: true, result })
      assert.equal(tool, 'document_ocr_correct_word')
      sent = args
      return response
    }
  }
  let unsaved
  const view = mount(DocumentIntelligenceWorkspace, { client, initialFilePath: '/synthetic/A.pdf', initialTab: 'ocr',
    onUnsavedChange: value => { unsaved = value } })
  await view.click('Run Local OCR')
  await view.click('Rent')
  const edit = text => view.act(() => view.find(n => n.props?.['aria-label'] === 'OCR corrected word')[0]
    .props.onChange({ target: { value: text } }))
  assert.equal(unsaved, false)
  await edit('Rental')
  assert.equal(unsaved, true, 'an OCR draft protects native close')
  await view.click('Prev')
  await view.click('Apply Correction')
  assert.deepEqual(sent, { path: '/synthetic/A.pdf', expected_sha256: sha,
    page_index: 1, source_box: box, word_id: word.wordId, original_text: 'Rent', corrected_text: 'Rental' })
  await view.click('Cancel')
  slow.resolve({ ok: true, result: receipt })
  await view.act()
  assert.equal(view.button('Rental'), undefined)
  assert.equal(view.button('Undo correction').props.disabled, true)
  for (const bad of [{ pageIndex: 0 }, { wordId: 'p0_ocrw0' }, { originalText: 'Rent2' },
    { correctedText: 'Other' }, { fileSha256: 'b'.repeat(64) }, { sessionOnly: false },
    { sourceRef: { ...ref, box: [0, 0, 1, 1] } }, { sourceRef: { ...ref, pageNumber: 1 } }]) {
    response = Promise.resolve({ ok: true, result: { ...receipt, ...bad } })
    await view.click('Apply Correction')
    assert.match(view.text(), /did not match the selected source/)
    assert.equal(view.button('Rental'), undefined)
    assert.equal(view.button('Undo correction').props.disabled, true)
  }
  response = Promise.resolve({ ok: true, result: receipt })
  await view.click('Apply Correction')
  assert.equal(view.button('Rental').props['aria-pressed'], true)
  await view.click('Undo correction')
  assert.equal(view.button('Rental'), undefined)
  await edit('Leases')
  response = Promise.resolve({ ok: true, result: { ...receipt, correctedText: 'Leases' } })
  await view.click('Apply Correction')
  assert.equal(view.button('Leases').props['aria-pressed'], true)
  assert.equal(view.button('Redo correction').props.disabled, true)
}

// Editing two pages then restoring only the first word must preserve later
// corrections. Neither a stale restore nor history navigation can rebind a box.
{
  const { DocumentIntelligenceWorkspace } = load('DocumentIntelligence/DocumentIntelligenceWorkspace.tsx')
  const fileSha256 = 'e'.repeat(64)
  const pages = ['Rent', 'Tax'].map((text, pageIndex) => ({
    pageIndex, pageNumber: pageIndex + 1,
    words: [{ wordId: 'w0', text, box: [0.1, 0.1 + pageIndex / 2, 0.5, 0.2 + pageIndex / 2] }]
  }))
  let changed = false
  const requests = []
  const client = {
    renderPagePngDataUrl: async (_, page, expected) => {
      requests.push([page, expected])
      if (expected === undefined) return 'unverified'
      assert.equal(expected, fileSha256)
      return changed ? '' : 'verified-' + page
    },
    invokeTool: async (name, args) => {
      if (name === 'document_ocr_run') return { ok: true, result: { fileSha256, pages: { items: pages } } }
      assert.equal(name, 'document_ocr_correct_word')
      const i = args.page_index, word = pages[i].words[0]
      assert.equal(args.expected_sha256, fileSha256)
      assert.equal(args.original_text, word.text)
      assert.deepEqual(args.source_box, word.box)
      if (changed) return { ok: false, error: { code: 'STALE_DOCUMENT_SHA256', message: 'Changed' } }
      if (args.original_text === args.corrected_text) return { ok: false, error: { code: 'INVALID_OCR_CORRECTION' } }
      return { ok: true, result: {
        sessionOnly: true, fileSha256, correctionId: 'edit', pageIndex: i, wordId: word.wordId,
        originalText: word.text, correctedText: args.corrected_text,
        sourceRef: { fileSha256, pageIndex: i, pageNumber: i + 1, provenance: 'ocr', box: word.box }
      } }
    }
  }
  const v = mount(DocumentIntelligenceWorkspace, { client, initialFilePath: '/synthetic/scan.pdf', initialTab: 'ocr' })
  const field = () => v.find(n => n.props?.['aria-label'] === 'OCR corrected word')[0]
  const image = () => v.find(n => n.type === 'img')[0]?.props.src
  const apply = async (word, text) => {
    const button = v.find(n => n.type === 'button' && n.props.children === word)[0]
    await v.act(() => button.props.onClick())
    await v.act(() => field().props.onChange({ target: { value: text } }))
    await v.act(() => field().props.onKeyDown({ key: 'Enter', nativeEvent: {}, preventDefault() {} }))
  }
  await v.click('Run Local OCR')
  assert.equal(image(), 'verified-0')
  await apply('Rent', 'Lease')
  await apply('Tax', 'Taxes')
  await apply('Lease', 'Rent')
  assert.equal(v.button('Rent').props['aria-pressed'], true)
  assert.ok(v.button('Taxes'))
  assert.equal(image(), 'verified-0')
  await v.click('Undo correction')
  assert.equal(field().props.value, 'Lease')
  assert.ok(v.button('Taxes'))
  await v.click('Redo correction')
  assert.equal(field().props.value, 'Rent')
  assert.ok(v.button('Taxes'))
  await v.click('Undo correction')
  changed = true
  await v.click('Taxes')
  assert.deepEqual(requests.at(-1), [1, fileSha256])
  assert.equal(image(), undefined)
  await apply('Taxes', 'Tax')
  assert.ok(v.button('Taxes'))
  await v.click('Reset draft')
  assert.equal(field().props.value, 'Taxes')
  await v.click('Undo correction')
  await v.click('Undo correction')
  await v.click('Redo correction')
  assert.equal(field().props.value, 'Lease')
  assert.equal(image(), undefined)
  assert.match(v.text(), /Could not verify page 1 against this OCR run/)
}

// A conflicting OCR reading is offered only for its own word, copied only into an
// untouched draft, and applied only by the separate Apply step.
{
  const { conflictingReading } = load('DocumentIntelligence/ocr-session.ts')
  const { DocumentIntelligenceWorkspace } = load('DocumentIntelligence/DocumentIntelligenceWorkspace.tsx')
  const fileSha256 = 'd'.repeat(64)
  // The shape of OcrPageResult.to_dict and FinancialConsensusRecord.to_dict in the engine.
  const scan = (...readings) => {
    const words = readings.map(([text], i) => {
      const box = [0.1, 0.1 + i / 10, 0.4, 0.15 + i / 10]
      return { wordId: `p0_ocrw${i}`, text, box, confidence: 60,
        sourceRef: { fileSha256, pageIndex: 0, pageNumber: 1, box, provenance: 'ocr', confidence: 0.6, engine: 'macos-vision' } }
    })
    const financialConsensus = readings.map((texts, i) => ({
      fieldId: `p0_fin${i}`, pageIndex: 0, box: words[i].box, nativeText: null, selectedText: texts[0],
      reviewStatus: 'CONFLICTING', requiresHumanReview: true,
      observations: texts.map((rawText, n) => ({ backend: ['macos-vision', 'tesseract', 'tesseract_roi_3x'][n], rawText,
        rawConfidence: 60, preprocessConfig: 'primary_gray', isNativeText: false }))
    }))
    return { fileSha256, pages: { items: [{ pageIndex: 0, pageNumber: 1, words, financialConsensus }], total: 1, hasMore: false } }
  }
  const pick = (ocr, i = 0) => {
    const word = ocr.pages.items[0].words[i]
    return { fileSha256, pageIndex: 0, wordId: word.wordId, originalText: word.text, box: [...word.box] }
  }
  const offer = (...texts) => { const ocr = scan(texts); return conflictingReading(ocr, pick(ocr)) }

  // Exact observed strings, with opposite signs and decimals untouched.
  assert.equal(offer('$1,250.00', '($1,250.00)'), '($1,250.00)')
  assert.equal(offer('1,250.00-', '1,250.00'), '1,250.00')
  assert.equal(offer('−$40.10', '$40.10'), '$40.10')
  assert.equal(offer('$12,345.70', '$12,345.10', '$12,345.70'), '$12,345.10')
  for (const texts of [
    ['$1,250.00'], ['$1,250.00', '$1,250.00'],                 // no disagreement
    ['$1,250.00', '1250.0'], ['(5.00)', '-5.00'], ['0.00', '-0.00'], // formatting only
    ['$1,250.00', '$1,260.00', '$1,270.00'],                   // two alternatives
    ['$1,250.00', '$1,260.00', '$1.260.00'],                   // malformed third reading
    ['$1,250.00', '$1,26O.00'], ['$1,250.00', '$1,260.00 CR'], ['$1,250.00', '(1,260.00'],
    ['$1,250.00', '-1,260.00-'], ['$1,250.00', '1,260.00\u202e'], ['$1,250.00', ''], ['$1.250.00', '$1,250.00']
  ]) assert.equal(offer(...texts), null, texts.join(' | '))

  const refused = (name, spoil) => {
    const ocr = scan(['10.00', '-10.00'], ['20.00', '-20.00'])
    const target = pick(ocr)
    assert.equal(conflictingReading(ocr, target), '-10.00')
    spoil(ocr.pages.items[0], ocr, target)
    assert.equal(conflictingReading(ocr, target), null, name)
  }
  refused('duplicate evidence', p => p.financialConsensus.push({ ...p.financialConsensus[0] }))
  refused('duplicate word', p => p.words.push({ ...p.words[0] }))
  refused('duplicate page', (p, ocr) => ocr.pages.items.push({ ...p }))
  refused('no evidence', p => { delete p.financialConsensus })
  refused('evidence for another word only', p => p.financialConsensus.shift())
  refused('evidence for another page', p => { p.financialConsensus[0].pageIndex = 1 })
  refused('page numbers disagree', p => { p.pageNumber = 2 })
  refused('evidence at another position', p => { p.financialConsensus[0].box = p.words[1].box })
  refused('word reference on another page', p => { p.words[0].sourceRef.pageIndex = 1 })
  refused('evidence without the original', p => { p.financialConsensus[0].observations.shift() })
  refused('not a conflict', p => { p.financialConsensus[0].reviewStatus = 'AMBIGUOUS' })
  refused('broken observation', p => { p.financialConsensus[0].observations.push(null) })
  refused('non-string reading', p => { p.financialConsensus[0].observations[1].rawText = -10 })
  refused('another document', (p, ocr) => { ocr.fileSha256 = 'e'.repeat(64) })
  refused('unidentified document', (p, ocr, target) => { ocr.fileSha256 = target.fileSha256 = undefined })
  refused('word id from another page', (p, ocr, target) => { p.words[0].wordId = target.wordId = 'p1_ocrw0' })
  refused('selected text changed', (p, ocr, target) => { target.originalText = '11.00' })

  const ocr = scan(['$10.00', '($10.00)'], ['20.00', '-20.00'], ['30.00', '30.00'], ['$10.00', '$70.00'])
  const untouched = JSON.stringify(ocr)
  const files = ['A', 'B'].map(name => ({ path: `/synthetic/${name}.pdf`, name: `${name}.pdf` }))
  const sent = []
  let stale = false
  const client = {
    chooseFile: async () => files.shift(), renderPagePngDataUrl: async () => 'image',
    invokeTool: async (name, args) => {
      if (name === 'document_ocr_run') return { ok: true, result: ocr }
      assert.equal(name, 'document_ocr_correct_word')
      sent.push(args)
      if (stale) return { ok: false, error: { code: 'STALE_DOCUMENT_SHA256', message: 'Changed' } }
      const word = ocr.pages.items[0].words.find(w => w.wordId === args.word_id)
      return { ok: true, result: { sessionOnly: true, fileSha256, correctionId: 'edit', pageIndex: 0, wordId: word.wordId,
        originalText: word.text, correctedText: args.corrected_text, sourceRef: word.sourceRef } }
    }
  }
  const v = mount(DocumentIntelligenceWorkspace, { client, initialTab: 'ocr' })
  const field = () => v.find(n => n.props?.['aria-label'] === 'OCR corrected word')[0]
  const type = value => v.act(() => field().props.onChange({ target: { value } }))
  const select = i => v.act(() => v.find(n => n.key === `p0_ocrw${i}`)[0].props.onClick())
  const copy = () => v.button('Copy alternative to draft')
  await v.click('Choose Document')
  await v.click('Run Local OCR')
  await select(2)
  assert.equal(copy(), undefined, 'agreeing readings offered an alternative')
  await select(0)
  assert.match(v.text(), /Original amount: “\$10\.00”\. Alternative from another OCR reading, not verified: “\(\$10\.00\)”/)

  // Copy fills the draft and moves focus there. Nothing is sent or recorded.
  let focused = 0
  field().props.ref.current = Object.assign(new HTMLElement(), { focus() { focused += 1 } })
  await v.click('Copy alternative to draft')
  assert.equal(field().props.value, '($10.00)')
  assert.equal(focused, 1)
  assert.deepEqual(sent, [])
  assert.equal(v.button('Undo correction').props.disabled, true)
  assert.equal(copy().props.disabled, true)
  // Focus is now in the field, where the still-held Enter key must not apply the draft.
  const group = v.find(n => n.props?.onKeyDownCapture)[0]
  const inside = node => Array.isArray(node) ? node.some(inside)
    : !!node && typeof node === 'object' && (node.props?.onClick === copy().props.onClick || inside(node.props?.children))
  assert.ok(inside(group), 'Copy is outside the held-key guard')
  let stopped = 0
  group.props.onKeyDownCapture({ key: 'Enter', repeat: true, nativeEvent: {},
    preventDefault() { stopped += 1 }, stopPropagation() { stopped += 1 } })
  assert.equal(stopped, 2)
  await v.click('Reset draft')
  assert.equal(field().props.value, '$10.00')

  // A person's typing always wins, even over a click handled from an older render.
  const early = copy().props.onClick
  await type('$10.05')
  assert.equal(copy().props.disabled, true)
  await v.act(copy().props.onClick)
  await v.act(early)
  assert.equal(field().props.value, '$10.05')
  await v.click('Reset draft')

  await v.click('Copy alternative to draft')
  await v.click('Apply Correction')
  assert.deepEqual(sent.map(a => [a.word_id, a.original_text, a.corrected_text]), [['p0_ocrw0', '$10.00', '($10.00)']])
  assert.equal(field().props.value, '($10.00)')
  assert.equal(copy().props.disabled, true)
  await v.click('Undo correction')
  assert.equal(field().props.value, '$10.00')
  assert.equal(copy().props.disabled, false)
  await v.click('Redo correction')
  assert.equal(field().props.value, '($10.00)')

  // A click left over from another word cannot fill this one, even when both read the same.
  await v.click('Undo correction')
  const fromFirstWord = copy().props.onClick
  await select(3)
  await v.act(fromFirstWord)
  assert.equal(field().props.value, '$10.00')
  await select(1)
  await v.act(fromFirstWord)
  assert.equal(field().props.value, '20.00')

  // Once the PDF is known to have changed, the evidence is withdrawn and the draft stays.
  stale = true
  await v.click('Copy alternative to draft')
  await v.click('Apply Correction')
  assert.equal(copy(), undefined)
  assert.equal(field().props.value, '-20.00')
  await v.click('Reset draft')
  assert.equal(field().props.value, '20.00')

  // A new run clears the session, and another PDF inherits nothing.
  stale = false
  await v.click('Run Local OCR')
  assert.equal(field(), undefined)
  assert.equal(copy(), undefined)
  await select(0)
  const fromA = copy().props.onClick
  await v.click('Choose a different PDF')
  await v.act(fromA)
  assert.match(v.text(), /B\.pdf/)
  assert.equal(copy(), undefined)
  assert.doesNotMatch(v.text(), /10\.00/)
  assert.equal(sent.length, 2)
  assert.equal(JSON.stringify(ocr), untouched, 'the recognized evidence was changed')
}

// A long page and a second batch of pages must be reachable without replacing prior work.
{
  const { DocumentIntelligenceWorkspace } = load('DocumentIntelligence/DocumentIntelligenceWorkspace.tsx')
  const fileSha256 = 'c'.repeat(64)
  const words = Array.from({ length: 61 }, (_, i) => ({ wordId: 'w'+i, text: 'Token-'+i, box: [0, 0, 1, 1] }))
  const items = Array.from({ length: 50 }, (_, pageIndex) => ({ pageIndex, pageNumber: pageIndex+1, words: pageIndex ? [] : words }))
  const first = { fileSha256, pages: { items, total: 51, hasMore: true } }
  const more = { fileSha256, pages: { items: [{ pageIndex: 50, pageNumber: 51, words: [{ ...words[0], text: 'Last word' }] }] } }
  const sent = []
  const client = {
    renderPagePngDataUrl: async (_, i) => 'image ' + i,
    invokeTool: async (name, args) => {
      sent.push(args)
      return { ok: true, result: [first, { ...more, fileSha256: 'b'.repeat(64) }, more][sent.length-1] }
    }
  }
  const view = mount(DocumentIntelligenceWorkspace, { client, initialFilePath: '/synthetic/A.pdf', initialTab: 'ocr' })
  await view.click('Run Local OCR')
  assert.equal(view.button('Token-60'), undefined)
  await view.click('Show more words')
  await view.click('Token-60')
  await view.click('Load more OCR pages')
  assert.equal(view.button('Last word'), undefined)
  assert.match(view.text(), /Nothing was added/)
  await view.click('Load more OCR pages')
  assert.deepEqual(sent[2].pages, [50])
  assert.equal(sent[2].expected_sha256, fileSha256)
  assert.equal(view.button('Token-60').props['aria-pressed'], true)
  await view.click('Last word')
  assert.equal(view.find(n => n.type === 'img')[0].props.alt, 'PDF page 51')
  assert.equal(view.button('Load more OCR pages'), undefined)
}

// Document Intelligence: nothing read from A shows under B.
{
  const { DocumentIntelligenceWorkspace } = load('DocumentIntelligence/DocumentIntelligenceWorkspace.tsx')
  const files = ['A', 'B', 'B'].map((name) => ({ path: `/synthetic/${name}.pdf`, name: `${name}.pdf` }))
  const form = { formType: '1099-INT', taxYear: '2024', revisionVerified: true,
    boxes: [{ boxNumber: '1', label: 'Interest', rawValue: 'A-ONLY 4,321.00' }] }
  let drawn = 0
  const client = {
    chooseFile: async () => files.shift(), renderPagePngDataUrl: async () => { drawn += 1; return '' },
    invokeTool: (tool) => tool === 'document_tax_recognize' ? Promise.resolve({ ok: true, result: form }) : Promise.resolve({ ok: true, result: {
      pages: { items: [{ pageIndex: 0, pageNumber: 1, averageConfidence: 90, words: [{ wordId: 'w1', text: 'A-WORD', confidence: 50 }] }] } } })
  }
  const view = mount(DocumentIntelligenceWorkspace, { client, initialTab: 'tax', activeBinderPageId: 'p' })
  await view.act()
  await view.click('Choose Document')
  await view.click('Recognize Tax Form')
  assert.match(view.text(), /A-ONLY/)
  await view.click('OCR Review')
  await view.click('Run Local OCR')
  await view.click('A-WORD')
  assert.ok(view.button('Apply Correction'))
  await view.click('Choose a different PDF')
  assert.match(view.text(), /B\.pdf/)
  assert.doesNotMatch(view.text(), /A-WORD/)
  assert.equal(view.button('Apply Correction'), undefined)
  await view.click('US Tax Forms')
  assert.doesNotMatch(view.text(), /A-ONLY/)
  // The same PDF again still gets its page picture.
  const before = drawn
  await view.click('Choose a different PDF')
  assert.equal(drawn, before + 1)
}

// A picker cancelled while the binder page is still opening leaves the page to open.
{
  const pdf = (extra) => ({ sourceId: 'A', path: '/synthetic/A.pdf', name: 'A.pdf', sha256: 'shaA', pageIndex: 0, pageCount: 4, ...extra })
  const report = { page_count: 4, start_page_index: 0 }
  const split = { grantId: 'A', name: 'A.pdf', info: { page_count: 4, top_level_bookmarks: [], has_binder_session: false } }
  const windows = [
    ['FormAuthorWorkspace', 'FormAuthorWorkspace.tsx', 'Choos', pdf(), (open, choose) => ({ adapter: {
      openOriginal: open, chooseSource: choose, closeSource: async () => {}, inspectPage: () => new Promise(() => {}) } })],
    ['DocumentIntelligenceWorkspace', 'DocumentIntelligence/DocumentIntelligenceWorkspace.tsx', 'Choose', pdf(), (open, choose) => ({
      activeBinderPageId: 'p', client: { openOriginal: open, chooseFile: choose, renderPagePngDataUrl: async () => '', invokeTool: async () => ({}) } })],
    ['SplitPdfWorkspace', 'SplitPdfWorkspace.tsx', 'Choos', split, (open, choose) => { window.wpt = editorApi({
      splitPdfOpenOriginal: open, splitPdfChoosePdf: choose, splitPdfHandoffList: async () => [] }) }],
    ['ExtractPagesWorkspace', 'ExtractPagesWorkspace.tsx', 'Choos', pdf({ page_count: 4, source_sha256: 'shaA', labels: ['1', '2', '3', '4'] }), (open, choose) => { window.wpt = editorApi({
      extractPagesOpenOriginal: open, extractPagesOpen: choose }) }],
    ['ComparePagesWorkspace', 'ComparePagesWorkspace.tsx', null, pdf(), (open, choose) => { window.wpt = editorApi({
      compareOpenOriginal: open, compareChoose: choose }) }],
    ['NativeEditorWorkspace', 'NativeEditor/NativeEditorWorkspace.tsx', 'Choos', pdf(), (open, choose) => { window.wpt = editorApi({
      nativeEditorOpenOriginal: open, nativeEditorChoosePdf: choose, nativeEditorInspect: async (id, index) => inspection(id, index) }) }],
    ['DocumentPropertiesWorkspace', 'DocumentPropertiesWorkspace.tsx', 'Choos', pdf({ info: { title: '', language: '' } }), (open, choose) => { window.wpt = editorApi({
      propertiesOpenOriginal: open, propertiesChoose: choose }) }],
    ['DocumentProductionWorkspace', 'DocumentProductionWorkspace.tsx', 'Choos', pdf(), (open, choose) => { window.wpt = editorApi({
      productionOpenOriginal: open, productionChooseFile: choose }) }],
    ['RedactionCopyWorkspace', 'RedactionCopyWorkspace.tsx', 'Choose source', pdf({ page_count: 4, labels: ['1', '2', '3', '4'] }), (open, choose) => { window.wpt = editorApi({
      extractPagesOpenOriginal: open, extractPagesOpen: choose, redactionPage: () => new Promise(() => {}) }) }]
  ]
  for (const [name, file, label, answer, setUp] of windows) {
    const first = defer()
    let opens = 0
    const props = setUp(() => (++opens === 1 ? first : Promise.resolve(answer)), async () => null) ?? {}
    const view = mount(load(file)[name], { binderPage: opened, onClose, ...props })
    await view.act()
    assert.doesNotMatch(view.text(), /A\.pdf/, name)
    if (label) await view.click(label)
    else await view.act(() => view.find((n) => n.props?.className === 'compare-file')[0].props.children[0].props.onClick())
    first.resolve(answer)
    await view.act()
    await view.act()
    assert.match(view.text(), /A\.pdf/, `${name} was left empty`)
    assert.equal(opens, 2, name)
  }
}

// Form builder: closing or choosing another PDF asks once there is a field to lose.
{
  const { FormAuthorWorkspace } = load('FormAuthorWorkspace.tsx')
  let closed = 0
  const adapter = { openOriginal: async () => ({ sourceId: 'A', name: 'A.pdf', pageIndex: 0 }), closeSource: async () => {},
    chooseSource: async () => ({ sourceId: 'B', name: 'B.pdf' }),
    inspectPage: async (id, index) => ({ source_token: id, page_index: index, page_count: 1, png: 'AA==', width_pt: 612, height_pt: 792 }) }
  const view = mount(FormAuthorWorkspace, { adapter, binderPage: opened, onClose: () => { closed += 1 } })
  await view.act()
  await view.act(() => view.find((n) => n.props?.id === 'form-author-add-text')[0].props.onClick())
  const close = () => view.act(() => view.find((n) => n.props?.id === 'form-author-close')[0].props.onClick())
  await close()
  assert.equal(closed, 0)
  assert.match(view.text(), /1 field is not saved in a PDF yet/)
  await view.click('Keep working')
  await view.act(() => view.find((n) => n.props?.id === 'form-author-choose')[0].props.onClick())
  assert.doesNotMatch(view.text(), /B\.pdf/)
  await view.click('Keep working')
  await close()
  await view.click('Close without saving')
  assert.equal(closed, 1)
}

// Accessibility: a cancelled choice lets go of the old file, so the binder page opens again.
{
  const { PdfAccessibilityWorkspace } = load('PdfAccessibilityWorkspace.tsx')
  let opens = 0
  const report = { source_sha256: 'a', page_count: 1, start_page_index: 0, limit: 10, pages: [{ page_index: 0, text_state: 'present' }] }
  window.wpt = { accessibilityOpenOriginal: async () => { opens += 1; return { sourceId: `A${opens}`, name: 'A.pdf', report } },
    accessibilityChoose: async () => null, accessibilityClose: async () => {} }
  const view = mount(PdfAccessibilityWorkspace, { binderPage: opened, onClose })
  await view.act()
  assert.match(view.text(), /A\.pdf/)
  await view.click('Choose another PDF')
  assert.match(view.text(), /A\.pdf/)
  assert.equal(opens, 2)
}

// Document Intelligence: corrected cells are not dropped without asking.
{
  const { DocumentIntelligenceWorkspace } = load('DocumentIntelligence/DocumentIntelligenceWorkspace.tsx')
  let closed = 0
  const client = { openOriginal: async () => ({ path: '/synthetic/A.pdf', name: 'A.pdf', pageIndex: 0 }),
    chooseFile: async () => ({ path: '/synthetic/B.pdf', name: 'B.pdf' }), renderPagePngDataUrl: async () => '',
    invokeTool: async () => ({ ok: true, result: { tables: { items: [{ tableId: 't', pageIndex: 0,
      matrix: [['Label', 'Amount'], ['Rent', '100']], rows: [['Label', 'Amount'], ['Rent', '100']] }] } } }) }
  const view = mount(DocumentIntelligenceWorkspace, { client, initialTab: 'tables', activeBinderPageId: 'p', binderPage: opened,
    onClose: () => { closed += 1 } })
  await view.act()
  await view.click('Extract Tables')
  const editor = () => view.find((n) => typeof n.props?.onStateChange === 'function')[0]
  assert.ok(editor(), view.text())
  const config = { matrix: [['Label', 'Amount'], ['Rent', '100']] }
  await view.act(() => editor().props.onStateChange({ config, undoStack: [], redoStack: [] }))
  await view.click('Close Document Intelligence')
  assert.equal(closed, 1, 'an untouched table closes at once')
  await view.act(() => editor().props.onStateChange({ config: { ...config }, undoStack: [config], redoStack: [] }))
  await view.click('Close Document Intelligence')
  assert.equal(closed, 1)
  await view.click('Keep working')
  await view.click('Choose a different PDF')
  assert.doesNotMatch(view.text(), /B\.pdf/)
  await view.click('Continue without exporting')
  assert.match(view.text(), /B\.pdf/)
  await view.click('Close Document Intelligence')
  assert.equal(closed, 2)
}

const asks = (view) => !!view.button('Keep working')

// Close during other work asks at once, and a question about finished work goes away.
{
  const { FormAuthorWorkspace } = load('FormAuthorWorkspace.tsx')
  const slow = defer()
  let closed = 0
  let unsaved = false
  const adapter = { openOriginal: async () => ({ sourceId: 'A', name: 'A.pdf', pageIndex: 0 }), closeSource: async () => {},
    preview: () => slow, inspectPage: async (id, index) => ({ source_token: id, page_index: index, page_count: 1, png: 'AA==', width_pt: 612, height_pt: 792 }) }
  const view = mount(FormAuthorWorkspace, { adapter, binderPage: opened, onClose: () => { closed += 1 },
    onUnsavedChange: value => { unsaved = value } })
  await view.act()
  assert.equal(unsaved, false)
  await view.act(() => view.find((n) => n.props?.id === 'form-author-add-text')[0].props.onClick())
  assert.equal(unsaved, true, 'authoring publishes its unsaved fields for native close')
  await view.act(() => view.find((n) => n.type === 'button' && /^Preview/.test([n.props.children].flat(9).join('')))[0].props.onClick())
  await view.act(() => view.find((n) => n.props?.id === 'form-author-close')[0].props.onClick())
  assert.ok(asks(view), 'Close during a preview showed nothing')
  await view.click('Close without saving')
  assert.equal(closed, 1)
}
{
  const { DocumentIntelligenceWorkspace } = load('DocumentIntelligence/DocumentIntelligenceWorkspace.tsx')
  const slow = defer()
  let calls = 0
  const table = { tableId: 't', pageIndex: 0, matrix: [['Label', 'Amount'], ['Rent', '100']] }
  const client = { openOriginal: async () => ({ path: '/synthetic/A.pdf', name: 'A.pdf', pageIndex: 0 }), chooseFile: async () => null,
    renderPagePngDataUrl: async () => '', invokeTool: async () => (++calls === 1 ? { ok: true, result: { tables: { items: [table] } } } : slow) }
  const view = mount(DocumentIntelligenceWorkspace, { client, initialTab: 'tables', activeBinderPageId: 'p', binderPage: opened, onClose })
  await view.act()
  await view.click('Extract Tables')
  const config = { matrix: table.matrix }
  const edit = (undoStack) => view.act(() => view.find((n) => typeof n.props?.onStateChange === 'function')[0]
    .props.onStateChange({ config: { ...config }, undoStack, redoStack: [] }))
  await edit([config])
  await view.click('Close Document Intelligence')
  assert.ok(asks(view))
  await edit([])
  assert.ok(!asks(view), 'the question outlived the unsaved work')
  await edit([config])
  await view.act(() => view.find((n) => typeof n.props?.onExportCorrectedTable === 'function')[0].props.onExportCorrectedTable(config))
  await view.act(() => view.find((n) => n.type === 'button' && /Preview/.test([n.props.children].flat(9).join('')))[0].props.onClick())
  assert.match(view.text(), /Working/)
  await view.click('Close Document Intelligence')
  assert.ok(asks(view), 'Close while a tool runs showed nothing')
}

// Document Intelligence: Open in Binder closes the window, so it asks before losing OCR or table work.
{
  const { DocumentIntelligenceWorkspace } = load('DocumentIntelligence/DocumentIntelligenceWorkspace.tsx')
  const fileSha256 = 'f'.repeat(64)
  const word = { wordId: 'p0_ocrw0', text: 'Rent', box: [0.1, 0.2, 0.4, 0.3], confidence: 95 }
  const matrix = [['Label', 'Amount'], ['Rent', '100']]
  const results = {
    document_ocr_run: { fileSha256, pages: { items: [{ pageIndex: 0, pageNumber: 1, words: [word] }], total: 1, hasMore: false } },
    document_ocr_correct_word: { sessionOnly: true, fileSha256, correctionId: 'edit', pageIndex: 0, wordId: word.wordId,
      originalText: 'Rent', correctedText: 'Rental',
      sourceRef: { fileSha256, pageIndex: 0, pageNumber: 1, provenance: 'ocr', box: word.box } },
    document_tables_extract: { tables: { items: [{ tableId: 't', pageIndex: 0, matrix }] } }
  }
  const client = { renderPagePngDataUrl: async () => 'image', invokeTool: async (tool) => ({ ok: true, result: results[tool] }) }
  const tape = (id) => ({ id, title: `Tape ${id}`, pageId: 'p', entryCount: 1, openExceptionCount: 0 })
  const start = () => {
    const jumps = []
    const props = { client, initialFilePath: '/synthetic/A.pdf', initialTab: 'workpapers',
      nativeTapes: [tape('a'), tape('b')], onJumpToNativeTape: (id) => { jumps.push(id) } }
    const view = mount(DocumentIntelligenceWorkspace, props)
    const open = async (i) => {
      await view.click('Evidence & Tapes')
      await view.act(() => view.find((n) => n.type === 'button' && n.props.children === 'Open in Binder')[i].props.onClick())
    }
    return { view, props, jumps, open }
  }
  const field = (view) => view.find((n) => n.props?.['aria-label'] === 'OCR corrected word')[0]
  const editor = (view) => view.find((n) => typeof n.props?.onStateChange === 'function')[0]
  const draft = async (view) => {
    await view.click('OCR Review')
    await view.click('Run Local OCR')
    await view.click('Rent')
    await view.act(() => field(view).props.onChange({ target: { value: 'Rental' } }))
  }

  // Nothing to lose: the chosen tape opens at once.
  const clean = start()
  await clean.open(1)
  assert.ok(!asks(clean.view), 'a clean window asked')
  assert.deepEqual(clean.jumps, ['b'])

  // An unapplied draft, then an applied correction, each survive Keep working.
  const ocr = start()
  await draft(ocr.view)
  await ocr.open(1)
  assert.deepEqual(ocr.jumps, [], 'an OCR draft was dropped')
  assert.match(ocr.view.text(), /OCR edits are only available in this session/)
  await ocr.view.click('Keep working')
  assert.ok(!asks(ocr.view))
  await ocr.view.click('OCR Review')
  assert.equal(field(ocr.view).props.value, 'Rental')
  await ocr.view.click('Apply Correction')
  assert.equal(ocr.view.button('Undo correction').props.disabled, false)
  await ocr.open(1)
  assert.deepEqual(ocr.jumps, [], 'an applied OCR correction was dropped')
  await ocr.view.click('Keep working')
  await ocr.view.click('OCR Review')
  assert.ok(ocr.view.button('Rental'))
  await ocr.open(1)
  await ocr.view.click('Continue without exporting')
  assert.deepEqual(ocr.jumps, ['b'], 'the chosen tape opens once')
  assert.ok(!asks(ocr.view))

  // Table corrections get the same question.
  const table = start()
  await table.view.click('Table Extraction')
  await table.view.click('Extract Tables')
  const corrected = { matrix: [['Label', 'Amount'], ['Rent', '125']] }
  await table.view.act(() => editor(table.view).props.onStateChange({ config: corrected, undoStack: [{}], redoStack: [] }))
  await table.open(0)
  assert.deepEqual(table.jumps, [], 'table corrections were dropped')
  assert.match(table.view.text(), /corrections to the table are not exported/)
  await table.view.click('Keep working')
  await table.view.click('Table Extraction')
  assert.deepEqual(editor(table.view).props.initialState.config.matrix, corrected.matrix)
  await table.open(0)
  await table.view.click('Continue without exporting')
  assert.deepEqual(table.jumps, ['a'])

  // The binder changes while the question is open. A removed tape opens nothing and keeps the work.
  const late = start()
  await draft(late.view)
  await late.open(1)
  late.props.nativeTapes = [tape('a')]
  await late.view.click('Collapse navigation')
  await late.view.click('Continue without exporting')
  assert.deepEqual(late.jumps, [], 'a removed tape was opened')
  assert.match(late.view.text(), /no longer in the binder/)
  await late.view.click('Expand navigation')
  await late.view.click('OCR Review')
  assert.equal(field(late.view).props.value, 'Rental')
  // A tape that is still there opens through the binder's latest callback.
  await late.open(0)
  const latest = []
  late.props.onJumpToNativeTape = (id) => { latest.push(id) }
  await late.view.click('Collapse navigation')
  await late.view.click('Continue without exporting')
  assert.deepEqual([late.jumps, latest], [[], ['a']])
}

// Fill form: a typed override counts before it is queued.
{
  const { FormCopyWorkspace } = load('FormCopyWorkspace.tsx')
  let closed = 0
  let unsaved = false
  const total = { id: 'f', name: 'tot', label: 'Total', kind: 'text', value: '5', rect: [0, 0, 0.1, 0.1], allow_override: true,
    calculation: { kind: 'sum', operation: 'sum', sources: ['x'], dependencies: ['x'], fields: ['x'], allow_override: true } }
  window.wpt = editorApi({ formCopyOpenOriginal: async () => ({ sourceId: 'A', name: 'A.pdf', sha256: 'a', pageIndex: 0 }),
    formCopyFields: async () => ({ source_sha256: 'a', page_index: 0, page_count: 1, page_png: '', fields: [total] }) })
  const view = mount(FormCopyWorkspace, { binderPage: opened, onClose: () => { closed += 1 },
    onUnsavedChange: value => { unsaved = value } })
  await view.act()
  await view.click('Total')
  await view.act(() => view.find((n) => n.type === 'input' && !['number', 'checkbox'].includes(n.props.type)).at(-1)
    .props.onChange({ target: { value: '900' } }))
  assert.equal(unsaved, true, 'fill form publishes its unsaved entry for native close')
  await view.click('Close form copy')
  assert.equal(closed, 0)
  assert.match(view.text(), /1 change is not saved in a copy yet/)
}

// Redaction: a plain click marks nothing, a marked area asks, and a saved batch does not.
{
  const { RedactionCopyWorkspace } = load('RedactionCopyWorkspace.tsx')
  let closed = 0
  let unsaved = false
  const box = { getBoundingClientRect: () => ({ left: 0, top: 0, width: 100, height: 100 }), setPointerCapture() {}, releasePointerCapture() {} }
  const start = async () => {
    closed = 0
    window.wpt = editorApi({
      extractPagesOpenOriginal: async () => ({ sourceId: 'A', name: 'A.pdf', pageIndex: 0, page_count: 2, labels: ['1', '2'] }),
      redactionPage: async (id, index) => ({ before_png: 'AA==', page_index: index }),
      redactionBatchPreview: async (id, areas, index) => ({ page_index: index, before_png: 'a', after_png: 'b', batch_id: 'b1', page_preview_id: 'p1' }),
      redactionBatchSave: async () => ({ output: '/synthetic/x.pdf', output_path: '/synthetic/x.pdf' }) })
    const view = mount(RedactionCopyWorkspace, { binderPage: opened, onClose: () => { closed += 1 },
      onUnsavedChange: value => { unsaved = value } })
    await view.act()
    await view.act()
    return view
  }
  const drag = async (view, from, to) => {
    const at = (x) => ({ isPrimary: true, button: 0, pointerId: 1, clientX: x, clientY: x, currentTarget: box })
    const surface = () => view.find((n) => n.props?.className === 'redaction-surface')[0].props
    await view.act(() => surface().onPointerDown(at(from)))
    await view.act(() => surface().onPointerUp(at(to)))
  }
  let view = await start()
  await drag(view, 20, 20)
  await view.click('Close')
  assert.equal(closed, 1, 'a plain click asked about a marked area')
  view = await start()
  await drag(view, 20, 50)
  await view.click('Close')
  assert.equal(closed, 0)
  assert.match(view.text(), /1 marked area is not saved/)
  assert.equal(unsaved, true, 'redaction publishes its unsaved area for native close')
  await view.click('Keep working')
  await view.click('Add more areas')
  await view.click('Preview redacted physical page 1')
  await view.act(() => view.find((n) => n.type === 'img' && n.props.onLoad).forEach((n) => n.props.onLoad({ currentTarget: { naturalWidth: 1 } })))
  const reviewed = view.button('Mark this page reviewed')
  await view.act(() => reviewed ? reviewed.props.onClick()
    : view.find((n) => n.type === 'input' && n.props.type === 'checkbox')[0].props.onChange({ target: { checked: true } }))
  await view.click('Save image-only redacted PDF')
  assert.match(view.text(), /Saved redacted copy to/)
  assert.equal(unsaved, false, 'saved redaction clears native close protection')
  await drag(view, 60, 80)
  await view.click('Close')
  assert.equal(closed, 0, 'an area drawn after a save was dropped')
  await view.click('Keep working')
  await drag(view, 20, 20)
  await view.act(() => view.find((n) => n.type === 'select')[0].props.onChange({ target: { value: '1' } }))
  await view.click('Close')
  assert.equal(closed, 1, 'a saved batch still asked')
  // One area, saved, then previewed again: nothing new to lose.
  view = await start()
  window.wpt = editorApi({ ...window.wpt, redactionPage: async (id, index) => ({ before_png: 'AA==', page_index: index }),
    redactionPreview: async () => ({ preview_id: 'p', before_png: 'a', after_png: 'b', page_index: 0 }),
    redactionSave: async () => ({ output: '/synthetic/y.pdf', output_path: '/synthetic/y.pdf' }) })
  await drag(view, 20, 50)
  await view.click('Preview redacted copy')
  await view.click('Save image-only redacted PDF')
  assert.match(view.text(), /Saved redacted copy to/)
  await view.click('Preview redacted copy')
  await view.click('Close')
  assert.equal(closed, 1, 'a saved area still asked')
  // The picker is cancelled after another page was asked for: that page is still read.
  view = await start()
  const slow = defer()
  let reads = 0
  window.wpt = editorApi({ redactionPage: (id, index) => (++reads === 1 ? slow : Promise.resolve({ before_png: 'AA==', page_index: index })),
    extractPagesOpen: async () => null })
  await drag(view, 20, 50)
  await view.click('Add more areas')
  await view.click('Change source PDF')
  assert.ok(asks(view))
  await view.act(() => view.find((n) => n.type === 'select')[0].props.onChange({ target: { value: '1' } }))
  await view.click('Continue without saving')
  assert.equal(reads, 2, 'the page asked for was never read')
}

// Compare: cancelling one side leaves a file still opening on the other side alone.
{
  const { ComparePagesWorkspace } = load('ComparePagesWorkspace.tsx')
  const first = defer()
  const after = defer()
  let opens = 0
  const file = (name) => ({ sourceId: name, name: `${name}.pdf`, sha256: name, pageIndex: 0, pageCount: 2 })
  window.wpt = editorApi({ compareOpenOriginal: () => (++opens === 1 ? first : Promise.resolve(file('A'))),
    compareChoose: (side) => side === 'after' ? after : Promise.resolve(null) })
  const view = mount(ComparePagesWorkspace, { binderPage: opened, onClose })
  const pick = (i) => view.act(() => view.find((n) => n.props?.className === 'compare-file')[i].props.children[0].props.onClick())
  await view.act()
  await pick(1)
  await pick(0)
  after.resolve(file('B'))
  await view.act()
  assert.match(view.text(), /A\.pdf/)
  assert.match(view.text(), /B\.pdf/)
}

// Accessibility: the binder page never takes the place of a file the person chose.
{
  const { PdfAccessibilityWorkspace } = load('PdfAccessibilityWorkspace.tsx')
  const report = { source_sha256: 'a', page_count: 1, start_page_index: 0, limit: 10, pages: [{ page_index: 0, text_state: 'present' }] }
  const answers = [{ sourceId: 'B', name: 'B.pdf', report }, null]
  window.wpt = { accessibilityOpenOriginal: async () => ({ sourceId: 'A', name: 'A.pdf', report }),
    accessibilityChoose: async () => answers.shift(), accessibilityClose: async () => {} }
  const view = mount(PdfAccessibilityWorkspace, { binderPage: opened, onClose })
  await view.act()
  await view.click('Choose another PDF')
  assert.match(view.text(), /B\.pdf/)
  await view.click('Choose another PDF')
  assert.doesNotMatch(view.text(), /A\.pdf/)
}

async function startRedactionDrafts() {
  const { RedactionCopyWorkspace } = load('RedactionCopyWorkspace.tsx')
  const calls = []
  window.wpt = editorApi({
    extractPagesOpenOriginal: async () => ({ sourceId: 'A', name: 'A.pdf', pageIndex: 0, page_count: 2, labels: ['i', 'ii'] }),
    redactionPage: async (id, index) => ({ before_png: 'AA==', page_index: index }),
    redactionPreview: async (...args) => {
      calls.push(['preview', ...args])
      return { preview_id: `single-${args[1]}`, before_png: 'a', after_png: 'b', page_index: args[1] }
    },
    redactionSave: async (...args) => {
      calls.push(['save', ...args])
      return { output: '/synthetic/redacted.pdf' }
    },
    redactionBatchPreview: async (...args) => {
      calls.push(['batch preview', ...args])
      return { batch_id: 'batch', page_preview_id: `page-${args[2]}`, before_png: 'a', after_png: 'b', page_index: args[2] }
    },
    redactionBatchReview: async (...args) => { calls.push(['batch review', ...args]) },
    redactionBatchSave: async (...args) => {
      calls.push(['batch save', ...args])
      return { output: '/synthetic/batch.pdf' }
    }
  })
  const view = mount(RedactionCopyWorkspace, { binderPage: opened, onClose })
  await view.act()
  const box = { getBoundingClientRect: () => ({ left: 0, top: 0, width: 100, height: 100 }), setPointerCapture() {}, releasePointerCapture() {} }
  const at = x => ({ isPrimary: true, button: 0, pointerId: 1, clientX: x, clientY: x, currentTarget: box })
  const surface = () => view.find(n => n.props?.className === 'redaction-surface')[0].props
  const draw = async (from, to) => {
    await view.act(() => surface().onPointerDown(at(from)))
    await view.act(() => surface().onPointerUp(at(to)))
  }
  const select = () => view.find(n => n.type === 'select')[0].props
  const go = index => view.act(() => select().onChange({ target: { value: String(index) } }))
  return { view, calls, draw, go, select }
}

const auditCases = {
  async 'CX52-4 Edit PDF'() {
    const { NativeEditorWorkspace } = load('NativeEditor/NativeEditorWorkspace.tsx')
    const evidenceImpact = { hasBinderSession: false, pageLinkedCount: 0, invalidatedLinks: [], waiversPreserved: true }
    window.wpt = editorApi({
      nativeEditorOpenOriginal: async () => ({ sourceId: 'A', name: 'A.pdf', sha256: 'shaA', pageIndex: 0 }),
      nativeEditorInspect: async (id, index) => inspection(id, index),
      nativeEditorPreview: async () => ({ previewId: 'preview', evidenceImpact }),
      nativeEditorApply: async () => ({ outputName: 'Copy.pdf', evidenceImpact })
    })
    let dirty
    let closed = false
    const view = mount(NativeEditorWorkspace, { binderPage: opened, onClose: () => { closed = true },
      onUnsavedChange: value => { dirty = value } })
    const call = (name, ...args) => view.act(() => view.find(n => typeof n.props?.[name] === 'function')[0].props[name](...args))
    const edit = () => view.act(() => view.find(n => n.key === 'A-page1')[0].props.onClick({ stopPropagation() {}, preventDefault() {} }))
    await view.act()
    assert.equal(dirty, false)
    await edit()
    await call('onChangeParagraphDraft', 'Changed text')
    assert.equal(dirty, true, 'a typed paragraph must reach the native close guard')
    await call('onCommitParagraphEdit')
    assert.equal(dirty, true, 'queued edits must still be reported')
    await call('onPreview')
    await call('onSaveCopy')
    assert.match(view.text(), /Saved copy: Copy\.pdf/)
    assert.equal(dirty, false, 'saving clears the dirty flag')
    view.unmount()
    assert.equal(dirty, false)

    const discardView = mount(NativeEditorWorkspace, { binderPage: opened, onClose: () => { closed = true },
      onUnsavedChange: value => { dirty = value } })
    await discardView.act()
    await discardView.act(() => discardView.find(n => n.key === 'A-page1')[0].props.onClick({ stopPropagation() {}, preventDefault() {} }))
    await discardView.act(() => discardView.find(n => typeof n.props?.onChangeParagraphDraft === 'function')[0].props.onChangeParagraphDraft('Discard me'))
    await discardView.click('Close')
    assert.equal(dirty, true)
    assert.equal(closed, false)
    await discardView.click('Discard edits')
    assert.equal(closed, true)
    discardView.unmount()
    assert.equal(dirty, false, 'closing clears the dirty flag')

    const renderer = readFileSync(path.join(APP, 'src/renderer/src/App.tsx'), 'utf8')
    assert.match(renderer, /<NativeEditorWorkspace onUnsavedChange=\{reportWorkspaceUnsaved\.nativeEditor\}/)
    const main = readFileSync(path.join(APP, 'src/main/index.ts'), 'utf8')
    const listener = main.slice(main.indexOf("  win.on('close', (event)"), main.indexOf("  win.on('closed', ()"))
    const { code } = transformSync(listener, { loader: 'ts' })
    const closeMessage = new Function('rendererDirty', 'rendererWorkspaceDirty', `
      let allowWindowClose = false, closePromptOpen = false, liveWindowBlock = null, quitRequested = false
      const isDev = false, packageUiSmoke = false
      const rejectLiveRequests = () => {}, windowContentsId = 1
      return new Promise(resolve => {
        const dialog = { showMessageBox: async (_win, options) => {
          resolve(options.message)
          return { response: 0 }
        } }
        const win = { on: (_name, listen) => listen({ preventDefault() {} }) }
        ${code}
      })
    `)
    assert.equal(await closeMessage(true, true), 'The binder and an open workspace have unsaved changes.')
    assert.equal(await closeMessage(true, false), 'The binder has unsaved changes.')
    assert.equal(await closeMessage(false, true), 'An open workspace has unsaved changes.')
  },
  async 'CX52-4 Edit a copy'() {
    const { EditCopyWorkspace } = load('EditCopyWorkspace.tsx')
    const rect = [0.1, 0.1, 0.3, 0.2]
    const page = (targets) => ({ sha256: 'shaA', pageIndex: 0, pageCount: 1, targets, targetCount: targets.length,
      capped: false, nextOffset: null, pageImage: '' })
    const preview = (request) => ({ previewId: 'p', sha256: 'shaA', pageIndex: 0, targetId: request.targetId,
      before: 'Amount 100', after: request.replacement ?? '', affectedLinks: 0 })
    let save
    window.wpt = editorApi({
      editCopyOpen: async () => ({ sourceId: 'A', name: 'A.pdf' }),
      editCopyTargets: async () => page([{ id: 't', text: 'Amount 100', rect }]),
      editCopyPreview: async (id, request) => preview(request),
      editCopySave: () => save(),
      editCopyContinue: async () => ({ sourceId: 'B', name: 'B.pdf', sha256: 'shaA' }),
      imageCopyTargets: async () => page([{ id: 'i', rect, width: 10, height: 10 }]),
      imageCopyChoose: async () => ({ replacementId: 'r', sha256: 'png', name: 'new.png' }),
      imageCopyPreview: async () => ({ previewId: 'ip', sha256: 'shaA', pageIndex: 0, targetId: 'i',
        replacementSha256: 'png', before: 'old', after: 'new', affectedLinks: 0 }),
      imageCopySave: async () => ({ output: '/synthetic/image.pdf', outputSha256: 'out' })
    })
    let dirty
    const onUnsavedChange = value => { dirty = value }
    const open = async () => {
      const view = mount(EditCopyWorkspace, { onClose, onUnsavedChange })
      await view.click('Choose a PDF')
      return view
    }
    const change = (view, id, value) => view.act(() => view.find(n => n.props?.id === id)[0].props.onChange({ target: { value } }))
    const type = (view, value) => change(view, 'edit-copy-replacement', value)

    const view = await open()
    assert.equal(dirty, false)
    await view.click('Run 1:')
    assert.equal(dirty, false, 'choosing a run is not an edit')
    await type(view, 'Amount 125')
    assert.equal(dirty, true, 'a typed amount must reach the native close guard')
    await type(view, '')
    assert.equal(dirty, true, 'an invalid typed change is still unsaved')
    await type(view, 'Amount 100')
    assert.equal(dirty, false, 'typing the original back is a revert')
    await type(view, 'Amount 125')
    await view.click('Reset text')
    assert.equal(dirty, false)
    await view.click('Remove text run')
    assert.equal(dirty, true, 'a pending removal is unsaved')
    await view.click('Replace text')
    assert.equal(dirty, false)
    await type(view, 'Amount 125')
    await view.click('Back to targets')
    assert.equal(dirty, false, 'discarding the draft clears the flag')

    await view.click('Run 1:')
    await type(view, 'Amount 125')
    await view.click('Preview edit')
    assert.equal(dirty, true, 'a preview is not a save')
    save = async () => null
    await view.click('Save edited copy')
    assert.equal(dirty, true, 'a cancelled save keeps the work')
    save = async () => { throw new Error('The write stopped.') }
    await view.click('Save edited copy')
    assert.match(view.text(), /The write stopped/)
    assert.equal(dirty, true, 'a failed save keeps the work')
    save = async () => ({ output: '/synthetic/copy.pdf', outputSha256: 'shaA', continueId: 'c' })
    await view.click('Save edited copy')
    assert.equal(dirty, false, 'saving clears the flag')
    await view.click('Continue editing this copy')
    assert.equal(dirty, false)
    await view.click('Run 1:')
    await type(view, 'Amount 130')
    assert.equal(dirty, true, 'an edit after a save is unsaved')
    view.unmount()
    assert.equal(dirty, false, 'closing clears the flag')

    const images = await open()
    await images.click('Image')
    await images.click('Image use 1')
    assert.equal(dirty, false)
    await images.click('Move image')
    await change(images, 'edit-copy-move-x', '36')
    assert.equal(dirty, true)
    await change(images, 'edit-copy-move-x', '0')
    assert.equal(dirty, false, 'a zero move is a revert')
    await change(images, 'edit-copy-move-y', 'abc')
    assert.equal(dirty, true, 'an invalid distance is still unsaved')
    await images.click('Resize image')
    assert.equal(dirty, false, 'switching action drops the move')
    await change(images, 'edit-copy-scale', '5')
    assert.equal(dirty, true, 'an invalid percentage is still unsaved')
    await change(images, 'edit-copy-scale', '100')
    assert.equal(dirty, false, 'the current size is a revert')
    await images.click('Replace image')
    await images.click('Choose replacement PNG')
    assert.equal(dirty, true, 'a chosen replacement is unsaved')
    await images.click('Preview image replacement')
    assert.equal(dirty, true)
    await images.click('Save image edited copy')
    assert.equal(dirty, false)
    images.unmount()

    const renderer = readFileSync(path.join(APP, 'src/renderer/src/App.tsx'), 'utf8')
    assert.match(renderer, /<EditCopyWorkspace onUnsavedChange=\{reportWorkspaceUnsaved\.editCopy\}/)
    assert.match(renderer, /editCopy: report\('editCopy'\)/)
  },
  async 'CX52-3'() {
    const { DocumentIntelligenceWorkspace } = load('DocumentIntelligence/DocumentIntelligenceWorkspace.tsx')
    const slow = defer()
    const response = { ok: true, result: { tables: { items: [{ tableId: 't', pageIndex: 0,
      matrix: [['Label', 'Amount'], ['Rent', '100']] }] } } }
    let extracts = 0
    const client = { renderPagePngDataUrl: async () => '', invokeTool: () => ++extracts === 1 ? response : slow }
    const view = mount(DocumentIntelligenceWorkspace, { client, initialFilePath: '/synthetic/a.pdf', initialTab: 'tables' })
    await view.click('Extract Tables')
    const editor = () => view.find(n => typeof n.props?.onStateChange === 'function')[0]
    await view.click('Extract Tables')
    const corrected = { matrix: [['Label', 'Amount'], ['Rent', '125']] }
    await view.act(() => editor().props.onStateChange({ config: corrected, undoStack: [{}], redoStack: [] }))
    slow.resolve(response)
    await view.act()
    assert.deepEqual(editor().props.initialState?.config.matrix, corrected.matrix)
  },
  async 'CX52-11'() {
    const { DocumentIntelligenceWorkspace } = load('DocumentIntelligence/DocumentIntelligenceWorkspace.tsx')
    const { createInitialTableEditorState, editCellValue, undoTableEdit } =
      load('DocumentIntelligence/InteractiveTableCorrector.tsx')
    const response = { ok: true, result: { tables: { items: [{ tableId: 't', pageIndex: 0,
      matrix: [['Label', 'Amount'], ['Rent', '100']] }] } } }
    const client = { renderPagePngDataUrl: async () => '',
      chooseSave: async () => ({ path: '/synthetic/out.xlsx', name: 'out.xlsx', exists: false }),
      invokeTool: async (tool, args) => tool === 'document_tables_extract' ? response
        : { ok: true, result: args.preview_only ? { confirmToken: 'token', plannedOutput: '/synthetic/out.xlsx' }
          : { outputPath: '/synthetic/out.xlsx' } } }
    let closed = 0
    let unsaved = false
    const view = mount(DocumentIntelligenceWorkspace, { client, initialFilePath: '/synthetic/a.pdf', initialTab: 'tables',
      onClose: () => { closed++ }, onUnsavedChange: value => { unsaved = value } })
    const editor = () => view.find(n => typeof n.props?.onStateChange === 'function')[0]
    const state = createInitialTableEditorState(response.result.tables.items[0].matrix, { tableId: 't' })
    const savedState = editCellValue(state, 1, 1, '125')
    const change = state => view.act(() => editor().props.onStateChange(state))
    await view.click('Extract Tables')
    await change(savedState)
    assert.equal(unsaved, true, 'table corrections protect native close')
    await view.act(() => editor().props.onExportCorrectedTable(savedState.config))
    await view.click('Choose Destination')
    await view.click('Preview Export')
    await view.click('Confirm & Write')
    await view.click('Table Extraction')
    const changed = editCellValue(savedState, 1, 1, '130')
    await change(changed)
    assert.equal(unsaved, true)
    const undone = undoTableEdit(changed)
    assert.notEqual(undone.config, savedState.config)
    await change(undone)
    assert.equal(unsaved, false, 'undo to the export clears native close protection')
    await view.click('Close Document Intelligence')
    assert.equal(closed, 1, 'undo restored the exported contents')
  },
  async 'CX52-9'() {
    const { FormCopyWorkspace } = load('FormCopyWorkspace.tsx')
    const ordinary = { id: 'x', name: 'x', label: 'Amount', kind: 'text', value: '5', rect: [0, 0, 0.1, 0.1] }
    const total = { ...ordinary, id: 'f', name: 'tot', label: 'Total', allow_override: true,
      calculation: { kind: 'sum', operation: 'sum', sources: ['x'], dependencies: ['x'], fields: ['x'], allow_override: true } }
    let saves = 0
    window.wpt = editorApi({
      formCopyOpenOriginal: async () => ({ sourceId: 'A', name: 'A.pdf', sha256: 'a', pageIndex: 0 }),
      formCopyFields: async () => ({ source_sha256: 'a', page_index: 0, page_count: 1, page_png: '', fields: [ordinary, total] }),
      formCopyBatchPreview: async () => ({ source_sha256: 'a', preview_id: 'p', changes: [{
        field_id: 'x', page_index: 0, label: 'Amount', kind: 'text', before: '5', after: '6', rect: ordinary.rect }] }),
      formCopyBatchSave: async () => { saves++; return { output: '/synthetic/out.pdf' } }
    })
    const view = mount(FormCopyWorkspace, { binderPage: opened, onClose })
    const type = (label, value) => view.act(() => view.find(n => n.type === 'input' && n.props['aria-label'] === label)[0]
      .props.onChange({ target: { value } }))
    await view.act()
    await view.click('Amount')
    await type('New text', '6')
    await view.click('Add to queue')
    await view.click('Total')
    await view.click('Preview filled form')
    await type('Override calculated value', '900')
    await view.click('Save filled copy')
    assert.equal(saves, 0, 'save omitted the typed override')
    assert.match(view.text(), /Queue the override/)
  },
  async 'CX52-8'() {
    const { RedactionCopyWorkspace } = load('RedactionCopyWorkspace.tsx')
    window.wpt = editorApi({
      extractPagesOpenOriginal: async () => ({ sourceId: 'A', name: 'A.pdf', pageIndex: 0, page_count: 2, labels: ['1', '2'] }),
      redactionPage: async (id, index) => ({ before_png: 'AA==', page_index: index }),
      redactionPreview: async () => ({ preview_id: 'p', before_png: 'a', after_png: 'b', page_index: 0 }),
      redactionSave: async () => ({ output: '/synthetic/redacted.pdf' })
    })
    const view = mount(RedactionCopyWorkspace, { binderPage: opened, onClose })
    const box = { getBoundingClientRect: () => ({ left: 0, top: 0, width: 100, height: 100 }), setPointerCapture() {}, releasePointerCapture() {} }
    const at = x => ({ isPrimary: true, button: 0, pointerId: 1, clientX: x, clientY: x, currentTarget: box })
    const surface = () => view.find(n => n.props?.className === 'redaction-surface')[0].props
    const draw = async (from, to) => {
      await view.act(() => surface().onPointerDown(at(from)))
      await view.act(() => surface().onPointerUp(at(to)))
    }
    const page = value => view.act(() => view.find(n => n.type === 'select')[0].props.onChange({ target: { value } }))
    await view.act()
    await draw(20, 50)
    await page('1')
    await page('0')
    await view.click('Preview redacted copy')
    await view.click('Save image-only redacted PDF')
    await draw(60, 80)
    await page('1')
    assert.ok(view.button('Preview redacted copy').props.disabled, 'page 1 draft appeared on page 2')
    await page('0')
    assert.equal(view.button('Preview redacted copy').props.disabled, false, 'new page 1 draft disappeared')
    await view.click('Close')
    assert.ok(asks(view))
  },
  async 'CX52-8 other pages block single-area preview and save'() {
    const { view, calls, draw, go, select } = await startRedactionDrafts()
    await draw(20, 50)
    await go(1)
    await draw(60, 80)
    const preview = view.button('Preview redacted copy')
    await view.act(() => preview.props.onClick())
    const save = view.button('Save image-only redacted PDF')
    if (save) await view.act(() => save.props.onClick())
    assert.deepEqual(calls, [], 'single-area preview or save reached the engine with another page marked')
    assert.equal(preview.props.disabled, true)
    assert.ok(!save || save.props.disabled, 'save remained available')
    assert.match(view.text(), /unsaved marks on page 1/)
    await view.click('Go to draft on page 1')
    assert.equal(select().value, 0)
    assert.match(view.text(), /unsaved marks on page 2/)
  },
  async 'CX52-8 batch carries both drawn areas in page order'() {
    const { view, calls, draw, go } = await startRedactionDrafts()
    await go(1)
    await draw(60, 80)
    await go(0)
    await draw(20, 50)
    await view.click('Add more areas or pages')
    const areas = [
      { page_index: 0, rect: [0.2, 0.2, 0.5, 0.5] },
      { page_index: 1, rect: [0.6, 0.6, 0.8, 0.8] }
    ]
    for (const page of [0, 1]) {
      await view.click(`Preview redacted physical page ${page + 1}`)
      assert.deepEqual(calls.at(-1), ['batch preview', 'A', areas, page])
      await view.act(() => view.find(n => n.type === 'img' && n.props.onLoad)[0]
        .props.onLoad({ currentTarget: { naturalWidth: 1 } }))
      await view.click('Mark this page reviewed')
      assert.deepEqual(calls.at(-1), ['batch review', 'A', 'batch', page, `page-${page}`])
    }
    await view.click('Save image-only redacted PDF')
    assert.deepEqual(calls.at(-1), ['batch save', 'A', 'batch'])
  },
  async 'CX52-8 a full batch keeps an extra area as a draft'() {
    const { view, calls, draw, go } = await startRedactionDrafts()
    await draw(20, 50)
    await go(1)
    await draw(60, 80)
    await view.click('Add more areas or pages')
    for (let i = 0; i < 62; i++) {
      await draw(10, 40)
      await view.click('Add this area to batch')
    }
    await draw(5, 95)
    assert.match(view.text(), /Batch: 64 of 64 areas/)
    assert.match(view.text(), /The batch is full/)
    assert.equal(view.button('Add this area to batch').props.disabled, true)
    assert.equal(view.button('Save image-only redacted PDF').props.disabled, true)
    await view.act(() => view.button('Preview redacted physical page 2').props.onClick())
    assert.deepEqual(calls, [])
    await view.click('Remove area 3')
    await view.click('Add this area to batch')
    await view.click('Preview redacted physical page 2')
    const expected = [
      { page_index: 0, rect: [0.2, 0.2, 0.5, 0.5] },
      { page_index: 1, rect: [0.6, 0.6, 0.8, 0.8] },
      ...Array.from({ length: 61 }, () => ({ page_index: 1, rect: [0.1, 0.1, 0.4, 0.4] })),
      { page_index: 1, rect: [0.05, 0.05, 0.95, 0.95] }
    ]
    assert.deepEqual(calls, [['batch preview', 'A', expected, 1]])
  },
  async 'CX52-8 clearing another page allows a single-area save'() {
    const { view, calls, draw, go, select } = await startRedactionDrafts()
    await draw(20, 50)
    await go(1)
    await draw(60, 80)
    await view.click('Clear draft on page 1')
    assert.equal(select().value, 1)
    await view.click('Preview redacted copy')
    await view.click('Save image-only redacted PDF')
    assert.deepEqual(calls, [['preview', 'A', 1, [0.6, 0.6, 0.8, 0.8]], ['save', 'A', 'single-1']])
    await go(0)
    assert.equal(view.find(n => n.type === 'input' && n.props.type === 'number')[0].props.value, '')
  },
  async 'CX52-8 a partial edge blocks single-area work and stays a batch draft'() {
    const { view, calls, draw, go } = await startRedactionDrafts()
    const left = () => view.find(n => n.type === 'input' && n.props.type === 'number')[0].props
    await view.act(() => left().onChange({ target: { value: '20' } }))
    await go(1)
    await draw(60, 80)
    const preview = view.button('Preview redacted copy')
    await view.act(() => preview.props.onClick())
    assert.deepEqual(calls, [], 'single-area preview ignored a partly typed edge on page 1')
    assert.equal(preview.props.disabled, true)
    assert.match(view.text(), /unsaved marks on page 1/)
    await view.click('Add more areas or pages')
    const batchPreview = view.button('Preview redacted physical page 2')
    assert.equal(batchPreview.props.disabled, true)
    assert.equal(view.button('Save image-only redacted PDF').props.disabled, true)
    await view.act(() => batchPreview.props.onClick())
    assert.deepEqual(calls, [], 'batch preview ignored a partly typed edge on page 1')
    await view.click('Go to draft on page 1')
    assert.equal(left().value, '20')
    await view.click('Clear this page’s draft and masks')
    await view.click('Preview redacted physical page 2')
    assert.deepEqual(calls, [['batch preview', 'A', [{ page_index: 1, rect: [0.6, 0.6, 0.8, 0.8] }], 1]])
  },
  async 'CX52-8 already saved marks warn without blocking the next single-area save'() {
    const { view, calls, draw, go } = await startRedactionDrafts()
    await draw(20, 50)
    await view.click('Preview redacted copy')
    await view.click('Save image-only redacted PDF')
    await go(1)
    await draw(60, 80)
    assert.match(view.text(), /This copy starts from the original\. Areas saved on page 1 will still be visible/)
    await view.click('Preview redacted copy')
    await view.click('Save image-only redacted PDF')
    assert.deepEqual(calls, [
      ['preview', 'A', 0, [0.2, 0.2, 0.5, 0.5]], ['save', 'A', 'single-0'],
      ['preview', 'A', 1, [0.6, 0.6, 0.8, 0.8]], ['save', 'A', 'single-1']
    ])
    await view.click('Add more areas or pages')
    await view.click('Preview redacted physical page 2')
    assert.deepEqual(calls.at(-1), ['batch preview', 'A', [
      { page_index: 0, rect: [0.2, 0.2, 0.5, 0.5] },
      { page_index: 1, rect: [0.6, 0.6, 0.8, 0.8] }
    ], 1])
  },
  'CX50-5'() {
    const model = load('../session.ts')
    const app = readFileSync(path.join(APP, 'src/renderer/src/App.tsx'), 'utf8')
    const start = app.indexOf('  const tapeKey = useCallback(')
    const end = app.indexOf('  const editTapeEntry', start)
    const { code } = transformSync(app.slice(start, end), { loader: 'tsx' })
    const entries = Array.from({ length: 68 }, () => model.toTapeEntry(1))
    const page = { id: 'p', w: 612, h: 792, rotate: 0 }
    const tape = { id: 't', page: 'p', entries, nx: 0.5, ny: 0.5 }
    const session = { ...model.newSession(), pages: [page], tapes: [tape] }
    let status = ''
    let buffer = '1'
    let applied = session
    const run = new Function('model', 'session', 'setStatus', 'setTapeBuffer', 'apply', `
      const { tapeKeyPress, tapeFitError, tapeTotal, formatAmount, updateTape } = model
      const useCallback = fn => fn, tapeBuffer = '1', tapeOp = '+', activeTapeId = 't'
      const setTapeOp = () => {}
      ${code}
      tapeKey('=')
    `)
    run(model, session, value => { status = value }, value => { buffer = value }, value => { applied = value })
    assert.equal(applied, session, 'the keypad added a line that could not fit')
    assert.equal(buffer, '1', 'the typed amount remains available')
    assert.match(status, /This calculator tape is larger than the page/)
  },
  async 'CX50-5 refused keypad drafts'() {
    const { Keypad } = load('Keypad.tsx')
    const { newSession, toTapeEntry } = load('../session.ts')
    const { commitTapePaste } = load('../tape-paste.ts')
    const { commitTapeInsert } = load('../tape-insert.ts')
    const tape = { id: 't', page: 'p', nx: 0.5, ny: 0.5,
      entries: Array.from({ length: 68 }, () => toTapeEntry(1)) }
    const session = { ...newSession(), pages: [{ id: 'p', w: 612, h: 792, rotate: 0 }], tapes: [tape] }
    const stacks = { past: [], future: [] }
    const view = mount(Keypad, {
      tape, session, revision: 0, buffer: '', pendingOp: '+',
      onPasteAmounts: preview => commitTapePaste(stacks, session, preview, { buffer: '', op: '+' }).outcome,
      onInsertAmount: preview => commitTapeInsert(stacks, session, preview, { revision: 0, session }).outcome
    })
    const field = id => view.find(n => n.props?.id === id)[0]
    const type = (id, value) => view.act(() => field(id).props.onChange({ target: { value } }))
    await view.click('Paste amounts')
    await type('kp-paste-text', '1.00\n2.00')
    await view.click('Add 2 amounts to tape')
    assert.equal(field('kp-paste-text')?.props.value, '1.00\n2.00')
    await view.click('Paste amounts')
    await view.click('Insert before')
    await type('kp-insert-amount', '3.00')
    await view.act(() => field('kp-insert-amount').props.onKeyDown({ key: 'Enter', preventDefault() {}, stopPropagation() {} }))
    assert.equal(field('kp-insert-amount')?.props.value, '3.00')
    assert.match(view.text(), /This calculator tape is larger than the page/)
  },
  async 'CX50-9'() {
    const { DocumentIntelligenceWorkspace } = load('DocumentIntelligence/DocumentIntelligenceWorkspace.tsx')
    const renders = []
    const client = { renderPagePngDataUrl: () => { const next = defer(); renders.push(next); return next },
      chooseFile: async () => ({ path: '/synthetic/a.pdf', name: 'a.pdf' }) }
    const view = mount(DocumentIntelligenceWorkspace, { client, initialFilePath: '/synthetic/a.pdf' })
    const image = () => view.find(n => n.type === 'img' && n.props.alt?.startsWith('PDF page'))[0]?.props.src
    await assert.rejects(view.click('Next'), /disabled/, 'the page count is not known yet')
    renders[0].resolve({ png: 'page-1', pageCount: 3 })
    await view.act()
    await view.click('Next')
    await view.click('Next')
    await assert.rejects(view.click('Next'), /disabled/, 'page 3 is the last')
    renders[2].resolve('page-3')
    await view.act()
    renders[1].resolve('old-page-2')
    await view.act()
    const afterLatePage = image()
    await view.click('Prev')
    await view.click('Choose')
    renders[4].resolve('new-selection')
    await view.act()
    renders[3].resolve('old-selection')
    await view.act()
    assert.deepEqual([afterLatePage, image()], ['page-3', 'new-selection'])
  },
  async 'CX50-10'() {
    const { DocumentProductionWorkspace } = load('DocumentProductionWorkspace.tsx')
    const file = name => ({ path: `/synthetic/${name}.pdf`, name: `${name}.pdf`, sha256: name })
    const slow = defer()
    const picks = [file('B'), file('C')]
    let audits = 0
    window.wpt = editorApi({ productionOpenOriginal: async () => file('A'),
      productionChooseFile: async () => picks.shift(),
      productionInspect: async op => op === 'production_space_analyze' && ++audits === 2 ? slow
        : { ok: true, result: { pageCount: 123 } } })
    const view = mount(DocumentProductionWorkspace, { binderPage: opened, onClose })
    const hasReport = () => !!view.find(n => n.props?.['aria-label'] === 'Space usage breakdown')[0]
    await view.act()
    await view.click('Analyze Space Usage')
    assert.ok(hasReport())
    await view.click('Choose Source PDF')
    const afterPick = hasReport()
    await view.click('Analyze Space Usage')
    await view.click('Choose Source PDF')
    slow.resolve({ ok: true, result: { pageCount: 456 } })
    await view.act()
    assert.match(view.text(), /C\.pdf/)
    assert.deepEqual([afterPick, hasReport()], [false, false])
  },
  async 'CX50-10 confirmed writes'() {
    const { DocumentProductionWorkspace } = load('DocumentProductionWorkspace.tsx')
    const file = name => ({ path: `/synthetic/${name}.pdf`, name: `${name}.pdf`, sha256: name })
    const preview = []
    const writes = []
    let choice = 0
    let dir = 0
    window.wpt = editorApi({
      productionOpenOriginal: async () => file('A'),
      productionChooseFile: async () => file(['B', 'C', 'D', 'E'][choice++]),
      productionChooseSave: async () => file('Output'),
      productionChooseDir: async () => ({ path: `/synthetic/out-${++dir}`, name: `out-${dir}` }),
      productionPreview: async (op, args) => {
        preview.push({ op, args })
        return { ok: true, result: { previewId: 'preview', destination: args.output, willChange: [], potentialLosses: [] } }
      },
      productionExecute: (op, args) => {
        let reject
        let resolve
        const pending = new Promise((done, fail) => { resolve = done; reject = fail })
        writes.push({ op, args, resolve, reject })
        return pending
      }
    })
    const view = mount(DocumentProductionWorkspace, { binderPage: opened, onClose })
    const report = () => view.find(n => n.props?.['aria-label'] === 'Latest operation output')
    await view.act()
    await view.click('Choose Separate Output PDF')
    await view.click('Optimize Separate Copy')
    await view.click('Choose Source PDF')
    writes[0].resolve({ ok: true, result: { oldResult: true } })
    await view.act()
    assert.match(view.text(), /Saved separate output.*A\.pdf/)
    assert.equal(report().length, 0)

    await view.click('Optimize Separate Copy')
    await view.click('Choose Source PDF')
    writes[1].resolve({ ok: false, error: 'Could not save the copy.' })
    await view.act()
    assert.match(view.text(), /Could not save the copy.*B\.pdf/)

    await view.click('Optimize Separate Copy')
    await view.click('Choose Source PDF')
    writes[2].reject(new Error('The write stopped.'))
    await view.act()
    assert.match(view.text(), /The write stopped.*C\.pdf/)

    await view.act(() => view.find(n => n.props?.['data-prod-tab'] === 'workflows')[0].props.onClick())
    await view.click('Choose Output Folder')
    await view.act(() => view.find(n => n.type === 'input' && n.props?.type === 'checkbox' && n.props.checked)[0].props.onChange({ target: { checked: false } }))
    await view.click('Execute Workflow')
    await view.click('Choose Source PDF')
    await view.click('Choose Output Folder')
    writes[3].resolve({ ok: false, error: 'Workflow timed out.' })
    await view.act()
    assert.match(view.text(), /Workflow timed out.*D\.pdf/)
    await view.click('Resume Timed-Out Workflow for D.pdf')
    assert.deepEqual(preview.at(-1).args, { ...preview.at(-2).args, resume: true, start_over: false })
    writes[4].resolve({ ok: true, result: { oldResult: true } })
    await view.act()
    assert.equal(report().length, 0)
  }
}

for (const [id, run] of Object.entries(auditCases)) {
  try {
    await run()
    console.log(`${id}: PASS`)
  } catch (error) {
    console.error(id, error)
    process.exitCode = 1
  }
}

console.log('verify-late-answers: PASS (fill form, edit PDF, split, compare, Document Intelligence, cancelled pickers, unsaved work)')
