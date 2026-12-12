/** Model checks for the shared native-PDF-comment listing (no engine, no Electron). */
import assert from 'node:assert/strict'
import { listBinderComments, safeCommentsError, validCommentsRequest } from '../src/main/source-comments'
import {
  displayCommentText, parseSourceCommentsWire, turnQuad, turnRect, validBinderComment,
  type CommentPlanPage
} from '../src/shared/source-comments'
import { COMMENT_SUMMARY_MAX_ROWS, commentSummaryCsv, safeCell } from '../src/shared/comment-summary'

const SHA = 'a'.repeat(64)
const hex = (n: number): string => n.toString(16).padStart(64, '0')
const omitted = { hidden: 0, unsupported: 0, invalid: 0, empty: 0, overLimit: 0, private: 0, ambiguous: 0 }
const note = (n: number, rect: number[], slot: number) =>
  ({ id: hex(n), slot, kind: 'Text', rect, author: 'Pat', contents: 'Review this amount' })

// Source page 0 holds two equal notes; source page 1 holds an equal note and a highlight.
const table: Record<number, object[]> = {
  0: [note(1, [0.1, 0.5, 0.2, 0.6], 0), note(2, [0.1, 0.2, 0.2, 0.3], 1)],
  1: [note(3, [0.3, 0.3, 0.4, 0.4], 0),
    { id: hex(4), slot: 1, kind: 'Highlight', rect: [0.1, 0.7, 0.6, 0.75], contents: 'Review this amount',
      quads: [[0.1, 0.7, 0.6, 0.7, 0.1, 0.75, 0.6, 0.75]] }]
}
let calls: Array<{ path: string; pages: number[] }> = []
const engine = async (command: unknown) => {
  const { path, pages, expected_sha256 } = command as { path: string; pages: number[]; expected_sha256: string }
  calls.push({ path, pages })
  return { ok: true, result: { sha256: expected_sha256, page_count: 2, pending: [],
    pages: pages.map((index) => ({ index, status: table[index] ? 'ok' : 'missing', rows: table[index] ?? [],
      omitted: { ...omitted, hidden: index === 0 ? 1 : 0 } })) } }
}
const deps = { authorizePath: (path: string) => path, runEngine: engine, sha256File: async () => SHA }
const page = (n: number, index: number, rotate = 0, path = '/approved/source.pdf'): CommentPlanPage =>
  ({ pageId: `pg_${n}`, binderPage: n, path, sha256: SHA, index, rotate })
// Source page 0 appears twice (pg_1 and pg_3, the second turned 90 degrees), source page 1 once (pg_2).
const plan = [page(1, 0), page(2, 1), page(3, 0, 90)]
const order = (rows: Array<{ pageId: string; sourceCommentId: string }>): string[] =>
  rows.map((row) => `${row.pageId}:${Number.parseInt(row.sourceCommentId, 16)}`)

async function refused(work: Promise<unknown>, pattern: RegExp): Promise<void> {
  await assert.rejects(work, (error: Error) => pattern.test(error.message))
}

async function main(): Promise<void> {
  // Rotation is the binder's clockwise turn, exactly like a found word.
  assert.deepEqual(turnRect([0.1, 0.2, 0.2, 0.3], 0), [0.1, 0.2, 0.2, 0.3])
  assert.deepEqual(turnRect([0.1, 0.2, 0.2, 0.3], 90), [0.7, 0.1, 0.8, 0.2])
  assert.deepEqual(turnRect([0.1, 0.2, 0.2, 0.3], 180), [0.8, 0.7, 0.9, 0.8])
  assert.deepEqual(turnRect([0.1, 0.2, 0.2, 0.3], 270), [0.2, 0.8, 0.3, 0.9])
  assert.deepEqual(turnQuad([0.1, 0.2, 0.2, 0.2, 0.1, 0.3, 0.2, 0.3], 90), [0.8, 0.1, 0.8, 0.2, 0.7, 0.1, 0.7, 0.2])

  const all = await listBinderComments({ pages: plan, limit: 100 }, deps)
  assert.equal(calls.length, 1, 'one engine read serves every instance of a source')
  assert.deepEqual(calls[0].pages, [0, 1], 'a repeated source page is read once')
  // Binder order, then top to bottom, then left to right; pg_3 is turned 90 degrees.
  assert.deepEqual(order(all.comments), ['pg_1:2', 'pg_1:1', 'pg_2:3', 'pg_2:4', 'pg_3:1', 'pg_3:2'])
  assert.equal(new Set(all.comments.map((row) => row.id)).size, 6, 'equal notes and repeated pages stay distinct')
  assert.equal(new Set(all.comments.map((row) => row.sourceCommentId)).size, 4)
  assert.deepEqual(all.comments[4].rect, [0.4, 0.1, 0.5, 0.2])
  assert.deepEqual(all.comments[3].quads, [[0.1, 0.7, 0.6, 0.7, 0.1, 0.75, 0.6, 0.75]])
  assert.deepEqual(all.comments.map((row) => [row.binderPage, row.sourcePage]),
    [[1, 1], [1, 1], [2, 2], [2, 2], [3, 1], [3, 1]])
  assert.equal(all.unlisted, 2, 'omitted annotations are counted, never described')
  assert.equal(all.scannedPages, 3)
  assert.equal(all.nextCursor, undefined)
  assert.ok(!JSON.stringify(all).includes('/approved'), 'no path in a listing')
  const ids = new Set(plan.map((item) => item.pageId))
  assert.ok(all.comments.every((row) => validBinderComment(row, ids)))

  // Pagination resumes exactly, even inside a page, and agrees with the unpaged order.
  for (const limit of [1, 2, 3, 4]) {
    const seen: string[] = []
    let cursor: string | undefined
    for (let hop = 0; hop < 20; hop++) {
      const next = await listBinderComments({ pages: plan, limit, ...(cursor ? { cursor } : {}) }, deps)
      assert.ok(next.comments.length <= limit)
      seen.push(...order(next.comments))
      cursor = next.nextCursor
      if (!cursor) break
    }
    assert.deepEqual(seen, order(all.comments), `limit ${limit}`)
  }

  // A cursor belongs to one binder state: reorder, rotation, filter or a bad token refuses it.
  const first = await listBinderComments({ pages: plan, limit: 2 }, deps)
  assert.ok(first.nextCursor)
  await refused(listBinderComments({ pages: [plan[1], plan[0], plan[2]], limit: 2, cursor: first.nextCursor }, deps), /stale/)
  await refused(listBinderComments({ pages: [plan[0], plan[1], page(3, 0, 180)], limit: 2, cursor: first.nextCursor }, deps), /stale/)
  await refused(listBinderComments({ pages: plan, limit: 2, kind: 'Text', cursor: first.nextCursor }, deps), /stale/)
  await refused(listBinderComments({ pages: plan, limit: 2, cursor: 'not-a-cursor' }, deps), /not valid/)

  // Filters and one-page scope.
  const highlights = await listBinderComments({ pages: plan, limit: 10, kind: 'Highlight' }, deps)
  assert.deepEqual(order(highlights.comments), ['pg_2:4'])
  const third = await listBinderComments({ pages: plan, limit: 10, pageId: 'pg_3' }, deps)
  assert.deepEqual(order(third.comments), ['pg_3:1', 'pg_3:2'])
  assert.equal(third.comments[0].binderPage, 3)
  await refused(listBinderComments({ pages: plan, limit: 10, pageId: 'pg_9' }, deps), /unknown binder page/)

  // A page whose source no longer has that page is unreadable, not empty.
  const gone = await listBinderComments({ pages: [page(1, 0), page(4, 9)], limit: 10 }, deps)
  assert.equal(gone.unreadablePages, 1)

  // Stale source, changed grant, and engine failures never leak a path.
  await refused(listBinderComments({ pages: plan, limit: 10 }, { ...deps, sha256File: async () => 'b'.repeat(64) }), /changed/)
  let authorizations = 0
  await refused(listBinderComments({ pages: plan, limit: 10 },
    { ...deps, authorizePath: (path) => (++authorizations > 1 ? '/elsewhere/other.pdf' : path) }), /authorization changed/)
  await refused(listBinderComments({ pages: plan, limit: 10 }, { ...deps, runEngine: async () =>
    ({ ok: false, error: 'COMMENTS_SOURCE_CHANGED: The PDF changed.' }) }), /changed/)
  for (const failing of [
    async () => ({ ok: false, error: '/Users/example/secret client/return.pdf: Traceback' }),
    async () => { throw new Error('/Users/example/secret client/return.pdf') }
  ]) {
    await assert.rejects(listBinderComments({ pages: plan, limit: 10 }, { ...deps, runEngine: failing }),
      (error: Error) => error.message === 'refused: source comments could not be read')
  }
  assert.equal(safeCommentsError(new Error('outside the approved folders: /Users/example/secret.pdf\nApproved folders: /Users/example')),
    'refused: source is outside the folders and files approved for this binder')
  assert.ok(!/[\\/]/.test(safeCommentsError(new Error('no such file: /Users/example/secret.pdf'))))
  assert.equal(safeCommentsError(new Error('boom /Users/example')), 'refused: source comments could not be read')

  // Work is bounded per call: at most eight engine reads, then a cursor.
  calls = []
  const many = Array.from({ length: 20 }, (_, index) => page(index + 1, 0, 0, `/approved/source-${index}.pdf`))
  const bounded = await listBinderComments({ pages: many, limit: 100 }, deps)
  assert.equal(calls.length, 8)
  assert.equal(bounded.scannedPages, 8)
  assert.ok(bounded.nextCursor)
  const rest = await listBinderComments({ pages: many, limit: 100, cursor: bounded.nextCursor }, deps)
  assert.equal(rest.scannedPages, 8)

  // The engine reply is data, not authority.
  const requested = [0, 1]
  const wire = (override: object = {}): unknown => ({ sha256: SHA, page_count: 2, pending: [],
    pages: [{ index: 0, status: 'ok', rows: [note(1, [0.1, 0.1, 0.2, 0.2], 0)], omitted }], ...override })
  assert.equal(parseSourceCommentsWire(wire(), SHA, requested).pages[0].rows.length, 1)
  for (const bad of [
    wire({ sha256: 'c'.repeat(64) }),
    wire({ pages: [{ index: 7, status: 'ok', rows: [], omitted }] }),
    wire({ pages: [{ index: 0, status: 'ok', rows: [note(1, [0.5, 0.1, 0.2, 0.2], 0)], omitted }] }),
    wire({ pages: [{ index: 0, status: 'ok', rows: [note(1, [0.1, 0.1, 1.2, 0.2], 0)], omitted }] }),
    wire({ pages: [{ index: 0, status: 'ok', rows: [{ ...note(1, [0.1, 0.1, 0.2, 0.2], 0), contents: undefined }], omitted }] }),
    wire({ pages: [{ index: 0, status: 'ok', rows: [{ ...note(1, [0.1, 0.1, 0.2, 0.2], 0), id: 'not-hex' }], omitted }] }),
    wire({ pages: [{ index: 0, status: 'ok', rows: [{ ...note(1, [0.1, 0.1, 0.2, 0.2], 0), contents: 'x'.repeat(4_097) }], omitted }] }),
    wire({ pages: [{ index: 1, status: 'ok', rows: [], omitted }] }),
    null
  ]) assert.throws(() => parseSourceCommentsWire(bad, SHA, requested), /invalid source comments response/)

  // Requests are bounded and shaped before any file is touched.
  for (const bad of [
    { pages: plan, limit: 101 }, { pages: plan, limit: 0 }, { pages: [], limit: 5 },
    { pages: [{ ...plan[0], path: '/approved/notes.txt' }], limit: 5 },
    { pages: [plan[0], plan[0]], limit: 5 }, { pages: [{ ...plan[0], rotate: 45 }], limit: 5 },
    { pages: [{ ...plan[0], sha256: 'short' }], limit: 5 }, { pages: plan, limit: 5, kind: 'Squiggly' }
  ]) assert.throws(() => validCommentsRequest(bad), /invalid comments request/)

  // Control and bidi characters are shown, never obeyed.
  assert.equal(displayCommentText('Résumé 同 ₹‮AB\u0007\nok'), 'Résumé 同 ₹[U+202E]AB[U+0007]\nok')

  // Plain-text replies stay grouped under their parent, are never rows of their own, keep a flat
  // listing identical for parents without replies, and bind per page instance like their parent.
  const threaded = async (command: unknown) => {
    const { pages, expected_sha256 } = command as { pages: number[]; expected_sha256: string }
    return { ok: true, result: { sha256: expected_sha256, page_count: 1, pending: [],
      pages: pages.map((index) => ({ index, status: 'ok', omitted: { ...omitted, unsupported: 2 },
        rows: [{ ...note(1, [0.1, 0.5, 0.2, 0.6], 0), replies: [
          { id: hex(11), slot: 3, author: 'Sam', contents: 'First <b>reply</b>', depth: 1, replyTo: hex(1) },
          { id: hex(12), slot: 4, contents: 'Nested', depth: 2, replyTo: hex(11) }] },
        note(2, [0.1, 0.2, 0.2, 0.3], 1)] })) } }
  }
  const twice = await listBinderComments({ pages: [page(1, 0), page(2, 0)], limit: 10 }, { ...deps, runEngine: threaded })
  assert.equal(twice.comments.length, 4, 'replies are never rows')
  const [flat, parent, flatAgain, parentAgain] = twice.comments
  assert.equal(flat.replies, undefined, 'a parent without replies keeps the flat shape')
  assert.equal(flat.ordinal, 2)
  assert.equal(parent.ordinal, 1)
  assert.deepEqual(parent.replies?.map((reply) => [reply.contents, reply.author ?? null, reply.depth]),
    [['First <b>reply</b>', 'Sam', 1], ['Nested', null, 2]], 'reply text is kept literally for the view to escape')
  assert.equal(parent.replies?.[0].replyTo, hex(1))
  assert.equal(parent.replies?.[1].replyTo, hex(11))
  assert.equal(parent.replies?.[0].sourceReplyId, hex(11))
  assert.notEqual(parent.replies?.[0].id, parentAgain.replies?.[0].id, 'a repeated page instance reuses no reply identity')
  assert.equal(parent.replies?.[0].sourceReplyId, parentAgain.replies?.[0].sourceReplyId)
  assert.equal(flatAgain.replies, undefined)
  assert.equal(twice.unlisted, 4, 'omissions are counted per page instance, replies shown are not omissions')
  assert.ok(twice.comments.every((row) => validBinderComment(row, new Set(['pg_1', 'pg_2']))))
  assert.equal(validBinderComment({ ...parent, replies: [{ ...parent.replies![0], depth: 9 }] }, new Set(['pg_1'])), false)
  const filtered = await listBinderComments({ pages: [page(1, 0)], limit: 10, kind: 'Highlight' }, { ...deps, runEngine: threaded })
  assert.deepEqual(filtered.comments, [], 'the kind filter applies to parents')

  // A response stays bounded by replies too: heavy parents continue through the cursor, and the
  // omissions of a page are counted exactly once however the listing is split.
  const heavy = (start: number, parents: number, replies: number): object[] => Array.from({ length: parents }, (_, p) => ({
    ...note(start + p, [0.1, 0.01 + p * 0.03, 0.2, 0.02 + p * 0.03], p),
    replies: Array.from({ length: replies }, (_, r) => ({ id: hex(100_000 + (start + p) * 100 + r), slot: parents + p * replies + r,
      contents: `Reply ${r}`, depth: 1, replyTo: hex(start + p) })) }))
  const heavyEngine = async (command: unknown) => {
    const { path, pages, expected_sha256 } = command as { path: string; pages: number[]; expected_sha256: string }
    const first = path.endsWith('a.pdf')
    return { ok: true, result: { sha256: expected_sha256, page_count: 1, pending: [],
      pages: pages.map((index) => ({ index, status: 'ok', rows: first ? heavy(1, 20, 20) : heavy(100, 1, 1),
        omitted: { ...omitted, unsupported: first ? 3 : 5 } })) } }
  }
  const bigPlan = [page(1, 0, 0, '/approved/a.pdf'), page(2, 0, 0, '/approved/b.pdf')]
  const big = { ...deps, runEngine: heavyEngine }
  const head = await listBinderComments({ pages: bigPlan, limit: 100 }, big)
  assert.equal(head.comments.length, 20)
  assert.equal(head.comments.reduce((sum, row) => sum + (row.replies?.length ?? 0), 0), 400)
  assert.ok(head.nextCursor, 'the reply budget ends the response with a cursor')
  assert.equal(head.scannedPages, 1)
  assert.equal(head.unlisted, 3)
  const tail = await listBinderComments({ pages: bigPlan, limit: 100, cursor: head.nextCursor }, big)
  assert.equal(tail.comments.length, 1)
  assert.equal(tail.unlisted, 5)
  assert.equal(head.unlisted + tail.unlisted, 8, 'no omission is counted twice or lost across a split')

  // Replies in an engine reply are data too.
  const replyWire = (replies: unknown): unknown => wire({ pages: [{ index: 0, status: 'ok', omitted,
    rows: [{ ...note(1, [0.1, 0.1, 0.2, 0.2], 0), replies }] }] })
  const reply = { id: hex(9), slot: 1, contents: 'ok', depth: 1, replyTo: hex(1) }
  assert.equal(parseSourceCommentsWire(replyWire([reply]), SHA, requested).pages[0].rows[0].replies?.length, 1)
  for (const bad of [
    replyWire([]), replyWire('nope'), replyWire([{ ...reply, replyTo: hex(77) }]), replyWire([{ ...reply, depth: 4 }]),
    replyWire([{ ...reply, depth: 0 }]), replyWire([{ ...reply, id: hex(1) }]), replyWire([{ ...reply, id: 'not-hex' }]),
    replyWire([{ ...reply, contents: undefined }]), replyWire([{ ...reply, contents: 'x'.repeat(4_097) }]),
    replyWire([reply, reply]), replyWire([{ ...reply, replyTo: hex(10) }, { ...reply, id: hex(10) }]),
    replyWire(Array.from({ length: 21 }, (_, n) => ({ ...reply, id: hex(50 + n) })))
  ]) assert.throws(() => parseSourceCommentsWire(bad, SHA, requested), /invalid source comments response/)
  console.log('PASS source comments model: rotation, repeated pages, reading order, cursors, stale refusal, redaction, bounds, replies')

  // ---- comment summary CSV: formula cells neutralized, quoting, replies folded, BOM, row cap
  for (const [raw, want] of [['=SUM(A1)', "'=SUM(A1)"], ['+1', "'+1"], ['-2', "'-2"], ['@x', "'@x"],
    ['plain', 'plain'], ['a,b', '"a,b"'], ['say "hi"', '"say ""hi"""'], ['line\nbreak', '"line\nbreak"'],
    ['bell\u0007', 'bell'], ['\u0007=hidden', "'=hidden"]] as const)
    assert.equal(safeCell(raw), want, raw)
  const base = { id: hex(1), sourceCommentId: hex(2), ordinal: 1, pageId: 'pg_1', binderPage: 3, sourcePage: 2,
    rect: [0, 0, 1, 1] as [number, number, number, number] }
  const csv = commentSummaryCsv([
    { ...base, kind: 'Text', author: 'Pat', contents: '=HYPERLINK("x")',
      replies: [{ id: hex(3), sourceReplyId: hex(4), author: 'Quinn', contents: 'ok', depth: 1, replyTo: hex(2) }] },
    { ...base, kind: 'StrikeOut', contents: 'Strike this' }
  ], () => 'source.pdf')
  assert(csv.startsWith('﻿Binder page,Source,Source page,Type,Author,Comment,Replies\r\n'))
  assert(csv.includes('3,source.pdf,2,Note,Pat,"\'=HYPERLINK(""x"")",Quinn: ok\r\n'), csv)
  assert(csv.includes('3,source.pdf,2,Strikethrough,,Strike this,\r\n'), csv)
  assert.throws(() => commentSummaryCsv(Array.from({ length: COMMENT_SUMMARY_MAX_ROWS + 1 },
    () => ({ ...base, kind: 'Text' as const })), () => ''), /more than/)
  console.log('PASS comment summary CSV: formula guard, quoting, replies, byte-order mark, row cap')
}

main().catch((error) => { console.error(error); process.exit(1) })
