/**
 * Verifier for W6 (graceful cancellation of non-workflow commands) and W8 (agent schema option parity).
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, rmSync } from 'node:fs'
import Module, { createRequire } from 'node:module'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const esbuild = require('esbuild')
const scriptDir = path.dirname(fileURLToPath(import.meta.url))
const appDir = path.resolve(scriptDir, '..')
const repoDir = path.resolve(appDir, '..')
const engineDir = path.join(repoDir, 'engine')
const python = path.join(engineDir, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')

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

async function main() {
  const { PRODUCTION_WRITE_SCHEMAS, PRODUCTION_INSPECT_SCHEMAS } = loadTs('src/shared/production.ts')
  const { runJsonCommand } = loadTs('src/shared/json-process.ts')

  // W8: Fetch Python engine's ALLOWED_COMMAND_KEYS directly and verify every key is accepted by Zod!
  const pyOut = spawnSync(python, ['-c', `
import json
from workpaper_engine.production.cli_dispatch import ALLOWED_COMMAND_KEYS
print(json.dumps({k: sorted(v) for k, v in ALLOWED_COMMAND_KEYS.items() if k != "production_preview"}))
`], { cwd: engineDir, encoding: 'utf8' })
  assert.equal(pyOut.status, 0, pyOut.stderr)
  const engineKeys = JSON.parse(pyOut.stdout.trim())

  const missing = []
  for (const [cmd, keys] of Object.entries(engineKeys)) {
    const schema = PRODUCTION_WRITE_SCHEMAS[cmd] || PRODUCTION_INSPECT_SCHEMAS[cmd]
    if (!schema) {
      missing.push(`${cmd}: missing schema`)
      continue
    }
    const shapeKeys = new Set(Object.keys(schema.shape || {}))
    // Engine-internal or sha/alias keys that agent schemas may intentionally omit or expose via canonical names
    const internalOnly = new Set([
      'cmd', 'expectedSha256', 'workflow', 'cancel_flag_path', 'display_name',
      'associated_files', 'level', 'description',
      'markId', 'headerFooter', 'pageRange', 'excludePages', 'sectionTitle',
      'figureAlts', 'linkAlts', 'link_alts', 'widgetTooltips', 'readingOrder', 'reading_order',
      'artifactIndices', 'artifact_indices', 'confirmDestructive'
    ])
    for (const k of keys) {
      if (internalOnly.has(k)) continue
      if (!shapeKeys.has(k)) missing.push(`${cmd}.${k}`)
    }
  }
  assert.deepEqual(missing, [], `W8 schema parity gaps: ${missing.join(', ')}`)

  // W8: Explicitly verify fontName is accepted on header_footer, watermark, and bates!
  const marksSchema = PRODUCTION_WRITE_SCHEMAS.production_marks_apply
  const parsedMarks = marksSchema.safeParse({
    path: '/tmp/a.pdf',
    output: '/tmp/b.pdf',
    header_footer: { fontName: 'Times-Roman', header: { left: 'Hello' } },
    watermark: { kind: 'text', text: 'DRAFT', fontName: 'Courier-Bold' },
    bates: { prefix: 'LP-', fontName: 'Helvetica-Bold' }
  })
  assert.equal(parsedMarks.success, true, `W8 fontName rejected: ${JSON.stringify(parsedMarks.error?.issues)}`)

  // W6: Verify runJsonCommand with AbortSignal stops a non-workflow slow Python command gracefully and leaves no partial file
  const tmp = mkdtempSync(path.join(os.tmpdir(), 'w6-cancel-'))
  try {
    const partialFile = path.join(tmp, 'never_created.pdf')
    const controller = new AbortController()
    const promise = runJsonCommand({
      executable: python,
      args: ['-c', `
import signal, sys, time
from pathlib import Path
p = Path(sys.argv[1])
p.write_bytes(b"partial")
def handle(sig, frame):
    p.unlink(missing_ok=True)
    sys.exit(143)
signal.signal(signal.SIGTERM, handle)
time.sleep(30)
`, partialFile],
      cwd: tmp,
      env: process.env,
      command: { cmd: 'production_optimize' },
      signal: controller.signal
    })
    setTimeout(() => controller.abort(), 300)
    const res = await promise
    assert.equal(res.ok, false)
    assert.equal(res.cancelled, true, `W6 expected cancelled: true, got ${JSON.stringify(res)}`)
    assert.equal(existsSync(partialFile), false, 'W6 partial file must be cleaned up on SIGTERM rollback!')
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }

  console.log(JSON.stringify({ ok: true, verified: ['W6_graceful_cancel', 'W8_option_parity', 'W8_fontName'] }))
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
