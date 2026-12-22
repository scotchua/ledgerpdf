/** Validate a JSON Session payload on stdin using the real app `parseSession`. */
import { readFileSync } from 'node:fs'
import assert from 'node:assert/strict'
import { parseSession } from '../src/renderer/src/session'

const rawText = readFileSync(0, 'utf8')
const payload = JSON.parse(rawText) as {
  session: unknown
  expectAgentRun?: string
  expectBookmarks?: number
  expectMarks?: number
  expectLinks?: number
  expectTapes?: number
  expectShapes?: number
  expectOpenExceptions?: number
  forbidDisposition?: boolean
  forbidStatuses?: boolean
  forbidSignoffs?: boolean
  forbidHandoff?: boolean
}

const parsed = parseSession(payload.session)
if ('error' in parsed) {
  console.error(JSON.stringify({ ok: false, error: parsed.error }))
  process.exit(1)
}
const s = parsed.session

assert(Array.isArray(s.sources) && s.sources.length >= 1, 'session must have sources')
assert(Array.isArray(s.pages) && s.pages.length >= 1, 'session must have pages')

if (payload.expectBookmarks !== undefined) {
  assert.equal((s.bookmarks ?? []).length, payload.expectBookmarks, 'bookmarks count mismatch after parseSession')
}
if (payload.expectMarks !== undefined) {
  assert.equal((s.marks ?? []).length, payload.expectMarks, 'marks count mismatch after parseSession')
}
if (payload.expectLinks !== undefined) {
  assert.equal((s.links ?? []).length, payload.expectLinks, 'links count mismatch after parseSession')
}
if (payload.expectTapes !== undefined) {
  assert.equal((s.tapes ?? []).length, payload.expectTapes, 'tapes count mismatch after parseSession')
}
if (payload.expectShapes !== undefined) {
  assert.equal((s.shapes ?? []).length, payload.expectShapes, 'shapes count mismatch after parseSession')
}
if (payload.expectOpenExceptions !== undefined) {
  assert.equal((s.footingExceptions ?? []).length, payload.expectOpenExceptions, 'footingExceptions count mismatch after parseSession')
}
if (payload.forbidDisposition) {
  for (const fx of s.footingExceptions ?? []) {
    assert.equal(fx.disposition, undefined, `exception ${fx.id} must not carry prior disposition`)
    assert.equal(fx.proposals, undefined, `exception ${fx.id} must not carry prior proposals`)
    assert.equal((fx as Record<string, unknown>).origin, undefined, `exception ${fx.id} must not carry origin`)
    assert.equal((fx as Record<string, unknown>).status, undefined, `exception ${fx.id} must not carry status`)
  }
}
if (payload.forbidStatuses) {
  assert.equal(Object.keys(s.statuses ?? {}).length, 0, 'statuses must not carry over')
}
if (payload.forbidSignoffs) {
  assert.equal((s.sectionSignoffs ?? []).length, 0, 'sectionSignoffs must not carry over')
}
if (payload.forbidHandoff) {
  assert.equal(s.handoff, undefined, 'handoff must not carry over')
}
if (payload.expectAgentRun) {
  const run = payload.expectAgentRun
  assert((s.journal ?? []).some((j) => j.by === 'agent' && j.run === run), 'missing agent journal entry')
  for (const bm of s.bookmarks ?? []) {
    assert.equal(bm.by, 'agent')
    assert.equal(bm.run, run)
  }
  for (const mk of s.marks ?? []) {
    assert.equal(mk.by, 'agent')
    assert.equal(mk.run, run)
  }
  for (const lk of s.links ?? []) {
    assert.equal(lk.by, 'agent')
    assert.equal(lk.run, run)
  }
  for (const tp of s.tapes ?? []) {
    assert.equal(tp.by, 'agent')
    assert.equal(tp.run, run)
  }
  for (const sh of s.shapes ?? []) {
    assert.equal(sh.by, 'agent')
    assert.equal(sh.run, run)
  }
  for (const fx of s.footingExceptions ?? []) {
    assert.equal(fx.actor, 'agent')
    assert.equal(fx.run, run)
  }
}

console.log(JSON.stringify({
  ok: true,
  formatVersion: s.formatVersion,
  sources: s.sources.length,
  pages: s.pages.length,
  bookmarks: (s.bookmarks ?? []).length,
  marks: (s.marks ?? []).length,
  links: (s.links ?? []).length,
  tapes: (s.tapes ?? []).length,
  shapes: (s.shapes ?? []).length,
  footingExceptions: (s.footingExceptions ?? []).length,
  journal: (s.journal ?? []).length
}))
