import { spawnSync } from 'node:child_process'
import path from 'node:path'
import { buildPython, REPO } from './lib/build-python.mjs'

const result = spawnSync(buildPython(), ['-m', 'pytest', 'tests'], {
  cwd: path.join(REPO, 'engine'),
  stdio: 'inherit'
})
if (result.error) throw result.error
process.exitCode = result.status ?? 1
