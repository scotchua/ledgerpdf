/**
 * Public MCP acceptance for footing-exception disposition.
 *
 * A person decides in the desktop Review center, so a human decision enters this
 * standalone run the way it does for real: inside a saved editable binder that the
 * agent then opens. The agent side can only propose, and must refuse stale,
 * unknown and conflicting calls without touching the original evidence.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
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
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-footing-disposition-'))
const source = path.join(root, 'source.pdf')
const access = isolatedAgentAccess(root, [root])
const REASON = 'Stated total was mistyped as 135.00; the printed total is 1,350.00'
let client

function python(code, args = []) {
  const run = spawnSync(PY, ['-c', code, ...args], { cwd: ENGINE, encoding: 'utf8',
    env: { ...process.env, PYTHONPATH: ENGINE }, maxBuffer: 4 * 1024 * 1024 })
  assert.equal(run.status, 0, run.stderr || run.stdout)
  return run.stdout.trim()
}
async function call(name, args = {}) {
  try {
    const reply = await client.callTool({ name, arguments: args })
    return { error: !!reply.isError, body: (reply.content ?? []).map((part) => part.text ?? '').join('\n') }
  } catch (error) {
    // Argument validation may surface as a protocol error; either way it is a refusal.
    return { error: true, body: String(error?.message ?? error) }
  }
}
async function ok(name, args = {}) {
  const response = await call(name, args)
  assert(!response.error, `${name}: ${response.body}`)
  return response.body
}
async function refused(name, args, why) {
  const response = await call(name, args)
  assert(response.error, `${name} accepted ${why}: ${response.body}`)
  return response.body
}
async function connect() {
  const next = new Client({ name: 'footing-disposition-acceptance', version: '1.0.0' })
  await next.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' } }))
  return next
}
const findings = (queue) => [...queue.matchAll(/footing exception (fx_\d+):[^\n]*?\[tape (tp_\d+)\]/g)]
  .map((match) => ({ id: match[1], tape: match[2] }))

try {
  python(`
import sys
from reportlab.pdfgen.canvas import Canvas
c=Canvas(sys.argv[1],pagesize=(612,792),invariant=1)
for i in range(2):
    c.drawString(72,700,f'Synthetic footing source page {i+1}')
    c.showPage()
c.save()
`, [source])
  client = await connect()
  const toolNames = new Set((await client.listTools()).tools.map((tool) => tool.name))
  assert(toolNames.has('binder_disposition_footing_exception'))
  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [source] })
  const pages = [...(await ok('binder_status')).matchAll(/\bpg_\d+\b/g)].map((match) => match[0])
    .filter((id, index, all) => all.indexOf(id) === index)
  assert.equal(pages.length, 2)

  // Two amounts total 1,350.00 but the stated total was typed as 135.00.
  assert.match(await ok('binder_foot', { pageId: pages[0], label: 'Receipts', amounts: ['1000.00', '350.00'],
    expectedTotal: '135.00', nx: 0.3, ny: 0.4 }), /DOES NOT FOOT/)
  // An unrelated 250.00 discrepancy that must stay open.
  assert.match(await ok('binder_foot', { pageId: pages[1], label: 'Other control', amounts: ['200.00', '150.00'],
    expectedTotal: '100.00', nx: 0.3, ny: 0.4 }), /DOES NOT FOOT/)
  const [mistaken, outstanding] = findings(await ok('binder_review_queue'))
  assert(mistaken && outstanding && mistaken.id !== outstanding.id)
  await ok('binder_follow_up_footing_exception', { exceptionId: mistaken.id,
    reason: 'Compared to the printed statement', by: 'QA' })
  const tapeBefore = JSON.parse(await ok('binder_tape_rows', { tapeId: mistaken.tape }))
  assert.equal(tapeBefore.outstandingExceptionId, mistaken.id)
  assert.equal(tapeBefore.variance, '+1215.00')

  // Refusals: unknown, blank reason, stale. None leaves history behind.
  const historyBefore = await ok('binder_history')
  assert.match(await refused('binder_disposition_footing_exception', { exceptionId: 'fx_999',
    decision: 'resolved', reason: 'x', by: 'AI' }, 'an unknown id'), /unknown footing exception/)
  await refused('binder_disposition_footing_exception', { exceptionId: mistaken.id,
    decision: 'resolved', reason: '   ', by: 'AI' }, 'a blank reason')
  await refused('binder_disposition_footing_exception', { exceptionId: mistaken.id,
    decision: 'dismissed', reason: 'x', by: 'AI' }, 'an unknown decision')
  assert.match(await refused('binder_disposition_footing_exception', { exceptionId: mistaken.id,
    decision: 'resolved', reason: 'x', by: 'AI', seenFollowUps: 0 }, 'a stale record'), /changed since/)
  assert.equal(await ok('binder_history'), historyBefore, 'refused calls leave no history')

  // An agent proposal is AI-attributed, retry-safe, and never closes the finding.
  const proposal = { exceptionId: mistaken.id, decision: 'resolved', reason: 'Stated total looks mistyped',
    by: 'AI', seenFollowUps: 1 }
  assert.match(await ok('binder_disposition_footing_exception', proposal), /\(AI\).*remains open/)
  assert.match(await ok('binder_disposition_footing_exception', proposal), /already recorded/)
  const history = await ok('binder_history')
  assert.equal(history.split('Proposed resolved for footing exception').length - 1, 1, 'a retry adds no second record')
  const proposedQueue = await ok('binder_review_queue')
  assert.match(proposedQueue, /^2 review item\(s\) need attention/)
  assert.match(proposedQueue, /AI proposal: resolved/)
  assert.deepEqual(findings(proposedQueue).map((item) => item.id), [mistaken.id, outstanding.id])

  // Persist, then open the binder a person decided in the Review center.
  const editable = path.join(root, 'editable.pdf')
  const decided = path.join(root, 'decided.pdf')
  await ok('binder_save', { path: editable })
  python(`
import sys, pikepdf
from workpaper_engine import session_store
with pikepdf.open(sys.argv[1]) as pdf:
    result = session_store.read_session(pdf)
    assert result['found'] and result['payload_intact'], result
    session = result['session']
    finding = next(item for item in session['footingExceptions'] if item['id'] == sys.argv[3])
    assert finding['proposals'][0]['actor'] == 'agent' and 'disposition' not in finding
    finding['disposition'] = {'decision': 'resolved', 'reason': sys.argv[4], 'by': 'RV',
                              'at': '2026-12-05T15:00:00.000Z', 'actor': 'human'}
    session['formatVersion'] = 14
    session_store.strip_embedded_session(pdf)
    session_store.embed_session(pdf, session)
    pdf.save(sys.argv[2])
`, [editable, decided, mistaken.id, REASON])
  await client.close()
  client = await connect()
  await ok('binder_open', { path: decided })

  const queue = await ok('binder_review_queue')
  const [openPart, decidedPart = ''] = queue.split('resolved or waived by a human')
  assert.match(openPart, /^1 review item\(s\) need attention/)
  assert(openPart.includes(outstanding.id) && !openPart.includes(mistaken.id), 'open and decided stay separate')
  assert(decidedPart.includes(mistaken.id) && decidedPart.includes(REASON) && decidedPart.includes('1 follow-up(s) retained'))
  const tapeAfter = JSON.parse(await ok('binder_tape_rows', { tapeId: mistaken.tape }))
  assert.equal(tapeAfter.outstandingExceptionId, undefined)
  assert.deepEqual(tapeAfter.dispositionedExceptions.map((item) => [item.id, item.decision, item.by]),
    [[mistaken.id, 'resolved', 'RV']])
  const { outstandingExceptionId: _a, ...beforeEvidence } = tapeBefore
  const { dispositionedExceptions: _b, ...afterEvidence } = tapeAfter
  assert.deepEqual(afterEvidence, beforeEvidence, 'tape operands, total and variance are unchanged')
  assert.equal(JSON.parse(await ok('binder_tape_rows', { tapeId: outstanding.tape })).outstandingExceptionId, outstanding.id)

  // The agent cannot change a human decision, follow up on a closed record, or hit an unknown id.
  const stateBefore = await ok('binder_history')
  assert.match(await refused('binder_disposition_footing_exception', { exceptionId: mistaken.id,
    decision: 'waived', reason: 'Agent override', by: 'RV' }, 'an override of a human decision'), /human decision/)
  assert.match(await refused('binder_follow_up_footing_exception', { exceptionId: mistaken.id,
    reason: 'Late note', by: 'QA' }, 'a follow-up on a closed record'), /closed/)
  assert.equal(await ok('binder_history'), stateBefore)

  // Client-facing summary carries a count only. The internal register lists open findings only.
  const summary = await ok('binder_summary', {})
  assert.match(summary, /1 footing exception was resolved or waived by a reviewer/)
  assert(!summary.includes(REASON) && !summary.includes('Stated total was mistyped'), 'no decision note in client-facing output')
  assert(summary.includes(outstanding.id) && summary.includes('still open'))
  const register = JSON.parse(await ok('binder_exception_register_preview')).result
  assert.deepEqual(register.rows.map((row) => row.id), [outstanding.id])

  // Persisted again, the decision, finding, anchors and history are intact at format 14.
  const resaved = path.join(root, 'resaved.pdf')
  await ok('binder_save', { path: resaved })
  python(`
import re, sys, pikepdf
from workpaper_engine import session_store
with pikepdf.open(sys.argv[1]) as pdf:
    result = session_store.read_session(pdf)
    assert result['found'] and result['payload_intact'], result
    session = result['session']
    assert session['formatVersion'] == 14, session['formatVersion']
    items = {item['id']: item for item in session['footingExceptions']}
    first, second = items[sys.argv[2]], items[sys.argv[4]]
    assert first['disposition']['decision'] == 'resolved' and first['disposition']['actor'] == 'human'
    assert first['disposition']['by'] == 'RV' and 'run' not in first['disposition']
    assert first['tapeId'] == sys.argv[3] and len(first['followUps']) == 1 and len(first['proposals']) == 1
    assert re.search(r'1,?215\\.00', first['detail']) and 'DOES NOT FOOT' in first['detail']
    tape = next(item for item in session['tapes'] if item['id'] == sys.argv[3])
    assert [entry['value'] for entry in tape['entries']] == [1000, 350]
    assert tape['footing']['expectedCents'] == 13500
    assert 'disposition' not in second and re.search(r'250\\.00', second['detail'])
`, [resaved, mistaken.id, mistaken.tape, outstanding.id])
  await client.close()
  client = await connect()
  await ok('binder_open', { path: resaved })
  const reopened = await ok('binder_review_queue')
  assert.match(reopened.split('resolved or waived by a human')[0], /^1 review item\(s\) need attention/)

  // A public agent may sign an OPEN finding with a reviewer's initials, but only as agent work:
  // an AI-attributed follow-up and proposal, never a human decision.
  assert.match(await ok('binder_follow_up_footing_exception', { exceptionId: outstanding.id,
    reason: 'Agent follow-up under reviewer initials', by: 'RV' }), /\(AI\).*remains open/)
  assert.match(await ok('binder_disposition_footing_exception', { exceptionId: outstanding.id,
    decision: 'waived', reason: 'Agent proposal under reviewer initials', by: 'RV' }), /\(AI\).*remains open/)
  const signed = await ok('binder_review_queue')
  const [signedOpen, signedDecided = ''] = signed.split('resolved or waived by a human')
  assert.match(signedOpen, /^1 review item\(s\) need attention/)
  assert(signedOpen.includes(outstanding.id) && !signedOpen.includes(mistaken.id))
  assert.match(signedOpen, /follow-up: Agent follow-up under reviewer initials · RV · [^\n]*\(AI\); exception remains open/)
  assert.match(signedOpen, /AI proposal: waived · Agent proposal under reviewer initials · RV · [^\n]*human decision required/)
  assert(signedDecided.includes(mistaken.id) && signedDecided.includes(REASON), 'the human decision is unchanged')
  console.log('PASS public footing disposition: AI proposals stay open, human decision separate on reopen and in reads, stale/unknown/duplicate refusals, evidence unchanged, private notes withheld, format 14')
} finally {
  if (client) await client.close()
  if (!process.env.WPT_KEEP_TEST_OUTPUT) rmSync(root, { recursive: true, force: true })
  else console.log(`Evidence retained at ${root}`)
}
