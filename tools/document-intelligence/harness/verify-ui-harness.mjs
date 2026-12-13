#!/usr/bin/env node
/**
 * Automated end-to-end verification of Milestones 28-31 + Milestone 40:
 * 1. Verifies Zod contracts for all 32 MCP tools + tsconfig.web/node inclusion (TS6307 fix)
 * 2. SSR-renders all 15 integrated workflows across all 3 themes (45 combinations)
 * 3. Exercises InteractiveTableCorrector pure reducer (bbox, col/row splits, merge/split,
 *    headers, sign flip, period tagging, undo/redo, save/reopen config)
 * 4. Exercises native tape-bridge.ts including the $250 unresolved footing exception guard!
 * 5. Exercises production MCP registrar (`registerDocumentIntelligenceMcpTools`) -> real
 *    `python3 -m workpaper_engine.cli` stdio sidecar with cross-process preview -> confirm -> replay rejection!
 * 6. Exercises live offline HTTP harness against real Python engine.
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { createHarnessServer } from './server.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '../../..');

function loadMod(modPathOrName) {
  const candidates = [
    path.join(repoRoot, 'app/node_modules'),
    ...(process.env.NODE_PATH ? process.env.NODE_PATH.split(path.delimiter).filter(Boolean) : []),
    '/app/node_modules',
  ];
  for (const base of candidates) {
    if (!fs.existsSync(base)) continue;
    try {
      const req = createRequire(path.join(base, 'package.json'));
      return req(modPathOrName);
    } catch {
      // try next candidate
    }
  }
  throw new Error(`Could not resolve module '${modPathOrName}' from ${candidates.join(', ')}`);
}

const React = loadMod('react');
const ReactDOMServer = loadMod('react-dom/server');
const localReq = createRequire(import.meta.url);

// 0. Verify TS6307 fix in app/tsconfig.web.json & app/tsconfig.node.json
const tsWeb = JSON.parse(fs.readFileSync(path.join(repoRoot, 'app/tsconfig.web.json'), 'utf8'));
const tsNode = JSON.parse(fs.readFileSync(path.join(repoRoot, 'app/tsconfig.node.json'), 'utf8'));
assert.ok(tsWeb.include.includes('src/shared/document-intelligence/**/*.ts'), 'tsconfig.web.json must include document-intelligence shared contracts');
assert.ok(tsNode.include.includes('src/shared/document-intelligence/**/*.ts'), 'tsconfig.node.json must include document-intelligence shared contracts');
console.log('[PASS] Verified TS6307 fix in app/tsconfig.web.json and app/tsconfig.node.json');

// 1. Validate 32 Zod MCP tool contracts
const contracts = localReq('./dist/mcp-contracts.cjs');
assert.equal(contracts.DOCUMENT_INTELLIGENCE_MCP_TOOLS.length, 32, 'Expected 32 MCP tool contracts');
for (const name of contracts.DOCUMENT_INTELLIGENCE_MCP_TOOLS) {
  assert.ok(contracts.MCP_TOOL_INPUT_SCHEMAS[name], `Missing Zod schema for ${name}`);
}
console.log('[PASS] Verified all 32 TypeScript/Zod MCP tool contracts');

// 2. SSR render all 15 integrated workflows across light, dark, and high-contrast themes
const { DocumentIntelligenceWorkspace } = localReq('./dist/workspace-ssr.cjs');
const dummyClient = {
  invokeTool: async () => ({ ok: true, result: {} }),
  renderPagePngDataUrl: async () => '',
};
const tabs = [
  'overview', 'ocr', 'tables', 'financial', 'conversion', 'batch', 'separation',
  'templates', 'tax', 'workpapers', 'pipelines', 'reconcile', 'collaboration', 'history', 'settings',
];
const themes = ['light', 'dark', 'high-contrast'];
for (const theme of themes) {
  for (const tab of tabs) {
    const html = ReactDOMServer.renderToStaticMarkup(
      React.createElement(DocumentIntelligenceWorkspace, {
        client: dummyClient,
        initialTab: tab,
        initialTheme: theme,
        initialFilePath: '/tmp/sample.pdf',
      }),
    );
    assert.ok(html.includes(`data-theme="${theme}"`), `Missing theme ${theme}`);
    assert.ok(html.includes(`data-workspace="${tab}"`), `Missing workspace ${tab}`);
    assert.ok(html.includes('role="tablist"'), 'Missing ARIA tablist');
  }
}
console.log(`[PASS] Verified SSR rendering of all ${tabs.length} workflows x ${themes.length} themes (${tabs.length * themes.length} combinations)`);

// 3. Exercise Milestone 30 InteractiveTableCorrector direct-manipulation reducer
const tc = localReq('./dist/table-corrector.cjs');
let st = tc.createInitialTableEditorState([
  ['Account', '2024', '2025'],
  ['Revenue', '$310,400.00', '$355,200.00'],
  ['Expense', '($120,000.00)', '($140,000.00)'],
]);
st = tc.adjustTableBbox(st, [0.06, 0.12, 0.94, 0.82]);
assert.deepEqual(st.config.bbox, [0.06, 0.12, 0.94, 0.82]);
st = tc.addColumnBoundary(st, 0.5);
assert.equal(st.config.matrix[0].length, 4);
st = tc.removeColumnBoundary(st, 2);
assert.equal(st.config.matrix[0].length, 3);
st = tc.addRowBoundary(st, 0.45);
assert.equal(st.config.matrix.length, 4);
st = tc.removeRowBoundary(st, 2);
assert.equal(st.config.matrix.length, 3);
st = tc.mergeCells(st, 0, 1, 1, 2);
assert.equal(st.config.mergedCells.length, 1);
st = tc.splitMergedCell(st, 0, 1);
assert.equal(st.config.mergedCells.length, 0);
st = tc.setHeaderRowCount(st, 2);
assert.equal(st.config.headerRowCount, 2);
st = tc.flipCellSign(st, 2, 1);
assert.equal(st.config.matrix[2][1], '$120,000.00');
st = tc.flipCellSign(st, 2, 1);
assert.equal(st.config.matrix[2][1], '($120,000.00)');
st = tc.setColumnPeriod(st, 1, 'FY2024');
assert.equal(st.config.columnPeriods[1], 'FY2024');
const savedJson = tc.serializeTableConfig(st.config);
const reopened = tc.deserializeTableConfig(savedJson);
assert.equal(reopened.columnPeriods[1], 'FY2024');
const undoLen = st.undoStack.length;
st = tc.undoTableEdit(st);
assert.equal(st.undoStack.length, undoLen - 1);
assert.equal(st.redoStack.length, 1);
st = tc.redoTableEdit(st);
assert.equal(st.config.columnPeriods[1], 'FY2024');
console.log('[PASS] Verified Milestone 30 InteractiveTableCorrector (bbox, splits, merge/split, headers, sign flip, period, undo/redo, save/reopen)');

// 4. Exercise Milestone 31 native tape-bridge.ts + $250 unresolved footing exception guard
const tb = localReq('./dist/tape-bridge.cjs');
const tape = tb.buildNativeTapeFromTableColumns({
  tapeId: 'tape-rev-1',
  title: 'Revenue Footing',
  sourceId: 'income_statement.pdf',
  page: 0,
  selectedCols: [1],
  labelCol: 0,
  cells: [
    { row: 0, col: 0, text: 'Account', isHeader: true },
    { row: 0, col: 1, text: '2025', isHeader: true },
    { row: 1, col: 0, text: 'Audit Revenue' },
    { row: 1, col: 1, text: '$1,000.00', sourceRef: { pageIndex: 0, box: [0.1, 0.2, 0.8, 0.25] } },
    { row: 2, col: 0, text: 'Tax Revenue' },
    { row: 2, col: 1, text: '$500.00', sourceRef: { pageIndex: 0, box: [0.1, 0.26, 0.8, 0.31] } },
    { row: 3, col: 0, text: 'Total Revenue', rowRole: 'grand_total' },
    { row: 3, col: 1, text: '$1,750.00', rowRole: 'grand_total', sourceRef: { pageIndex: 0, box: [0.1, 0.32, 0.8, 0.37] } },
  ],
});
assert.equal(tape.footing?.computedTotalCents, 150000);
assert.equal(tape.footing?.statedTotalCents, 175000);
assert.equal(tape.footing?.varianceCents, 25000); // $250.00 unresolved discrepancy!
assert.equal(tape.footing?.status, 'open');

let wpState = {
  revision: 1,
  tapes: [tape],
  pageReviews: { 0: { page: 0, status: 'unreviewed' } },
  reviewHistory: [],
};
// Marking page Reviewed MUST NEVER auto-waive or close the $250 open footing exception!
wpState = tb.markPageReviewedPreservingExceptions(wpState, 0, 'CPA Jane');
assert.equal(wpState.pageReviews[0].status, 'reviewed');
assert.equal(wpState.tapes[0].footing?.status, 'open');
assert.equal(wpState.tapes[0].footing?.varianceCents, 25000);

// Explicit human disposition requires non-empty rationale
assert.throws(() => tb.dispositionFootingException(wpState, 'tape-rev-1', 'waived', 'CPA Jane', '   '));
wpState = tb.dispositionFootingException(
  wpState,
  'tape-rev-1',
  'waived',
  'CPA Jane',
  'Immaterial rounding threshold documented in WP-100',
);
assert.equal(wpState.tapes[0].footing?.status, 'waived');
console.log('[PASS] Verified Milestone 31 native tape-bridge.ts & $250 unresolved exception guard on page Reviewed');

// 5. Generate real synthetic PDFs and verify:
//    (a) Production MCP Registrar (M40) -> real `python3 -m workpaper_engine.cli` stdio sidecar!
//    (b) Cross-process parameter-bound single-use preview -> confirm -> replay rejection!
//    (c) Live offline HTTP harness!
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'docintel-prod-harness-'));
const stmtPdf = path.join(tmpDir, 'income_statement.pdf');
const w2Pdf = path.join(tmpDir, 'w2_2025.pdf');
const xlsxOut = path.join(tmpDir, 'exported_stmt.xlsx');

execFileSync('python3', ['-c', `
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter
c = canvas.Canvas(${JSON.stringify(stmtPdf)}, pagesize=letter)
c.setFont("Helvetica-Bold", 12)
c.drawString(72, 740, "Income Statement")
c.setFont("Helvetica-Bold", 10)
c.drawString(72, 700, "Account")
c.drawRightString(480, 700, "2025")
c.setFont("Helvetica", 10)
c.drawString(72, 680, "Audit Revenue")
c.drawRightString(480, 680, "$1,000.00")
c.drawString(72, 660, "Tax Revenue")
c.drawRightString(480, 660, "$500.00")
c.drawString(72, 640, "Total Revenue")
c.drawRightString(480, 640, "$1,750.00")
c.showPage(); c.save()

c2 = canvas.Canvas(${JSON.stringify(w2Pdf)}, pagesize=letter)
c2.setFont("Helvetica-Bold", 13)
c2.drawString(72, 740, "Form W-2 Wage and Tax Statement 2025")
c2.setFont("Helvetica", 10)
c2.drawString(72, 710, "Box 1 Wages, tips, other compensation $91,200.00")
c2.showPage(); c2.save()
`]);

function runRealPythonCli(command) {
  const env = { ...process.env, PYTHONPATH: path.join(repoRoot, 'engine') };
  const stdout = execFileSync('python3', ['-m', 'workpaper_engine.cli'], {
    input: JSON.stringify(command),
    encoding: 'utf8',
    env,
  });
  return JSON.parse(stdout);
}

// Test Production MCP Registrar (M40) registering all 32 tools against real Python CLI
const { registerDocumentIntelligenceMcpTools } = localReq('./dist/mcp-registrar.cjs');
const registeredTools = new Map();
const mockMcpServer = {
  registerTool(name, meta, handler) {
    registeredTools.set(name, { meta, handler });
  },
};
const registeredList = registerDocumentIntelligenceMcpTools(mockMcpServer, {
  readApprovedRoots: async () => [tmpDir],
  runEngine: async (cmd) => runRealPythonCli(cmd),
});
assert.equal(registeredList.length, 32, 'Production MCP registrar must register all 32 tools');
assert.equal(registeredTools.size, 32);

// Call read tool via registered MCP tool -> real Python CLI
const finResp = await registeredTools.get('document_financial_validate').handler({ path: stmtPdf });
assert.equal(finResp.isError, false);
const finPayload = JSON.parse(finResp.content[0].text);
assert.equal(finPayload.ok, true);
assert.equal(finPayload.result.classification.primaryType, 'income_statement');

// Call write tool across SEPARATE Python CLI processes: Preview -> Confirm -> Replay Rejection!
const prevResp = await registeredTools.get('document_export_excel').handler({
  path: stmtPdf,
  output_path: xlsxOut,
  preview_only: true,
});
assert.equal(prevResp.isError, false);
const prevPayload = JSON.parse(prevResp.content[0].text);
assert.equal(prevPayload.result.status, 'preview');
const token = prevPayload.result.confirmToken;
assert.ok(token && token.startsWith('wauth_'));
assert.equal(fs.existsSync(xlsxOut), false, 'Preview must not write file');

const confResp = await registeredTools.get('document_export_excel').handler({
  path: stmtPdf,
  output_path: xlsxOut,
  confirm_token: token,
});
assert.equal(confResp.isError, false);
assert.equal(fs.existsSync(xlsxOut), true, 'Confirmed cross-process write must succeed');

// Replay attempt in a third CLI subprocess MUST fail with CONFIRM_TOKEN_REPLAYED!
let replayFailed = false;
try {
  const replayResp = await registeredTools.get('document_export_excel').handler({
    path: stmtPdf,
    output_path: xlsxOut,
    confirm_token: token,
  });
  if (replayResp.isError) replayFailed = true;
} catch {
  replayFailed = true;
}
assert.equal(replayFailed, true, 'Cross-process token replay must be rejected');

// Verify CLI renderPage directly
const renderRes = runRealPythonCli({
  cmd: 'docintel_render_page',
  path: stmtPdf,
  page_index: 0,
  approved_roots: [tmpDir],
});
assert.equal(renderRes.ok, true);
assert.ok(renderRes.result.result.pngDataUrl.startsWith('data:image/png;base64,'));
console.log('[PASS] Verified Milestone 40 MCP registrar + real Python CLI stdio sidecar (32 tools, cross-process preview->confirm->replay rejection, renderPage)');

// 6. Live offline HTTP harness check
const server = createHarnessServer({
  approvedRoots: [tmpDir],
  demoFiles: [
    { label: 'Income Statement', path: stmtPdf },
    { label: 'Form W-2 2025', path: w2Pdf },
  ],
});
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const { port } = server.address();
const baseUrl = `http://127.0.0.1:${port}`;
try {
  const idxResp = await fetch(`${baseUrl}/`);
  assert.equal(idxResp.status, 200);
  const rTax = await (await fetch(`${baseUrl}/api/tool`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ tool: 'document_tax_recognize', args: { path: w2Pdf } }),
  })).json();
  assert.equal(rTax.ok, true);
  assert.equal(rTax.result.formType, 'W-2');
  assert.equal(rTax.result.boxes[0].parsedAmount.amount, '91200.00');
  console.log('[PASS] Verified live HTTP harness -> real Python engine');
} finally {
  server.close();
  fs.rmSync(tmpDir, { recursive: true, force: true });
}
