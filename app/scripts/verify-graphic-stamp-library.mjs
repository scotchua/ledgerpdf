/** Headless v2 palette, canonical PNG boundary and immutable-mark checks. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { legendEntries, newSession } from '../src/renderer/src/session.ts'
import { addGraphicStamp } from '../src/shared/graphic-stamps.ts'
import {
  applyStampLibraryImport,
  applyVerifiedStampLibraryImport,
  exportStampLibrary,
  parseStampLibrary,
  previewStampLibraryImport,
  verifyStampLibraryAssets
} from '../src/shared/stamp-library.ts'
import { readStampLibraryFile, writeStampLibraryFileExclusive } from '../src/shared/stamp-library-file.ts'
import { runEngine } from '../src/mcp/engine.ts'

const buildPython = () => process.env.WPT_BUILD_PYTHON || path.join(
  process.cwd(), '..', 'engine', '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')

async function main() {
const dir = await mkdtemp(path.join(os.tmpdir(), 'wpt-graphic-library-'))
try {
  const pngA = path.join(dir, 'blue.png')
  const pngB = path.join(dir, 'red.png')
  const made = spawnSync(buildPython(), ['-c', `
from PIL import Image, ImageDraw
import sys
for path, color in [(sys.argv[1], (20, 70, 220, 220)), (sys.argv[2], (220, 30, 30, 220))]:
    image = Image.new('RGBA', (48, 24), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((3, 3, 44, 20), fill=color)
    image.save(path)
`, pngA, pngB], { encoding: 'utf8' })
  assert.equal(made.status, 0, made.stderr)
  const canonical = async (file) => {
    const result = await runEngine({ cmd: 'canonicalize_stamp', path: file })
    assert.equal(result.ok, true, result.error)
    return result.asset
  }
  const assetA = await canonical(pngA)
  const assetB = await canonical(pngB)
  assert.notEqual(assetA.id, assetB.id)
  const verify = async (asset) => {
    const result = await runEngine({ cmd: 'verify_stamp_asset', asset })
    assert.equal(result.ok, true, result.error)
    return result.asset
  }
  const defined = addGraphicStamp({ ...newSession(), stamps: ['GL'], legend: { GL: 'Text meaning' } },
    { label: 'GL', meaning: 'Graphic meaning', assetId: assetA.id }, assetA)
  const marked = { ...defined, pages: [{ id: 'pg_1', source: 'src_1', index: 0, rotate: 0 }], marks: [
    { id: 'text-1', page: 'pg_1', kind: 'text', text: 'GL', nx: .2, ny: .3, size: 24 },
    { id: 'graphic-1', page: 'pg_1', kind: 'graphic', text: 'GL', meaning: 'Graphic meaning',
      assetId: assetA.id, nx: .3, ny: .3, size: 24 }
  ] }
  const exported = exportStampLibrary(marked)
  assert.equal(exported.version, 2)
  const textOnly = exportStampLibrary(newSession())
  assert.equal(textOnly.version, 1)
  assert.throws(() => parseStampLibrary(JSON.stringify(textOnly) + ' '.repeat(64 * 1024)), /too large/)
  assert.equal(exported.graphicStamps.length, 1)
  assert.deepEqual(Object.keys(exported.graphicAssets), [assetA.id])
  assert.deepEqual(await verifyStampLibraryAssets(exported, verify), exported)

  // The pixel identity survives a different lossless PNG encoder/compression setting.
  const alternate = spawnSync(buildPython(), ['-c', `
from PIL import Image
from io import BytesIO
import base64, sys
image = Image.open(BytesIO(base64.b64decode(sys.argv[1]))).convert('RGBA')
out = BytesIO()
image.save(out, format='PNG', compress_level=0)
print(base64.b64encode(out.getvalue()).decode('ascii'))
`, assetA.pngBase64], { encoding: 'utf8' })
  assert.equal(alternate.status, 0, alternate.stderr)
  const alternateAsset = { ...assetA, pngBase64: alternate.stdout.trim() }
  assert.notEqual(alternateAsset.pngBase64, assetA.pngBase64)
  const portable = parseStampLibrary({ ...exported,
    graphicAssets: { [assetA.id]: alternateAsset } })
  const normalized = await verifyStampLibraryAssets(portable, verify)
  assert.equal(normalized.graphicAssets[assetA.id].pngBase64, assetA.pngBase64)
  const importedPortable = await applyVerifiedStampLibraryImport(newSession(), portable, {}, verify)
  assert.equal(importedPortable.graphicAssets[assetA.id].pngBase64, assetA.pngBase64,
    'the verified PNG returned by the engine reaches the imported session')
  const withMetadata = spawnSync(buildPython(), ['-c', `
from PIL import Image, PngImagePlugin
from io import BytesIO
import base64, sys
image = Image.open(BytesIO(base64.b64decode(sys.argv[1]))).convert('RGBA')
metadata = PngImagePlugin.PngInfo()
metadata.add_text('Private note', 'must not enter portable artwork')
out = BytesIO()
image.save(out, format='PNG', pnginfo=metadata)
print(base64.b64encode(out.getvalue()).decode('ascii'))
`, assetA.pngBase64], { encoding: 'utf8' })
  assert.equal(withMetadata.status, 0, withMetadata.stderr)
  const annotated = parseStampLibrary({ ...exported, graphicAssets: {
    [assetA.id]: { ...assetA, pngBase64: withMetadata.stdout.trim() }
  } })
  await assert.rejects(verifyStampLibraryAssets(annotated, verify), /metadata|normalized/,
    'portable library assets must reject hidden PNG metadata')

  const incoming = parseStampLibrary({ ...exported, meanings: { GL: 'Changed text meaning' },
    graphicAssets: { [assetB.id]: assetB },
    graphicStamps: [{ label: 'GL', meaning: 'Graphic meaning', assetId: assetB.id }] })
  const preview = previewStampLibraryImport(marked, incoming)
  assert.deepEqual(preview.conflicts.map((item) => item.stamp), ['GL'])
  assert.deepEqual(preview.graphicConflicts.map((item) => item.key), ['graphic:GL'])
  assert.equal(preview.graphicConflicts[0].inUse, true)
  assert.throws(() => parseStampLibrary({ ...textOnly, stamps: ['graphic:GL'] }),
    /invalid or duplicate stamp token/, 'a text token cannot overlap a graphic conflict decision key')
  const graphicOnly = { ...marked, marks: marked.marks.filter((mark) => mark.kind === 'graphic') }
  const separateKinds = previewStampLibraryImport(graphicOnly, incoming)
  assert.equal(separateKinds.conflicts[0].inUse, false,
    'a graphic GL mark does not make the separate text GL meaning immutable')
  assert.equal(legendEntries(graphicOnly).some((row) => row.token === 'GL'), false,
    'graphic GL does not appear as a text GL legend use')
  const textRevised = await applyVerifiedStampLibraryImport(graphicOnly, incoming,
    { GL: 'use-imported', 'graphic:GL': 'keep-existing' }, verify)
  assert.equal(textRevised.legend.GL, 'Changed text meaning')
  assert.equal(textRevised.marks[0].meaning, 'Graphic meaning')
  const sameIdNewMeaning = parseStampLibrary({ ...exported,
    graphicStamps: [{ label: 'GL', meaning: 'Future graphic meaning', assetId: assetA.id }] })
  const existingEncoding = { ...marked, graphicAssets: { [assetA.id]: alternateAsset } }
  const preserved = await applyVerifiedStampLibraryImport(existingEncoding, sameIdNewMeaning,
    { 'graphic:GL': 'use-imported' }, verify)
  assert.equal(preserved.graphicAssets[assetA.id].pngBase64, alternateAsset.pngBase64,
    'import keeps the existing asset object under an already pinned pixel id')
  assert.throws(() => applyStampLibraryImport(marked, incoming), /engine verification/)
  await assert.rejects(applyVerifiedStampLibraryImport(marked, incoming, { GL: 'keep-existing' }, verify),
    /unresolved graphic stamp conflict/)
  const applied = await applyVerifiedStampLibraryImport(marked, incoming,
    { GL: 'keep-existing', 'graphic:GL': 'use-imported' }, verify)
  assert.equal(applied.legend.GL, 'Text meaning')
  assert.equal(applied.graphicStamps[0].assetId, assetB.id)
  assert.equal(applied.marks[1].assetId, assetA.id)
  assert.equal(applied.marks[1].meaning, 'Graphic meaning')
  assert.equal(applied.graphicAssets[assetA.id].pngBase64, assetA.pngBase64)
  assert.equal(applied.graphicAssets[assetB.id].pngBase64, assetB.pngBase64)

  const file = path.join(dir, 'library.wptstamps.json')
  await writeStampLibraryFileExclusive(file, incoming, verify)
  assert.deepEqual(await readStampLibraryFile(file, verify), incoming)
  const before = await readFile(file)
  await assert.rejects(writeStampLibraryFileExclusive(file, incoming, verify), /EEXIST/)
  assert.deepEqual(await readFile(file), before)
  await assert.rejects(readStampLibraryFile(file), /requires engine artwork verification/)
  const portableFile = path.join(dir, 'portable.wptstamps.json')
  await writeStampLibraryFileExclusive(portableFile, portable, verify)
  assert.equal((await readStampLibraryFile(portableFile, verify)).graphicAssets[assetA.id].pngBase64,
    assetA.pngBase64)

  const tampered = parseStampLibrary({ ...incoming,
    graphicAssets: { [assetB.id]: { ...assetB, pngBase64: assetA.pngBase64 } } })
  await assert.rejects(verifyStampLibraryAssets(tampered, verify), /identity|recorded identity/)
  await assert.rejects(applyVerifiedStampLibraryImport(marked, tampered,
    { GL: 'keep-existing', 'graphic:GL': 'use-imported' }, verify), /identity|recorded identity/)
  const refusedOutput = path.join(dir, 'refused.wptstamps.json')
  await assert.rejects(writeStampLibraryFileExclusive(refusedOutput, tampered, verify),
    /identity|recorded identity/)
  await assert.rejects(readFile(refusedOutput), /ENOENT/)
  const tamperedFile = path.join(dir, 'tampered.wptstamps.json')
  await writeFile(tamperedFile, JSON.stringify(tampered))
  await assert.rejects(readStampLibraryFile(tamperedFile, verify), /identity|recorded identity/)

  assert.throws(() => parseStampLibrary({ ...incoming,
    graphicAssets: { [assetA.id]: assetB } }), /Invalid graphic stamp artwork/,
  'the asset map key must match its declared identity')

  assert.throws(() => parseStampLibrary({ ...incoming,
    graphicAssets: Object.fromEntries(Array.from({ length: 33 }, (_, n) => [String(n), assetB])) }),
    /graphic stamp library/)
  assert.throws(() => parseStampLibrary({ ...incoming,
    graphicStamps: [{ ...incoming.graphicStamps[0], stray: 'hidden' }] }),
    /invalid graphic stamp definition/)
  console.log('Graphic stamp v2 library, conflict keys, engine verification, pinned marks and bounded file I/O passed.')
} finally {
  await rm(dir, { recursive: true, force: true })
}
}

main().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
