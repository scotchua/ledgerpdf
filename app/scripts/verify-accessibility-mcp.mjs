/** Public read-only MCP accessibility metadata acceptance on synthetic PDFs. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync,
  symlinkSync, writeFileSync } from 'node:fs'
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
assert(existsSync(SERVER), 'run npm run build:mcp first')
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-accessibility-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-accessibility-denied-'))
const source = path.join(root, 'accessible.pdf')
const sparse = path.join(root, 'sparse.pdf')
const outside = path.join(deniedRoot, 'accessible.pdf')
const alias = path.join(root, 'offroot-alias.pdf')
const privateWorking = path.join(root, '.accessible.wpt-working.pdf')
const privateAlias = path.join(root, 'private-alias.pdf')
const privateNameAlias = path.join(root, '.ordinary.wpt-working.pdf')
const stage = path.join(root, '.ledgerpdf-edit-copy-test')
const stagedPdf = path.join(stage, 'draft.pdf')
const stageAlias = path.join(root, 'stage-alias.pdf')
const delayedEngine = path.join(root, 'delayed-engine.py')
const access = isolatedAgentAccess(path.join(root, 'agent-profile'), [root])
const hash = file => createHash('sha256').update(readFileSync(file)).digest('hex')
let client

function makeFixtures() {
  const made = spawnSync(PY, ['-c', `
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib.utils import ImageReader
from PIL import Image
from pikepdf import Dictionary, Name, String, Array
import pikepdf, sys
source,sparse,outside=sys.argv[1:]
image=Image.new('RGB',(80,40),(30,130,210))
for target,decorated in ((source,True),(sparse,False),(outside,False)):
    canvas=Canvas(target,pagesize=(612,792),invariant=1)
    if decorated: canvas.setTitle('PRIVATE TITLE MUST NOT LEAK')
    canvas.drawString(72,700,'PRIVATE PAGE TEXT MUST NOT LEAK') if decorated else None
    canvas.showPage()
    canvas.showPage()
    canvas.drawImage(ImageReader(image),72,500,width=160,height=80)
    canvas.showPage()
    canvas.save()
    if not decorated:
        with pikepdf.open(target) as pdf:
            if Name('/Title') in pdf.docinfo: del pdf.docinfo[Name('/Title')]
            pdf.save(target+'.metadata')
        import os
        os.replace(target+'.metadata',target)
    if decorated:
        with pikepdf.open(target) as pdf:
            pdf.Root.Lang=String('en-US')
            pdf.Root.MarkInfo=Dictionary(Marked=True)
            pdf.Root.StructTreeRoot=Dictionary(Type=Name('/StructTreeRoot'),K=Array())
            pdf.save(target+'.metadata')
        import os
        os.replace(target+'.metadata',target)
`, source, sparse, outside], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(made.status, 0, made.stderr || made.stdout)
  if (process.platform !== 'win32') symlinkSync(outside, alias)
}

async function waitFor(file) {
  const until = Date.now() + 15000
  while (!existsSync(file)) {
    assert(Date.now() < until, `engine gate did not reach ${file}`)
    await new Promise(resolve => setTimeout(resolve, 20))
  }
}

async function waitForGatedEngines(count) {
  const until = Date.now() + 15000
  while (readdirSync(root).filter(name => name.startsWith('gate-ready-')).length < count) {
    assert(Date.now() < until, `fewer than ${count} native inspections entered the gate`)
    await new Promise(resolve => setTimeout(resolve, 20))
  }
}

try {
  makeFixtures()
  const originalBytes = readFileSync(source)
  writeFileSync(privateWorking, originalBytes)
  mkdirSync(stage)
  writeFileSync(stagedPdf, originalBytes)
  if (process.platform !== 'win32') {
    symlinkSync(privateWorking, privateAlias)
    symlinkSync(source, privateNameAlias)
    symlinkSync(stagedPdf, stageAlias)
  }
  const original = hash(source)
  const sparseHash = hash(sparse)
  if (process.platform !== 'win32') {
    writeFileSync(delayedEngine, `#!${PY}\n` + `
import json,pathlib,subprocess,sys,time
command=json.loads(sys.stdin.read())
root=pathlib.Path(${JSON.stringify(root)})
if command.get('cmd')=='inspect_pdf_accessibility' and (root/'inject-error').exists():
    sys.stdout.write(json.dumps({'ok':False,'error':'PRIVATE /absolute/native/error and title'}))
    sys.exit(0)
if command.get('cmd')=='inspect_pdf_accessibility' and (root/'gate-enabled').exists():
    (root/'gate-ready').write_text('ready')
    (root/('gate-ready-'+str(__import__('os').getpid()))).write_text('ready')
    deadline=time.monotonic()+15
    while not (root/'gate-go').exists():
        if time.monotonic()>deadline: raise TimeoutError('accessibility gate not released')
        time.sleep(.02)
reply=subprocess.run([${JSON.stringify(PY)},*sys.argv[1:]],input=json.dumps(command),
                     text=True,capture_output=True)
if command.get('cmd')=='inspect_pdf_accessibility' and (root/'inject-extra').exists():
    parsed=json.loads(reply.stdout)
    if parsed.get('ok'):
        parsed['result']['title']='PRIVATE TITLE MUST NOT LEAK'
        parsed['result']['pages'][0]['text']='PRIVATE PAGE TEXT MUST NOT LEAK'
        sys.stdout.write(json.dumps(parsed))
    else: sys.stdout.write(reply.stdout)
elif command.get('cmd')=='inspect_pdf_accessibility' and (root/'inject-malformed').exists():
    parsed=json.loads(reply.stdout)
    if parsed.get('ok'):
        parsed['result']['pages'][0]['page_index']=999
        sys.stdout.write(json.dumps(parsed))
    else: sys.stdout.write(reply.stdout)
else: sys.stdout.write(reply.stdout)
sys.stderr.write(reply.stderr)
sys.exit(reply.returncode)
`)
    chmodSync(delayedEngine, 0o700)
  }
  const transport = new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1',
      ...(process.platform !== 'win32' ? { WPT_ENGINE_PYTHON: delayedEngine } : {}) } })
  client = new Client({ name: 'wpt-accessibility-check', version: '1.0.0' })
  await client.connect(transport)
  assert((await client.listTools()).tools.some(tool => tool.name === 'inspect_pdf_accessibility'))
  async function call(args) {
    const reply = await client.callTool({ name: 'inspect_pdf_accessibility', arguments: args })
    const body = (reply.content ?? []).map(part => part.text ?? '').join('\n')
    assert(!/PRIVATE TITLE|PRIVATE PAGE TEXT|\/absolute\/native\/error|Traceback|\.ledgerpdf/i.test(body),
      `private PDF or native error content escaped: ${body}`)
    return { error: !!reply.isError, body }
  }
  async function success(args) {
    const reply = await call(args)
    assert(!reply.error, reply.body)
    const parsed = JSON.parse(reply.body)
    assert.equal(parsed.ok, true)
    assert.deepEqual(Object.keys(parsed.result).sort(), [
      'sha256','pageCount','startPageNumber','pageLimit','nextPageNumber',
      'titleState','languageState','markedState','structureTreeState','pages'].sort())
    for (const page of parsed.result.pages) {
      assert.deepEqual(Object.keys(page).sort(), ['pageNumber','textState'])
    }
    return parsed.result
  }
  async function denied(args, reason) {
    const reply = await call(args)
    assert(reply.error, `accepted ${reason}: ${reply.body}`)
  }
  const binderBefore = await client.callTool({ name: 'binder_status', arguments: {} })
  await denied({ path: outside }, 'off-root same basename')
  if (process.platform !== 'win32') await denied({ path: alias }, 'symlink to off-root PDF')
  await denied({ path: privateWorking }, 'reserved working copy')
  await denied({ path: stagedPdf }, 'private PDF stage')
  if (process.platform !== 'win32') {
    await denied({ path: privateAlias }, 'alias to reserved working copy')
    await denied({ path: privateNameAlias }, 'reserved requested name')
    await denied({ path: stageAlias }, 'alias into private PDF stage')
  }
  await denied({ path: source, startPageNumber: 3 }, 'nonfirst window without a revision')
  await denied({ path: source, pageLimit: 21 }, 'window above the page cap')
  await denied({ path: source, startPageNumber: 10_001 }, 'page number above the page cap')
  await denied({ path: source, expectedSha256: '0'.repeat(64) }, 'wrong revision')
  const first = await success({ path: source, pageLimit: 2 })
  assert.equal(first.sha256, original)
  assert.equal(first.pageCount, 3)
  assert.deepEqual(first.pages.map(page => [page.pageNumber, page.textState]),
    [[1, 'present'], [2, 'none']])
  assert.equal(first.nextPageNumber, 3)
  assert.equal(first.titleState, 'present')
  assert.equal(first.languageState, 'present')
  const next = await success({ path: source, startPageNumber: 3,
    pageLimit: 1, expectedSha256: first.sha256 })
  assert.deepEqual(next.pages, [{ pageNumber: 3, textState: 'none' }])
  assert.equal(next.nextPageNumber, null)
  const sparseResult = await success({ path: sparse })
  assert.equal(sparseResult.sha256, sparseHash)
  assert.equal(sparseResult.titleState, 'absent')
  assert.equal(sparseResult.languageState, 'absent')
  assert.equal(sparseResult.markedState, 'absent')
  assert.equal(sparseResult.structureTreeState, 'absent')
  if (process.platform !== 'win32') {
    writeFileSync(path.join(root, 'inject-extra'), '')
    await denied({ path: source }, 'unexpected native title and text fields')
    rmSync(path.join(root, 'inject-extra'))
    writeFileSync(path.join(root, 'inject-malformed'), '')
    await denied({ path: source }, 'malformed native page window')
    rmSync(path.join(root, 'inject-malformed'))
    writeFileSync(path.join(root, 'inject-error'), '')
    await denied({ path: source }, 'native error path and title')
    rmSync(path.join(root, 'inject-error'))
    writeFileSync(path.join(root, 'gate-enabled'), '')
    const changing = call({ path: source })
    await waitFor(path.join(root, 'gate-ready'))
    writeFileSync(source, readFileSync(sparse))
    writeFileSync(path.join(root, 'gate-go'), '')
    assert((await changing).error, 'source changed during inspection must refuse delivery')
    writeFileSync(source, originalBytes)
    rmSync(path.join(root, 'gate-ready'))
    rmSync(path.join(root, 'gate-go'))
    for (const name of readdirSync(root).filter(name => name.startsWith('gate-ready-'))) {
      rmSync(path.join(root, name))
    }
    const pending = call({ path: source, startPageNumber: 3,
      pageLimit: 1, expectedSha256: original })
    await waitFor(path.join(root, 'gate-ready'))
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
    writeFileSync(path.join(root, 'gate-go'), '')
    assert((await pending).error, 'revoked source grant must refuse delivery')
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
    rmSync(path.join(root, 'gate-ready'))
    rmSync(path.join(root, 'gate-go'))
    for (const name of readdirSync(root).filter(name => name.startsWith('gate-ready-'))) {
      rmSync(path.join(root, name))
    }
    const firstInFlight = call({ path: source })
    const secondInFlight = call({ path: sparse })
    await waitForGatedEngines(1)
    const thirdInFlight = call({ path: source })
    await new Promise(resolve => setTimeout(resolve, 100))
    assert.equal(readdirSync(root).filter(name => name.startsWith('gate-ready-')).length, 1,
      'the binder tool queue must keep additional native parsers pending')
    writeFileSync(path.join(root, 'gate-go'), '')
    assert.equal((await firstInFlight).error, false)
    assert.equal((await secondInFlight).error, false)
    assert.equal((await thirdInFlight).error, false)
  }
  assert.equal(hash(source), original)
  assert.equal(hash(sparse), sparseHash)
  assert.deepEqual(await client.callTool({ name: 'binder_status', arguments: {} }), binderBefore)
  console.log('Public accessibility inspection: states, windows, private files, concurrency, tamper and read-only PASS')
} finally {
  if (client) await client.close().catch(() => {})
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
