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
  for (const kind of ['currency', 'number', 'percent']) {
    const spec = { format: { kind, decimals: 2 } }
    assert.equal(valuesMatchFormRequest('text', '', '', spec), true)
    assert.equal(valuesMatchFormRequest('text', ' ', '', spec), false)
    assert.equal(valuesMatchFormRequest('text', '0', '', spec), false)
    assert.equal(valuesMatchFormRequest('text', '', '0.00', spec), false)
  }
  const exactMoney = { format: { kind: 'currency', decimals: 2 }, preserve_input_precision: true }
  for (const [input, output, matches] of [
    ['-0.004', '-$0.00', true], ['-0.004', '$0.00', false], ['0.004', '-$0.00', false],
    ['-0.000', '$0.00', true], ['-0.000', '-$0.00', false], ['-0.005', '-$0.01', true]
  ]) assert.equal(valuesMatchFormRequest('text', input, output, exactMoney), matches, input + ' as ' + output)
  assert.equal(valuesMatchFormRequest('text', '-0.004', '-$0.00', { format: exactMoney.format }), false)
  assert.equal(valuesMatchFormRequest('text', '-0.004', '($0.00)', {
    ...exactMoney, format: { ...exactMoney.format, negative_style: 'parens' }
  }), true)
  assert.equal(valuesMatchFormRequest('text', '-0.00001', '0.00%', {
    ...exactMoney, format: { kind: 'percent', decimals: 2 }
  }), true)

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
    formFillMatchesMeta, formPreviewSchema, formPageFieldKey, formCalcMatchesRequest, parseFormCalcManifest,
    parseFormCalcReply } = require(mcpCopyBundle)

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
  // Listed metadata is bound to a 1-based physical page + field id (FG3-2). codeMeta is also listed on page 2.
  const byPage = (entries) => new Map(entries.map(([pageNumber, m]) => [formPageFieldKey(pageNumber, m.id), m]))
  const metaByPageField = byPage([...[codeMeta, amtMeta, dateMeta, isoDateMeta, choiceMeta, sumMeta, lockedMeta]
    .map(m => [1, m]), [2, codeMeta]])
  const metaByName = new Map([amtMeta, dateMeta, isoDateMeta, choiceMeta, sumMeta, lockedMeta].map(m => [m.name, m]))
  // Expected calculated set (R3-CALC-1) is mandatory; these direct-change cases return no calculated rows.
  const guard = { metaByPageField, metaByName, pagesByName: new Map(), expectedCalculated: new Set() }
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
  // Without independent metadata, the reply's own format is still never trusted, and the guard fails closed
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '123', { format: { kind: 'number', decimals: 0 } })]), codeReq), false)
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123')]), codeReq), false,
    'exact echo refused without an independent listing and expected calculated set')
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123')]), codeReq, { ...guard, expectedCalculated: undefined }), false,
    'exact echo refused without an expected calculated set')
  assert.equal(formBatchMatchesRequest(reply([row(codeMeta, '0123')]), codeReq, { ...guard, metaByPageField: undefined }), false,
    'exact echo refused without page-bound listed metadata')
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
  const totalOnly = { ...guard, pagesByName: new Map([['total', new Set([0])]]), expectedCalculated: new Set(['total']) }
  assert.equal(formBatchMatchesRequest(reply([], { recalculated: ovOk }), [], { ...totalOnly, overrides: { total: '5' } }), true)
  assert.equal(formBatchMatchesRequest(reply([], { recalculated: ovOk }), [], { ...totalOnly, overrides: { total: '5', ghost: '1' } }), false,
    'unknown override in batch refused')
  assert.equal(formBatchMatchesRequest(reply([], { recalculated: [rstRow({ after: '$5.00' })] }), [], { ...totalOnly, resetOverrides: ['total'] }), false,
    'wrong reset result in batch refused')
  assert.equal(formBatchMatchesRequest(reply([], { recalculated: ovOk }), [], { ...guard, overrides: { total: '5' } }), false,
    'calculated row outside the expected calculated set refused')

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
  // Each case names the exact calculated set the original document listing would expect.
  const crossGuard = (names) => ({ metaByPageField, metaByName: fullByName, pagesByName, expectedCalculated: new Set(names) })
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50')], { recalculated: [calcRow(sumMeta, '$1,200.50'),
    calcRow(grandMeta, '$1,200.50', { page_index: 1 })] }), amtReq, crossGuard(['total', 'grand'])), true,
    'cross-page batch recalculation accepted')
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50')], { recalculated: [calcRow(sumMeta, '$1,200.50'),
    ovRow(savedMeta, '$7.00', { calculated_value: '$1,200.50' })] }), amtReq, crossGuard(['total', 'saved'])), true,
    'batch preserving an existing override accepted')
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50')], { recalculated: [ovRow(sumMeta, '$5.00')] }), amtReq,
    crossGuard(['total'])), false, 'batch with no override ops refuses an unrequested override row')
  assert.equal(formBatchMatchesRequest(applyOf([row(amtMeta, '$1,200.50')]), amtReq, crossGuard([])), true)
  assert.equal(formBatchMatchesRequest(formBatchApplySchema.parse({ source_sha256: sha, page_count: 2, preview_id: 'prev-1',
    changes: [row(amtMeta, '$1,200.50')], recalculated: [ovRow(lockedMeta, '$5.00')], output_path: '/tmp/stage.pdf', output_sha256: sha }),
  amtReq, crossGuard(['locked'])), false, 'batch apply with an unexpected locked override refused')
  assert.equal(formBatchMatchesRequest(formBatchApplySchema.parse({ source_sha256: sha, page_count: 2, preview_id: 'prev-1',
    changes: [row(amtMeta, '$1,200.50')], recalculated: [calcRow(lockedMeta, '$5.00')], output_path: '/tmp/stage.pdf', output_sha256: sha }),
  amtReq, crossGuard(['locked'])), true, 'control: the same locked row unflagged is accepted, so the refusal above is the lock')

  // FM3-2: direct changes targeting read_only or calculated fields are refused
  const roMeta = { id: 'ro-id', label: 'Ref', name: 'ref', kind: 'text', value: '', rect: [0.1, 0.5, 0.2, 0.04], read_only: true }
  const calcEditableMeta = { ...grandMeta, id: 'calc-edit-id', name: 'calc_edit', read_only: undefined }
  const directGuard = { metaByPageField: new Map([...metaByPageField, ...byPage([roMeta, calcEditableMeta].map(m => [1, m]))]),
    metaByName: fullByName, pagesByName: new Map(), expectedCalculated: new Set() }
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

  // Single-field fill guard: (reply, request, page-bound listed meta, calculated guard)
  const fillReply = (meta, after, extra = {}) => formPreviewSchema.parse({ source_sha256: sha, page_count: 2, page_index: 0,
    field_id: meta.id, before: meta.value, after, rect: [...meta.rect], preview_id: 'p1', ...extra })
  const fillReq = (meta, value, pageNumber = 1) => ({ pageNumber, fieldId: meta.id, value })
  const noCalc = { metaByName: fullByName, pagesByName, expectedCalculated: new Set() }
  const totalCalc = { metaByName: fullByName, pagesByName, expectedCalculated: new Set(['total']) }
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '$1,200.50', { recalculated: [calcRow(sumMeta, '$1,200.50')] }),
    fillReq(amtMeta, '1200.5'), amtMeta, totalCalc), true, 'single fill with listed recalculation accepted')
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '$1,200.50', { recalculated: [ovRow(sumMeta, '$5.00')] }),
    fillReq(amtMeta, '1200.5'), amtMeta, totalCalc), false, 'single fill with an unrequested override row refused')
  assert.equal(formFillMatchesMeta(fillReply(roMeta, 'X'), fillReq(roMeta, 'X'), roMeta, noCalc), false, 'single fill on a read-only field refused')
  assert.equal(formFillMatchesMeta(fillReply(lockedMeta, '5'), fillReq(lockedMeta, '5'), lockedMeta, noCalc), false,
    'single fill on a locked calculated field refused')
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '$1,200.50', { before: 'old' }), fillReq(amtMeta, '1200.5'), amtMeta, noCalc), false,
    'single fill before mismatch')
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '$1,200.50'), fillReq(amtMeta, '1200.5'), undefined, noCalc), false,
    'single fill on unlisted field refused')

  // FG3-1 / R3-AGENT8-2: single fill pinned to original metadata (exact rect, choice membership, normalization)
  assert.equal(formFillMatchesMeta(fillReply(codeMeta, '0123'), fillReq(codeMeta, '0123'), codeMeta, noCalc), true,
    'control: plain text exact echo accepted')
  assert.equal(formFillMatchesMeta(fillReply(codeMeta, '123'), fillReq(codeMeta, '0123'), codeMeta, noCalc), false,
    'single fill plain text leading zero dropped')
  assert.equal(formFillMatchesMeta(fillReply(codeMeta, '0123', { rect: [...amtRect] }), fillReq(codeMeta, '0123'), codeMeta, noCalc), false,
    'single fill rect swap')
  assert.equal(formFillMatchesMeta(fillReply(codeMeta, '0123', { rect: [0.1000001, 0.1, 0.2, 0.04] }), fillReq(codeMeta, '0123'),
    codeMeta, noCalc), false, 'single fill rect is exact, not approximate')
  assert.equal(formFillMatchesMeta(fillReply(codeMeta, '0123', { page_index: 1 }), fillReq(codeMeta, '0123'), codeMeta, noCalc), false,
    'single fill page swap')
  assert.equal(formFillMatchesMeta(fillReply(codeMeta, '0123'), { ...fillReq(codeMeta, '0123'), fieldId: 'amt-id' }, codeMeta, noCalc), false,
    'single fill request id differs from listed id')
  assert.equal(formFillMatchesMeta(fillReply(codeMeta, '0123'), fillReq(codeMeta, '0123'), codeMeta, undefined), false,
    'single fill refused without an expected calculated set')
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '$1,200.50'), fillReq(amtMeta, '1200.5'), amtMeta, noCalc), true,
    'single fill formatted numeric normalized under listed format accepted')
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '1200.5'), fillReq(amtMeta, '1200.5'), amtMeta, noCalc), false,
    'single fill raw echo under a listed currency format refused')
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '$1,200.5'), fillReq(amtMeta, '1200.5'), amtMeta, noCalc), false,
    'single fill non-canonical currency refused')
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '$1,201.00'), fillReq(amtMeta, '1200.5'), amtMeta, noCalc), false,
    'single fill wrong numeric value refused')
  const amtSet = { ...amtMeta, value: '$5.00' }
  assert.equal(formFillMatchesMeta(fillReply(amtSet, ''), fillReq(amtSet, ''), amtSet, noCalc), true, 'single fill clears a formatted field')
  assert.equal(formFillMatchesMeta(fillReply(amtSet, '$0.00'), fillReq(amtSet, ''), amtSet, noCalc), false,
    'single fill clear may not become a value')
  assert.equal(formFillMatchesMeta(fillReply(choiceMeta, 'MFJ'), fillReq(choiceMeta, 'MFJ'), choiceMeta, noCalc), true,
    'control: listed choice export value accepted')
  assert.equal(formFillMatchesMeta(fillReply(choiceMeta, 'X'), fillReq(choiceMeta, 'X'), choiceMeta, noCalc), false,
    'single fill unlisted choice value refused')
  assert.equal(formFillMatchesMeta(fillReply(choiceMeta, 'Married Joint'), fillReq(choiceMeta, 'Married Joint'), choiceMeta, noCalc), false,
    'single fill choice label is not an export value')
  assert.equal(formFillMatchesMeta(fillReply(choiceMeta, 'Married Joint'), fillReq(choiceMeta, 'MFJ'), choiceMeta, noCalc), false,
    'single fill choice label returned for value refused')
  assert.equal(formFillMatchesMeta(fillReply(dateMeta, '04/15/2026'), fillReq(dateMeta, '2026-04-15'), dateMeta, noCalc), true,
    'single fill date normalized under listed date_format accepted')
  assert.equal(formFillMatchesMeta(fillReply(dateMeta, '2026-04-15'), fillReq(dateMeta, '2026-04-15'), dateMeta, noCalc), false,
    'single fill date not normalized under listed date_format refused')
  const cbMeta = { id: 'cb-id', label: 'Reviewed', name: 'reviewed', kind: 'checkbox', value: false, rect: [0.8, 0.8, 0.04, 0.04] }
  assert.equal(formFillMatchesMeta(fillReply(cbMeta, true), fillReq(cbMeta, true), cbMeta, noCalc), true, 'control: checkbox accepted')
  assert.equal(formFillMatchesMeta(fillReply(cbMeta, 'true'), fillReq(cbMeta, 'true'), cbMeta, noCalc), false,
    'single fill checkbox with a string value refused')

  // FG3-2: direct-change metadata binds by physical page + field id; same id on adjacent pages never collapses
  const linkedP1 = { id: 'linked-id', label: 'Entity', name: 'entity', kind: 'text', value: '', rect: [0.1, 0.7, 0.3, 0.04] }
  const linkedP2 = { ...linkedP1, rect: [0.1, 0.1, 0.3, 0.04] }
  const linkedListing = byPage([[1, linkedP1], [2, linkedP2], [1, amtMeta]])
  const linkedGuard = { metaByPageField: linkedListing, ...noCalc }
  const linkedReq = (pageNumber) => [{ pageNumber, fieldId: 'linked-id', value: 'Acme' }]
  assert.equal(formBatchMatchesRequest(reply([row(linkedP2, 'Acme', { page_index: 1 })]), linkedReq(2), linkedGuard), true,
    'linked widget on page 2 matched to its page 2 listing')
  assert.equal(formBatchMatchesRequest(reply([row(linkedP1, 'Acme', { page_index: 1 })]), linkedReq(2), linkedGuard), false,
    'page 2 change carrying the page 1 widget rect refused (no collapse into the first page)')
  assert.equal(formBatchMatchesRequest(reply([row(linkedP1, 'Acme')]), linkedReq(1), linkedGuard), true,
    'linked widget on page 1 matched to its page 1 listing')
  assert.equal(formBatchMatchesRequest(reply([row(linkedP2, 'Acme')]), linkedReq(1), linkedGuard), false,
    'page 1 change carrying the page 2 widget rect refused')
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50', { page_index: 1 })]), [req(amtMeta, '1200.5', 2)], linkedGuard), false,
    'wrong page: field listed only on page 1 refused on page 2')
  assert.equal(formBatchMatchesRequest(reply([row(linkedP2, 'Acme', { page_index: 1 }), row(amtMeta, '$1,200.50', { page_index: 1 })]),
    [...linkedReq(2), req(amtMeta, '1200.5', 2)], linkedGuard), false, 'missing page + id pair is never skipped')
  assert.equal(formFillMatchesMeta(fillReply(linkedP2, 'Acme', { page_index: 1 }), fillReq(linkedP2, 'Acme', 2),
    linkedListing.get(formPageFieldKey(2, 'linked-id')), noCalc), true, 'single fill on the page 2 linked widget accepted')
  assert.equal(formFillMatchesMeta(fillReply(linkedP1, 'Acme', { page_index: 1 }), fillReq(linkedP1, 'Acme', 2),
    linkedListing.get(formPageFieldKey(2, 'linked-id')), noCalc), false, 'single fill page 2 with the page 1 rect refused')
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '$1,200.50', { page_index: 1 }), fillReq(amtMeta, '1200.5', 2),
    linkedListing.get(formPageFieldKey(2, 'amt-id')), noCalc), false, 'single fill on a page where the id was not listed refused')

  // R3-CALC-1: the exact expected calculated set is required; omitted rows or arrays are refused
  const sameAndCross = [calcRow(sumMeta, '$1,200.50'), calcRow(grandMeta, '$1,200.50', { page_index: 1 })]
  const bothCalc = { metaByName: fullByName, pagesByName, expectedCalculated: new Set(['total', 'grand']) }
  const expectBoth = bothCalc.expectedCalculated
  assert.equal(verifyOverrideReplies(sameAndCross, undefined, undefined, fullByName, pagesByName, expectBoth), true,
    'control: complete same-page and cross-page calculated set accepted')
  assert.equal(verifyOverrideReplies([sameAndCross[1]], undefined, undefined, fullByName, pagesByName, expectBoth), false,
    'omitted same-page total refused')
  assert.equal(verifyOverrideReplies([sameAndCross[0]], undefined, undefined, fullByName, pagesByName, expectBoth), false,
    'omitted downstream cross-page total refused')
  assert.equal(verifyOverrideReplies(undefined, undefined, undefined, fullByName, pagesByName, expectBoth), false,
    'entire recalculated array missing refused')
  assert.equal(verifyOverrideReplies([], undefined, undefined, fullByName, pagesByName, expectBoth), false, 'empty recalculated array refused')
  assert.equal(verifyOverrideReplies([...sameAndCross, ovRow(savedMeta, '$7.00', { calculated_value: '$12.00' })],
    undefined, undefined, fullByName, pagesByName, expectBoth), false, 'row outside the expected calculated set refused')
  assert.equal(verifyOverrideReplies(undefined, undefined, undefined, fullByName, pagesByName, new Set()), true,
    'control: document with no calculated fields and no rows accepted')
  assert.equal(verifyOverrideReplies(sameAndCross, undefined, undefined, fullByName, undefined, expectBoth), false,
    'expected set without page metadata refused')
  assert.equal(verifyOverrideReplies(sameAndCross, undefined, undefined, undefined, pagesByName, expectBoth), false,
    'expected set without stored field metadata refused')
  // Single fill path
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '$1,200.50', { recalculated: sameAndCross }), fillReq(amtMeta, '1200.5'),
    amtMeta, bothCalc), true, 'control: single fill with the complete calculated set accepted')
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '$1,200.50', { recalculated: [sameAndCross[1]] }), fillReq(amtMeta, '1200.5'),
    amtMeta, bothCalc), false, 'single fill omitting the same-page total refused')
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '$1,200.50', { recalculated: [sameAndCross[0]] }), fillReq(amtMeta, '1200.5'),
    amtMeta, bothCalc), false, 'single fill omitting the downstream cross-page total refused')
  assert.equal(formFillMatchesMeta(fillReply(amtMeta, '$1,200.50'), fillReq(amtMeta, '1200.5'), amtMeta, bothCalc), false,
    'single fill with the recalculated array missing refused')
  // Batch preview and apply paths
  const batchCalc = { metaByPageField, ...bothCalc }
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50')], { recalculated: sameAndCross }), amtReq, batchCalc), true,
    'control: batch with the complete calculated set accepted')
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50')], { recalculated: [sameAndCross[1]] }), amtReq, batchCalc), false,
    'batch omitting the same-page total refused')
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50')], { recalculated: [sameAndCross[0]] }), amtReq, batchCalc), false,
    'batch omitting the downstream cross-page total refused')
  assert.equal(formBatchMatchesRequest(reply([row(amtMeta, '$1,200.50')]), amtReq, batchCalc), false,
    'batch with the recalculated array missing refused')
  assert.equal(formBatchMatchesRequest(applyOf([row(amtMeta, '$1,200.50')]), amtReq, batchCalc), false,
    'batch apply with the recalculated array missing refused')
  // Calculation preview path
  const calcReply = (rows, order = rows.map(r => r.name)) => parseFormCalcReply({ source_sha256: sha, page_count: 2, order, recalculated: rows })
  assert.equal(formCalcMatchesRequest(calcReply(sameAndCross), undefined, undefined, bothCalc), true,
    'control: calc preview with the complete calculated set accepted')
  assert.equal(formCalcMatchesRequest(calcReply([sameAndCross[1]]), undefined, undefined, bothCalc), false,
    'calc preview omitting the same-page total refused')
  assert.equal(formCalcMatchesRequest(calcReply([sameAndCross[0]]), undefined, undefined, bothCalc), false,
    'calc preview omitting the downstream cross-page total refused')
  assert.equal(formCalcMatchesRequest(calcReply([]), undefined, undefined, bothCalc), false, 'calc preview with no rows refused')
  assert.equal(formCalcMatchesRequest(calcReply(sameAndCross, ['grand', 'total']), undefined, undefined, bothCalc), false,
    'calc preview rows out of reported order refused')
  assert.equal(formCalcMatchesRequest(calcReply(sameAndCross, ['total']), undefined, undefined, bothCalc), false,
    'calc preview order omitting a row refused')
  assert.equal(formCalcMatchesRequest(calcReply(sameAndCross), undefined, undefined, undefined), false,
    'calc preview refused without an expected calculated set')
  assert.equal(formCalcMatchesRequest(calcReply([ovRow(sumMeta, '$5.00'), calcRow(grandMeta, '$5.00', { page_index: 1 })]),
    { total: '5' }, undefined, bothCalc), true, 'control: calc preview override with the downstream total accepted')
  assert.equal(formCalcMatchesRequest(calcReply([ovRow(sumMeta, '$5.00')]), { total: '5' }, undefined, bothCalc), false,
    'calc preview override omitting the downstream cross-page total refused')

  // Opt-in original calculated-field manifest from one form_fields listing
  const manifestOf = (entries, extra = {}) => ({ source_sha256: sha, page_count: 2, page_index: 0, field_count: 0, fields: [],
    ...(entries === undefined ? {} : { calculated_fields: entries }), ...extra })
  const manifest = parseFormCalcManifest(manifestOf([{ page_index: 0, field: sumMeta }, { page_index: 1, field: grandMeta }]), sha, 2)
  assert.deepEqual([...manifest.expectedCalculated].sort(), ['grand', 'total'])
  assert.deepEqual([...manifest.pagesByName.get('grand')], [1])
  assert.equal(manifest.metaByName.get('total').value, '$10.00')
  assert.equal(formCalcMatchesRequest(calcReply(sameAndCross), undefined, undefined, manifest), true,
    'control: parsed manifest drives the calculated-set check')
  assert.equal(parseFormCalcManifest(manifestOf([]), sha, 2).expectedCalculated.size, 0, 'empty manifest parsed')
  assert.throws(() => parseFormCalcManifest(manifestOf(undefined), sha, 2), 'listing without a manifest (unsupported engine) refused')
  assert.throws(() => parseFormCalcManifest(manifestOf([{ page_index: 0, field: sumMeta }, { page_index: 0, field: { ...sumMeta, id: 'x-id' } }]),
    sha, 2), 'duplicate manifest name refused')
  assert.throws(() => parseFormCalcManifest(manifestOf([{ page_index: 0, field: sumMeta }, { page_index: 1, field: { ...grandMeta, id: 'sum-id' } }]),
    sha, 2), 'duplicate manifest id refused')
  assert.throws(() => parseFormCalcManifest(manifestOf([{ page_index: 2, field: sumMeta }]), sha, 2), 'manifest page out of range refused')
  assert.throws(() => parseFormCalcManifest(manifestOf([{ page_index: 0, field: amtMeta }]), sha, 2), 'non-calculated manifest entry refused')
  assert.throws(() => parseFormCalcManifest(manifestOf([{ page_index: 0, field: sumMeta }]), altSha, 2), /FORM_SOURCE_CHANGED/,
    'manifest from another source refused')
  assert.throws(() => parseFormCalcManifest(manifestOf([{ page_index: 0, field: sumMeta }]), sha, 3), /FORM_SOURCE_CHANGED/,
    'manifest page count mismatch refused')

  console.log('PASS verify-forms-contracts: BigInt/calendar valuesMatchFormRequest, percent live Python parity, calcPreview/override guards, AF-agent-4 substitutions, AF-agent-1/8 MCP batch guards, FM3-1 full recalculated-row validation, FM3-2 protected direct-change refusals, FG3-1 single-fill metadata pinning, FG3-2 page-bound metadata, R3-CALC-1 exact calculated set & error mappings OK')
} finally {
  delete process.env.WPT_DEV_FORM_COPY_SOURCE
  await rm(root, { recursive: true, force: true })
}
