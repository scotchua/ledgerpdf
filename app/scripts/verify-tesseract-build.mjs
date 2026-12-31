/** The rules of the Tesseract build that need no compiler: what it downloads and what it may ship. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { checkFiles, fetchPinned, pinModule, pinProgram } from './build-tesseract.mjs'

const good = Buffer.from('the pinned bytes')
const asked = []
const server = createServer((request, response) => {
  asked.push(request.url)
  if (request.url === '/down') response.writeHead(503).end()
  else response.end(request.url === '/good' ? good : 'something else')
})
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
const root = await mkdtemp(path.join(os.tmpdir(), 'wpt-tesseract-rules-'))
try {
  const at = (name) => `http://127.0.0.1:${server.address().port}/${name}`
  const pin = (...names) => ({ name: 'sample', version: '1', sha256: createHash('sha256').update(good).digest('hex'), urls: names.map(at) })
  assert.deepEqual(await fetchPinned(pin('down', 'good')), good, 'a site that is down is passed over')
  asked.length = 0
  await assert.rejects(fetchPinned(pin('other', 'good')), /did not serve the pinned sample 1/)
  assert.deepEqual(asked, ['/other'], 'wrong bytes stop the build, whatever the next site has')
  await assert.rejects(fetchPinned(pin('down')), /Could not fetch sample 1/)

  const pins = JSON.parse(await readFile(path.join(path.dirname(fileURLToPath(import.meta.url)), 'lib', 'tesseract-sources.json'), 'utf8'))
  const exe = process.platform === 'win32' ? 'tesseract.exe' : 'tesseract'
  const files = [exe, 'sources.json', 'tessdata/configs/tsv', ...pins.data.map((one) => `tessdata/${one.name}`),
    ...pins.sources.map((one) => `licenses/${one.name}.txt`)]
  const put = async (name) => {
    await mkdir(path.dirname(path.join(root, name)), { recursive: true })
    await writeFile(path.join(root, name), '')
  }
  for (const name of files) await put(name)
  await writeFile(path.join(root, exe), good)
  const modules = await mkdtemp(path.join(os.tmpdir(), 'wpt-tesseract-pin-'))
  try {
    const digest = createHash('sha256').update(good).digest('hex')
    assert.equal(await pinProgram(root, modules), digest)
    assert.equal(await readFile(path.join(modules, `${pinModule}.py`), 'utf8'), `PROGRAM_SHA256 = "${digest}"\n`)
  } finally {
    await rm(modules, { recursive: true, force: true })
  }
  await checkFiles(root, pins)
  for (const stray of ['avcodec-61.dll', 'tessdata/fra.traineddata', 'licenses/extra/readme.txt']) {
    await put(stray)
    await assert.rejects(checkFiles(root, pins), /files it should not/, stray)
    await rm(path.join(root, stray))
  }
  await rm(path.join(root, 'tessdata/configs/tsv'))
  await assert.rejects(checkFiles(root, pins), /missing files: tessdata\/configs\/tsv/)
  console.log('verify-tesseract-build: PASS')
} finally {
  server.close()
  await rm(root, { recursive: true, force: true })
}
