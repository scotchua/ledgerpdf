import assert from 'node:assert/strict'
import { setImmediate } from 'node:timers/promises'
import { ThumbnailRenderer } from '../src/renderer/src/thumbnail-renderer'

async function main(): Promise<void> {
  const renderer = new ThumbnailRenderer(3, 4, 32)
  const controllers = Array.from({ length: 500 }, () => new AbortController())
  const started: number[] = []
  const finish = new Map<number, (url: string) => void>()
  const all = Promise.allSettled(controllers.map((controller, index) =>
    renderer.request('binder', String(index), controller.signal, () => {
      started.push(index)
      return new Promise<string>(resolve => finish.set(index, resolve))
    })))
  await setImmediate()
  assert.deepEqual(started, [0, 1, 2])
  for (const controller of controllers.slice(0, -1)) controller.abort()
  // Pending source reads may be non-interruptible. Their replies must not
  // escape the cache or release more concurrent slots than actually settled.
  finish.get(1)!('obsolete')
  await setImmediate()
  assert.deepEqual(started, [0, 1, 2, 499])
  finish.get(0)!('obsolete')
  finish.get(2)!('obsolete')
  finish.get(499)!('last page')
  const results = await all
  assert.equal(results.filter(row => row.status === 'rejected').length, 499)
  assert.deepEqual(results[499], { status: 'fulfilled', value: 'last page' })
  const fresh = new AbortController().signal
  const cached = (key: string, value: string) =>
    renderer.request('binder', key, fresh, async () => value)
  assert.equal(await cached('499', 'unexpected'), 'last page')
  assert.equal(await cached('1', 'fresh page'), 'fresh page')

  let oldRead!: (url: string) => void
  const old = renderer.request('binder', 'shared', fresh, () => new Promise(resolve => { oldRead = resolve }))
  const refused = assert.rejects(old, { name: 'AbortError' })
  await setImmediate()
  renderer.forget('binder')
  const replacement = await cached('shared', 'new source')
  oldRead('old source')
  await refused
  assert.equal(await cached('shared', 'unexpected'), replacement)
  assert.equal(await cached('499', 'reopened'), 'reopened')

  // A document's terminated worker may never reply to an old getPage call.
  // All slots still become available to a newly opened binder.
  let heldReads = 0
  const held = Promise.allSettled([0, 1, 2].map(i =>
    renderer.request('old', 'held-' + i, fresh, () => {
      heldReads++
      return new Promise<string>(() => {})
    })))
  await setImmediate()
  assert.equal(heldReads, 3)
  const newPage = renderer.request('new', 'page', fresh, async () => 'new page')
  renderer.forget('old')
  assert.equal(await newPage, 'new page')
  assert((await held).every(item => item.status === 'rejected'))

  const budget = new ThumbnailRenderer(1, 2, 8)
  const paint = (source: string, key: string, url: string) =>
    budget.request(source, key, fresh, async () => url)
  await paint('A', 'a', 'aaa')
  await paint('B', 'b', 'bbb')
  assert.equal(await paint('A', 'a', '?'), 'aaa')
  await paint('C', 'c', 'cc')
  assert.equal(await paint('B', 'b', 'bbbbbb'), 'bbbbbb')
  assert.equal(await paint('C', 'c', 'x'), 'cc')
  await paint('A', 'too-long', '0123456789')
  assert.equal(await paint('A', 'too-long', 'ok'), 'ok')
  budget.forget('A')
  assert.equal(await paint('C', 'c', 'x'), 'cc')
  console.log('Thumbnail renderer passed bounded concurrency, cancellation, source replacement and both cache limits.')
}
void main().catch(error => { console.error(error); process.exitCode = 1 })
