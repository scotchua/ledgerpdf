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

  console.log('PASS verify-forms-contracts: BigInt/calendar valuesMatchFormRequest, percent live Python parity, calcPreview/override guards, AF-agent-4 substitutions & error mappings OK')
} finally {
  delete process.env.WPT_DEV_FORM_COPY_SOURCE
  await rm(root, { recursive: true, force: true })
}
