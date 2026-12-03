/** Public stdio acceptance for bounded, read-only positional PDF comparison. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { chmodSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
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
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-compare-range-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-compare-range-denied-'))
const before = path.join(root, 'before.pdf')
const after = path.join(root, 'after.pdf')
const short = path.join(root, 'short.pdf')
const outside = path.join(deniedRoot, 'outside.pdf')
const access = isolatedAgentAccess(path.join(root, 'agent-profile'), [root])
const wrapper = path.join(root, 'range-engine.py')
const hash = file => createHash('sha256').update(readFileSync(file)).digest('hex')

function fixtures() {
  const made = spawnSync(PY, ['-c', `
from reportlab.pdfgen.canvas import Canvas
import sys
before, after, short, outside = sys.argv[1:]
def make(path, rows):
    pdf = Canvas(path, pagesize=(612,792), invariant=1)
    for row in rows:
        pdf.drawString(72,700,row)
        pdf.showPage()
    pdf.save()
rows = ['PRIVATE-COMPARISON-ROW-%02d' % n for n in range(1,13)]
make(before, rows)
make(after, rows[:4] + ['Inserted page'] + rows[4:])
make(short, rows[:10])
make(outside, ['Unapproved source'])
`, before, after, short, outside], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(made.status, 0, made.stderr)
}

let client
try {
  fixtures()
  const original = [before, after, short].map(hash)
  if (process.platform !== 'win32') {
    writeFileSync(wrapper, `#!${PY}\n` + `
import json, pathlib, subprocess, sys, time
command = json.loads(sys.stdin.read())
root = pathlib.Path(${JSON.stringify(root)})
if command.get('cmd') == 'compare_pdf_range' and (root/'gate-enabled').exists():
    (root/'gate-ready').write_text('ready')
    deadline = time.monotonic() + 15
    while not (root/'gate-go').exists():
        if time.monotonic() > deadline: raise TimeoutError('test gate was not released')
        time.sleep(.02)
reply = subprocess.run([${JSON.stringify(PY)}, *sys.argv[1:]], input=json.dumps(command),
                       text=True, capture_output=True)
if command.get('cmd') == 'compare_pdf_range' and any((root/name).exists() for name in
    ('inject-extra', 'inject-incomplete', 'inject-inconsistent')):
    parsed = json.loads(reply.stdout)
    if parsed.get('ok'):
        if (root/'inject-extra').exists():
            parsed['result']['beforeImage'] = 'iVBORw0KPRIVATE_BYTES'
            parsed['result']['secretPath'] = str(root/'private-client.pdf')
            parsed['result']['rows'][0]['addedLines'] = ['PRIVATE-COMPARISON-ROW-01']
        if (root/'inject-incomplete').exists():
            parsed['result']['rows'][0]['textChanged'] = None
            parsed['result']['rows'][0]['textTruncated'] = True
        if (root/'inject-inconsistent').exists():
            parsed['result']['rows'][0]['textChanged'] = False
            parsed['result']['rows'][0]['textTruncated'] = True
        sys.stdout.write(json.dumps(parsed))
    else: sys.stdout.write(reply.stdout)
else: sys.stdout.write(reply.stdout)
sys.stderr.write(reply.stderr)
sys.exit(reply.returncode)
`)
    chmodSync(wrapper, 0o700)
  }
  const transport = new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1',
      ...(process.platform !== 'win32' ? { WPT_ENGINE_PYTHON: wrapper } : {}) } })
  client = new Client({ name: 'wpt-compare-range-check', version: '1.0.0' })
  await client.connect(transport)
  const names = (await client.listTools()).tools.map(tool => tool.name)
  assert(names.includes('compare_pdf_info') && names.includes('compare_pdf_range'))
  const call = async (name, args = {}) => {
    const reply = await client.callTool({ name, arguments: args })
    return { error: !!reply.isError, text: (reply.content ?? []).map(item => item.text ?? '').join('\n') }
  }
  const success = async (name, args) => {
    const reply = await call(name, args)
    assert(!reply.error, `${name}: ${reply.text}`)
    const parsed = JSON.parse(reply.text)
    assert.equal(parsed.ok, true)
    return { result: parsed.result, text: reply.text }
  }
  const refusal = async (name, args, reason) => {
    const reply = await call(name, args)
    assert(reply.error, `${name} accepted ${reason}: ${reply.text}`)
    assert(!reply.text.includes(root) && !reply.text.includes(deniedRoot), 'an absolute path escaped in a refusal')
    return reply
  }

  assert(!(await call('binder_add_pdfs', { paths: [before] })).error)
  const binderBefore = (await call('binder_status')).text
  assert.match(binderBefore, /pg_\d+/)
  const beforeInfo = (await success('compare_pdf_info', { path: before })).result
  const afterInfo = (await success('compare_pdf_info', { path: after })).result
  const shortInfo = (await success('compare_pdf_info', { path: short })).result
  assert.deepEqual([beforeInfo.pageCount, afterInfo.pageCount, shortInfo.pageCount], [12, 13, 10])
  const request = { beforePath: before, afterPath: after,
    beforeSha256: beforeInfo.sha256.toUpperCase(), afterSha256: afterInfo.sha256.toUpperCase(),
    startPageNumber: 1, limit: 8 }
  const first = await success('compare_pdf_range', request)
  assert.deepEqual(first.result.rows.map(row => row.pageNumber), [1,2,3,4,5,6,7,8])
  assert.equal(first.result.beforeSha256, original[0])
  assert.equal(first.result.afterSha256, original[1])
  assert.deepEqual([first.result.beforeCount, first.result.afterCount, first.result.totalPageCount], [12,13,13])
  assert.equal(first.result.startPageNumber, 1)
  assert.equal(first.result.coveredThroughPageNumber, 8)
  assert.equal(first.result.hasMore, true)
  assert.equal(first.result.nextStartPageNumber, 9)
  assert.equal(first.result.rows[0].kind, 'pair')
  assert.equal(first.result.rows[0].textChanged, false)
  assert.equal(first.result.rows[4].textChanged, true) // insertion shifts only positional peers
  assert.match(first.result.comparisonBasis, /same numbered physical pages only.*no page alignment/i)
  assert(!/beforeImage|afterImage|diffImage|addedLines|removedLines|secretPath|PRIVATE-COMPARISON-ROW|beforePath|afterPath|"startPage"|"page"\s*:/.test(first.text),
    'private text/image/path or zero-based engine fields escaped')
  assert(first.result.rows.every(row => row.kind !== 'pair' ||
    (typeof row.appearanceChanged === 'boolean' && typeof row.textTruncated === 'boolean' &&
      (typeof row.textChanged === 'boolean' || row.textChanged === null))))

  const second = (await success('compare_pdf_range', { ...request, startPageNumber: 9 })).result
  assert.deepEqual(second.rows.map(row => row.pageNumber), [9,10,11,12,13])
  assert.deepEqual(second.rows.at(-1), { pageNumber: 13, kind: 'afterOnly' })
  assert.equal(second.coveredThroughPageNumber, 13)
  assert.equal(second.hasMore, false)
  assert(!('nextStartPageNumber' in second))
  const last = (await success('compare_pdf_range', { ...request, startPageNumber: 13 })).result
  assert.deepEqual(last.rows, [{ pageNumber: 13, kind: 'afterOnly' }])
  const removed = (await success('compare_pdf_range', { ...request, afterPath: short,
    afterSha256: shortInfo.sha256, startPageNumber: 11 })).result
  assert.deepEqual(removed.rows, [{ pageNumber: 11, kind: 'beforeOnly' },
                                  { pageNumber: 12, kind: 'beforeOnly' }])

  if (process.platform !== 'win32') {
    writeFileSync(path.join(root, 'inject-extra'), 'on')
    const stripped = await success('compare_pdf_range', { ...request, limit: 1 })
    assert(!/beforeImage|secretPath|addedLines|PRIVATE-COMPARISON-ROW|private-client/.test(stripped.text),
      'injected engine-only fields reached the MCP text result')
    rmSync(path.join(root, 'inject-extra'))
    writeFileSync(path.join(root, 'inject-incomplete'), 'on')
    const incomplete = (await success('compare_pdf_range', { ...request, limit: 1 })).result
    assert.equal(incomplete.rows[0].textChanged, null)
    assert.equal(incomplete.rows[0].textTruncated, true)
    rmSync(path.join(root, 'inject-incomplete'))
    writeFileSync(path.join(root, 'inject-inconsistent'), 'on')
    await refusal('compare_pdf_range', { ...request, limit: 1 }, 'inconsistent native-text flags')
    rmSync(path.join(root, 'inject-inconsistent'))
  }
  await refusal('compare_pdf_range', { ...request, beforePath: outside }, 'unapproved earlier PDF')
  await refusal('compare_pdf_range', { ...request, afterPath: outside }, 'unapproved later PDF')
  await refusal('compare_pdf_range', { ...request, beforeSha256: '0'.repeat(64) }, 'stale earlier digest')
  await refusal('compare_pdf_range', { ...request, afterSha256: '0'.repeat(64) }, 'stale later digest')
  await refusal('compare_pdf_range', { ...request, startPageNumber: 0 }, 'zero page number')
  await refusal('compare_pdf_range', { ...request, startPageNumber: 14 }, 'out-of-range start')
  await refusal('compare_pdf_range', { ...request, limit: 9 }, 'range over cap')

  if (process.platform !== 'win32') {
    writeFileSync(path.join(root, 'gate-enabled'), 'on')
    const pending = call('compare_pdf_range', request)
    for (let attempt = 0; attempt < 500 && !existsSync(path.join(root, 'gate-ready')); attempt++)
      await new Promise(resolve => setTimeout(resolve, 20))
    assert(existsSync(path.join(root, 'gate-ready')), 'range engine did not reach the test gate')
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
    writeFileSync(path.join(root, 'gate-go'), 'go')
    const revoked = await pending
    assert(revoked.error, `a revoked grant released range data: ${revoked.text}`)
    assert.match(revoked.text, /approved folder|file access is disabled/i)
  }
  assert.deepEqual([before, after, short].map(hash), original, 'comparison modified a source PDF')
  assert.equal((await call('binder_status')).text, binderBefore, 'comparison changed a live binder state')
  console.log('PASS MCP compare range: bounded windows/tails, privacy, stale/grant refusal, unchanged PDFs and binder')
} finally {
  await client?.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
