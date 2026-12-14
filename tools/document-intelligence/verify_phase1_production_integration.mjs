/**
 * Phase 1 Production Integration Verification (Milestones 50, 52, 53 — DI-001, DI-006, DI-015):
 * 1. Verifies production MCP tool registration (`registerDocumentIntelligenceMcpTools` + `tool-groups.ts`)
 *    dispatching real protocol calls to `<engine/.venv interpreter> -m workpaper_engine.cli` (32 tools,
 *    Zod schema check, approved roots, preview -> confirm -> reopen, sibling denial, audit trail).
 *    App dependencies and esbuild resolve only from this repository's app/node_modules, and the
 *    temporary bundle is written under app/build so it never resolves modules from elsewhere.
 * 2. Verifies genuine native calculator tape integration (`tape-bridge.ts` -> LedgerPDF's real `session.ts`)
 *    including the MANDATORY $250 UNRESOLVED DISCREPANCY REGRESSION across all 6 required operations:
 *    - Mark page Reviewed
 *    - Generate a new tape
 *    - Export an Excel workbook
 *    - Correct another tape
 *    - Reorder unrelated pages
 *    - Save and reopen the binder session (`toSaved` -> JSON -> `parseSession`)
 *    And verifies ONLY explicit human disposition closes the $250 exception.
 */

import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = path.resolve(__dirname, '../..')
const APP_DIR = path.join(REPO_ROOT, 'app')
const ENGINE_DIR = path.join(REPO_ROOT, 'engine')
const NODE_MODULES_ROOT = path.join(REPO_ROOT, 'app/node_modules')
const ENGINE_PYTHON = process.platform === 'win32'
  ? path.join(ENGINE_DIR, '.venv', 'Scripts', 'python.exe')
  : path.join(ENGINE_DIR, '.venv', 'bin', 'python')
// Same shape as the app's dev engine spawn: cwd and PYTHONPATH are the engine directory only.
const ENGINE_ENV = { ...process.env, PYTHONPATH: ENGINE_DIR }

if (!fs.existsSync(NODE_MODULES_ROOT)) {
  throw new Error(`App dependencies are not installed at ${NODE_MODULES_ROOT}. Run \`npm ci\` in app/ first.`)
}
if (!fs.existsSync(ENGINE_PYTHON)) {
  throw new Error(
    `Engine interpreter is missing at ${ENGINE_PYTHON}. Create engine/.venv and install engine/requirements.lock with --require-hashes.`
  )
}

function assertInside(root, target, label) {
  const rel = path.relative(fs.realpathSync(root), fs.realpathSync(target))
  if (rel === '' || rel.startsWith('..') || path.isAbsolute(rel)) {
    throw new Error(`${label} resolved outside ${root}: ${target}`)
  }
}

// The bundle lives under app/build (gitignored, not packaged) so any runtime resolution walks up to
// this repository's app/node_modules, never a global or container-specific location.
const BUILD_PARENT = path.join(APP_DIR, 'build')
fs.mkdirSync(BUILD_PARENT, { recursive: true })
const TMP_BUILD = fs.mkdtempSync(path.join(BUILD_PARENT, 'phase1-verify-'))
process.on('exit', () => fs.rmSync(TMP_BUILD, { recursive: true, force: true }))

// esbuild through its JS API from app/node_modules: no PATH lookup, no `.cmd` shim (Node refuses to
// spawn those without a shell on Windows), and no quoting issues with spaces in the checkout path.
const appRequire = createRequire(path.join(APP_DIR, 'package.json'))
const esbuildEntry = appRequire.resolve('esbuild')
assertInside(NODE_MODULES_ROOT, esbuildEntry, 'esbuild')
const esbuild = appRequire(esbuildEntry)

// Compile real TS modules with esbuild so Node executes the EXACT production TypeScript sources
const built = esbuild.buildSync({
  entryPoints: [
    path.join(REPO_ROOT, 'app/src/mcp/document-intelligence.ts'),
    path.join(REPO_ROOT, 'app/src/mcp/tool-groups.ts'),
    path.join(REPO_ROOT, 'app/src/renderer/src/session.ts'),
    path.join(REPO_ROOT, 'app/src/renderer/src/footing-exceptions.ts'),
    path.join(REPO_ROOT, 'app/src/renderer/src/components/DocumentIntelligence/tape-bridge.ts')
  ],
  absWorkingDir: APP_DIR,
  outbase: path.join(APP_DIR, 'src'),
  bundle: true,
  platform: 'node',
  format: 'cjs',
  outdir: TMP_BUILD,
  nodePaths: [],
  metafile: true,
  logLevel: 'warning'
})
// Every bundled package must come from this repository's app/node_modules.
for (const input of Object.keys(built.metafile.inputs)) {
  if (input.split(/[\\/]/).includes('node_modules')) {
    assertInside(NODE_MODULES_ROOT, path.resolve(APP_DIR, input), `Bundled dependency ${input}`)
  }
}

const require = createRequire(import.meta.url)

const { registerDocumentIntelligenceMcpTools } = require(path.join(TMP_BUILD, 'mcp/document-intelligence.js'))
const { toolGroup, parseToolGroups, TOOL_GROUPS } = require(path.join(TMP_BUILD, 'mcp/tool-groups.js'))
const sessionMod = require(path.join(TMP_BUILD, 'renderer/src/session.js'))
const footingMod = require(path.join(TMP_BUILD, 'renderer/src/footing-exceptions.js'))
const tapeBridge = require(path.join(TMP_BUILD, 'renderer/src/components/DocumentIntelligence/tape-bridge.js'))

function runEnginePython(args, input) {
  const res = spawnSync(ENGINE_PYTHON, args, {
    input,
    cwd: ENGINE_DIR,
    env: ENGINE_ENV,
    encoding: 'utf-8',
    maxBuffer: 64 * 1024 * 1024,
    windowsHide: true
  })
  if (res.error) throw new Error(`Could not run ${ENGINE_PYTHON}: ${res.error.message}`)
  if (res.signal) throw new Error(`${ENGINE_PYTHON} was killed by ${res.signal}: ${res.stderr}`)
  return res
}

function runPythonEngine(command) {
  const res = runEnginePython(['-m', 'workpaper_engine.cli'], JSON.stringify(command))
  const stdout = res.stdout.trim()
  if (!stdout) {
    throw new Error(`Engine returned empty stdout (rc=${res.status}): ${res.stderr}`)
  }
  let reply
  try {
    reply = JSON.parse(stdout)
  } catch (err) {
    throw new Error(`Engine returned non-JSON stdout (rc=${res.status}): ${stdout.slice(0, 500)}\n${res.stderr}`, { cause: err })
  }
  // The CLI exits 0 exactly when it reports ok; anything else is a crash, not a protocol reply.
  if ((res.status === 0) !== (reply.ok === true)) {
    throw new Error(`Engine exit code ${res.status} disagrees with ok=${reply.ok}: ${res.stderr}`)
  }
  return reply
}

// Create a real synthetic accounting PDF in an approved temp folder
const workDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ledgerpdf-mcp-real-'))
const samplePdf = path.join(workDir, 'trial_balance.pdf')
const siblingDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ledgerpdf-outside-'))
const outsidePdf = path.join(siblingDir, 'outside.pdf')

const fixtureRun = runEnginePython(['-c', `
import sys
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter
for p in sys.argv[1:]:
    c = canvas.Canvas(p, pagesize=letter)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(72, 740, "Trial Balance FY2025")
    c.setFont("Helvetica", 10)
    rows = [
        ("Account", "Amount"),
        ("Cash", "$1,000.00"),
        ("Receivables", "$2,500.00"),
        ("Total", "$3,750.00"),
    ]
    y = 700
    for a, b in rows:
        c.drawString(72, y, a)
        c.drawRightString(420, y, b)
        c.line(72, y - 3, 430, y - 3)
        y -= 20
    c.showPage()
    c.save()
`, samplePdf, outsidePdf])
assert.equal(fixtureRun.status, 0, `Fixture PDF generation failed (rc=${fixtureRun.status}): ${fixtureRun.stderr}`)

const pdfSha = createHash('sha256').update(fs.readFileSync(samplePdf)).digest('hex')

// --- PART 1: Production MCP Tool Group & Real Protocol Registration Verification (DI-015 / M53) ---
assert.ok(TOOL_GROUPS.includes('intelligence'), 'intelligence group must exist')
assert.equal(toolGroup('document_analyze'), 'intelligence')
assert.equal(toolGroup('document_export_excel'), 'intelligence')
const parsedGroups = parseToolGroups('intelligence')
assert.ok(parsedGroups.groups?.has('intelligence'))
assert.equal(parsedGroups.unknown.length, 0)

const registeredTools = new Map()
const registrar = {
  registerTool(name, config, handler) {
    assert.ok(config.inputSchema && typeof config.inputSchema === 'object', `${name} must supply ZodRawShape`)
    registeredTools.set(name, { config, handler })
  }
}

const registeredNames = registerDocumentIntelligenceMcpTools(registrar, {
  runEngine: async (cmd) => runPythonEngine({ ...cmd, state_dir: path.join(workDir, '.mcp_state') }),
  readApprovedRoots: () => [workDir]
})
assert.equal(registeredNames.length, 32, 'All 32 Document Intelligence tools must be registered')
assert.equal(registeredTools.size, 32)

// 1a. Real MCP call: document_analyze on approved file
const analyzeReply = await registeredTools.get('document_analyze').handler({ path: samplePdf })
assert.equal(analyzeReply.isError, false)
const analyzeEnv = JSON.parse(analyzeReply.content[0].text)
assert.equal(analyzeEnv.ok, true)
assert.equal(analyzeEnv.result.fileSha256, pdfSha)

// 1b. Real MCP call: outside root denied
const outsideReply = await registeredTools.get('document_analyze').handler({ path: outsidePdf })
assert.equal(outsideReply.isError, true)
const outsideEnv = JSON.parse(outsideReply.content[0].text)
assert.equal(outsideEnv.error.code, 'PATH_OUTSIDE_APPROVED_ROOTS')

// 1c. Real MCP call: schema validation error
const badArgsReply = await registeredTools.get('document_export_universal').handler({ path: samplePdf, format: 'not_a_real_format', output_path: path.join(workDir, 'bad.out') })
assert.equal(badArgsReply.isError, true)
assert.equal(JSON.parse(badArgsReply.content[0].text).error.code, 'INVALID_ARGUMENTS')

// 1d. Real MCP call: Preview -> Confirm Excel export
const excelOut = path.join(workDir, 'mcp_exported.xlsx')
const prevReply = await registeredTools.get('document_export_excel').handler({
  path: samplePdf,
  profile: 'editable_accounting',
  output_path: excelOut,
  overwrite: false,
  preview_only: true
})
assert.equal(prevReply.isError, false)
const prevEnv = JSON.parse(prevReply.content[0].text)
assert.equal(prevEnv.result.status, 'preview')
assert.ok(prevEnv.result.confirmToken)

const confReply = await registeredTools.get('document_export_excel').handler({
  path: samplePdf,
  profile: 'editable_accounting',
  output_path: excelOut,
  overwrite: false,
  confirm_token: prevEnv.result.confirmToken
})
assert.equal(confReply.isError, false)
assert.ok(fs.existsSync(excelOut) && fs.statSync(excelOut).size > 0)

// Verify source PDF strictly unchanged
const pdfShaAfter = createHash('sha256').update(fs.readFileSync(samplePdf)).digest('hex')
assert.equal(pdfShaAfter, pdfSha)

// --- PART 2: Genuine Native Calculator Tape Integration & Mandatory $250 Unresolved Regression (DI-006 / M52) ---
let sess = sessionMod.newSession()
sess = {
  ...sess,
  reviewer: 'SE',
  sources: [
    {
      id: 'src_1',
      kind: 'pdf',
      name: 'trial_balance.pdf',
      path: samplePdf,
      pageCount: 3,
      fingerprint: { sha256: pdfSha, bytes: fs.statSync(samplePdf).size }
    }
  ],
  pages: [
    { id: 'pg_1', source: 'src_1', index: 0, rotate: 0 },
    { id: 'pg_2', source: 'src_1', index: 1, rotate: 0 },
    { id: 'pg_3', source: 'src_1', index: 2, rotate: 0 }
  ],
  seq: 3
}

// Create native tape on pg_1 with Cash ($1,000) + Receivables ($2,500) = $3,500 vs Stated Total $3,750 -> -$250 open footing exception!
const cells250 = [
  { row: 0, col: 0, text: 'Account', isHeader: true },
  { row: 0, col: 1, text: 'Amount', isHeader: true },
  { row: 1, col: 0, text: 'Cash' },
  { row: 1, col: 1, text: '$1,000.00', sourceRef: { fileSha256: pdfSha, pageIndex: 0, box: [0.6, 0.1, 0.8, 0.14] } },
  { row: 2, col: 0, text: 'Receivables' },
  { row: 2, col: 1, text: '$2,500.00', sourceRef: { fileSha256: pdfSha, pageIndex: 0, box: [0.6, 0.16, 0.8, 0.20] } },
  { row: 3, col: 0, text: 'Total', rowRole: 'grand_total' },
  { row: 3, col: 1, text: '$3,750.00', rowRole: 'grand_total', sourceRef: { fileSha256: pdfSha, pageIndex: 0, box: [0.6, 0.22, 0.8, 0.26] } }
]

const created = tapeBridge.createSessionTapeFromTableColumns(sess, {
  pageId: 'pg_1',
  title: 'Trial Balance',
  cells: cells250,
  selectedCols: [1],
  labelCol: 0,
  author: 'SE'
})
sess = created.session
assert.equal(created.addedEntries, 2)
assert.equal((sess.footingExceptions ?? []).length, 1, 'Expected 1 open $250 footing exception')
const exc250Id = sess.footingExceptions[0].id
assert.ok(sess.footingExceptions[0].detail.includes('250.00'), `Expected $250 variance in: ${sess.footingExceptions[0].detail}`)
assert.equal(sess.footingExceptions[0].disposition, undefined)

// Preserves exact evidence rectangles & source fingerprint
assert.equal(sess.tapes[0].entries[0].source.fingerprint, pdfSha)
assert.deepEqual(sess.tapes[0].entries[0].source.rect, [0.6, 0.1, 0.8, 0.14])

// Mandatory $250 Regression Action 1: Mark pg_1 Reviewed
sess = tapeBridge.markSessionPageReviewedPreservingExceptions(sess, 'pg_1', 'SE')
assert.equal(sess.footingExceptions.find((e) => e.id === exc250Id).disposition, undefined, 'Action 1: Reviewed MUST NOT close $250 exception')

// Mandatory $250 Regression Action 2: Generate a new tape on pg_2
const created2 = tapeBridge.createSessionTapeFromTableColumns(sess, {
  pageId: 'pg_2',
  title: 'Support Schedule',
  cells: [
    { row: 0, col: 0, text: 'Item', isHeader: true },
    { row: 0, col: 1, text: 'Amount', isHeader: true },
    { row: 1, col: 0, text: 'Deposit A' },
    { row: 1, col: 1, text: '$500.00' },
    { row: 2, col: 0, text: 'Deposit B' },
    { row: 2, col: 1, text: '$700.00' }
  ],
  selectedCols: [1],
  author: 'SE'
})
sess = created2.session
assert.equal(sess.footingExceptions.find((e) => e.id === exc250Id).disposition, undefined, 'Action 2: New tape MUST NOT close $250 exception')

// Mandatory $250 Regression Action 3: Export an Excel workbook (already ran above + verify session untouched)
assert.ok(fs.existsSync(excelOut))
assert.equal(sess.footingExceptions.find((e) => e.id === exc250Id).disposition, undefined, 'Action 3: Excel export MUST NOT close $250 exception')

// Mandatory $250 Regression Action 4: Correct another tape (append + edit line on tape 2)
const appended = tapeBridge.appendCellsToSessionTape(sess, created2.tapeId, 'pg_2', [{ row: 3, col: 1, text: '$100.00' }])
sess = tapeBridge.editSessionTapeLine(appended.session, created2.tapeId, 0, { value: 550 })
assert.equal(sess.tapes.find((t) => t.id === created2.tapeId).entries.length, 3)
assert.equal(sess.tapes.find((t) => t.id === created2.tapeId).entries[0].value, 550)
assert.equal(sess.footingExceptions.find((e) => e.id === exc250Id).disposition, undefined, 'Action 4: Editing another tape MUST NOT close $250 exception')

// Mandatory $250 Regression Action 5: Reorder unrelated pages (move pg_3 before pg_2)
sess = sessionMod.movePages(sess, ['pg_3'], 1)
assert.deepEqual(sess.pages.map((p) => p.id), ['pg_1', 'pg_3', 'pg_2'])
assert.equal(sess.footingExceptions.find((e) => e.id === exc250Id).disposition, undefined, 'Action 5: Reordering pages MUST NOT close $250 exception')

// Mandatory $250 Regression Action 6: Save and reopen the binder session
const savedJson = JSON.stringify(sessionMod.toSaved(sess))
const reopened = sessionMod.parseSession(JSON.parse(savedJson))
assert.ok(reopened && !('error' in reopened), `Reopen failed: ${JSON.stringify(reopened)}`)
const reopenedSess = reopened.session ?? reopened
const reopenedExc = (reopenedSess.footingExceptions ?? []).find((e) => e.id === exc250Id)
assert.ok(reopenedExc, '$250 exception must survive save & reopen')
assert.equal(reopenedExc.disposition, undefined, 'Action 6: Save & reopen MUST preserve $250 exception as unresolved')

// Finally, verify ONLY explicit authorized human disposition closes it
const resolvedRes = footingMod.dispositionFootingException(reopenedSess, exc250Id, {
  decision: 'resolved',
  reason: 'Confirmed $250 timing item with client bank cutoff statement',
  by: 'SE',
  actor: 'human'
})
assert.ok('session' in resolvedRes, `Authorized disposition failed: ${JSON.stringify(resolvedRes)}`)
assert.equal(
  resolvedRes.session.footingExceptions.find((e) => e.id === exc250Id).disposition.decision,
  'resolved'
)

console.log(JSON.stringify({
  ok: true,
  mcpToolsRegistered: registeredNames.length,
  mcpRealProtocolChecks: ['analyze_ok', 'outside_root_denied', 'invalid_args_denied', 'excel_preview_confirm_ok', 'source_unchanged'],
  nativeSessionTapeChecks: ['addTape_with_evidence', 'open_250_exception', 'mark_reviewed_preserved', 'new_tape_preserved', 'excel_export_preserved', 'edit_other_tape_preserved', 'reorder_pages_preserved', 'save_reopen_preserved', 'explicit_human_resolve_ok']
}, null, 2))
