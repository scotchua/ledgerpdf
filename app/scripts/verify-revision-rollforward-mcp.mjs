/** Public stdio MCP + CLI parity acceptance for document revision comparison and rollforward (RF-1..RF-13). */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '..', 'engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out', 'mcp-server.cjs')
const PARSE_CJS = path.join(APP, 'out', 'verify-revision-parse-session.cjs')
assert(existsSync(SERVER), 'run npm run build:mcp first')

// Bundle real parseSession verifier
const ESBUILD = path.join(APP, 'node_modules', '.bin', process.platform === 'win32' ? 'esbuild.cmd' : 'esbuild')
const bundleRes = spawnSync(
  ESBUILD,
  [path.join(APP, 'scripts', 'verify-revision-parse-session.ts'),
    '--bundle', '--platform=node', '--format=cjs', `--outfile=${PARSE_CJS}`, '--log-level=warning'],
  { cwd: APP, encoding: 'utf8' }
)
assert.equal(bundleRes.status, 0, bundleRes.stderr || String(bundleRes.error))

const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-rev-mcp-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-rev-mcp-denied-'))
const beforePdf = path.join(root, 'prior-workpaper.pdf')
const afterPdf = path.join(root, 'revised-packet.pdf')
const priorBinderPdf = path.join(root, 'prior-binder.pdf')
const wrongBinderPdf = path.join(root, 'wrong-binder.pdf')
const reorderedBinderPdf = path.join(root, 'reordered-binder.pdf')
const rollOutPdf = path.join(root, 'rollforward-out.pdf')
const reportDir = path.join(root, 'reports-out')
const outsidePdf = path.join(deniedRoot, 'outside.pdf')
const access = isolatedAgentAccess(path.join(root, 'agent-profile'), [root])
const sha256 = (p) => createHash('sha256').update(readFileSync(p)).digest('hex')

function buildFixtures() {
  const pyCode = `
import hashlib, json, os, sys
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
from workpaper_engine import binder as binder_mod

before_p, after_p, prior_binder_p, wrong_binder_p, reordered_binder_p, outside_p = sys.argv[1:]

def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()

def make_doc(path, pages):
    c = Canvas(path, pagesize=(612, 792), invariant=1)
    for lines in pages:
        y = 720
        for line in lines:
            c.drawString(54, y, line)
            y -= 18
        c.showPage()
    c.save()

make_doc(before_p, [
    ['Balance Sheet FY2024', 'December 31, 2025', 'Cash and Equivalents     2024     2023', 'Cash Reserve             $10,000.00   $9,500.00', 'Supplies                 2000', 'Open Variance            $250.00      $0.00'],
    ['Notes to Financial Statements', 'Significant Accounting Policies', 'Revenue recognition follows ASC 606'],
    ['Schedule B - Debt Rollforward', 'Term Loan A              $50,000.00   $55,000.00', 'Interest Expense         $2,100.00    $2,400.00'],
])
make_doc(after_p, [
    ['Cover Sheet - Revised Audit Packet 2025', 'Prepared for External Review Only'],
    ['Balance Sheet FY2024', 'December 31, 2026', 'Cash and Equivalents     2024     2023', 'Cash Reserve             $10,000.01   $9,500.00', 'Supplies                 2050', 'Open Variance            $250.00      $0.00'],
    ['Notes to Financial Statements', 'Significant Accounting Policies', 'Revenue recognition follows ASC 606'],
    ['Schedule B - Debt Rollforward', 'Term Loan A              $50,000.00   $55,000.00', 'Interest Expense         $2,100.00    $2,400.00'],
])
make_doc(outside_p, ['UNAPPROVED SECRET PAGE'])

other_p = str(Path(before_p).parent / 'other.pdf')
make_doc(other_p, [['Other A'], ['Other B'], ['Other C']])

def export_real_binder(src_p, out_p, reorder=False):
    st = os.stat(src_p)
    s_sha = sha(src_p)
    idxs = [2, 1, 0] if reorder else [0, 1, 2]
    pages = [{'id': f'pg_{i}', 'source': 'B', 'index': src_idx, 'rotate': 0, 'w': 612, 'h': 792} for i, src_idx in enumerate(idxs)]
    now = '2026-12-21T12:00:00.000Z'
    session = {
        'formatVersion': 15,
        'sources': [{
            'id': 'B', 'path': src_p, 'name': Path(src_p).name, 'nPages': 3, 'kind': 'pdf',
            'fingerprint': {'sha256': s_sha, 'size': int(st.st_size), 'mtime_ns': int(st.st_mtime_ns)},
            'outline': [],
        }],
        'pages': pages,
        'seq': 20,
        'bookmarks': [{'id': 'bm_1', 'page': 'pg_0', 'title': 'Balance Sheet', 'depth': 0}],
        'marks': [
            {'id': 'mk_1', 'kind': 'tick', 'page': 'pg_0', 'nx': 0.5, 'ny': 0.25, 'size': 24, 'note': 'Agreed to bank stmt', 'refTarget': 'pg_2', 'created': now},
            {'id': 'mk_2', 'kind': 'note', 'page': 'pg_1', 'nx': 0.3, 'ny': 0.4, 'size': 24, 'note': 'Unchanged note', 'created': now},
        ],
        'links': [
            {'id': 'lk_1', 'page': 'pg_0', 'target': 'pg_1', 'rect': [0.1, 0.2, 0.3, 0.25], 'label': 'Tie to notes', 'created': now},
        ],
        'tapes': [
            {'id': 'tp_1', 'page': 'pg_1', 'nx': 0.6, 'ny': 0.6, 'title': 'Note tie', 'entries': [{'value': 50.0, 'op': '+'}], 'created': now},
        ],
        'shapes': [
            {'id': 'sh_1', 'page': 'pg_1', 'kind': 'rect', 'nx': 0.1, 'ny': 0.1, 'nx2': 0.2, 'ny2': 0.2, 'color': 'blue', 'width': 1.5, 'created': now},
        ],
        'footingExceptions': [
            {'id': 'fx_250', 'page': 'pg_0', 'actor': 'human', 'detail': 'Unresolved $250 variance', 'tapeId': 'tp_1', 'markId': 'mk_1', 'created': now, 'followUps': []},
            {
                'id': 'fx_waived', 'page': 'pg_0', 'actor': 'human', 'detail': 'Prior waived $50 variance', 'created': now, 'followUps': [],
                'disposition': {'decision': 'waived', 'reason': 'Prior immaterial waiver', 'by': 'SE', 'at': now, 'actor': 'human'},
            },
        ],
        'statuses': {'pg_0': {'status': 'reviewed', 'by': 'SE', 'at': now}},
        'sectionSignoffs': [{
            'id': 'so_1', 'role': 'reviewer', 'initials': 'SE', 'date': '2026-12-21', 'at': now,
            'actor': 'human', 'title': 'Balance Sheet',
            'pages': [{'id': 'pg_0', 'fingerprint': s_sha, 'sourceIndex': 0}],
        }],
    }
    binder_mod.export_binder({
        'sources': {'B': src_p},
        'pages': pages,
        'bookmarks': [{'title': 'Balance Sheet', 'page': 'pg_0', 'children': []}],
        'annotations': [],
        'links': [],
        'flatten': False,
        'session': session,
        'output': out_p,
    })

export_real_binder(before_p, prior_binder_p, reorder=False)
export_real_binder(other_p, wrong_binder_p, reorder=False)
export_real_binder(before_p, reordered_binder_p, reorder=True)
`
  const res = spawnSync(PY, ['-c', pyCode, beforePdf, afterPdf, priorBinderPdf, wrongBinderPdf, reorderedBinderPdf, outsidePdf], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(res.status, 0, res.stderr || res.stdout)
}

function readEmbeddedSession(pdfPath) {
  const py = `
import json, pikepdf, sys
from workpaper_engine import session_store
with pikepdf.open(sys.argv[1]) as pdf:
    print(json.dumps(session_store.read_session(pdf)['session']))
`
  const res = spawnSync(PY, ['-c', py, pdfPath], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(res.status, 0, res.stderr)
  return JSON.parse(res.stdout)
}

function callCli(cmdObj) {
  const res = spawnSync(PY, ['-m', 'workpaper_engine.cli'], {
    cwd: ENGINE,
    input: JSON.stringify(cmdObj),
    encoding: 'utf8'
  })
  assert.equal(res.status, 0, res.stderr || res.stdout)
  return JSON.parse(res.stdout)
}

function parseTool(reply) {
  const txt = reply.content?.[0]?.text ?? ''
  return JSON.parse(txt)
}

let client
try {
  buildFixtures()
  const origBeforeSha = sha256(beforePdf)
  const origAfterSha = sha256(afterPdf)
  const origBinderSha = sha256(priorBinderPdf)

  // Verify prior binder session passes real parseSession!
  const priorCheck = spawnSync(process.execPath, [PARSE_CJS], {
    input: JSON.stringify({ session: readEmbeddedSession(priorBinderPdf) }),
    encoding: 'utf8'
  })
  assert.equal(priorCheck.status, 0, priorCheck.stderr || String(priorCheck.error))

  const cliAlign = callCli({ cmd: 'revision_index_align', beforePath: beforePdf, afterPath: afterPdf })
  assert.equal(cliAlign.ok, true)

  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' }
  })
  client = new Client({ name: 'wpt-rev-mcp-check', version: '1.0.0' })
  await client.connect(transport)

  // Outside approved folder MUST be refused
  const denied = parseTool(await client.callTool({
    name: 'revision_compare_start',
    arguments: { beforePath: outsidePdf, afterPath: afterPdf }
  }))
  assert.equal(denied.ok, false)
  assert.match(denied.error, /approved/i)

  const start = parseTool(await client.callTool({
    name: 'revision_compare_start',
    arguments: { beforePath: beforePdf, afterPath: afterPdf }
  }))
  assert.equal(start.ok, true, JSON.stringify(start))
  const { runId, summary, beforeSha256, afterSha256 } = start.result
  assert.equal(beforeSha256, origBeforeSha)
  assert.equal(afterSha256, origAfterSha)
  assert.deepEqual(summary, cliAlign.result.alignment.summary)
  assert.equal(summary.matchedCount, 3)
  assert.equal(summary.addedCount, 1)

  // Negative control
  assert.throws(() => assert.deepEqual(summary, { ...summary, matchedCount: 999 }))

  // Paging + status
  const pageRes = parseTool(await client.callTool({
    name: 'revision_compare_page',
    arguments: { runId, section: 'mappings', offset: 0, limit: 10 }
  }))
  assert.equal(pageRes.ok, true)
  assert.equal(pageRes.result.items.length, 3)

  // RF-13: calling evidence twice on same page pair must NOT duplicate financial findings!
  const ev1 = parseTool(await client.callTool({
    name: 'revision_compare_evidence',
    arguments: { runId, beforePageNumber: 1, afterPageNumber: 2 }
  }))
  assert.equal(ev1.ok, true, JSON.stringify(ev1))
  assert.equal(ev1.result.financial.oneCentChangeCount >= 1, true)
  // RF-9: bare 2000 -> 2050 is flagged to check, NOT a confirmed finding; December 31 date has NO finding!
  assert.equal(ev1.result.financial.flaggedYearCount >= 1, true, 'RF-9: expected flaggedYearCount >= 1')
  assert.equal(
    ev1.result.financial.flaggedYearChecks.some((f) => f.label === 'Supplies' && f.message === 'may be a year, check'),
    true,
    'RF-9: expected Supplies bare 2000->2050 flagged'
  )
  assert.equal(
    ev1.result.financial.findings.some((f) => f.label === 'Supplies' || f.label === 'December'),
    false,
    'RF-9: Supplies bare year & December date must NOT appear in confirmed findings'
  )
  assert.equal(ev1.result.diff.beforeImage, undefined)
  const st1 = parseTool(await client.callTool({ name: 'revision_compare_status', arguments: { runId } }))
  assert.equal(st1.result.flaggedYearChecksRecorded >= 1, true, 'RF-9: status must report flaggedYearChecksRecorded')
  const ev2 = parseTool(await client.callTool({
    name: 'revision_compare_evidence',
    arguments: { runId, beforePageNumber: 1, afterPageNumber: 2 }
  }))
  assert.equal(ev2.ok, true)
  const st2 = parseTool(await client.callTool({ name: 'revision_compare_status', arguments: { runId } }))
  assert.equal(st2.result.financialFindingsRecorded, st1.result.financialFindingsRecorded, 'RF-13: duplicate findings detected')
  assert.equal(st2.result.flaggedYearChecksRecorded, st1.result.flaggedYearChecksRecorded, 'RF-13: duplicate flagged checks detected')

  // RF-6: different prior binder & reordered prior binder MUST be refused!
  const rfWrong = parseTool(await client.callTool({
    name: 'revision_rollforward_preview',
    arguments: { runId, priorBinderPath: wrongBinderPdf }
  }))
  assert.equal(rfWrong.ok, false, 'RF-6: wrong binder must be refused')

  const rfReord = parseTool(await client.callTool({
    name: 'revision_rollforward_preview',
    arguments: { runId, priorBinderPath: reorderedBinderPdf }
  }))
  assert.equal(rfReord.ok, false, 'RF-6: reordered binder must be refused')

  // Real rollforward preview
  const rfPrev = parseTool(await client.callTool({
    name: 'revision_rollforward_preview',
    arguments: { runId, priorBinderPath: priorBinderPdf }
  }))
  assert.equal(rfPrev.ok, true, JSON.stringify(rfPrev))
  const preview = rfPrev.result.preview
  const byId = Object.fromEntries(preview.items.map((i) => [i.itemId, i]))
  assert.equal(byId['exc:fx_waived'].classification, 'refused_policy', 'RF-1: dispositioned exception refused')
  assert.equal(byId['status:pg_0'].classification, 'refused_policy', 'RF-3: status refused')
  assert.equal(byId['signoff:so_1'].classification, 'refused_policy', 'RF-3: signoff refused')
  assert.equal(byId['mark:mk_1'].classification, 'uncertain', 'RF-7: mark on changed page must be uncertain')
  assert.equal(byId['mark:mk_2'].classification, 'transferable', 'Unchanged page mark transferable')
  assert.equal(byId['tape:tp_1'].classification, 'transferable', 'Unchanged page tape transferable')
  assert.equal(byId['shape:sh_1'].classification, 'transferable', 'Unchanged page shape transferable')
  // RF-16: open exception referencing tapeId tp_1 & markId mk_1 MUST disclose both in droppedNotices!
  const allDrops = (preview.droppedNotices ?? []).join('\n')
  assert.equal(allDrops.includes('tp_1') && allDrops.includes('mk_1'), true, `RF-16: expected tp_1 and mk_1 in droppedNotices: ${allDrops}`)

  const eligibleIds = preview.items.filter((i) => i.classification === 'transferable' || i.classification === 'uncertain').map((i) => i.itemId)

  // RF-8: tampered preview classification MUST be refused!
  const tamperedCls = structuredClone(preview)
  tamperedCls.items.find((i) => i.itemId === 'exc:fx_waived').classification = 'transferable'
  const badCls = parseTool(await client.callTool({
    name: 'revision_rollforward_apply',
    arguments: {
      runId, preview: tamperedCls, outputBinderPath: rollOutPdf, selectedItemIds: ['mark:mk_2'],
      expectedPreviewId: preview.previewId, expectedAfterSha256: afterSha256, userConfirmed: true
    }
  }))
  assert.equal(badCls.ok, false, 'RF-8: tampered classification must be refused')
  assert.equal(existsSync(rollOutPdf), false)

  // RF-8: tampered payload MUST be refused!
  const tamperedPay = structuredClone(preview)
  tamperedPay.items.find((i) => i.itemId === 'mark:mk_2').payload.note = 'TAMPERED'
  const badPay = parseTool(await client.callTool({
    name: 'revision_rollforward_apply',
    arguments: {
      runId, preview: tamperedPay, outputBinderPath: rollOutPdf, selectedItemIds: ['mark:mk_2'],
      expectedPreviewId: preview.previewId, expectedAfterSha256: afterSha256, userConfirmed: true
    }
  }))
  assert.equal(badPay.ok, false, 'RF-8: tampered payload must be refused')
  assert.equal(existsSync(rollOutPdf), false)

  // Unconfirmed + stale SHA refusals
  const unconfirmed = parseTool(await client.callTool({
    name: 'revision_rollforward_apply',
    arguments: {
      runId, outputBinderPath: rollOutPdf, selectedItemIds: eligibleIds,
      expectedPreviewId: preview.previewId, expectedAfterSha256: afterSha256, userConfirmed: false
    }
  }))
  assert.equal(unconfirmed.ok, false)

  const stale = parseTool(await client.callTool({
    name: 'revision_rollforward_apply',
    arguments: {
      runId, outputBinderPath: rollOutPdf, selectedItemIds: eligibleIds,
      expectedPreviewId: preview.previewId, expectedAfterSha256: '0'.repeat(64), userConfirmed: true
    }
  }))
  assert.equal(stale.ok, false)

  // Confirmed apply using server-held preview (caller does NOT even need to resend preview!)
  const applied = parseTool(await client.callTool({
    name: 'revision_rollforward_apply',
    arguments: {
      runId, outputBinderPath: rollOutPdf, selectedItemIds: eligibleIds,
      expectedPreviewId: preview.previewId, expectedAfterSha256: afterSha256, userConfirmed: true
    }
  }))
  assert.equal(applied.ok, true, JSON.stringify(applied))
  assert.equal(applied.result.actorKind, 'agent')
  assert.ok(applied.result.agentRun, 'RF-8: agentRun required')
  assert.equal(applied.result.reopenVerified, true)
  assert.equal(applied.result.preservedOpenExceptions, 1)

  // RF-2 & RF-8: Validate output binder session through real `parseSession` with agent attribution checks!
  const outSess = readEmbeddedSession(rollOutPdf)
  const outCheck = spawnSync(process.execPath, [PARSE_CJS], {
    input: JSON.stringify({
      session: outSess,
      expectAgentRun: applied.result.agentRun,
      expectBookmarks: 1,
      expectMarks: 2,
      expectLinks: 1,
      expectTapes: 1,
      expectShapes: 1,
      expectOpenExceptions: 1,
      forbidDisposition: true,
      forbidStatuses: true,
      forbidSignoffs: true,
      forbidHandoff: true
    }),
    encoding: 'utf8'
  })
  assert.equal(outCheck.status, 0, outCheck.stderr)
  // RF-16: refTarget pointing at itemless matched page pg_2 (shifted to afterPage 3) MUST remap to rf_p_3!
  const mkRef = outSess.marks.find((m) => m.note === 'Agreed to bank stmt')
  assert.equal(mkRef?.refTarget, 'rf_p_3', `RF-16: expected refTarget rf_p_3, got ${mkRef?.refTarget}`)

  // Report preview & export — RF-19: uses server-held rollforwardPreviewId only!
  const badRepPrev = parseTool(await client.callTool({
    name: 'revision_report_preview',
    arguments: { runId, rollforwardPreviewId: 'f'.repeat(64) }
  }))
  assert.equal(badRepPrev.ok, false, 'RF-19: unknown previewId must be refused')

  const repPrev = parseTool(await client.callTool({
    name: 'revision_report_preview',
    arguments: { runId, rollforwardPreviewId: preview.previewId }
  }))
  assert.equal(repPrev.ok, true, JSON.stringify(repPrev))
  assert.equal(repPrev.result.preview.embedsEditableSession, false)
  assert.equal(repPrev.result.preview.uncomparedPairCount, 2, 'RF-17: 2 of 3 matched pairs were not compared')
  // RF-20: uncomparedPairs MUST be 1-based human strings like 'p.2 -> p.3'!
  assert.equal(
    repPrev.result.preview.uncomparedPairs.every((s) => /^p\.\d+ -> p\.\d+$/.test(s)),
    true,
    `RF-20: expected 1-based pairs, got ${JSON.stringify(repPrev.result.preview.uncomparedPairs)}`
  )
  assert.equal(repPrev.result.preview.counts.flaggedYearChecks >= 1, true, 'RF-9: report preview must count flaggedYearChecks')

  const badRepExp = parseTool(await client.callTool({
    name: 'revision_report_export',
    arguments: { runId, outputDir: reportDir, stem: 'bad-rep', rollforwardPreviewId: 'e'.repeat(64), userConfirmed: true }
  }))
  assert.equal(badRepExp.ok, false, 'RF-19: unknown previewId in export must be refused')

  const repExp = parseTool(await client.callTool({
    name: 'revision_report_export',
    arguments: { runId, outputDir: reportDir, stem: 'mcp-check-report', rollforwardPreviewId: preview.previewId, userConfirmed: true }
  }))
  assert.equal(repExp.ok, true, JSON.stringify(repExp))
  assert.equal(repExp.result.reconciled, true)

  // RF-18: prior waiver reason & private mark note must NOT appear in exported JSON report!
  const repJsonText = readFileSync(path.join(reportDir, 'mcp-check-report.json'), 'utf8')
  const repJsonObj = JSON.parse(repJsonText)
  assert.equal(repJsonObj.counts.flaggedYearChecks >= 1, true, 'RF-9: JSON report must include flaggedYearChecks count')
  assert.equal(repJsonObj.flaggedYearChecks.length, repJsonObj.counts.flaggedYearChecks, 'RF-9: JSON flaggedYearChecks count mismatch')
  assert.equal(
    repJsonObj.uncomparedPairs.every((s) => /^p\.\d+ -> p\.\d+$/.test(s)),
    true,
    'RF-20: JSON report uncomparedPairs must be 1-based'
  )
  assert.equal(repJsonText.includes('Prior immaterial waiver'), false, 'RF-18: waiver reason leaked into JSON report')
  assert.equal(repJsonText.includes('Agreed to bank stmt'), false, 'RF-18: private note leaked into JSON report')
  assert.equal(repJsonText.includes('"payload"'), false, 'RF-18: raw payload leaked into JSON report')

  // RF-17 & RF-19: proposing a mapping invalidates held previewId AND prunes affected pair findings
  const propRes = parseTool(await client.callTool({
    name: 'revision_compare_propose_mapping',
    arguments: { runId, action: 'unpair_before', beforePageNumber: 1, reason: 'Check shifted cover' }
  }))
  assert.equal(propRes.ok, true)
  const staleRep = parseTool(await client.callTool({
    name: 'revision_report_preview',
    arguments: { runId, rollforwardPreviewId: preview.previewId }
  }))
  assert.equal(staleRep.ok, false, 'RF-19: outdated previewId must be refused after mapping proposal')
  const stAfterProp = parseTool(await client.callTool({ name: 'revision_compare_status', arguments: { runId } }))
  assert.equal(stAfterProp.result.financialFindingsRecorded, 0, 'RF-17: old pair findings must be pruned on mapping change')
  assert.equal(stAfterProp.result.flaggedYearChecksRecorded, 0, 'RF-17/RF-9: old pair flagged checks must be pruned on mapping change')

  // Cancel run -> subsequent page fails
  const cancelled = parseTool(await client.callTool({ name: 'revision_compare_cancel', arguments: { runId } }))
  assert.equal(cancelled.ok, true)
  const afterCancel = parseTool(await client.callTool({
    name: 'revision_compare_page',
    arguments: { runId, section: 'mappings', offset: 0, limit: 5 }
  }))
  assert.equal(afterCancel.ok, false)

  // Original hashes untouched
  assert.equal(sha256(beforePdf), origBeforeSha)
  assert.equal(sha256(afterPdf), origAfterSha)
  assert.equal(sha256(priorBinderPdf), origBinderSha)

  console.log(JSON.stringify({
    ok: true,
    matchedCount: summary.matchedCount,
    addedCount: summary.addedCount,
    oneCentChangeCount: ev1.result.financial.oneCentChangeCount,
    dedupedFindingsCount: st2.result.financialFindingsRecorded,
    wrongBinderRefused: true,
    reorderedBinderRefused: true,
    tamperedPreviewRefused: true,
    parseSessionAgentVerified: true,
    preservedOpenExceptions: applied.result.preservedOpenExceptions,
    reportsReconciled: repExp.result.reconciled,
    negativeControlPassed: true,
    originalsUntouched: true
  }, null, 2))
} finally {
  if (client) await client.close().catch(() => {})
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
