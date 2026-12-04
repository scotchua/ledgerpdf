/** Headless model and bounded-file checks for reusable stamp libraries. */

import assert from 'node:assert/strict'
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { newSession, type Session } from '../src/renderer/src/session'
import {
  STAMP_LIBRARY_FORMAT,
  STAMP_LIBRARY_MAX_BYTES,
  addPaletteStamp,
  applyStampLibraryImport,
  exportStampLibrary,
  parseStampLibrary,
  previewStampLibraryImport,
  type StampLibrary
} from '../src/shared/stamp-library'
import { readStampLibraryFile, writeStampLibraryFileExclusive } from '../src/shared/stamp-library-file'

async function main(): Promise<void> {
  const marked: Session = {
    ...newSession(),
    stamps: ['GL'],
    legend: { GL: 'Agrees to general ledger' },
    marks: [{ id: 'm1', page: 'p1', kind: 'text', text: 'GL', nx: 0.2, ny: 0.2, size: 24 }]
  }
  const roundTrip = parseStampLibrary(JSON.stringify(exportStampLibrary(marked)))
  assert.throws(() => addPaletteStamp(marked, 'GL', 'New meaning'), /conflict/)
  assert.throws(() => addPaletteStamp({ ...marked, legend: {} }, 'GL', 'New meaning'), /conflict/)
  assert.equal(addPaletteStamp(marked, 'GL', marked.legend!.GL), marked)
  assert.equal(addPaletteStamp(marked, 'PY', 'Prior year').legend?.PY, 'Prior year')
  assert.deepEqual(roundTrip.stamps, ['GL'])
  assert.equal(roundTrip.meanings.GL, 'Agrees to general ledger')

  const incoming: StampLibrary = parseStampLibrary({
    format: STAMP_LIBRARY_FORMAT,
    version: 1,
    stamps: ['GL', 'PY'],
    meanings: { GL: 'Ties to a different account', PY: 'Agrees to prior year', tick: 'Checked' }
  })
  const preview = previewStampLibraryImport(marked, incoming)
  assert.deepEqual(preview.conflicts.map((row) => [row.stamp, row.inUse]), [['GL', true]])
  assert.deepEqual(preview.additions.map((row) => row.stamp), ['PY', 'tick'])
  assert.throws(() => applyStampLibraryImport(marked, incoming), /unresolved.*GL/)
  assert.throws(() => applyStampLibraryImport(marked, incoming, { GL: 'use-imported' }),
    /already used/)
  const merged = applyStampLibraryImport(marked, incoming, { GL: 'keep-existing' })
  assert.deepEqual(merged.stamps, ['GL', 'PY'])
  assert.equal(merged.legend?.GL, 'Agrees to general ledger')
  assert.equal(merged.legend?.PY, 'Agrees to prior year')
  assert.equal(merged.legend?.tick, 'Checked')
  assert.deepEqual(merged.marks, marked.marks)
  const unmarked = { ...marked, marks: [] }
  assert.equal(applyStampLibraryImport(unmarked, incoming, { GL: 'use-imported' }).legend?.GL,
    'Ties to a different account')

  const bad = (value: unknown): void => assert.throws(() => parseStampLibrary(value))
  bad({ ...incoming, format: 'other' })
  bad({ ...incoming, stamps: ['GL', 'GL'] })
  bad({ ...incoming, meanings: { GL: 'line\ncontrol' } })
  bad({ ...incoming, meanings: { toString: 'unsafe key' } })
  bad(' '.repeat(STAMP_LIBRARY_MAX_BYTES + 1))

  const dir = await mkdtemp(path.join(os.tmpdir(), 'wpt-stamps-'))
  try {
    const file = path.join(dir, 'library.wptstamps.json')
    await writeStampLibraryFileExclusive(file, incoming)
    assert.deepEqual(await readStampLibraryFile(file), incoming)
    const original = await readFile(file)
    await assert.rejects(writeStampLibraryFileExclusive(file, roundTrip), /EEXIST/)
    assert.deepEqual(await readFile(file), original)
    const tooLarge = path.join(dir, 'large.wptstamps.json')
    await writeFile(tooLarge, ' '.repeat(STAMP_LIBRARY_MAX_BYTES + 1))
    await assert.rejects(readStampLibraryFile(tooLarge), /at most 64 KiB/)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
  console.log('Stamp library model, conflicts, bounded read and exclusive write passed.')
}

main().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
