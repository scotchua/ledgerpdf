// Measures OCR accuracy on the fixed scanned pages in tools/ocr-accuracy and
// fails when a limit is missed or an OCR engine is absent. It never skips.
//   node scripts/verify-ocr-accuracy.mjs                   the source engine
//   node scripts/verify-ocr-accuracy.mjs --engine <file>   a packaged engine
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import { buildPython, REPO } from './lib/build-python.mjs'

const result = spawnSync(
  buildPython(),
  [path.join(REPO, 'tools', 'ocr-accuracy', 'measure.py'), ...process.argv.slice(2)],
  { cwd: REPO, stdio: 'inherit' }
)
if (result.error) throw result.error
process.exitCode = result.status ?? 1
