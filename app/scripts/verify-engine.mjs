import { spawnSync } from 'node:child_process'
import path from 'node:path'
import { buildPython, REPO } from './lib/build-python.mjs'

// The inspection guard measures process-lifetime peak RSS. Keep the OCR and
// Office fixtures in their own process so they cannot contaminate that reading.
const intelligence = 'tests/document_intelligence'
for (const args of [['tests', '--ignore', intelligence], [intelligence]]) {
  const result = spawnSync(buildPython(), ['-m', 'pytest', ...args], {
    cwd: path.join(REPO, 'engine'),
    stdio: 'inherit'
  })
  if (result.error) throw result.error
  if (result.status !== 0) {
    process.exitCode = result.status ?? 1
    break
  }
}
