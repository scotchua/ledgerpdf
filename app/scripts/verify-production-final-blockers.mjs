#!/usr/bin/env node
/**
 * Commit 2 verifier for Y1, Y3, Y4, Y9:
 * - Y1: Timeout without explicit checkpoint_path reads real checkpointPath after child closes and counts completed files.
 * - Y3: Null queue entry does not block approve/reject/dismiss on a valid proposal.
 * - Y4: getPidStartTime runs `ps` with LC_ALL=C and TZ=UTC.
 * - Y9: Cancel during production:preview aborts preview & blocks execute; late cancel reports alreadyFinished; SIGKILL reports forcedStop + leftoverFiles.
 */

import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import Module, { createRequire } from 'node:module'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const esbuild = require('esbuild')
const scriptDir = path.dirname(fileURLToPath(import.meta.url))
const appDir = path.resolve(scriptDir, '..')
const repoDir = path.resolve(appDir, '..')
const python = path.join(repoDir, 'engine', '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')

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

function sha256(buf) {
  return createHash('sha256').update(buf).digest('hex')
}

async function main() {
  const td = realpathSync(mkdtempSync(path.join(os.tmpdir(), 'lpdf-final-c2-')))
  const handlers = new Map()
  const fakeElectron = {
    app: { getPath: () => td },
    ipcMain: { handle: (ch, fn) => handlers.set(ch, fn), removeHandler: () => {} }
  }
  const origLoad = Module._load
  Module._load = function patched(request, parent, isMain) {
    if (request === 'electron') return fakeElectron
    return origLoad.call(this, request, parent, isMain)
  }

  try {
    const { runJsonCommand } = loadTs('src/shared/json-process.ts')
    const { getPidStartTime, canonicalProposalDigest } = loadTs('src/shared/production-handoff.ts')
    const { registerProductionIpc } = loadTs('src/main/production.ts')

    // ── Y1: Timeout reads real checkpointPath AFTER child exits and reports exact count ──
    const ckptPath = path.join(td, 'default.checkpoint.json')
    const outFile = path.join(td, 'partial_out.pdf')
    const scriptY1 = `
import json, sys, time, signal
from pathlib import Path
def _stop(_sig, _f):
    Path(${JSON.stringify(ckptPath)}).write_text(json.dumps({"completed": {"a": {}, "b": {}, "c": {}}}), encoding="utf-8")
    sys.exit(143)
signal.signal(signal.SIGTERM, _stop)
sys.stdin.read()
time.sleep(10)
`
    const resY1 = await runJsonCommand({
      executable: python,
      args: ['-c', scriptY1],
      cwd: td,
      env: process.env,
      command: { cmd: 'production_workflow_run' },
      timeoutMs: 300,
      checkpointPath: ckptPath
    })
    assert.equal(resY1.ok, false)
    assert.match(resY1.error, /3 completed file\(s\)/i, `Y1 expected '3 completed file(s)' in error, got: ${resY1.error}`)

    // ── Y9a: Late cancel when child already emitted valid JSON reports alreadyFinished ──
    const scriptLate = `
import json, sys, time
sys.stdin.read()
print(json.dumps({"ok": True, "result": {"done": True}}), flush=True)
time.sleep(0.35)
`
    const acLate = new AbortController()
    const pLate = runJsonCommand({
      executable: python,
      args: ['-c', scriptLate],
      cwd: td,
      env: process.env,
      command: { cmd: 'production_optimize' },
      signal: acLate.signal
    })
    setTimeout(() => acLate.abort(), 150)
    const resLate = await pLate
    assert.equal(resLate.alreadyFinished, true, `Y9a expected alreadyFinished=true, got: ${JSON.stringify(resLate)}`)

    // ── Y9b: Forced stop (ignores SIGTERM -> SIGKILL) reports forcedStop + leftoverFiles ──
    writeFileSync(outFile, 'leftover')
    const scriptIgn = `
import signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
sys.stdin.read()
time.sleep(10)
`
    const acIgn = new AbortController()
    const pIgn = runJsonCommand({
      executable: python,
      args: ['-c', scriptIgn],
      cwd: td,
      env: process.env,
      command: { cmd: 'production_optimize' },
      signal: acIgn.signal,
      outputPaths: [outFile]
    })
    setTimeout(() => acIgn.abort(), 150)
    const resIgn = await pIgn
    assert.equal(resIgn.forcedStop, true, `Y9b expected forcedStop=true, got: ${JSON.stringify(resIgn)}`)
    assert.ok(Array.isArray(resIgn.leftoverFiles) && resIgn.leftoverFiles.includes(outFile), `Y9b expected leftoverFiles containing ${outFile}, got: ${JSON.stringify(resIgn)}`)

    // ── Y4: getPidStartTime consistent across LANG / TZ ──
    const origLang = process.env.LANG
    const origLc = process.env.LC_ALL
    const origTz = process.env.TZ
    try {
      process.env.LC_ALL = 'C'
      process.env.TZ = 'UTC'
      const t1 = getPidStartTime(process.pid)
      process.env.TZ = 'Asia/Tokyo'
      const t2 = getPidStartTime(process.pid)
      assert.ok(t1 && t2 && t1 === t2, `Y4 expected TZ-invariant start time, got t1=${t1} vs t2=${t2}`)
    } finally {
      if (origLang === undefined) delete process.env.LANG; else process.env.LANG = origLang
      if (origLc === undefined) delete process.env.LC_ALL; else process.env.LC_ALL = origLc
      if (origTz === undefined) delete process.env.TZ; else process.env.TZ = origTz
    }

    // ── Y3 + Y9c: IPC tests via registerProductionIpc ──
    const handoffFile = path.join(td, 'handoffs.json')
    process.env.WPT_PRODUCTION_HANDOFF_FILE = handoffFile
    const samplePdf = path.join(td, 'src.pdf')
    writeFileSync(samplePdf, '%PDF-1.4\n')
    const sampleSha = sha256(readFileSync(samplePdf))
    const outPdf = path.join(td, 'o2.pdf')
    const validItem = {
      id: 'prop_valid_1',
      status: 'pending',
      operation: 'production_optimize',
      params: { path: samplePdf, output: path.join(td, 'out.pdf'), profile: 'office' },
      inputHashes: { [samplePdf]: sampleSha },
      destination: path.join(td, 'out.pdf'),
      willChange: ['optimize'],
      potentialLosses: [],
      proposedAt: new Date().toISOString(),
      reason: 'test'
    }
    validItem.approvalDigest = canonicalProposalDigest(validItem)
    writeFileSync(handoffFile, JSON.stringify([null, validItem], null, 2))

    registerProductionIpc({
      assertTrusted: () => {},
      runEngine: async (_cmd, opts) => {
        return await new Promise((resolve) => {
          const tm = setTimeout(() => resolve({ ok: true, result: { inputHashes: {}, destination: td, willChange: [], potentialLosses: [] } }), 400)
          if (opts?.signal) {
            opts.signal.addEventListener('abort', () => {
              clearTimeout(tm)
              resolve({ ok: false, error: 'Operation cancelled by user; stopped cleanly.' })
            }, { once: true })
          }
        })
      },
      dialog: {
        showOpenDialog: async () => ({ canceled: false, filePaths: [samplePdf] }),
        showSaveDialog: async () => ({ canceled: false, filePath: outPdf })
      },
      readApprovedRoots: async () => [td],
      hiddenDevTest: true
    })

    const event = { sender: { id: 1 } }
    await handlers.get('production:chooseFile')(event)
    await handlers.get('production:chooseSave')(event, { suggestedName: 'o2.pdf' })

    // Y3: reject on queue [null, validItem] succeeds!
    const rejRes = await handlers.get('production:handoffResolve')(event, 'prop_valid_1', 'rejected', 'no thanks')
    assert.equal(rejRes.ok, true, `Y3 expected reject with null entry to succeed, got: ${JSON.stringify(rejRes)}`)

    // Y9c: Cancel during production:preview stops preview and blocks execute
    const pTask = 'task_prev_cancel_1'
    const prevPromise = handlers.get('production:preview')(event, 'production_optimize', { path: samplePdf, output: outPdf }, pTask)
    await new Promise((r) => setTimeout(r, 80))
    const cancelRes = await handlers.get('production:cancel')(event, pTask)
    const prevRes = await prevPromise
    assert.equal(prevRes.ok, false, `Y9c expected cancelled preview to fail, got: ${JSON.stringify(prevRes)}`)
    assert.equal(cancelRes.cancelled, true, `Y9c expected cancelRes.cancelled=true, got: ${JSON.stringify(cancelRes)}`)
    const execAfterCancel = await handlers.get('production:execute')(event, 'production_optimize', { path: samplePdf, output: outPdf, previewId: 'pprev_fake' }, pTask)
    assert.equal(execAfterCancel.ok, false)
    assert.equal(execAfterCancel.code, 'CANCELLED', `Y9c expected execute after cancel to be blocked with CANCELLED, got: ${JSON.stringify(execAfterCancel)}`)

    // Unknown cancel ID reports cancelled=false
    const unkCancel = await handlers.get('production:cancel')(event, 'task_never_existed')
    assert.equal(unkCancel.cancelled, false)

    console.log('ALL FINAL BLOCKERS COMMIT 2 NODE CHECKS PASSED (Y1, Y3, Y4, Y9)')
  } finally {
    Module._load = origLoad
    delete process.env.WPT_PRODUCTION_HANDOFF_FILE
    rmSync(td, { recursive: true, force: true })
  }
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
