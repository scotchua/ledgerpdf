/** Headless MCP + real-PDF check for reusable bookmark repagination. */

import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { spawn, spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const REPO = path.resolve(APP, '..')
const ENGINE = path.join(REPO, 'engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const A = path.join(REPO, 'spike', 'fixtures', 'fixture_a.pdf')
const B = path.join(REPO, 'spike', 'fixtures', 'fixture_b.pdf')
const SERVER = path.join(APP, 'out', 'mcp-server.cjs')
if (![A, B, SERVER].every(existsSync)) throw new Error('Build MCP and generate spike fixtures first')
const OUT = mkdtempSync(path.join(REPO, 'spike', 'out', 'repagination-'))
const OUTSIDE = mkdtempSync(path.join(os.tmpdir(), 'wpt-repagination-denied-'))
const ACCESS = isolatedAgentAccess(path.join(OUT, 'agent-profile'), [path.join(REPO, 'spike')])

function engine(command) {
  return new Promise((resolve, reject) => {
    const child = spawn(PY, ['-m', 'workpaper_engine.cli'], {
      cwd: ENGINE, env: { ...process.env, PYTHONPATH: ENGINE }
    })
    let stdout = ''
    child.stdout.on('data', (chunk) => { stdout += chunk })
    child.on('error', reject)
    child.on('close', () => {
      try { resolve(JSON.parse(stdout.trim())) }
      catch { reject(new Error('engine returned no JSON')) }
    })
    child.stdin.end(JSON.stringify(command))
  })
}

function pageIds(status) {
  return [...status.matchAll(/\bpg_\d+\b/g)].map((match) => match[0])
}

function bookmarkKey(list, title) {
  const row = list.split('\n').find((line) => line.trim().startsWith(title + ' '))
  const key = row?.match(/\[key ([^ ]+) →/)?.[1]
  if (!key) throw new Error(`missing bookmark ${title}: ${list}`)
  return key
}

function renderSame(source, output, allPages = false) {
  const script = `import sys,pypdfium2 as p\n` +
    `a=p.PdfDocument(sys.argv[1]);b=p.PdfDocument(sys.argv[2])\n` +
    `indices=range(len(a)) if sys.argv[3]=='all' else [0]\n` +
    `same=len(a)==len(b) if sys.argv[3]=='all' else True\n` +
    `for i in indices:\n` +
    ` x=a[i].render(scale=1.5).to_pil().convert('RGB');y=b[i].render(scale=1.5).to_pil().convert('RGB')\n` +
    ` same=same and x.size==y.size and x.tobytes()==y.tobytes()\n` +
    `print(same)\n`
  const result = spawnSync(PY, ['-c', script, source, output, allPages ? 'all' : 'first'], {
    cwd: ENGINE, encoding: 'utf8', env: { ...process.env, PYTHONPATH: ENGINE }
  })
  if (result.status !== 0) throw new Error(result.stderr)
  return result.stdout.trim() === 'True'
}

let client
try {
  const transport = new StdioClientTransport({
    command: process.execPath, args: [SERVER],
    env: { ...process.env, ...ACCESS.env, WPT_NO_LIVE: '1' }
  })
  client = new Client({ name: 'wpt-repagination-check', version: '1.0.0' })
  await client.connect(transport)
  const call = async (name, args = {}) => {
    const result = await client.callTool({ name, arguments: args })
    return { isError: !!result.isError,
      text: (result.content ?? []).map((item) => item.text ?? '').join('\n') }
  }
  const requireOk = async (name, args) => {
    const result = await call(name, args)
    if (result.isError) throw new Error(`${name}: ${result.text}`)
    return result.text
  }

  await requireOk('binder_new')
  await requireOk('binder_add_pdfs', { paths: [A, B] })
  const original = pageIds(await requireOk('binder_status'))
  if (original.length !== 6) throw new Error('expected six synthetic pages')
  await requireOk('binder_place_mark', { pageId: original[0], kind: 'tick', nx: 0.7, ny: 0.7 })
  await requireOk('binder_add_tape', {
    pageId: original[5], nx: 0.65, ny: 0.65, entries: [10, 20, -5]
  })
  await requireOk('binder_place_connector', { pageId: original[1], nx: 0.5, ny: 0.5, label: 'A' })
  await requireOk('binder_place_connector', { pageId: original[4], nx: 0.5, ny: 0.5, label: 'A' })
  const bookmarks = await requireOk('binder_bookmarks')
  const keyA = bookmarkKey(bookmarks, 'fixture_a')
  const keyB = bookmarkKey(bookmarks, 'fixture_b')
  const template = JSON.parse(await requireOk('binder_capture_bookmark_template', {
    name: 'B then A', bookmarkKeys: [keyB, keyA]
  }))
  const partial = JSON.parse(await requireOk('binder_capture_bookmark_template', {
    name: 'B with unmatched A', bookmarkKeys: [keyB]
  }))
  const partialPreview = JSON.parse(await requireOk('binder_preview_repagination', { template: partial }))
  if (!partialPreview.ok || partialPreview.preview.unfiledPageIds.join(',') !== original.slice(0, 3).join(',') ||
      partialPreview.preview.targetPageIds.join(',') !==
      [...original.slice(3), ...original.slice(0, 3)].join(',')) {
    throw new Error('unmatched pages did not retain their relative order')
  }
  const templatePath = path.join(OUT, 'order.wptbookmarks.json')
  await requireOk('binder_export_bookmark_template', { output: templatePath, template })
  const originalTemplate = readFileSync(templatePath)
  const overwrite = await call('binder_export_bookmark_template', { output: templatePath, template })
  if (!overwrite.isError || !readFileSync(templatePath).equals(originalTemplate)) {
    throw new Error('template export replaced an existing file')
  }
  const imported = JSON.parse(await requireOk('binder_import_bookmark_template', { file: templatePath }))
  if (JSON.stringify(imported) !== JSON.stringify(template)) throw new Error('template did not round trip')
  const tooLarge = path.join(OUT, 'large.wptbookmarks.json')
  writeFileSync(tooLarge, ' '.repeat(65537))
  if (!(await call('binder_import_bookmark_template', { file: tooLarge })).isError) {
    throw new Error('oversized template was accepted')
  }
  const outsideTemplate = path.join(OUTSIDE, 'valid.wptbookmarks.json')
  writeFileSync(outsideTemplate, originalTemplate)
  const deniedImport = await call('binder_import_bookmark_template', { file: outsideTemplate })
  const outsideOutput = path.join(OUTSIDE, 'new.wptbookmarks.json')
  const deniedExport = await call('binder_export_bookmark_template', {
    output: outsideOutput, template
  })
  if (!deniedImport.isError || !/outside the approved folders/.test(deniedImport.text) ||
      !deniedExport.isError || !/outside the approved folders/.test(deniedExport.text) ||
      existsSync(outsideOutput)) {
    throw new Error(`unapproved template path escaped the root gate: ${deniedImport.text} | ${deniedExport.text}`)
  }

  const stalePreview = JSON.parse(await requireOk('binder_preview_repagination', { template: imported }))
  if (!stalePreview.ok || stalePreview.preview.targetPageIds.join(',') !==
      [...original.slice(3), ...original.slice(0, 3)].join(',')) {
    throw new Error('initial preview order was wrong')
  }
  await requireOk('binder_rename_bookmark', { key: keyB, title: 'Renamed B' })
  const stale = await call('binder_apply_repagination', { previewId: stalePreview.previewId })
  if (!stale.isError || !/changed after preview/i.test(stale.text)) {
    throw new Error('stale preview was applied')
  }
  const fresh = JSON.parse(await requireOk('binder_preview_repagination', { template: imported }))
  if (!fresh.ok || !fresh.preview.issues.every((issue) => issue.severity !== 'error')) {
    throw new Error('fresh preview should resolve by same-origin identity')
  }
  await requireOk('binder_apply_repagination', { previewId: fresh.previewId })
  const reordered = pageIds(await requireOk('binder_status'))
  if (reordered.join(',') !== [...original.slice(3), ...original.slice(0, 3)].join(',')) {
    throw new Error('physical page order did not change')
  }
  const history = await requireOk('binder_history')
  if (!/Repaginated 6 page\(s\)/.test(history) || !/structural/.test(history)) {
    throw new Error('structural journal entry missing')
  }
  const replay = JSON.parse(await requireOk('binder_preview_repagination', { template: imported }))
  const replayResult = await requireOk('binder_apply_repagination', { previewId: replay.previewId })
  if (!/Already in the previewed page order/.test(replayResult)) {
    throw new Error('same-order replay was not a no-op')
  }

  const exportedPath = path.join(OUT, 'repaginated.pdf')
  const savedPath = path.join(OUT, 'repaginated-saved.pdf')
  await requireOk('binder_export', { output: exportedPath })
  await requireOk('binder_save', { path: savedPath })
  const probed = await engine({ cmd: 'probe', path: exportedPath })
  if (!probed.ok || probed.probe.pages.length !== 6) throw new Error('exported PDF failed probe')
  const pages = probed.probe.pages
  const kinds = (index) => (pages[index].annotations ?? []).map((a) => a.wpt_kind)
  if (!kinds(3).includes('tick') || !kinds(2).includes('tape') ||
      !kinds(1).includes('link') || !kinds(4).includes('link')) {
    throw new Error('marks, tape, or ordinary links did not travel with their pages')
  }
  const targets = [1, 4].map((index) => (pages[index].annotations ?? [])
    .find((a) => a.wpt_kind === 'link')?.dest_page)
  if (targets.join(',') !== '4,1') throw new Error(`link targets drifted: ${targets}`)
  if (!probed.probe.outline.some((node) => node.title === 'Renamed B' && node.dest_page === 0)) {
    throw new Error('exported bookmark did not follow page order')
  }
  if (!renderSame(B, exportedPath)) throw new Error('PDFium rendered first source page differently')

  await requireOk('binder_new')
  await requireOk('binder_open', { path: savedPath })
  const reopenedOrder = pageIds(await requireOk('binder_status'))
  if (reopenedOrder.join(',') !== reordered.join(',')) throw new Error('reopened page order drifted')
  const reopenedExport = path.join(OUT, 'reopened.pdf')
  await requireOk('binder_export', { output: reopenedExport })
  const reprobed = await engine({ cmd: 'probe', path: reopenedExport })
  if (!reprobed.ok || !reprobed.probe.pages[2].annotations.some((a) => a.wpt_kind === 'tape') ||
      !reprobed.probe.pages[4].annotations.some((a) => a.wpt_kind === 'link')) {
    throw new Error('reopen/export lost tape or link')
  }
  if (!renderSame(exportedPath, reopenedExport, true)) {
    throw new Error('PDFium render changed across save/reopen/export')
  }

  // Reuse title-path mappings in a different binder whose source IDs differ.
  await requireOk('binder_new')
  await requireOk('binder_add_pdfs', { paths: [B, A] })
  const otherOrder = pageIds(await requireOk('binder_status'))
  await requireOk('binder_move_pages', { pageIds: otherOrder.slice(3), beforeIndex: 0 })
  const crossBinder = JSON.parse(await requireOk('binder_preview_repagination', { template: imported }))
  if (!crossBinder.ok || crossBinder.preview.targetPageIds.join(',') !== otherOrder.join(',')) {
    throw new Error('exact title paths did not resolve in the other binder')
  }
  // Start a new agent run at the deliberately reversed order. Undoing the
  // repagination would now produce a different order from skipping it.
  const baselineOrder = pageIds(await requireOk('binder_status'))
  if (baselineOrder.join(',') === otherOrder.join(',')) throw new Error('reorder baseline is not distinct')
  const undoBaseline = path.join(OUT, 'before-repagination.pdf')
  await requireOk('binder_save', { path: undoBaseline })
  await requireOk('binder_new')
  await requireOk('binder_open', { path: undoBaseline })
  if (pageIds(await requireOk('binder_status')).join(',') !== baselineOrder.join(',')) {
    throw new Error('separate agent run did not start in the expected order')
  }
  const decorated = JSON.parse(await requireOk('binder_preview_repagination', { template: imported }))
  const suggestion = decorated.preview.issues.find((issue) => issue.suggestedBookmarkKey)
  if (decorated.ok || !suggestion || pageIds(await requireOk('binder_status')).join(',') !== baselineOrder.join(',')) {
    throw new Error('count-decorated titles must offer a mapping without moving a page')
  }
  const portable = JSON.parse(await requireOk('binder_preview_repagination', { template: imported,
    mappings: { [suggestion.sectionId]: suggestion.suggestedBookmarkKey } }))
  if (!portable.ok || portable.preview.targetPageIds.join(',') !== otherOrder.join(',')) {
    throw new Error('confirmed section mapping did not restore the intended order')
  }
  await requireOk('binder_apply_repagination', { previewId: portable.previewId })
  if (pageIds(await requireOk('binder_status')).join(',') !== otherOrder.join(',')) {
    throw new Error('portable apply changed the intended order')
  }
  const missing = structuredClone(imported)
  delete missing.originSourceSignature
  missing.sections = [
    { ...missing.sections[0], path: ['No such bookmark'] }
  ]
  const missingPreview = JSON.parse(await requireOk('binder_preview_repagination', { template: missing }))
  if (missingPreview.ok || !missingPreview.preview.issues.some((issue) => issue.kind === 'missing-anchor')) {
    throw new Error('missing template anchor was not refused')
  }
  const duplicate1 = await requireOk('binder_add_bookmark', {
    pageId: otherOrder[0], title: 'Duplicate', depth: 0
  })
  await requireOk('binder_add_bookmark', {
    pageId: otherOrder[3], title: 'Duplicate', depth: 0
  })
  const duplicateTemplate = structuredClone(missing)
  duplicateTemplate.sections[0].path = ['Duplicate']
  const ambiguous = JSON.parse(await requireOk('binder_preview_repagination', {
    template: duplicateTemplate
  }))
  if (ambiguous.ok || !ambiguous.preview.issues.some((issue) => issue.kind === 'ambiguous-path')) {
    throw new Error('duplicate title path was not refused')
  }
  const duplicateKey = duplicate1.match(/key ([^)]*)\)/)?.[1]
  if (!duplicateKey) throw new Error('duplicate bookmark key missing')
  const ambiguousCapture = await call('binder_capture_bookmark_template', {
    name: 'Ambiguous duplicate', bookmarkKeys: [duplicateKey]
  })
  if (!ambiguousCapture.isError || !/ambiguous/.test(ambiguousCapture.text)) {
    throw new Error('capture accepted a title path that cannot be reused safely')
  }
  const resolved = JSON.parse(await requireOk('binder_preview_repagination', {
    template: duplicateTemplate, mappings: { [duplicateTemplate.sections[0].id]: duplicateKey }
  }))
  if (!resolved.ok || pageIds(await requireOk('binder_status')).join(',') !== otherOrder.join(',')) {
    throw new Error('explicit duplicate-path mapping did not resolve as preview only')
  }
  const runHistory = await requireOk('binder_history')
  const repaginationLine = runHistory.split('\n').find((line) =>
    line.includes('Repaginated 6 page(s) from a bookmark template'))
  const run = repaginationLine?.match(/\((run_\d+)\)\s*$/)?.[1]
  if (!run) throw new Error(`repagination run not identified in journal: ${runHistory}`)
  const beforeUndo = pageIds(await requireOk('binder_status'))
  const undo = await call('binder_revert_run', { run })
  const afterUndo = pageIds(await requireOk('binder_status'))
  // Repagination records its inverse, so reverting the run walks the page
  // order back, newest first, without dropping or duplicating a page.
  if (undo.isError || !/Reversed \d+ page move or rotation change/.test(undo.text) ||
      beforeUndo.join(',') !== otherOrder.join(',') ||
      afterUndo.length !== beforeUndo.length ||
      [...afterUndo].sort().join(',') !== [...beforeUndo].sort().join(',') ||
      // Back to the order the earlier move left, just before the repagination.
      afterUndo.join(',') !== [...otherOrder.slice(3), ...otherOrder.slice(0, 3)].join(',')) {
    throw new Error(`undo failed to report and preserve structural repagination: ${undo.text}`)
  }
  console.log('Repagination MCP template round-trip, stale refusal, PDF render/reopen, annotations, links and portable replay passed.')
} finally {
  if (client) await client.close()
  rmSync(OUT, { recursive: true, force: true })
  rmSync(OUTSIDE, { recursive: true, force: true })
}
