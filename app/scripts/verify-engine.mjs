import { spawnSync } from 'node:child_process'
import { readdirSync } from 'node:fs'
import path from 'node:path'
import { buildPython, REPO } from './lib/build-python.mjs'

// The inspection guard measures process-lifetime peak RSS. Keep the OCR and
// Office fixtures in their own process so they cannot contaminate that reading.
// On Windows that guard also caps the whole test process at 768 MB for good, so
// the full-page scan fixtures in the production tests need their own process too.
const intelligence = 'tests/document_intelligence'
const production = readdirSync(path.join(REPO, 'engine', 'tests'))
  .filter((name) => /^test_production_.*\.py$/.test(name))
  .sort()
  .map((name) => `tests/${name}`)
if (production.length === 0) throw new Error('No production tests found')
const everythingElse = ['tests', '--ignore', intelligence, ...production.flatMap((file) => ['--ignore', file])]
for (const args of [everythingElse, production, [intelligence]]) {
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
