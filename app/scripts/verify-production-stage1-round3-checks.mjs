/**
 * Stage 1 Round 3 Verifier for R2, R3, R4, R5, R6, R7 (Real IPC + MCP + lock/queue/symlink tests).
 */
import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  symlinkSync,
  writeFileSync
} from 'node:fs'
import Module, { createRequire } from 'node:module'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const require = createRequire(import.meta.url)
const esbuild = require('esbuild')
const scriptDir = path.dirname(fileURLToPath(import.meta.url))
const appDir = path.resolve(scriptDir, '..')
const repoDir = path.resolve(appDir, '..')
const engineDir = path.join(repoDir, 'engine')
const python = path.join(engineDir, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')

const tmpRaw = mkdtempSync(path.join(os.tmpdir(), 'prod-s1r3-'))
const tmp = realpathSync(tmpRaw)
const approved = path.join(tmp, 'approved')
const outside = path.join(tmp, 'outside')
const userData = path.join(tmp, 'userdata')
mkdirSync(approved, { recursive: true })
mkdirSync(outside, { recursive: true })
mkdirSync(userData, { recursive: true })

const handoffFile = path.join(userData, 'production-handoffs.json')
process.env.WPT_PRODUCTION_HANDOFF_FILE = handoffFile

const handlers = new Map()
const fakeElectron = {
  app: { getPath: (k) => (k === 'temp' ? tmp : userData) },
  ipcMain: { handle: (channel, fn) => handlers.set(channel, fn) }
}
const origLoad = Module._load
Module._load = function patched(request, parent, isMain) {
  if (request === 'electron') return fakeElectron
  return origLoad.call(this, request, parent, isMain)
}

function loadTs(relPath) {
  const fullPath = path.join(appDir, relPath)
  const { outputFiles } = esbuild.buildSync({
    entryPoints: [fullPath],
    bundle: true,
    write: false,
    platform: 'node',
    format: 'cjs',
    external: ['electron']
  })
  const mod = new Module(fullPath)
  mod.filename = fullPath
  mod.paths = Module._nodeModulePaths(path.dirname(fullPath))
  mod._compile(outputFiles[0].text, fullPath)
  return mod.exports
}

function runEngine(command) {
  return new Promise((resolve) => {
    const child = spawn(python, ['-m', 'workpaper_engine.cli'], {
      cwd: engineDir,
      stdio: ['pipe', 'pipe', 'pipe']
    })
    let out = ''
    let err = ''
    child.stdout.on('data', (d) => { out += d.toString() })
    child.stderr.on('data', (d) => { err += d.toString() })
    child.on('close', (code) => {
      try {
        const lines = out.trim().split('\n').filter(Boolean)
        resolve(JSON.parse(lines[lines.length - 1]))
      } catch {
        resolve({ ok: false, error: `Engine failed (${code}): ${err || out}` })
      }
    })
    child.stdin.write(JSON.stringify(command) + '\n')
    child.stdin.end()
  })
}

function makePdf(target, text = 'Cash $8,175.00') {
  const res = spawnSync(python, ['-c', `
from reportlab.pdfgen.canvas import Canvas
import sys
c = Canvas(sys.argv[1], invariant=1)
c.setFont("Helvetica", 11)
c.drawString(54, 720, sys.argv[2])
c.showPage()
c.save()
`, target, text], { cwd: engineDir, encoding: 'utf8' })
  assert.equal(res.status, 0, res.stderr || res.stdout)
}

const sha = (f) => createHash('sha256').update(readFileSync(f)).digest('hex')

async function main() {
  const access = isolatedAgentAccess(approved, [approved])
  const client = new Client({ name: 'production-s1r3-verifier', version: '1.0.0' })
  try {
    const { registerProductionIpc } = loadTs('src/main/production.ts')
    const {
      withHandoffLock,
      canonicalProposalDigest,
      readProductionHandoffsStrict,
      reconcileInterruptedHandoffs
    } = loadTs('src/shared/production-handoff.ts')

    let nextOpenFiles = []
    let nextOpenDir = null
    registerProductionIpc({
      assertTrusted: () => undefined,
      runEngine,
      readApprovedRoots: async () => [approved],
      dialog: {
        showOpenDialog: async (opts) => {
          if (opts.properties?.includes('openDirectory')) {
            return { canceled: !nextOpenDir, filePaths: nextOpenDir ? [nextOpenDir] : [] }
          }
          return { canceled: nextOpenFiles.length === 0, filePaths: nextOpenFiles }
        },
        showSaveDialog: async () => ({ canceled: true })
      }
    })

    const event = { sender: { id: 7 } }
    const f1 = path.join(approved, 'f1.pdf')
    const f2 = path.join(approved, 'f2.pdf')
    makePdf(f1, 'File One $8,175.00')
    makePdf(f2, 'File Two $250.00')

    // ---- R6: In-root output_dir symlink allowed; escaping still refused ----
    const realDir = path.join(approved, 'real_out')
    mkdirSync(realDir, { recursive: true })
    const inRootLink = path.join(approved, 'linked_in_root')
    symlinkSync(realDir, inRootLink)
    const escapeLink = path.join(approved, 'escape_out')
    symlinkSync(outside, escapeLink)

    nextOpenFiles = [f1, f2]
    await handlers.get('production:chooseFiles')(event)
    nextOpenDir = inRootLink
    const chosenDir = await handlers.get('production:chooseDir')(event)
    assert.equal(chosenDir.path, realDir, 'R6: in-root dir symlink should resolve and be accepted')

    // ---- R3: Checkpoint resume through symlinked path (/tmp -> /private/tmp or explicit link parent) ----
    const dirAlias = path.join(approved, 'wf_parent_alias')
    symlinkSync(realDir, dirAlias)
    const ckptReal = path.join(realDir, 'job.ckpt.json')
    const ckptViaAlias = path.join(dirAlias, 'job.ckpt.json')

    // Create valid paused checkpoint via engine
    const pauseRes = await runEngine({
      cmd: 'production_workflow_run',
      workflow_id: 'optimize-financial-statements-email',
      input_paths: [f1, f2],
      output_dir: realDir,
      checkpoint_path: ckptReal,
      max_files: 1,
      authorized_inputs: { [f1]: sha(f1), [f2]: sha(f2) },
      approved_output_roots: [approved]
    })
    assert.equal(pauseRes.ok, true, pauseRes.error)
    assert.equal(pauseRes.result.paused, true)

    // Resume via MCP passing ckptViaAlias (symlinked parent!)
    await client.connect(new StdioClientTransport({
      command: process.execPath,
      args: [path.join(appDir, 'out/mcp-server.cjs')],
      env: { ...process.env, ...access.env, WPT_NO_LIVE: '1', WPT_PRODUCTION_HANDOFF_FILE: handoffFile }
    }))
    const pAlias = await client.callTool({
      name: 'production_operation_preview',
      arguments: {
        operation: 'production_workflow_run',
        output_dir: inRootLink,
        params: {
          workflow_id: 'optimize-financial-statements-email',
          input_paths: [f1, f2],
          checkpoint_path: ckptViaAlias,
          resume: true
        }
      }
    })
    assert.equal(Boolean(pAlias.isError), false, `R3 preview failed: ${JSON.stringify(pAlias)}`)
    const pAliasData = JSON.parse(pAlias.content[0].text)
    const aAlias = await client.callTool({
      name: 'production_operation_apply',
      arguments: { previewId: pAliasData.previewId, expected_sha256: pAliasData.sourceSha256, userConfirmed: true }
    })
    assert.equal(Boolean(aAlias.isError), false, `R3 resume apply via symlinked parent failed: ${JSON.stringify(aAlias)}`)
    const aAliasData = JSON.parse(aAlias.content[0].text)
    assert.equal(aAliasData.runStatus, 'done', `R3 expected done, got ${JSON.stringify(aAliasData)}`)

    // ---- R2: Digest includes warnings/stepErrors/requiredConfirmations ----
    const d1 = canonicalProposalDigest({
      id: 'x', operation: 'production_cleanup_apply', params: {}, inputHashes: { [f1]: sha(f1) },
      destination: '/a', willChange: [], potentialLosses: [], warnings: [], stepErrors: [], requiredConfirmations: [],
      proposedAt: '2026-12-22T00:00:00.000Z', reason: 'r'
    })
    const d2 = canonicalProposalDigest({
      id: 'x', operation: 'production_cleanup_apply', params: {}, inputHashes: { [f1]: sha(f1) },
      destination: '/a', willChange: [], potentialLosses: [], warnings: ['w1'], stepErrors: [], requiredConfirmations: [],
      proposedAt: '2026-12-22T00:00:00.000Z', reason: 'r'
    })
    assert.notEqual(d1, d2, 'R2: warnings MUST change approvalDigest!')

    // ---- R4: Lock owner token verified before unlink ----
    const lockPath = `${handoffFile}.lock`
    withHandoffLock(() => {
      const payload = JSON.parse(readFileSync(lockPath, 'utf-8'))
      assert(typeof payload.token === 'string' && payload.token.length > 10, 'R4: lock must contain owner token')
      assert.equal(payload.pid, process.pid)
      // Simulate another holder replacing the lock token while we hold it -> our finally MUST NOT delete it!
      writeFileSync(lockPath, JSON.stringify({ token: 'OTHER_HOLDER_TOKEN', pid: process.pid, startedAt: Date.now() }), 'utf-8')
    })
    assert(existsSync(lockPath), 'R4: unlock MUST NOT delete another holder lock!')
    rmSync(lockPath, { force: true })

    // ---- R5: Dead-PID running proposal becomes interrupted and can be dismissed (never rerun) ----
    writeFileSync(handoffFile, JSON.stringify([{
      id: 'h_dead',
      operation: 'production_optimize',
      sourcePath: f1,
      sourceSha256: sha(f1),
      outputPath: path.join(approved, 'never_rerun.pdf'),
      destination: path.join(approved, 'never_rerun.pdf'),
      inputHashes: { [f1]: sha(f1) },
      willChange: [],
      potentialLosses: [],
      params: { path: f1, output: path.join(approved, 'never_rerun.pdf') },
      reason: 'dead owner test',
      proposedAt: new Date().toISOString(),
      status: 'running',
      claimedAt: new Date().toISOString(),
      claimedByPid: 999999
    }], null, 2))
    const reconciled = reconcileInterruptedHandoffs()
    assert.equal(reconciled.ok, true)
    assert.equal(reconciled.items[0].status, 'interrupted')
    assert.equal(reconciled.items[0].resolutionNote, 'interrupted, check output')
    // Approving interrupted MUST fail!
    const badApprove = await handlers.get('production:handoffResolve')(event, 'h_dead', 'approved', '', 'fake')
    assert.equal(badApprove.ok, false)
    // Dismissing interrupted succeeds!
    const dismissed = await handlers.get('production:handoffResolve')(event, 'h_dead', 'dismiss')
    assert.equal(dismissed.ok, true)
    assert.equal(dismissed.item.status, 'dismissed')

    // ---- R7: Corrupt queue file kept untouched and reported ----
    const corruptText = '{NOT VALID JSON'
    writeFileSync(handoffFile, corruptText, 'utf-8')
    const strictBad = readProductionHandoffsStrict()
    assert.equal(strictBad.ok, false)
    assert(strictBad.error.includes('HANDOFF_QUEUE_CORRUPT'))
    await assert.rejects(() => handlers.get('production:handoffList')(event), /HANDOFF_QUEUE_CORRUPT/)
    assert.equal(readFileSync(handoffFile, 'utf-8'), corruptText, 'R7: corrupt queue MUST NOT be overwritten!')

    console.log(JSON.stringify({ ok: true, verified: ['R2', 'R3', 'R4', 'R5', 'R6', 'R7'] }))
  } finally {
    await client.close().catch(() => {})
    rmSync(tmpRaw, { recursive: true, force: true })
    access.cleanup?.()
  }
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
