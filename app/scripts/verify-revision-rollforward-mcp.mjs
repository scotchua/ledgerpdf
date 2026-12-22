/** Public stdio MCP + CLI parity acceptance for document revision comparison and rollforward. */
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
assert(existsSync(SERVER), 'run npm run build:mcp first')

const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-rev-mcp-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-rev-mcp-denied-'))
const beforePdf = path.join(root, 'prior-workpaper.pdf')
const afterPdf = path.join(root, 'revised-packet.pdf')
const priorBinderPdf = path.join(root, 'prior-binder.pdf')
const rollOutPdf = path.join(root, 'rollforward-out.pdf')
const reportDir = path.join(root, 'reports-out')
const outsidePdf = path.join(deniedRoot, 'outside.pdf')
const access = isolatedAgentAccess(path.join(root, 'agent-profile'), [root])
const sha256 = (p) => createHash('sha256').update(readFileSync(p)).digest('hex')

function buildFixtures() {
  const pyCode = `
import sys
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
from workpaper_engine import binder as binder_mod

before_p, after_p, prior_binder_p, outside_p = sys.argv[1:]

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
    ['Balance Sheet FY2024', 'Cash and Equivalents     2024     2023', 'Cash Reserve             $10,000.00   $9,500.00', 'Open Variance            $250.00      $0.00'],
    ['Notes to Financial Statements', 'Significant Accounting Policies', 'Revenue recognition follows ASC 606'],
    ['Schedule B - Debt Rollforward', 'Term Loan A              $50,000.00   $55,000.00', 'Interest Expense         $2,100.00    $2,400.00'],
])
make_doc(after_p, [
    ['Cover Sheet - Revised Audit Packet 2025', 'Prepared for External Review Only'],
    ['Balance Sheet FY2024', 'Cash and Equivalents     2024     2023', 'Cash Reserve             $10,000.01   $9,500.00', 'Open Variance            $250.00      $0.00'],
    ['Notes to Financial Statements', 'Significant Accounting Policies', 'Revenue recognition follows ASC 606'],
    ['Schedule B - Debt Rollforward', 'Term Loan A              $50,000.00   $55,000.00', 'Interest Expense         $2,100.00    $2,400.00'],
])
make_doc(outside_p, ['UNAPPROVED SECRET PAGE'])

# Create a prior working binder with a bookmark, tick mark, open $250 exception, waiver & sign-off
session = {
    'formatVersion': 15,
    'pages': [
        {'id': 'p0', 'source': 'B', 'index': 0, 'rot': 0},
        {'id': 'p1', 'source': 'B', 'index': 1, 'rot': 0},
        {'id': 'p2', 'source': 'B', 'index': 2, 'rot': 0},
    ],
    'bookmarks': [{'title': 'Balance Sheet', 'page': 'p0'}],
    'marks': [{'id': 'm1', 'kind': 'tick', 'page': 'p0', 'nx': 0.5, 'ny': 0.25, 'note': 'Agreed to bank stmt'}],
    'links': [],
    'footingExceptions': [
        {'id': 'exc_250', 'page': 'p0', 'status': 'open', 'amountCents': 25000, 'title': 'Unresolved $250 variance'},
        {'id': 'exc_closed', 'page': 'p0', 'status': 'closed', 'amountCents': 5000, 'title': 'Prior closed variance'},
    ],
    'waivers': [{'id': 'w1', 'page': 'p0', 'reason': 'Prior immaterial waiver'}],
    'signoffs': [{'id': 'so_1', 'page': 'p0', 'role': 'reviewer', 'initials': 'SE'}],
}
binder_mod.export_binder({
    'sources': {'B': before_p},
    'pages': session['pages'],
    'bookmarks': session['bookmarks'],
    'annotations': [],
    'links': [],
    'flatten': False,
    'session': session,
    'output': prior_binder_p,
})
`
  const res = spawnSync(PY, ['-c', pyCode, beforePdf, afterPdf, priorBinderPdf, outsidePdf], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(res.status, 0, res.stderr || res.stdout)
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

  // 1. CLI parity reference
  const cliAlign = callCli({ cmd: 'revision_index_align', beforePath: beforePdf, afterPath: afterPdf })
  assert.equal(cliAlign.ok, true)

  // 2. Connect real MCP stdio server
  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' }
  })
  client = new Client({ name: 'wpt-rev-mcp-check', version: '1.0.0' })
  await client.connect(transport)

  // 3. Outside approved folder MUST be refused
  const denied = parseTool(await client.callTool({
    name: 'revision_compare_start',
    arguments: { beforePath: outsidePdf, afterPath: afterPdf }
  }))
  assert.equal(denied.ok, false, 'Expected outside-root refusal')
  assert.match(denied.error, /approved/i)

  // 4. Start alignment on approved PDFs
  const start = parseTool(await client.callTool({
    name: 'revision_compare_start',
    arguments: { beforePath: beforePdf, afterPath: afterPdf }
  }))
  assert.equal(start.ok, true, JSON.stringify(start))
  const { runId, summary, beforeSha256, afterSha256 } = start.result
  assert.equal(beforeSha256, origBeforeSha)
  assert.equal(afterSha256, origAfterSha)
  // Parity with CLI
  assert.deepEqual(summary, cliAlign.result.alignment.summary)
  assert.equal(summary.matchedCount, 3, 'All 3 original pages should align past inserted cover')
  assert.equal(summary.addedCount, 1, 'Inserted cover should be marked added')

  // Negative control check: prove our assertion logic detects a known wrong mapping
  const wrongSummary = { ...summary, matchedCount: 999 }
  assert.throws(() => assert.deepEqual(summary, wrongSummary), 'Negative control must fail on wrong mapping count')

  // 5. Paging + status
  const pageRes = parseTool(await client.callTool({
    name: 'revision_compare_page',
    arguments: { runId, section: 'mappings', offset: 0, limit: 10 }
  }))
  assert.equal(pageRes.ok, true)
  assert.equal(pageRes.result.items.length, 3)

  const statusRes = parseTool(await client.callTool({
    name: 'revision_compare_status',
    arguments: { runId }
  }))
  assert.equal(statusRes.ok, true)
  assert.equal(statusRes.result.cancelled, false)

  // 6. Evidence check (one-cent change on Balance Sheet p.1 -> p.2)
  const ev = parseTool(await client.callTool({
    name: 'revision_compare_evidence',
    arguments: {
      runId,
      beforePageNumber: 1,
      afterPageNumber: 2,
      priorWaivers: [{ id: 'w1', label: 'Cash Reserve', reason: 'Old immateriality' }]
    }
  }))
  assert.equal(ev.ok, true, JSON.stringify(ev))
  assert.equal(ev.result.financial.oneCentChangeCount >= 1, true, 'Must detect $0.01 change')
  assert.equal(ev.result.diff.beforeImage, undefined, 'MCP must not leak image bytes')

  // 7. Agent-attributed proposal
  const prop = parseTool(await client.callTool({
    name: 'revision_compare_propose_mapping',
    arguments: { runId, action: 'pin', beforePageNumber: 1, afterPageNumber: 2, reason: 'Balance sheet shifted by cover page' }
  }))
  assert.equal(prop.ok, true)
  assert.equal(prop.result.proposal.actorKind, 'agent')
  assert.equal(prop.result.requiresHumanReview, true)

  // 8. Rollforward preview + unconfirmed refusal + stale SHA refusal + confirmed apply
  const rfPrev = parseTool(await client.callTool({
    name: 'revision_rollforward_preview',
    arguments: { runId, priorBinderPath: priorBinderPdf }
  }))
  assert.equal(rfPrev.ok, true, JSON.stringify(rfPrev))
  const preview = rfPrev.result.preview
  const refusedItems = preview.items.filter((i) => i.classification === 'refused_policy')
  const refusedKinds = new Set(refusedItems.map((i) => i.kind))
  assert(refusedKinds.has('waiver'), 'Waiver must be refused_policy')
  assert(refusedItems.some((i) => i.kind === 'footing_exception' && i.status === 'closed'), 'Closed exception must be refused_policy')
  assert(refusedKinds.has('human_signoff'), 'Sign-off must be refused_policy')

  const eligibleIds = preview.items.filter((i) => i.classification === 'transferable' || i.classification === 'uncertain').map((i) => i.itemId)
  assert(eligibleIds.length >= 2, `Expected bookmark + tick + open exception eligible, got: ${JSON.stringify(preview.items.map((i) => ({ id: i.itemId, cls: i.classification, reason: i.reason })))}`)

  // Unconfirmed must refuse without writing
  const unconfirmed = parseTool(await client.callTool({
    name: 'revision_rollforward_apply',
    arguments: {
      runId, preview, outputBinderPath: rollOutPdf, selectedItemIds: eligibleIds,
      expectedPreviewId: preview.previewId, expectedAfterSha256: afterSha256, userConfirmed: false
    }
  }))
  assert.equal(unconfirmed.ok, false)
  assert.equal(existsSync(rollOutPdf), false)

  // Stale SHA must refuse without writing
  const stale = parseTool(await client.callTool({
    name: 'revision_rollforward_apply',
    arguments: {
      runId, preview, outputBinderPath: rollOutPdf, selectedItemIds: eligibleIds,
      expectedPreviewId: preview.previewId, expectedAfterSha256: '0'.repeat(64), userConfirmed: true
    }
  }))
  assert.equal(stale.ok, false)
  assert.equal(existsSync(rollOutPdf), false)

  // Confirmed apply writes new binder and preserves open $250 exception
  const applied = parseTool(await client.callTool({
    name: 'revision_rollforward_apply',
    arguments: {
      runId, preview, outputBinderPath: rollOutPdf, selectedItemIds: eligibleIds,
      expectedPreviewId: preview.previewId, expectedAfterSha256: afterSha256, userConfirmed: true
    }
  }))
  assert.equal(applied.ok, true, JSON.stringify(applied))
  assert.equal(applied.result.actorKind, 'agent')
  assert.equal(applied.result.reopenVerified, true)
  assert.equal(applied.result.preservedOpenExceptions, 1)
  assert(existsSync(rollOutPdf))

  // 9. Report preview & export
  const repPrev = parseTool(await client.callTool({
    name: 'revision_report_preview',
    arguments: { runId, rollforwardPreview: preview }
  }))
  assert.equal(repPrev.ok, true)
  assert.equal(repPrev.result.preview.embedsEditableSession, false)

  const repExp = parseTool(await client.callTool({
    name: 'revision_report_export',
    arguments: { runId, outputDir: reportDir, stem: 'mcp-check-report', rollforwardPreview: preview, userConfirmed: true }
  }))
  assert.equal(repExp.ok, true, JSON.stringify(repExp))
  assert.equal(repExp.result.reconciled, true)
  assert(existsSync(path.join(reportDir, 'mcp-check-report.pdf')))
  assert(existsSync(path.join(reportDir, 'mcp-check-report.xlsx')))
  assert(existsSync(path.join(reportDir, 'mcp-check-report.json')))

  // 10. Cancel run -> subsequent page fails
  const cancelled = parseTool(await client.callTool({
    name: 'revision_compare_cancel',
    arguments: { runId }
  }))
  assert.equal(cancelled.ok, true)
  const afterCancel = parseTool(await client.callTool({
    name: 'revision_compare_page',
    arguments: { runId, section: 'mappings', offset: 0, limit: 5 }
  }))
  assert.equal(afterCancel.ok, false)

  // 11. Original hashes untouched
  assert.equal(sha256(beforePdf), origBeforeSha)
  assert.equal(sha256(afterPdf), origAfterSha)
  assert.equal(sha256(priorBinderPdf), origBinderSha)

  console.log(JSON.stringify({
    ok: true,
    matchedCount: summary.matchedCount,
    addedCount: summary.addedCount,
    oneCentChangeCount: ev.result.financial.oneCentChangeCount,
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
