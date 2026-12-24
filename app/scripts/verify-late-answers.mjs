/**
 * What a tool window shows when a picker is cancelled, or an answer arrives after another PDF was
 * chosen. The real window components run here on a small hook runner. Synthetic data only.
 */
import assert from 'node:assert/strict'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const req = createRequire(path.join(APP, 'package.json'))
const React = req('react')
const { buildSync } = req('esbuild')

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

// Document Intelligence: nothing read from A, on time or late, shows under B.
{
  const { DocumentIntelligenceWorkspace } = load('DocumentIntelligence/DocumentIntelligenceWorkspace.tsx')
  const files = ['A', 'B', 'A', 'B'].map((name) => ({ path: `/synthetic/${name}.pdf`, name: `${name}.pdf` }))
  const form = { formType: '1099-INT', taxYear: '2024', revisionVerified: true,
    boxes: [{ boxNumber: '1', label: 'Interest', rawValue: 'A-ONLY 4,321.00' }] }
  let tax = async () => ({ ok: true, result: form })
  const client = {
    chooseFile: async () => files.shift(), renderPagePngDataUrl: async () => '',
    invokeTool: (tool) => tool === 'document_tax_recognize' ? tax() : Promise.resolve({ ok: true, result: {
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
  // The late answer.
  await view.click('Choose a different PDF')
  const late = defer()
  tax = () => late
  await view.click('Recognize Tax Form')
  const choose = view.button('Choose a different PDF')
  if (!choose.props.disabled) await view.act(() => choose.props.onClick())
  late.resolve({ ok: true, result: form })
  await view.act()
  if (/Selected B\.pdf/.test(view.text())) assert.doesNotMatch(view.text(), /A-ONLY/)
}

console.log('verify-late-answers: PASS (fill form, edit PDF, split, compare, Document Intelligence)')
