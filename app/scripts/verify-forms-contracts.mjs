/** Contract tests for AF-ipc-1..5: exact BigInt/calendar matching, calcPreview source/gen binding, and FORM_CALC_* mappings. */
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'
import { build } from 'esbuild'

const require = createRequire(import.meta.url)
const root = await mkdtemp(path.join(tmpdir(), 'wpt-forms-contracts-'))

try {
  // 1. Test valuesMatchFormRequest in isolation (AF-ipc-2 negative + positive cases)
  const sharedCopyBundle = path.join(root, 'shared-copy.cjs')
  await build({
    entryPoints: [fileURLToPath(new URL('../src/shared/form-copy.ts', import.meta.url))],
    bundle: true, platform: 'node', format: 'cjs', outfile: sharedCopyBundle, logLevel: 'silent'
  })
  const { valuesMatchFormRequest } = require(sharedCopyBundle)

  // Negative cases required by AF-ipc-2:
  assert.equal(valuesMatchFormRequest('date', '2026-01-01', '2026-12-31'), false, 'different dates must never match')
  assert.equal(valuesMatchFormRequest('date', '2026-04-15', '2026-04-15', { date_format: 'YYYY-MM-DD' }), true)
  assert.equal(valuesMatchFormRequest('date', '2026-04-15', '2026-04-15', { date_format: 'MM/DD/YYYY' }), false, 'unformatted date must not match formatted spec')
  assert.equal(valuesMatchFormRequest('date', '2026-04-15', '04/15/2026', { date_format: 'MM/DD/YYYY' }), true, 'canonical date normalization must pass')
  assert.equal(valuesMatchFormRequest('date', '2026-02-29', '02/29/2026', { date_format: 'MM/DD/YYYY' }), false, 'invalid non-leap date rejected')

  assert.equal(valuesMatchFormRequest('text', '01234', '1234'), false, 'plain text leading zero preserved')
  assert.equal(valuesMatchFormRequest('text', 'abc5', '5'), false, 'plain text prefix never stripped')
  assert.equal(valuesMatchFormRequest('text', '9007199254740992', '9007199254740993'), false, 'large integer plain text exact')

  const numFmt = { kind: 'number', decimals: 0, thousands_sep: true }
  assert.equal(valuesMatchFormRequest('text', 'abc5', '5', { format: numFmt }), false, 'formatted number rejects leading garbage')
  assert.equal(valuesMatchFormRequest('text', '9007199254740992', '9007199254740993', { format: numFmt }), false, 'BigInt precision prevents 2^53 collision')
  assert.equal(valuesMatchFormRequest('text', '9007199254740993', '9,007,199,254,740,993', { format: numFmt }), true, 'BigInt formats large integer accurately')

  const currFmt = { kind: 'currency', decimals: 2, thousands_sep: true, negative_style: 'parens', currency_symbol: '$' }
  assert.equal(valuesMatchFormRequest('text', '1200.5', '$1,200.50', { format: currFmt }), true)
  assert.equal(valuesMatchFormRequest('text', '-42.1', '($42.10)', { format: currFmt }), true)
  const evenFmt = { kind: 'number', decimals: 2, rounding: 'half_even', thousands_sep: false }
  assert.equal(valuesMatchFormRequest('text', '1.005', '1.00', { format: evenFmt }), true)
  assert.equal(valuesMatchFormRequest('text', '1.005', '1.01', { format: evenFmt }), false)

  // 2. Test main formCopy:calcPreview binding, overrides validation, and FORM_CALC_* mapping (AF-ipc-1, 3, 4, 5)
  const mainCopyBundle = path.join(root, 'main-copy.cjs')
  await build({
    entryPoints: [fileURLToPath(new URL('../src/main/form-copy.ts', import.meta.url))],
    bundle: true, platform: 'node', format: 'cjs', outfile: mainCopyBundle, external: ['electron'], logLevel: 'silent'
  })
  const Module = require('node:module')
  const origLoad = Module._load
  const handlers = new Map()
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') return { ipcMain: { handle: (ch, fn) => handlers.set(ch, fn) }, BrowserWindow: { fromWebContents: () => null } }
    return origLoad.call(this, name, parent, isMain)
  }
  const { registerFormCopyIpc } = require(mainCopyBundle)
  Module._load = origLoad

  const sha = 'a'.repeat(64)
  const altSha = 'c'.repeat(64)
  const srcPdf = path.join(root, 'form.pdf')
  await writeFile(srcPdf, '%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n')
  const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9YfB5mAAAAAASUVORK5CYII='
  let engineMode = 'normal'
  let forcedErr = null
  const sender = new EventEmitter()
  const event = { sender }

  registerFormCopyIpc({
    assertTrusted: () => {},
    hiddenDevTest: true,
    dialog: {
      showOpenDialog: async () => ({ canceled: false, filePaths: [srcPdf] }),
      showSaveDialog: async () => ({ canceled: true, filePath: '' })
    },
    runEngine: async (cmd) => {
      if (forcedErr) {
        const e = forcedErr
        forcedErr = null
        return { ok: false, error: e }
      }
      if (cmd.cmd === 'form_fields') {
        return {
          ok: true,
          result: {
            source_sha256: sha, page_count: 1, page_index: 0, field_count: 2, page_png: png,
            fields: [
              { id: 'f1', label: 'A', name: 'a', kind: 'text', value: '10', rect: [0.1, 0.1, 0.2, 0.04] },
              { id: 'f2', label: 'Sum', name: 'sum_a', kind: 'text', value: '10', rect: [0.1, 0.2, 0.2, 0.04],
                read_only: true, allow_override: true, calculation: { op: 'sum', fields: ['a'] } }
            ]
          }
        }
      }
      if (cmd.cmd === 'form_calc_preview') {
        if (engineMode === 'bad_sha') {
          return { ok: true, result: { source_sha256: altSha, page_count: 1, order: ['sum_a'], recalculated: [] } }
        }
        return { ok: true, result: { source_sha256: sha, page_count: 1, order: ['sum_a'], recalculated: [] } }
      }
      if (cmd.cmd === 'form_batch_preview') {
        return {
          ok: true,
          result: {
            source_sha256: sha, page_count: 1, preview_id: 'prev-1',
            preview_field_id: engineMode === 'bad_preview_id' ? 'ghost-field' : 'f1',
            changes: [{ page_index: 0, field_id: 'f1', label: 'A', kind: 'text', rect: [0.1, 0.1, 0.2, 0.04], before: '10', after: '20' }],
            recalculated: [{ name: 'sum_a', field_id: 'f2', page_index: 0, before: '10', after: '20', calculated_value: '20',
              overridden: engineMode === 'override_lie' ? false : false, dependencies: ['a'] }]
          }
        }
      }
      return { ok: false, error: 'FORM_OPERATION_REFUSED' }
    }
  })

  process.env.WPT_DEV_FORM_COPY_SOURCE = srcPdf
  const picked = await handlers.get('formCopy:open')(event)
  await handlers.get('formCopy:fields')(event, picked.sourceId, 0)

  // AF-ipc-1: Mismatched source_sha256 to calcPreview rejected & mismatched reply rejected
  await assert.rejects(
    () => handlers.get('formCopy:calcPreview')(event, picked.sourceId, { source_sha256: altSha, changes: [] }),
    /changed/i
  )
  engineMode = 'bad_sha'
  await assert.rejects(
    () => handlers.get('formCopy:calcPreview')(event, picked.sourceId, { source_sha256: sha, changes: [] }),
    /verified/i
  )
  engineMode = 'normal'

  // AF-ipc-3: Disjoint override + reset & non-ASCII/non-calculated override rejected
  await assert.rejects(
    () => handlers.get('formCopy:calcPreview')(event, picked.sourceId, {
      source_sha256: sha, changes: [], overrides: { sum_a: '5' }, reset_overrides: ['sum_a']
    }),
    /Queue 1–24|parameters|override|reset/i
  )
  await assert.rejects(
    () => handlers.get('formCopy:calcPreview')(event, picked.sourceId, {
      source_sha256: sha, changes: [], overrides: { a: '5' }
    }),
    /calculated/i
  )

  // AF-ipc-4: Bogus preview_field_id rejected
  engineMode = 'bad_preview_id'
  await assert.rejects(
    () => handlers.get('formCopy:batchPreview')(event, picked.sourceId, {
      source_sha256: sha, changes: [{ page_index: 0, field_id: 'f1', value: '20' }]
    }),
    /does not match/i
  )
  engineMode = 'normal'

  // AF-ipc-5: All FORM_CALC_* error codes map cleanly
  for (const [code, rx] of [
    ['FORM_PROTECTED_FIELD', /protected/i],
    ['FORM_CALC_CYCLE', /cycle/i],
    ['FORM_CALC_UNKNOWN_REF', /unknown/i],
    ['FORM_CALC_DIV_ZERO', /zero/i],
    ['FORM_CALC_OVERFLOW', /limit/i],
    ['FORM_CALC_INVALID_INPUT', /numeric calculation/i],
    ['FORM_INVALID_DATE', /calendar date/i]
  ]) {
    forcedErr = code
    await assert.rejects(
      () => handlers.get('formCopy:calcPreview')(event, picked.sourceId, { source_sha256: sha, changes: [] }),
      rx
    )
  }

  console.log('PASS verify-forms-contracts: BigInt/calendar valuesMatchFormRequest, calcPreview binding, override guards & error mappings OK')
} finally {
  delete process.env.WPT_DEV_FORM_COPY_SOURCE
  await rm(root, { recursive: true, force: true })
}
