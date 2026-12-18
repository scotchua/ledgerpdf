/** Contract tests for AF-ipc-1..5: exact BigInt/calendar matching, calcPreview source/gen binding, and FORM_CALC_* mappings. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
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

  // Live Python Decimal vs TypeScript BigInt parity across all 6 rounding modes, positive, negative, ties & percent 1.005000000001% (AF-ipc-2)
  const pyExe = fileURLToPath(new URL('../../engine/.venv/bin/python', import.meta.url))
  const engRoot = fileURLToPath(new URL('../../engine', import.meta.url))
  const pyCases = [
    ['1.005000000001%', 'half_even', 2, '1.01%', '1.00%'],
    ['-1.005000000001%', 'half_even', 2, '-1.01%', '-1.00%'],
    ['1.005%', 'half_even', 2, '1.00%', '1.01%'],
    ['-1.005%', 'half_even', 2, '-1.00%', '-1.01%'],
    ['1.005%', 'half_up', 2, '1.01%', '1.00%'],
    ['-1.005%', 'half_up', 2, '-1.01%', '-1.00%'],
    ['1.005%', 'half_down', 2, '1.00%', '1.01%'],
    ['0.000000000001%', 'ceiling', 6, '0.000001%', '0.000000%'],
    ['-0.000000000001%', 'floor', 6, '-0.000001%', '0.000000%'],
    ['0.000000000001%', 'truncate', 6, '0.000000%', '0.000001%'],
    ['12.5', 'half_up', 2, '1,250.00%', '12.50%'],
    ['0.125', 'half_up', 2, '12.50%', '0.13%']
  ]
  const pyOut = spawnSync(pyExe, ['-c', `
import json, sys
from workpaper_engine.form_calc import evaluate_form
cases = json.loads(sys.argv[1])
out = [evaluate_form([{"name":"p","kind":"text","value":v,"format":{"kind":"percent","decimals":d,"rounding":m}}])["values"]["p"]
       for v, m, d, _, _ in cases]
print(json.dumps(out))
`, JSON.stringify(pyCases)], { cwd: engRoot, encoding: 'utf8' })
  assert.equal(pyOut.status, 0, pyOut.stderr)
  const pyVals = JSON.parse(pyOut.stdout)
  pyCases.forEach(([rawVal, mode, dec, expGood, expWrong], idx) => {
    assert.equal(pyVals[idx], expGood, `Python sanity failed for ${rawVal} ${mode}`)
    const fmt = { kind: 'percent', decimals: dec, rounding: mode }
    assert.equal(valuesMatchFormRequest('text', rawVal, expGood, { format: fmt }), true,
      `TS refused engine value ${expGood} for ${rawVal} (${mode})`)
    assert.equal(valuesMatchFormRequest('text', rawVal, expWrong, { format: fmt }), false,
      `TS wrongly accepted ${expWrong} for ${rawVal} (${mode})`)
  })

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
        if (engineMode === 'override_lie') {
          return {
            ok: true,
            result: {
              source_sha256: sha, page_count: 1, order: ['sum_a'],
              recalculated: [{ name: 'sum_a', field_id: 'f2', page_index: 0, before: '10', after: '5', calculated_value: '20', overridden: false, dependencies: ['a'] }]
            }
          }
        }
        if (engineMode === 'override_wrong_val') {
          return {
            ok: true,
            result: {
              source_sha256: sha, page_count: 1, order: ['sum_a'],
              recalculated: [{ name: 'sum_a', field_id: 'f2', page_index: 0, before: '10', after: '999', calculated_value: '20', overridden: true, dependencies: ['a'] }]
            }
          }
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
            recalculated: [{ name: 'sum_a', field_id: 'f2', page_index: 0, before: '10', after: engineMode === 'override_wrong_val' ? '999' : '5', calculated_value: '20',
              overridden: engineMode === 'override_lie' ? false : true, dependencies: ['a'] }]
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

  // AF-ipc-3: Disjoint override + reset, unknown override key & override value/flag echo mismatches rejected
  await assert.rejects(
    () => handlers.get('formCopy:calcPreview')(event, picked.sourceId, {
      source_sha256: sha, changes: [], overrides: { sum_a: '5' }, reset_overrides: ['sum_a']
    }),
    /Queue 1–24/
  )
  await assert.rejects(
    () => handlers.get('formCopy:calcPreview')(event, picked.sourceId, {
      source_sha256: sha, changes: [], overrides: { a: '5' }
    }),
    /calculated fields/i
  )
  await assert.rejects(
    () => handlers.get('formCopy:calcPreview')(event, picked.sourceId, {
      source_sha256: sha, changes: [], overrides: { ghost: '5' }
    }),
    /calculated fields/i
  )
  engineMode = 'override_lie'
  await assert.rejects(
    () => handlers.get('formCopy:calcPreview')(event, picked.sourceId, {
      source_sha256: sha, changes: [], overrides: { sum_a: '5' }
    }),
    /did not apply the requested override/i
  )
  await assert.rejects(
    () => handlers.get('formCopy:batchPreview')(event, picked.sourceId, {
      source_sha256: sha, changes: [{ page_index: 0, field_id: 'f1', value: '20' }], overrides: { sum_a: '5' }
    }),
    /did not apply the requested override/i
  )
  engineMode = 'override_wrong_val'
  await assert.rejects(
    () => handlers.get('formCopy:calcPreview')(event, picked.sourceId, {
      source_sha256: sha, changes: [], overrides: { sum_a: '5' }
    }),
    /did not apply the requested override/i
  )
  engineMode = 'normal'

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

  // 3. Test AF-agent-4 (same-length option/widget substitutions + tabOrderMode binding) & AF-ipc-6 strict default equality
  const mcpAuthorBundle = path.join(root, 'mcp-author.cjs')
  await build({
    entryPoints: [fileURLToPath(new URL('../src/mcp/form-author.ts', import.meta.url))],
    bundle: true, platform: 'node', format: 'cjs', outfile: mcpAuthorBundle, logLevel: 'silent'
  })
  const { parseFormAuthorPreview, parseFormAuthorApply } = require(mcpAuthorBundle)
  const pid = 'b'.repeat(64)
  const reqAuthor = [
    {
      kind: 'radio', name: 'r1', pageNumber: 1, rect: [0.1, 0.1, 0.3, 0.1],
      options: [
        { value: 'A', label: 'Opt A', rect: [0.1, 0.1, 0.04, 0.04], tabIndex: 0 },
        { value: 'B', label: 'Opt B', rect: [0.2, 0.1, 0.04, 0.04], tabIndex: 1 }
      ]
    },
    {
      kind: 'text', name: 't1', pageNumber: 1, rect: [0.1, 0.3, 0.2, 0.05],
      format: { kind: 'currency' },
      widgets: [{ pageNumber: 1, rect: [0.1, 0.3, 0.2, 0.05], tabIndex: 2 }]
    }
  ]
  const validEcho = {
    source_sha256: sha, preview_id: pid, page_count: 1, preview_page_number: 1, tab_order_mode: 'row', page_png: png,
    fields: [
      {
        kind: 'radio', name: 'r1', page_number: 1, rect: [0.1, 0.1, 0.3, 0.1],
        options: [
          { value: 'A', label: 'Opt A', page_number: 1, rect: [0.1, 0.1, 0.04, 0.04], tab_index: 0 },
          { value: 'B', label: 'Opt B', page_number: 1, rect: [0.2, 0.1, 0.04, 0.04], tab_index: 1 }
        ]
      },
      {
        kind: 'text', name: 't1', page_number: 1, rect: [0.1, 0.3, 0.2, 0.05],
        format: { kind: 'currency', decimals: 2, rounding: 'half_up', thousands_sep: true, negative_style: 'minus', currency_symbol: '$' },
        widgets: [{ page_number: 1, rect: [0.1, 0.3, 0.2, 0.05], tab_index: 2 }]
      }
    ]
  }
  assert.ok(parseFormAuthorPreview(validEcho, reqAuthor, 1, sha, 'row'))
  // Same-length option value swap, option rect shift, widget page swap, wrong tabOrderMode, wrong engine default rejected
  const subOptVal = structuredClone(validEcho); subOptVal.fields[0].options[0].value = 'EVIL'
  assert.throws(() => parseFormAuthorPreview(subOptVal, reqAuthor, 1, sha, 'row'), /FORM_SOURCE_CHANGED/)
  const subOptRect = structuredClone(validEcho); subOptRect.fields[0].options[0].rect = [0.5, 0.5, 0.04, 0.04]
  assert.throws(() => parseFormAuthorPreview(subOptRect, reqAuthor, 1, sha, 'row'), /FORM_SOURCE_CHANGED/)
  const subWidgetPage = structuredClone(validEcho); subWidgetPage.fields[1].widgets[0].rect = [0.5, 0.3, 0.2, 0.05]
  assert.throws(() => parseFormAuthorPreview(subWidgetPage, reqAuthor, 1, sha, 'row'), /FORM_SOURCE_CHANGED/)
  assert.throws(() => parseFormAuthorPreview(validEcho, reqAuthor, 1, sha, 'explicit'), /FORM_SOURCE_CHANGED/)
  const badDefault = structuredClone(validEcho); badDefault.fields[1].format.decimals = 0
  assert.throws(() => parseFormAuthorPreview(badDefault, reqAuthor, 1, sha, 'row'), /FORM_SOURCE_CHANGED/)
  assert.throws(() => parseFormAuthorApply({ ...subOptVal, output_path: '/tmp/out.pdf', output_sha256: sha }, reqAuthor, 1, sha, pid, 'row'), /FORM_SOURCE_CHANGED/)

  // Same-count option label swap and reorder (values, rects and tabs otherwise untouched)
  const subOptLabels = structuredClone(validEcho)
  subOptLabels.fields[0].options[0].label = 'Opt B'
  subOptLabels.fields[0].options[1].label = 'Opt A'
  assert.throws(() => parseFormAuthorPreview(subOptLabels, reqAuthor, 1, sha, 'row'), /FORM_SOURCE_CHANGED/)
  const subOptOrder = structuredClone(validEcho); subOptOrder.fields[0].options.reverse()
  assert.equal(subOptOrder.fields[0].options.length, validEcho.fields[0].options.length)
  assert.throws(() => parseFormAuthorPreview(subOptOrder, reqAuthor, 1, sha, 'row'), /FORM_SOURCE_CHANGED/)
  assert.throws(() => parseFormAuthorApply({ ...subOptOrder, output_path: '/tmp/out.pdf', output_sha256: sha }, reqAuthor, 1, sha, pid, 'row'), /FORM_SOURCE_CHANGED/)
  // Option tab swap and option page swap with an in-range page
  const subOptTabs = structuredClone(validEcho)
  subOptTabs.fields[0].options[0].tab_index = 1
  subOptTabs.fields[0].options[1].tab_index = 0
  assert.throws(() => parseFormAuthorPreview(subOptTabs, reqAuthor, 1, sha, 'row'), /FORM_SOURCE_CHANGED/)
  const subOptPage = structuredClone(validEcho); subOptPage.page_count = 2
  subOptPage.fields[0].options[1].page_number = 2
  assert.throws(() => parseFormAuthorPreview(subOptPage, reqAuthor, 1, sha, 'row'), /FORM_SOURCE_CHANGED/)
  // Actual widget page swap (same rect, in-range page) and widget tab swap
  const realWidgetPage = structuredClone(validEcho); realWidgetPage.page_count = 2
  realWidgetPage.fields[1].widgets[0].page_number = 2
  assert.deepEqual(realWidgetPage.fields[1].widgets[0].rect, validEcho.fields[1].widgets[0].rect)
  assert.throws(() => parseFormAuthorPreview(realWidgetPage, reqAuthor, 1, sha, 'row'), /FORM_SOURCE_CHANGED/)
  assert.throws(() => parseFormAuthorApply({ ...realWidgetPage, output_path: '/tmp/out.pdf', output_sha256: sha }, reqAuthor, 1, sha, pid, 'row'), /FORM_SOURCE_CHANGED/)
  const realWidgetTab = structuredClone(validEcho); realWidgetTab.fields[1].widgets[0].tab_index = 0
  assert.throws(() => parseFormAuthorPreview(realWidgetTab, reqAuthor, 1, sha, 'row'), /FORM_SOURCE_CHANGED/)
  const noWidgetTab = structuredClone(validEcho); delete noWidgetTab.fields[1].widgets[0].tab_index
  assert.throws(() => parseFormAuthorPreview(noWidgetTab, reqAuthor, 1, sha, 'row'), /FORM_SOURCE_CHANGED/)

  // 4. Direct MCP guard tests: formBatchMatchesRequest & verifyOverrideReplies (AF-agent-1, AF-agent-8)
  const mcpCopyBundle = path.join(root, 'mcp-copy.cjs')
  await build({
    entryPoints: [fileURLToPath(new URL('../src/mcp/form-copy.ts', import.meta.url))],
    bundle: true, platform: 'node', format: 'cjs', outfile: mcpCopyBundle, logLevel: 'silent'
  })
  const { formBatchMatchesRequest, verifyOverrideReplies, formBatchPreviewSchema, formBatchApplySchema,
    formFillMatchesMeta, formPreviewSchema } = require(mcpCopyBundle)

  const codeRect = [0.1, 0.1, 0.2, 0.04]
  const amtRect = [0.1, 0.2, 0.2, 0.04]
  const dateRect = [0.1, 0.3, 0.2, 0.04]
  const isoDateRect = [0.5, 0.3, 0.2, 0.04]
  const choiceRect = [0.5, 0.1, 0.2, 0.04]
  const sumRect = [0.5, 0.2, 0.2, 0.04]
  const currency = { kind: 'currency', decimals: 2, rounding: 'half_up', thousands_sep: true, negative_style: 'parens', currency_symbol: '$' }
  const codeMeta = { id: 'code-id', label: 'Code', kind: 'text', value: '', rect: codeRect }
  const amtMeta = { id: 'amt-id', label: 'Amount', name: 'amount', kind: 'text', value: '', rect: amtRect, format: currency }
  const dateMeta = { id: 'date-id', label: 'Close', name: 'close', kind: 'date', value: '', rect: dateRect, date_format: 'MM/DD/YYYY' }
  const isoDateMeta = { id: 'iso-id', label: 'Start', name: 'start', kind: 'date', value: '', rect: isoDateRect }
  const choiceMeta = { id: 'choice-id', label: 'Status', name: 'status', kind: 'choice', value: 'S', rect: choiceRect,
    options: [{ value: 'S', label: 'Single' }, { value: 'MFJ', label: 'Married Joint' }] }
  const sumMeta = { id: 'sum-id', label: 'Total', name: 'total', kind: 'text', value: '$10.00', rect: sumRect,
    read_only: true, allow_override: true, format: currency, calculation: { op: 'sum', fields: ['amount'] } }
  const lockedMeta = { ...sumMeta, id: 'locked-id', name: 'locked', allow_override: false }
  const metaById = new Map([codeMeta, amtMeta, dateMeta, isoDateMeta, choiceMeta, sumMeta, lockedMeta].map(m => [m.id, m]))
  const metaByName = new Map([amtMeta, dateMeta, isoDateMeta, choiceMeta, sumMeta, lockedMeta].map(m => [m.name, m]))
  const guard = { metaById, metaByName }
  const row = (meta, after, extra = {}) => ({ page_index: 0, field_id: meta.id, label: meta.label, kind: meta.kind,
    rect: [...meta.rect], before: meta.value, after,
    ...(meta.format ? { format: { ...meta.format } } : {}),
    ...(meta.date_format ? { date_format: meta.date_format } : {}), ...extra })
  const reply = (rows, extra = {}) => formBatchPreviewSchema.parse({
    source_sha256: sha, page_count: 2, preview_id: 'prev-1', changes: rows, ...extra })
  const req = (meta, value, pageNumber = 1) => ({ pageNumber, fieldId: meta.id, value })
  const without = (obj, key) => { const copy = structuredClone(obj); delete copy[key]; return copy }

  // AF-agent-8: plain text Code '0123' must never accept '123', even when the reply injects a number format
  const codeReq = [req(codeMeta, '0123')]
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123')]), codeReq, guard), true, 'plain text exact echo accepted')
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '123', { format: { kind: 'number', decimals: 0 } })]), codeReq, guard), false,
    'reply-injected number format must not normalize plain text')
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123', { format: { kind: 'number', decimals: 0 } })]), codeReq, guard), false,
    'reply-injected format on an unformatted field is a substitution')
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '123')]), codeReq, guard), false, 'leading zero dropped')
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123', { date_format: 'MM/DD/YYYY' })]), codeReq, guard), false,
    'reply-injected date_format on plain text refused')
  // Without independent metadata, the reply's own format is still never trusted
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '123', { format: { kind: 'number', decimals: 0 } })]), codeReq), false)
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123')]), codeReq), true)
  // Same guard across batch apply replies
  const applyOf = (rows) => formBatchApplySchema.parse({ source_sha256: sha, page_count: 2, preview_id: 'prev-1',
    changes: rows, output_path: '/tmp/stage.pdf', output_sha256: sha })
  assert.equal(formBatchMatchesRequest(applyOf([row(codeMeta, '0123')]), codeReq, guard), true)
  assert.equal(formBatchMatchesRequest(applyOf([row(codeMeta, '123', { format: { kind: 'number', decimals: 0 } })]), codeReq, guard), false)

  // Formatted currency: listed metadata decides; correct canonical values preserved
  const amtReq = [req(amtMeta, '1200.5')]
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50')]), amtReq, guard), true, 'canonical currency accepted')
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '($42.10)')]), [req(amtMeta, '-42.1')], guard), true, 'parens negative accepted')
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50', { format: { ...currency, decimals: 0 } })]), amtReq, guard), false,
    'substituted format spec refused')
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,201', { format: { ...currency, decimals: 0 } })]), amtReq, guard), false,
    'value formatted under substituted spec refused')
  assert.equal(formBatchMatchesRequest(reply([without(row(amtMeta, '1200.5'), 'format')]), amtReq, guard), false,
    'dropped format echo refused')
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.5')]), amtReq, guard), false, 'non-canonical currency refused')
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '1,200.50', { format: { ...currency, kind: 'number' } })]), amtReq, guard), false,
    'substituted format domain refused')

  // Dates: listed date_format (or its absence) is authoritative
  const dateReq = [req(dateMeta, '2026-04-15')]
  assert.equal(formBatchMatchesRequest(reply([row(dateMeta, '04/15/2026')]), dateReq, guard), true)
  assert.equal(formBatchMatchesRequest(reply([without(row(dateMeta, '2026-04-15'), 'date_format')]), dateReq, guard), false,
    'dropped date_format refused')
  assert.equal(formBatchMatchesRequest(reply([row(dateMeta, '15/04/2026', { date_format: 'DD/MM/YYYY' })]), dateReq, guard), false,
    'substituted date_format refused')
  const isoReq = [req(isoDateMeta, '2026-04-15')]
  assert.equal(formBatchMatchesRequest(reply([row(isoDateMeta, '2026-04-15')]), isoReq, guard), true)
  assert.equal(formBatchMatchesRequest(reply([row(isoDateMeta, '04/15/2026', { date_format: 'MM/DD/YYYY' })]), isoReq, guard), false,
    'reply-injected date_format on default ISO field refused')
  assert.equal(formBatchMatchesRequest(reply([row(isoDateMeta, '2026-04-15', { kind: 'text' })]), isoReq, guard), false, 'kind swap refused')

  // Identity, geometry, page, order and original-value echo
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123', { label: 'Other' })]), codeReq, guard), false, 'label swap')
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123', { rect: [...amtRect] })]), codeReq, guard), false, 'rect swap')
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123', { page_index: 1 })]), codeReq, guard), false, 'page swap')
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123', { page_index: 1 })]), [req(codeMeta, '0123', 2)], guard), true,
    'listed id on requested page 2 accepted')
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123', { field_id: 'amt-id' })]), codeReq, guard), false, 'field id swap')
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123', { before: 'old' })]), codeReq, guard), false, 'original value not echoed')
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123', { field_id: 'ghost' })]),
    [{ pageNumber: 1, fieldId: 'ghost', value: '0123' }], guard), false, 'unlisted field refused')
  const two = [req(codeMeta, '0123'), req(amtMeta, '1200.5')]
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123'), row(amtMeta, '$1,200.50')]), two, guard), true)
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50'), row(codeMeta, '0123')]), two, guard), false, 'reordered rows')
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123')]), two, guard), false, 'dropped row')
  assert.equal(formBatchMatchesRequest(reply([]), [], guard), false, 'empty plan refused')
  assert.equal(formBatchMatchesRequest(reply([row(choiceMeta, 'MFJ')]), [req(choiceMeta, 'MFJ')], guard), true)
  assert.equal(formBatchMatchesRequest(reply([row(choiceMeta, 'X')]), [req(choiceMeta, 'X')], guard), false, 'unlisted choice value')
  assert.equal(formBatchMatchesRequest(reply([row(choiceMeta, 'Married Joint')]), [req(choiceMeta, 'MFJ')], guard), false, 'label for value')

  // Overrides & resets (AF-agent-1)
  const ovRow = (meta, after, extra = {}) => ({ name: meta.name, field_id: meta.id, page_index: 0, before: meta.value,
    after, calculated_value: '$10.00', overridden: true, dependencies: ['amount'], ...extra })
  const ovOk = [ovRow(sumMeta, '$5.00')]
  assert.equal(verifyOverrideReplies(ovOk, { total: '5' }, undefined, metaByName), true, 'exact override accepted')
  assert.equal(verifyOverrideReplies(undefined, undefined, undefined, metaByName), true, 'no override ops')
  assert.equal(verifyOverrideReplies(ovOk, { total: '6' }, undefined, metaByName), false, 'wrong override value')
  assert.equal(verifyOverrideReplies([ovRow(sumMeta, '5')], { total: '5' }, undefined, metaByName), false, 'unformatted override echo')
  assert.equal(verifyOverrideReplies([ovRow(sumMeta, '$5.00', { overridden: false })], { total: '5' }, undefined, metaByName), false,
    'override flag lie')
  assert.equal(verifyOverrideReplies([ovRow(sumMeta, '$5.00', { field_id: 'amt-id' })], { total: '5' }, undefined, metaByName), false,
    'override row field id swap')
  assert.equal(verifyOverrideReplies([ovRow(sumMeta, '$5.00', { before: '$99.00' })], { total: '5' }, undefined, metaByName), false,
    'override row original value not echoed')
  assert.equal(verifyOverrideReplies([], { total: '5' }, undefined, metaByName), false, 'missing override row')
  assert.equal(verifyOverrideReplies([...ovOk, ...ovOk], { total: '5' }, undefined, metaByName), false, 'duplicate rows')
  assert.equal(verifyOverrideReplies([{ ...ovRow(sumMeta, '$5.00'), name: 'ghost' }], { ghost: '5' }, undefined, metaByName), false,
    'unknown override refused')
  assert.equal(verifyOverrideReplies([ovRow(amtMeta, '$5.00')], { amount: '5' }, undefined, metaByName), false, 'non-calculated override')
  assert.equal(verifyOverrideReplies([ovRow(lockedMeta, '$5.00')], { locked: '5' }, undefined, metaByName), false, 'override-locked field')
  assert.equal(verifyOverrideReplies(ovOk, { total: '5' }, ['total'], metaByName), false, 'override and reset overlap')
  const rstRow = (extra = {}) => ovRow(sumMeta, '$10.00', { overridden: false, ...extra })
  assert.equal(verifyOverrideReplies([rstRow()], undefined, ['total'], metaByName), true, 'exact reset accepted')
  assert.equal(verifyOverrideReplies([rstRow({ after: '$5.00' })], undefined, ['total'], metaByName), false, 'reset kept override value')
  assert.equal(verifyOverrideReplies([rstRow({ overridden: true })], undefined, ['total'], metaByName), false, 'reset flag lie')
  assert.equal(verifyOverrideReplies([rstRow({ field_id: 'code-id' })], undefined, ['total'], metaByName), false, 'reset row id swap')
  assert.equal(verifyOverrideReplies([{ ...rstRow(), name: 'ghost' }], undefined, ['ghost'], metaByName), false, 'unknown reset')
  // Override-only batch through formBatchMatchesRequest
  assert.equal(formBatchMatchesRequest(reply([], { recalculated: ovOk }), [], { ...guard, overrides: { total: '5' } }), true)
  assert.equal(formBatchMatchesRequest(reply([], { recalculated: ovOk }), [], { ...guard, overrides: { total: '5', ghost: '1' } }), false,
    'unknown override in batch refused')
  assert.equal(formBatchMatchesRequest(reply([], { recalculated: [rstRow({ after: '$5.00' })] }), [], { ...guard, resetOverrides: ['total'] }), false,
    'wrong reset result in batch refused')

  // FM3-1: every returned recalculated row is validated, even with no override or reset request
  const savedMeta = { ...sumMeta, id: 'saved-id', name: 'saved', value: '$7.00', rect: [0.5, 0.25, 0.2, 0.04], overridden: true }
  const lockedSavedMeta = { ...lockedMeta, id: 'locked-saved-id', name: 'locked_saved', value: '$7.00', overridden: true }
  const grandMeta = { ...sumMeta, id: 'grand-id', label: 'Grand', name: 'grand', value: '$10.00', rect: [0.5, 0.6, 0.2, 0.04],
    calculation: { op: 'sum', fields: ['total'] } }
  const fullByName = new Map([...metaByName, ...[savedMeta, lockedSavedMeta, grandMeta].map(m => [m.name, m])])
  const calcRow = (meta, after, extra = {}) => ovRow(meta, after, { overridden: false, calculated_value: after, ...extra })
  assert.equal(verifyOverrideReplies([calcRow(sumMeta, '$10.00')], undefined, undefined, fullByName), true,
    'plain recalculated row accepted without override ops')
  assert.equal(verifyOverrideReplies([ovRow(sumMeta, '$5.00')], undefined, undefined, fullByName), false,
    'unrequested new override refused when no override ops were sent')
  assert.equal(verifyOverrideReplies([ovRow(sumMeta, '$5.00')], undefined, undefined), false,
    'unrequested override refused without metadata')
  assert.equal(verifyOverrideReplies([ovRow(sumMeta, '$5.00'), ovRow(grandMeta, '$9.00')], { total: '5' }, undefined, fullByName), false,
    'extra unrequested override beside a requested one refused')
  assert.equal(verifyOverrideReplies([calcRow(sumMeta, '$10.00'), ovRow(grandMeta, '$9.00')], undefined, ['total'], fullByName), false,
    'extra unrequested override beside a reset refused')
  assert.equal(verifyOverrideReplies([ovRow(lockedMeta, '$5.00')], undefined, undefined, fullByName), false,
    'unexpected locked override refused')
  assert.equal(verifyOverrideReplies([ovRow(lockedSavedMeta, '$7.00')], undefined, undefined, fullByName), false,
    'override on a locked field refused even when metadata claims it was saved')
  assert.equal(verifyOverrideReplies([calcRow(sumMeta, '$5.00', { calculated_value: '$10.00' })], undefined, undefined, fullByName), false,
    'non-overridden row whose after differs from its calculated value refused')
  assert.equal(verifyOverrideReplies([calcRow(sumMeta, '$10.00', { name: 'ghost' })], undefined, undefined, fullByName), false,
    'unlisted extra row refused')
  assert.equal(verifyOverrideReplies([calcRow(amtMeta, '$10.00')], undefined, undefined, fullByName), false,
    'non-calculated extra row refused')
  assert.equal(verifyOverrideReplies([calcRow(sumMeta, '$10.00', { before: '$1.00' })], undefined, undefined, fullByName), false,
    'extra row original value not echoed')
  assert.equal(verifyOverrideReplies([calcRow(sumMeta, '$10.00', { field_id: 'grand-id' })], undefined, undefined, fullByName), false,
    'extra row field id swap')
  assert.equal(verifyOverrideReplies([calcRow(sumMeta, '$10.00'), calcRow(grandMeta, '$10.00', { field_id: 'sum-id' })],
    undefined, undefined), false, 'duplicate calculated field id refused')
  assert.equal(verifyOverrideReplies([calcRow(sumMeta, '$10.00'), calcRow(sumMeta, '$10.00')], undefined, undefined, fullByName), false,
    'duplicate calculated field name refused')

  // Legitimate already-saved overrides are preserved; silently dropping or altering them is refused
  assert.equal(verifyOverrideReplies([ovRow(savedMeta, '$7.00', { calculated_value: '$12.00' })], undefined, undefined, fullByName), true,
    'preserved existing override accepted')
  assert.equal(verifyOverrideReplies([calcRow(sumMeta, '$10.00'), ovRow(savedMeta, '$7.00', { calculated_value: '$12.00' })],
    { total: '10' }, undefined, fullByName), false, 'requested override must be flagged')
  assert.equal(verifyOverrideReplies([ovRow(sumMeta, '$10.00'), ovRow(savedMeta, '$7.00', { calculated_value: '$12.00' })],
    { total: '10' }, undefined, fullByName), true, 'new override beside a preserved existing override accepted')
  assert.equal(verifyOverrideReplies([ovRow(savedMeta, '$8.00', { calculated_value: '$12.00' })], undefined, undefined, fullByName), false,
    'existing override value altered')
  assert.equal(verifyOverrideReplies([calcRow(savedMeta, '$12.00')], undefined, undefined, fullByName), false,
    'existing override silently dropped')
  assert.equal(verifyOverrideReplies([calcRow(savedMeta, '$12.00')], undefined, ['saved'], fullByName), true,
    'explicit reset of an existing override accepted')
  assert.equal(verifyOverrideReplies([ovRow(savedMeta, '$3.00', { calculated_value: '$12.00' })], { saved: '3' }, undefined, fullByName), true,
    'replacing an existing override accepted')

  // Cross-page: each row must sit on a page where the field was independently listed
  const pagesByName = new Map([['total', new Set([0])], ['grand', new Set([1])], ['saved', new Set([0])],
    ['locked', new Set([0])]])
  const crossPage = [ovRow(sumMeta, '$5.00'), calcRow(grandMeta, '$5.00', { page_index: 1 })]
  assert.equal(verifyOverrideReplies(crossPage, { total: '5' }, undefined, fullByName, pagesByName), true,
    'cross-page dependent total accepted')
  assert.equal(verifyOverrideReplies([crossPage[0], { ...crossPage[1], page_index: 0 }], { total: '5' }, undefined, fullByName, pagesByName), false,
    'row page not where the field was listed')
  assert.equal(verifyOverrideReplies(crossPage, { total: '5' }, undefined, fullByName,
    new Map([['total', new Set([0])]])), false, 'row whose page metadata was never gathered refused')
  assert.equal(verifyOverrideReplies(crossPage, { total: '5' }, undefined, metaByName, pagesByName), false,
    'row whose field metadata was never gathered refused')
  const crossGuard = { metaById, metaByName: fullByName, pagesByName }
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50')], { recalculated: [calcRow(sumMeta, '$1,200.50'),
    calcRow(grandMeta, '$1,200.50', { page_index: 1 })] }), amtReq, crossGuard), true, 'cross-page batch recalculation accepted')
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50')], { recalculated: [calcRow(sumMeta, '$1,200.50'),
    ovRow(savedMeta, '$7.00', { calculated_value: '$1,200.50' })] }), amtReq, crossGuard), true,
    'batch preserving an existing override accepted')
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50')], { recalculated: [ovRow(sumMeta, '$5.00')] }), amtReq, crossGuard), false,
    'batch with no override ops refuses an unrequested override row')
  assert.equal(formBatchMatchesRequest(applyOf([row(amtMeta, '$1,200.50')]), amtReq, crossGuard), true)
  assert.equal(formBatchMatchesRequest(formBatchApplySchema.parse({ source_sha256: sha, page_count: 2, preview_id: 'prev-1',
    changes: [row(amtMeta, '$1,200.50')], recalculated: [ovRow(lockedMeta, '$5.00')], output_path: '/tmp/stage.pdf', output_sha256: sha }),
  amtReq, crossGuard), false, 'batch apply with an unexpected locked override refused')
  assert.equal(formBatchMatchesRequest(formBatchApplySchema.parse({ source_sha256: sha, page_count: 2, preview_id: 'prev-1',
    changes: [row(amtMeta, '$1,200.50')], recalculated: [calcRow(lockedMeta, '$5.00')], output_path: '/tmp/stage.pdf', output_sha256: sha }),
  amtReq, crossGuard), true, 'control: the same locked row unflagged is accepted, so the refusal above is the lock')

  // FM3-2: direct changes targeting read_only or calculated fields are refused
  const roMeta = { id: 'ro-id', label: 'Ref', name: 'ref', kind: 'text', value: '', rect: [0.1, 0.5, 0.2, 0.04], read_only: true }
  const calcEditableMeta = { ...grandMeta, id: 'calc-edit-id', name: 'calc_edit', read_only: undefined }
  const directGuard = { metaById: new Map([...metaById, ...[roMeta, calcEditableMeta].map(m => [m.id, m])]), metaByName: fullByName }
  assert.equal(formBatchMatchesRequest(reply([row(lockedMeta, '$5.00')]), [req(lockedMeta, '5')], directGuard), false,
    'direct change to a locked calculated field refused')
  assert.equal(formBatchMatchesRequest(reply([row(sumMeta, '$5.00')]), [req(sumMeta, '5')], directGuard), false,
    'direct change to an overridable calculated field refused')
  assert.equal(formBatchMatchesRequest(reply([row(roMeta, 'X')]), [req(roMeta, 'X')], directGuard), false,
    'direct change to a read-only field refused')
  assert.equal(formBatchMatchesRequest(reply([row(calcEditableMeta, '$5.00')]), [req(calcEditableMeta, '5')], directGuard), false,
    'direct change to a calculated field without read_only refused')
  assert.equal(formBatchMatchesRequest(applyOf([row(lockedMeta, '$5.00')]), [req(lockedMeta, '5')], directGuard), false,
    'direct change to a locked field refused on apply')
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50')]), amtReq, directGuard), true, 'editable control still accepted')

  // Single-field fill guard
  const fillReply = (meta, after, extra = {}) => formPreviewSchema.parse({ source_sha256: sha, page_count: 2, page_index: 0,
    field_id: meta.id, before: meta.value, after, rect: [...meta.rect], preview_id: 'p1', ...extra })
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '1200.5', { recalculated: [calcRow(sumMeta, '$1,200.50')] }), amtMeta, fullByName,
    pagesByName), true, 'single fill with listed recalculation accepted')
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '1200.5', { recalculated: [ovRow(sumMeta, '$5.00')] }), amtMeta, fullByName,
    pagesByName), false, 'single fill with an unrequested override row refused')
  assert.equal(formFillMatchesMeta(fillReply(roMeta, 'X'), roMeta, fullByName), false, 'single fill on a read-only field refused')
  assert.equal(formFillMatchesMeta(fillReply(lockedMeta, '5'), lockedMeta, fullByName), false, 'single fill on a locked calculated field refused')
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '1200.5', { before: 'old' }), amtMeta, fullByName), false, 'single fill before mismatch')
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '1200.5'), undefined, fullByName), false, 'single fill on unlisted field refused')

  console.log('PASS verify-forms-contracts: BigInt/calendar valuesMatchFormRequest, percent live Python parity, calcPreview/override guards, AF-agent-4 substitutions, AF-agent-1/8 MCP batch guards, FM3-1 full recalculated-row validation & FM3-2 protected direct-change refusals & error mappings OK')
} finally {
  delete process.env.WPT_DEV_FORM_COPY_SOURCE
  await rm(root, { recursive: true, force: true })
}
