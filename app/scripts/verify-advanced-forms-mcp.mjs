/** End-to-end public MCP parity & security tests for FORM-04 & FORM-05. Synthetic PDFs only. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { chmodSync, copyFileSync, existsSync, mkdtempSync, readFileSync, readdirSync, rmSync, mkdirSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out/mcp-server.cjs')

const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-adv-forms-mcp-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-adv-forms-denied-'))
const profile = isolatedAgentAccess(root, [root])
const source = path.join(root, 'workpaper.pdf')
const outside = path.join(deniedRoot, 'outside.pdf')
const authored = path.join(root, 'workpaper-authored.pdf')
const filled = path.join(root, 'workpaper-filled.pdf')
const overridden = path.join(root, 'workpaper-overridden.pdf')
const resetOut = path.join(root, 'workpaper-reset.pdf')
const readonlyDir = path.join(root, 'readonly-dir')
const sha = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')

let client
try {
  const made = spawnSync(PY, ['-c', `
from reportlab.pdfgen.canvas import Canvas
import sys
c = Canvas(sys.argv[1], pagesize=(612, 792), invariant=1)
c.drawString(72, 740, 'Synthetic Schedule A')
c.showPage()
c.drawString(72, 740, 'Synthetic Summary Page')
c.showPage()
c.save()
`, source], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(made.status, 0, made.stderr)
  copyFileSync(source, outside)
  mkdirSync(readonlyDir)

  client = new Client({ name: 'verify-advanced-forms-mcp', version: '1.0.0' })
  await client.connect(new StdioClientTransport({
    command: process.execPath,
    args: [SERVER],
    env: {
      ...process.env,
      ...profile.env,
      WPT_NO_LIVE: '1',
      WPT_LIVE_ENDPOINT: path.join(root, 'no-live.json')
    }
  }))

  const tools = (await client.listTools()).tools.map((t) => t.name)
  assert(tools.includes('form_calc_preview'), 'missing form_calc_preview tool')

  async function call(name, args) {
    const reply = await client.callTool({ name, arguments: args })
    const content = reply.content ?? []
    const body = content.map((p) => p.text ?? '').join('\n')
    assert(!/iVBORw0KGgo|traceback/i.test(body), `private bytes or traceback leaked in MCP text: ${body}`)
    return { error: !!reply.isError, body, content }
  }
  async function ok(name, args) {
    const r = await call(name, args)
    assert(!r.error, `${name} failed: ${r.body}`)
    const parsed = JSON.parse(r.body)
    assert.equal(parsed.ok, true)
    return parsed.result
  }
  async function fail(name, args, pattern, label) {
    const r = await call(name, args)
    assert(r.error, `${label}: expected error, got ${r.body}`)
    assert.match(r.body, pattern, `${label}: unexpected error ${r.body}`)
    assert(!r.body.includes(source) && !r.body.includes(outside), `${label}: leaked filesystem path`)
    return r.body
  }

  const srcSha = sha(source)
  const fields = [
    {
      kind: 'text', name: 'rev_a', description: 'Line A Revenue', required: true,
      pageNumber: 1, rect: [0.1, 0.15, 0.25, 0.05], tabIndex: 0,
      format: { kind: 'currency', decimals: 2, negative_style: 'parens' }
    },
    {
      kind: 'text', name: 'rev_b', description: 'Line B Revenue',
      pageNumber: 1, rect: [0.5, 0.15, 0.25, 0.05], tabIndex: 1,
      format: { kind: 'currency', decimals: 2, negative_style: 'parens' }
    },
    {
      kind: 'text', name: 'total_rev', description: 'Total Revenue', readOnly: true, allowOverride: true,
      pageNumber: 2, rect: [0.1, 0.20, 0.30, 0.05], tabIndex: 0,
      format: { kind: 'currency', decimals: 2, negative_style: 'parens' },
      calculation: { op: 'sum', fields: ['rev_a', 'rev_b'] }
    },
    {
      kind: 'date', name: 'close_date', description: 'Close Date', dateFormat: 'MM/DD/YYYY',
      pageNumber: 1, rect: [0.1, 0.30, 0.25, 0.05], tabIndex: 2
    },
    {
      kind: 'dropdown', name: 'status', description: 'Status',
      pageNumber: 1, rect: [0.5, 0.30, 0.25, 0.05], tabIndex: 3,
      options: [{ value: 'S', label: 'Single' }, { value: 'MFJ', label: 'Married Joint' }]
    },
    {
      kind: 'radio', name: 'basis', description: 'Basis',
      pageNumber: 1, rect: [0.1, 0.45, 0.35, 0.05],
      options: [
        { value: 'Cash', label: 'Cash Basis', rect: [0.1, 0.45, 0.04, 0.04], tabIndex: 4 },
        { value: 'Accrual', label: 'Accrual Basis', rect: [0.25, 0.45, 0.04, 0.04], tabIndex: 5 }
      ]
    },
    { kind: 'checkbox', name: 'reviewed', description: 'Reviewed', pageNumber: 2, rect: [0.1, 0.35, 0.04, 0.04], tabIndex: 1 },
    { kind: 'signature', name: 'signer', description: 'Signer Slot', pageNumber: 2, rect: [0.1, 0.60, 0.35, 0.06], tabIndex: 2 },
    {
      kind: 'text', name: 'pct_even', description: 'Percent Tie', pageNumber: 2, rect: [0.5, 0.35, 0.25, 0.05], tabIndex: 3,
      format: { kind: 'percent', decimals: 2, rounding: 'half_even' }
    },
    {
      kind: 'text', name: 'locked_sum', description: 'Locked Total', readOnly: true, allowOverride: false,
      pageNumber: 2, rect: [0.5, 0.20, 0.28, 0.05], tabIndex: 4,
      format: { kind: 'currency', decimals: 2, negative_style: 'parens' },
      calculation: { op: 'sum', fields: ['rev_a', 'rev_b'] }
    }
  ]

  // 1. Author preview & apply
  const aPrev = await ok('form_author_preview', {
    path: source, expectedSha256: srcSha, fields, previewPageNumber: 1, tabOrderMode: 'explicit'
  })
  assert.equal(typeof aPrev.previewId, 'string')
  assert(aPrev.previewId.length === 64, 'aPrev.previewId must be 64-hex string')

  // Stale/replay guard: modified plan with old previewId must be refused without mutating source
  const tamperedFields = fields.map((f, i) => i === 0 ? { ...f, rect: [0.12, 0.15, 0.25, 0.05] } : f)
  await fail('form_author_apply', {
    path: source, expectedSha256: srcSha, fields: tamperedFields, previewPageNumber: 1,
    tabOrderMode: 'explicit', previewId: aPrev.previewId, output: path.join(root, 'tampered.pdf')
  }, /FORM_SOURCE_CHANGED/, 'replay with modified plan')
  assert.equal(sha(source), srcSha, 'source mutated after replay refusal')

  // Same-count option label swap/reorder and real page/tab swaps (rects unchanged) must not reuse a stale previewId
  const byFieldName = (name, patch) => fields.map((f) => f.name === name ? patch(structuredClone(f)) : f)
  const replayTampers = [
    ['dropdown label swap', byFieldName('status', (f) => ({ ...f, options: [
      { value: 'S', label: 'Married Joint' }, { value: 'MFJ', label: 'Single' }] }))],
    ['radio option reorder', byFieldName('basis', (f) => ({ ...f, options: [...f.options].reverse() }))],
    ['radio option tab swap', byFieldName('basis', (f) => ({ ...f, options: [
      { ...f.options[0], tabIndex: f.options[1].tabIndex }, { ...f.options[1], tabIndex: f.options[0].tabIndex }] }))],
    ['field tab swap', fields.map((f) => f.name === 'rev_a' ? { ...f, tabIndex: 1 } : f.name === 'rev_b' ? { ...f, tabIndex: 0 } : f)],
    ['field page swap', byFieldName('signer', (f) => ({ ...f, pageNumber: 1 }))]
  ]
  for (const [label, tampered] of replayTampers) {
    assert.equal(tampered.length, fields.length, `${label}: field count changed`)
    const out = path.join(root, `tampered-${label.replace(/\W+/g, '-')}.pdf`)
    await fail('form_author_apply', {
      path: source, expectedSha256: srcSha, fields: tampered, previewPageNumber: 1,
      tabOrderMode: 'explicit', previewId: aPrev.previewId, output: out
    }, /^FORM_SOURCE_CHANGED$/, `replay with ${label}`)
    assert(!existsSync(out), `${label}: output written`)
    assert.equal(sha(source), srcSha, `${label}: source mutated`)
  }

  // Unauthorized source outside approved root (AF-tests-2 & AF-tests-4 exact single code)
  const outsideSha = sha(outside)
  await fail('form_author_preview', {
    path: outside, expectedSha256: srcSha, fields, previewPageNumber: 1
  }, /^FORM_ACCESS_DENIED$/, 'unauthorized outside path')
  assert.equal(sha(outside), outsideSha, 'outside file mutated after access refusal')
  assert.equal(sha(source), srcSha)

  // Same-name source overwrite refusal (AF-tests-4 exact single code)
  await fail('form_author_apply', {
    path: source, expectedSha256: srcSha, fields, previewPageNumber: 1,
    tabOrderMode: 'explicit', previewId: aPrev.previewId, output: source
  }, /^FORM_OUTPUT_EXISTS$/, 'same-name overwrite refusal')
  assert.equal(sha(source), srcSha)

  // Valid author apply
  await ok('form_author_apply', {
    path: source, expectedSha256: srcSha, fields, previewPageNumber: 1,
    tabOrderMode: 'explicit', previewId: aPrev.previewId, output: authored
  })
  assert(existsSync(authored))
  assert.equal(sha(source), srcSha, 'source mutated during valid apply')

  // Changed source between preview & apply must fail cleanly
  const changedSrc = path.join(root, 'mutable.pdf')
  copyFileSync(source, changedSrc)
  const mutPrev = await ok('form_author_preview', {
    path: changedSrc, expectedSha256: sha(changedSrc), fields: [fields[3]], previewPageNumber: 1
  })
  assert(typeof mutPrev.previewId === 'string' && mutPrev.previewId.length === 64)
  const origDigest = sha(changedSrc)
  spawnSync(PY, ['-c', 'import pathlib, sys; p=pathlib.Path(sys.argv[1]); p.write_bytes(p.read_bytes()+b"\\n% changed\\n")', changedSrc])
  await fail('form_author_apply', {
    path: changedSrc, expectedSha256: origDigest, fields: [fields[3]], previewPageNumber: 1,
    previewId: mutPrev.previewId, output: path.join(root, 'mut-out.pdf')
  }, /FORM_SOURCE_CHANGED/, 'changed source between preview and apply')

  // Denied write directory must refuse and leave no temp/stage files
  if (process.platform !== 'win32') {
    chmodSync(readonlyDir, 0o500)
    try {
      await fail('form_author_apply', {
        path: source, expectedSha256: srcSha, fields, previewPageNumber: 1,
        tabOrderMode: 'explicit', previewId: aPrev.previewId, output: path.join(readonlyDir, 'denied.pdf')
      }, /^FORM_WRITE_FAILED$/, 'denied write folder')
      assert.deepEqual(readdirSync(readonlyDir), [])
      assert.equal(sha(source), srcSha)
    } finally {
      chmodSync(readonlyDir, 0o700)
    }
  }

  // 2. Inspect, calc preview, batch fill, override, reset & refusals (AF-tests-2..5, AF-agent-7..8)
  const aSha = sha(authored)
  const p1 = await ok('form_fields', { path: authored, pageNumber: 1, expectedSha256: aSha })
  const p2 = await ok('form_fields', { path: authored, pageNumber: 2, expectedSha256: aSha })
  const byName = Object.fromEntries([...p1.fields, ...p2.fields].map((f) => [f.name ?? f.label, { ...f, pg: p1.fields.includes(f) ? 1 : 2 }]))

  // Negative fill refusals: signature slot fill, calculated direct fill, non-numeric input, override on non-calc
  await fail('form_batch_preview', {
    path: authored, sourceSha256: aSha,
    changes: [{ pageNumber: 2, fieldId: byName.signer.id, value: 'Signed' }]
  }, /FORM_PROTECTED_FIELD/, 'signature direct fill refused')
  await fail('form_batch_preview', {
    path: authored, sourceSha256: aSha,
    changes: [{ pageNumber: 2, fieldId: byName.total_rev.id, value: '999' }]
  }, /FORM_PROTECTED_FIELD/, 'calculated read-only direct fill refused')
  await fail('form_batch_preview', {
    path: authored, sourceSha256: aSha,
    changes: [{ pageNumber: 1, fieldId: byName.rev_a.id, value: 'abc5' }]
  }, /FORM_CALC_INVALID_INPUT/, 'invalid numeric rejected')
  await fail('form_batch_preview', {
    path: authored, sourceSha256: aSha, changes: [], overrides: { rev_a: '100' }
  }, /^FORM_CALC_UNKNOWN_REF$/, 'override on non-calculated field refused')
  await fail('form_batch_preview', {
    path: authored, sourceSha256: aSha, changes: [], overrides: { locked_sum: '100' }
  }, /^FORM_CALC_INVALID_SPEC$/, 'override on allowOverride:false field refused (AF-tests-5)')
  await fail('form_batch_preview', {
    path: authored, sourceSha256: aSha, changes: [], overrides: { total_rev: 'not-num' }
  }, /^FORM_CALC_INVALID_INPUT$/, 'non-numeric override refused')
  assert.equal(sha(authored), aSha, 'authored mutated during refusals')

  // R3-CALC-1: the engine's opt-in calculated-field manifest lists every calculated field once, on its physical page
  const probe = spawnSync(PY, ['-c', `
import json, sys
from workpaper_engine.form_copy import form_fields
listed = form_fields({"path": sys.argv[1], "page_index": 0, "include_calculated_manifest": True})
plain = form_fields({"path": sys.argv[1], "page_index": 0})
print(json.dumps({"manifest": sorted([e["page_index"], e["field"]["name"], e["field"]["id"]] for e in listed["calculated_fields"]),
                  "plain_has_manifest": "calculated_fields" in plain}))
`, authored], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(probe.status, 0, probe.stderr)
  const probed = JSON.parse(probe.stdout)
  assert.equal(probed.plain_has_manifest, false, 'calculated-field manifest must stay opt-in')
  assert.deepEqual(probed.manifest, [[1, 'locked_sum', byName.locked_sum.id], [1, 'total_rev', byName.total_rev.id]],
    'manifest must list every calculated field on its own page')

  // FG3-1: single fill is checked against listed metadata, so a formatted numeric value is accepted once normalized
  const single = await ok('form_fill_preview', {
    path: authored, pageNumber: 1, fieldId: byName.rev_a.id, sourceSha256: aSha, value: '1200.5'
  })
  assert.equal(single.after, '$1,200.50', 'single fill returns the listed currency format')
  assert.deepEqual((single.recalculated ?? []).map((r) => r.name).sort(), ['locked_sum', 'total_rev'],
    'single fill returns every calculated field, including cross-page totals')
  const singleOut = path.join(root, 'workpaper-single.pdf')
  await ok('form_fill_apply', {
    path: authored, pageNumber: 1, fieldId: byName.rev_a.id, sourceSha256: aSha, value: '1200.5',
    previewId: single.preview_id, output: singleOut
  })
  assert(existsSync(singleOut), 'single fill apply output missing')
  assert.equal(sha(authored), aSha, 'authored mutated during single fill apply')
  await fail('form_fill_preview', {
    path: authored, pageNumber: 1, fieldId: byName.status.id, sourceSha256: aSha, value: 'X'
  }, /^FORM_INVALID_VALUE$/, 'single fill unlisted choice value refused')
  await fail('form_fill_preview', {
    path: authored, pageNumber: 1, fieldId: byName.status.id, sourceSha256: aSha, value: 'Married Joint'
  }, /^FORM_INVALID_VALUE$/, 'single fill choice label is not an export value')

  // FG3-2: a field id is bound to the physical page it was listed on
  await fail('form_fill_preview', {
    path: authored, pageNumber: 2, fieldId: byName.rev_a.id, sourceSha256: aSha, value: '1200.5'
  }, /^FORM_UNSUPPORTED_FIELD$/, 'single fill on a page where the field id is not listed')
  await fail('form_batch_preview', {
    path: authored, sourceSha256: aSha, changes: [{ pageNumber: 2, fieldId: byName.rev_a.id, value: '1' }]
  }, /^FORM_UNSUPPORTED_FIELD$/, 'batch change on a page where the field id is not listed')
  await fail('form_calc_preview', {
    path: authored, sourceSha256: aSha, changes: [{ pageNumber: 2, fieldId: byName.rev_a.id, value: '1' }]
  }, /^FORM_UNSUPPORTED_FIELD$/, 'calc preview change on a page where the field id is not listed')
  assert.equal(sha(authored), aSha, 'authored mutated during page-binding refusals')

  const batchChanges = [
    { pageNumber: 1, fieldId: byName.rev_a.id, value: '1200.50' },
    { pageNumber: 1, fieldId: byName.rev_b.id, value: '300.50' },
    { pageNumber: 1, fieldId: byName.close_date.id, value: '2026-04-15' },
    { pageNumber: 1, fieldId: byName.status.id, value: 'MFJ' },
    { pageNumber: 1, fieldId: byName.basis.id, value: 'Accrual' },
    { pageNumber: 2, fieldId: byName.reviewed.id, value: true },
    { pageNumber: 2, fieldId: byName.pct_even.id, value: '1.005000000001%' }
  ]
  const calcRes = await ok('form_calc_preview', { path: authored, sourceSha256: aSha, changes: batchChanges })
  const totalRec = calcRes.recalculated.find((r) => r.name === 'total_rev')
  assert.equal(totalRec.after, '$1,501.00')
  assert.deepEqual(calcRes.recalculated.map((r) => r.name).sort(), ['locked_sum', 'total_rev'],
    'calc preview returns every calculated field')

  const bPrev = await ok('form_batch_preview', { path: authored, sourceSha256: aSha, changes: batchChanges })
  assert.equal(bPrev.changes.find((c) => c.fieldId === byName.pct_even.id).after, '1.01%')
  assert.equal(typeof bPrev.preview_id, 'string')
  assert(bPrev.preview_id.length === 64)
  await ok('form_batch_apply', { path: authored, sourceSha256: aSha, changes: batchChanges, previewId: bPrev.preview_id, output: filled })
  assert.equal(sha(authored), aSha)

  const filledSha = sha(filled)
  const ovPrev = await ok('form_batch_preview', {
    path: filled, sourceSha256: filledSha, changes: [], overrides: { total_rev: '2000' }
  })
  assert.equal(typeof ovPrev.preview_id, 'string')
  assert(ovPrev.preview_id.length === 64)
  const ovRec1 = ovPrev.recalculated.find((r) => r.name === 'total_rev')
  assert.equal(ovRec1.after, '$2,000.00')
  assert.equal(ovRec1.overridden, true)

  // Changed override with unchanged previewId must fail (AF-agent-7).
  await fail('form_batch_apply', {
    path: filled, sourceSha256: filledSha, changes: [], overrides: { total_rev: '2001' },
    previewId: ovPrev.preview_id, output: path.join(root, 'tampered-ov.pdf')
  }, /^FORM_SOURCE_CHANGED$/, 'override tampered with stale previewId')
  assert.equal(sha(filled), filledSha)

  await ok('form_batch_apply', {
    path: filled, sourceSha256: filledSha, changes: [], overrides: { total_rev: '2000' },
    previewId: ovPrev.preview_id, output: overridden
  })
  assert.equal(sha(authored), aSha, 'authored mutated during override apply')
  assert.equal(sha(filled), filledSha)

  const ovSha = sha(overridden)
  const rstPrev = await ok('form_batch_preview', {
    path: overridden, sourceSha256: ovSha, changes: [], resetOverrides: ['total_rev']
  })
  assert.equal(typeof rstPrev.preview_id, 'string')
  assert(rstPrev.preview_id.length === 64)
  const rstRec1 = rstPrev.recalculated.find((r) => r.name === 'total_rev')
  assert.equal(rstRec1.after, '$1,501.00')
  assert.equal(rstRec1.overridden, false)
  await ok('form_batch_apply', {
    path: overridden, sourceSha256: ovSha, changes: [], resetOverrides: ['total_rev'],
    previewId: rstPrev.preview_id, output: resetOut
  })
  assert.equal(sha(authored), aSha, 'authored mutated during reset apply')
  assert.equal(sha(filled), filledSha, 'filled mutated during reset apply')
  assert.equal(sha(overridden), ovSha)

  // Verify final reopened PDF independently with python oracle
  const verify = spawnSync(PY, ['-c', `
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(sys.argv[1])))
from tools.forms_validation.oracle import verify_pdf_contract
res = verify_pdf_contract(pathlib.Path(sys.argv[2]), source_path=pathlib.Path(sys.argv[3]), expected={
    'values': {'rev_a': '$1,200.50', 'rev_b': '$300.50', 'total_rev': '$1,501.00', 'close_date': '04/15/2026',
               'status': 'MFJ', 'basis': 'Accrual', 'reviewed': True, 'pct_even': '1.01%', 'locked_sum': '$1,501.00'},
    'unsigned_signatures': ['signer'],
})
assert res['readers']['pypdf']['status'] == 'PASS'
assert res['readers']['pypdfium2']['status'] == 'PASS'
`, path.resolve(APP, '..'), resetOut, authored], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(verify.status, 0, verify.stderr || verify.stdout)

  console.log('PASS verify-advanced-forms-mcp: author/fill/calc/override/reset, stale/replay/unauthorized/same-name/changed-source/denied-write & oracle OK')
} finally {
  await client?.close().catch(() => {})
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
