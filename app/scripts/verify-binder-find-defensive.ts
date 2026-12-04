import assert from 'node:assert/strict'
import { findBinderBatch } from '../src/main/binder-find'
import { readTextWindow, type BinderFindWirePage } from '../src/shared/binder-find'

export async function verifyBinderFindEdges(): Promise<void> {
  const first = 'source.pdf'
  const fingerprint = 'a'.repeat(64)
  const row = 'alpha outside target'
  const words = [
    { t: 'alpha', row, nx: .1, ny: .5, box: [.05, .45, .15, .55] as [number, number, number, number], r: 0, ro: 0 },
    { t: 'outside', row, nx: -.1, ny: .5, box: [-.2, .45, -.01, .55] as [number, number, number, number], r: 0, ro: 1 },
    { t: 'target', row, nx: .3, ny: .5, box: [.25, .45, .35, .55] as [number, number, number, number], r: 0, ro: 2 }
  ]
  const page: BinderFindWirePage = { index: 0, text: row, has_text: true, source: 'pdf', words }
  const deps = { authorizePath: (file: string) => file, sha256File: async () => fingerprint,
    runEngine: async () => ({ ok: true, text: { pages: [page] } }) }
  const request = { path: first, sha256: fingerprint, pages: [{ pageId: 'pg_1', index: 0, rotate: 0 }],
    query: 'alpha target', ocr: false, limit: 200 }
  assert.equal((await findBinderBatch(request, deps)).hits.length, 0,
    'a word outside the visible page must still separate a printed phrase')
  const partlyVisible = await findBinderBatch({ ...request, query: 'outside target' }, deps)
  assert.equal(partlyVisible.hits.length, 1)
  assert.deepEqual(partlyVisible.hits[0].rect, [0, .45, .35, .55])
  const outside = await findBinderBatch({ ...request, query: 'outside' }, deps)
  assert.equal(outside.hits.length, 0)
  assert.equal(outside.unlocatable, 1)
  const photo = 'photo.png'
  const noOcr = await findBinderBatch({ ...request, path: photo }, {
    ...deps, runEngine: async () => { throw new Error('native-only image search invoked the engine') }
  })
  assert.deepEqual(noOcr, { hits: [], skipped: 1, truncated: 0, capped: false })
  await assert.rejects(findBinderBatch(request, { ...deps,
    runEngine: async () => ({ ok: true, text: { pages: [{ ...page, words: [words[0],
      { ...words[1], box: [NaN, 0, 1, 1] }, words[2]] }] } })
  }), /invalid source word geometry/)

  const scan: BinderFindWirePage = { index: 1, text: '', has_text: false, source: 'none', words: [] }
  const calls: Array<{ indices: number[]; ocr: boolean }> = []
  const reread = async (indices: number[], ocr: boolean): Promise<BinderFindWirePage[]> => {
    calls.push({ indices, ocr })
    return indices.length > 1 ? [page, scan] : [{ ...scan, text: 'target', has_text: true,
      source: 'ocr', words: [words[2]] }]
  }
  const resolved = await readTextWindow([0, 1], true, reread)
  assert.equal(resolved.get(1)?.source, 'ocr')
  assert.deepEqual(calls, [{ indices: [0, 1], ocr: false }, { indices: [1], ocr: true }])
  await assert.rejects(readTextWindow([0, 1], true, async (indices) =>
    indices.length > 1 ? [page, scan] : [page]), /Invalid source page index/,
    'a singleton retry must identify the page it replaces')
  console.log('Binder Find page-edge coordinates, OCR selection and single-page retries passed.')
}
