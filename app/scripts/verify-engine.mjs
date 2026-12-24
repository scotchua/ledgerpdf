import { spawnSync } from 'node:child_process'
import { readdirSync } from 'node:fs'
import path from 'node:path'
import { buildPython, REPO } from './lib/build-python.mjs'

// The inspection guard measures process-lifetime peak RSS. Keep the OCR and
// Office fixtures in their own process so they cannot contaminate that reading.
// On Windows that guard also caps the whole test process at 768 MB for good, so
// the full-page scan fixtures in the production tests and the native editor
// suites each run in their own process too.
const intelligence = 'tests/document_intelligence'
const testFiles = readdirSync(path.join(REPO, 'engine', 'tests')).sort()
const production = testFiles
  .filter((name) => /^test_production_.*\.py$/.test(name))
  .map((name) => `tests/${name}`)
if (production.length === 0) throw new Error('No production tests found')
const nativeEditor = testFiles
  .filter((name) => /^test_native_(editor_.*|figure_identity)\.py$/.test(name))
  .map((name) => `tests/${name}`)
if (nativeEditor.length === 0) throw new Error('No native editor tests found')
const everythingElse = [
  'tests',
  '--ignore',
  intelligence,
  ...production.flatMap((file) => ['--ignore', file]),
  ...nativeEditor.flatMap((file) => ['--ignore', file])
]
for (const args of [everythingElse, production, nativeEditor, [intelligence]]) {
  const result = spawnSync(buildPython(), ['-m', 'pytest', ...args], {
    cwd: path.join(REPO, 'engine'),
    stdio: 'inherit'
  })
  if (result.error) throw result.error
  if (result.status !== 0) {
    // Keep going so one run reports every failing group.
    process.exitCode = result.status ?? 1
  }
}
