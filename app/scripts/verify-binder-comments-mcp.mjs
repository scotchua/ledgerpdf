/**
 * Public stdio MCP acceptance for `binder_comments`: native PDF sticky notes and
 * highlights from synthetic sources, read-only, bounded, source-digest bound.
 *
 * Reuses the repository's iPad comments fixture generator and adds a rotated,
 * offset-CropBox geometry PDF. Needs a built MCP server (`npm run build:mcp`).
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { build } from 'esbuild'
import { appendFileSync, copyFileSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const FIXTURE = path.resolve(APP, '../ipad/Tests/make_comments_fixture.py')
const GEOMETRY_FIXTURE = path.join(APP, 'scripts/lib/geometry_comments_fixture.py')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out/mcp-server.cjs')
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-binder-comments-'))
const comments = path.join(root, 'comments.pdf')
const geometry = path.join(root, 'geometry.pdf')
const access = isolatedAgentAccess(root, [root])
let client

function python(args, script) {
  const run = spawnSync(PY, script ? ['-c', script, ...args] : args, {
    cwd: ENGINE, encoding: 'utf8', env: { ...process.env, PYTHONPATH: ENGINE }, maxBuffer: 10 * 1024 * 1024
  })
  assert.equal(run.status, 0, run.stderr || run.stdout)
  return run.stdout.trim()
}

const digest = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')

function fixtures() {
  python([FIXTURE, comments])
  python([GEOMETRY_FIXTURE, geometry])
}

async function checkLiveReports(fixture) {
  const readDir = mkdtempSync(path.join(root, 'inputs-'))
  const writeDir = mkdtempSync(path.join(root, 'reports-'))
  const source = path.join(readDir, 'live.pdf')
  copyFileSync(fixture, source)
  const load = async (entry, name) => {
    const outfile = path.join(root, name + '.cjs')
    await build({ entryPoints: [path.join(APP, entry)], outfile, bundle: true, platform: 'node', format: 'cjs' })
    return createRequire(import.meta.url)(outfile)
  }
  const model = await load('src/renderer/src/session.ts', 'model')
  const host = await load('src/main/live-host.ts', 'host')
  const result = spawnSync(PY, ['-m', 'workpaper_engine.cli'], { cwd: ENGINE, encoding: 'utf8',
    input: JSON.stringify({ cmd: 'probe', path: source }) })
  assert.equal(result.status, 0, result.stderr)
  const session = model.addSource(model.newSession(), JSON.parse(result.stdout).probe)
  const env = { ...access.env, WPT_LIVE_ENDPOINT: path.join(root, 'live-endpoint.json') }
  const prior = Object.fromEntries(Object.keys(env).map(key => [key, process.env[key]]))
  Object.assign(process.env, env)
  let change, keepOnly, revision = 1, documentId = 'original', pushes = 0
  try {
    const handle = await host.startLive({
      pull: async () => {
        const snapshot = { session: structuredClone(session), path: null, revision, documentId }
        // Change the owner immediately after capturing this turn's initial state.
        if (change === 'revision') revision++
        if (change === 'document') documentId += '-next'
        // Withdraw just one grant during the final live check.
        if (keepOnly) {
          writeFileSync(access.rootsFile, JSON.stringify({ roots: [keepOnly] }))
          keepOnly = undefined
        }
        if (change === 'source') keepOnly = writeDir
        if (change === 'destination') keepOnly = readDir
        change = null
        return snapshot
      },
      push: async () => { pushes++; throw Error('Unexpected report write to binder') }
    })
    const child = { ...process.env, WPT_LIVE_ENDPOINT: handle.endpointFile, WPT_ENGINE_PYTHON: PY }
    delete child.WPT_NO_LIVE
    client = new Client({ name: 'live-comment-export', version: '1' })
    await client.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER], env: child }))
    const count = (await list()).count
    assert(count > 0)
    const originalRoots = readFileSync(access.rootsFile)
    try {
      for (const cause of ['revision', 'document', 'source', 'destination', 'stable']) {
        const output = path.join(writeDir, 'live-' + cause + '.csv')
        change = cause
        if (cause === 'stable') {
          assert.equal(JSON.parse(await ok('binder_comments_export', { output })).count, count)
          assert(existsSync(output))
        } else {
          const message = cause === 'source' ? /source.*approved/i :
            cause === 'destination' ? /destination.*approved/i : /live binder changed/i
          await refused('binder_comments_export', { output }, message, cause)
          writeFileSync(access.rootsFile, originalRoots)
          assert(!existsSync(output))
        }
        assert.equal(change, null)
        assert.equal(keepOnly, undefined)
        assert.equal(pushes, 0)
      }
    } finally { writeFileSync(access.rootsFile, originalRoots) }
    assert.deepEqual(readFileSync(source), readFileSync(fixture))
    console.log('PASS live CSV revision, document and both permission changes followed by a fresh export')
  } finally {
    await host.stopLive()
    for (const [key, value] of Object.entries(prior)) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
  }
}

async function call(name, args = {}) {
  const reply = await client.callTool({ name, arguments: args })
  return { error: !!reply.isError, body: (reply.content ?? []).map((part) => part.text ?? '').join('\n') }
}
async function ok(name, args = {}) {
  const result = await call(name, args)
  assert(!result.error, `${name}: ${result.body}`)
  return result.body
}
async function refused(name, args, pattern, why) {
  const result = await call(name, args)
  assert(result.error, `${name} accepted ${why}: ${result.body}`)
  assert.match(result.body, pattern, `${name}: ${result.body}`)
  assert(!result.body.includes(root) && !result.body.includes(path.basename(root)), `${name} leaked a path: ${result.body}`)
  return result.body
}
const list = async (args = {}) => JSON.parse(await ok('binder_comments', { limit: 100, ...args }))
const pageIds = (status) => [...new Set([...status.matchAll(/\bpg_\d+\b/g)].map((match) => match[0]))]
const near = (actual, expected, label) => {
  assert.equal(actual.length, expected.length, label)
  actual.forEach((value, at) => assert(Math.abs(value - expected[at]) < 2e-5, `${label}[${at}]: ${value} vs ${expected[at]}`))
}
const snapshotTools = ['binder_status', 'binder_history', 'binder_bookmarks', 'binder_current_page',
  'binder_review_queue', 'binder_annotations']
const snapshot = async () => Object.fromEntries(await Promise.all(snapshotTools.map(async (name) => [name, await ok(name)])))

try {
  fixtures()
  assert(existsSync(SERVER), 'Build MCP before running this check (npm run build:mcp)')
  client = new Client({ name: 'binder-comments-acceptance', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' } }))
  const tool = (await client.listTools()).tools.find((item) => item.name === 'binder_comments')
  assert(tool, 'binder_comments is not public')
  assert.match(tool.description, /read-only/i)
  assert.match(tool.description, /untrusted/i)
  assert.match(tool.description, /replies/i)

  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [comments, geometry] })
  const pages = pageIds(await ok('binder_status'))
  assert.equal(pages.length, 6)
  const sources = [comments, geometry, `${comments}.empty.pdf`]
  const sourceDigests = sources.map(digest)
  assert.equal(await ok('binder_annotations'), 'No marks or tapes.', 'native comments are not LedgerPDF marks')
  const before = await snapshot()

  // ---- one reading-order listing
  const all = await list()
  assert.equal(all.count, 10, JSON.stringify(all))
  assert.equal(all.nextCursor, undefined)
  assert.equal(all.skippedPages, 0)
  assert.equal(all.scannedPages, 6)
  assert.match(all.textTrust, /untrusted/i)
  // Reading order: binder order, then top to bottom. On the rotated page the tall highlight starts higher.
  const [first, second, cross, highlight, strike, underline, cropped, tall, rotated, turned] = all.comments
  assert.deepEqual(all.comments.map((row) => row.pageId),
    [pages[0], pages[0], pages[1], pages[1], pages[1], pages[2], pages[3], pages[4], pages[4], pages[5]])
  assert.deepEqual(all.comments.map((row) => row.binderPage), [1, 1, 2, 2, 2, 3, 4, 5, 5, 6])
  assert.deepEqual(all.comments.map((row) => row.sourcePage), [1, 1, 2, 2, 2, 3, 1, 2, 2, 3])
  assert.deepEqual(all.comments.map((row) => row.kind),
    ['Text', 'Text', 'Text', 'Highlight', 'StrikeOut', 'Underline', 'Text', 'Highlight', 'Text', 'Text'])
  assert.equal(new Set(all.comments.map((row) => row.id)).size, 10)
  // Strike-out and underline comments are listed with their quads, like a highlight.
  assert(strike.contents === 'Strike this' && strike.quads?.length === 1)
  assert(underline.contents === 'Rotated underline' && underline.quads?.length === 1)
  for (const row of all.comments) assert.match(row.id, /^[0-9a-f]{64}$/)
  // Equal notes on the same page and on a different page remain distinct rows.
  assert([first, second, cross].every((row) => row.contents === 'Review this amount' && row.author === 'Pat'))
  assert.equal(new Set([first.id, second.id, cross.id]).size, 3)
  assert.equal(first.source, 'comments.pdf')
  near(first.rect, [100 / 612, 1 - 524 / 792, 124 / 612, 1 - 500 / 792], 'first')
  near(second.rect, [140 / 612, 1 - 524 / 792, 164 / 612, 1 - 500 / 792], 'reversed /Rect')
  assert.equal(highlight.contents, 'Résumé 同 ₹‮AB')
  assert.equal(highlight.author, 'Zoë')
  assert.equal(highlight.quads.length, 1)
  near(highlight.quads[0].slice(0, 2), [200 / 612, 1 - 420 / 792], 'highlight quad')
  // Offset CropBox, /Rotate 90 with a CropBox, and /Rotate 270, in displayed top-left space.
  near(cropped.rect, [10 / 300, 1 - 34 / 300, 34 / 300, 1 - 10 / 300], 'offset crop box')
  near(rotated.rect, [300 / 600, 160 / 450, 324 / 600, 184 / 450], 'rotate 90 crop box')
  near(turned.rect, [(792 - 44) / 792, (612 - 34) / 612, (792 - 20) / 792, (612 - 10) / 612], 'rotate 270')
  assert.equal(tall.quads[0].length, 8)
  const quadX = tall.quads[0].filter((_, at) => at % 2 === 0)
  const quadY = tall.quads[0].filter((_, at) => at % 2 === 1)
  near([Math.min(...quadX), Math.max(...quadX), Math.min(...quadY), Math.max(...quadY)],
    [20 / 600, 40 / 600, 10 / 450, 110 / 450], 'rotated highlight quad')
  // Flat callers still get one row per parent; the outside reader's ordinary /IRT reply is grouped under
  // the first note it names and is never a row. The equal second note has none, and its annotation
  // number tells the two apart.
  assert.deepEqual([first.ordinal, second.ordinal, cross.ordinal], [1, 2, 1])
  assert.deepEqual(first.replies.map((reply) => [reply.contents, reply.author, reply.depth]), [['Reply not listed', 'Pat', 1]])
  assert.equal(first.replies[0].replyTo, first.sourceCommentId)
  assert.equal(second.replies, undefined)
  assert(all.comments.every((row) => row.contents !== 'Reply not listed'), 'a reply became a row')
  // Never disclosed: hidden, rich, action, off-page, wrong page, attachment, blank, unsupported markup.
  const body = JSON.stringify(all)
  for (const secret of ['Hidden comment', 'Ambiguous rich comment', 'Rich content',
    'Action not listed', 'never-open', 'example.invalid', 'Off page', 'Wrong physical page', 'File action',
    'Rotated squiggly', 'Wide mismatch']) {
    assert(!body.includes(secret), `${secret} was disclosed`)
  }
  assert(all.unlisted >= 8, `omitted annotations are counted, not described (${all.unlisted})`)
  assert(!body.includes(root) && !body.includes(path.basename(root)), 'a source path was disclosed')

  // ---- filters and one-page scope
  const highlights = await list({ kind: 'Highlight' })
  assert.deepEqual(highlights.comments.map((row) => row.id), [highlight.id, tall.id])
  const onePage = await list({ pageId: pages[4] })
  assert.deepEqual(onePage.comments.map((row) => row.id), [tall.id, rotated.id])
  await refused('binder_comments', { pageId: 'pg_999' }, /unknown page id/, 'an unknown page')
  assert((await client.callTool({ name: 'binder_comments', arguments: { limit: 101 } })).isError, 'limit over 100 was accepted')

  // ---- bounded pagination agrees with the whole listing
  for (const limit of [1, 3]) {
    const seen = []
    let cursor
    for (let hop = 0; hop < 30; hop++) {
      const next = await list({ limit, ...(cursor ? { cursor } : {}) })
      assert(next.count <= limit)
      seen.push(...next.comments.map((row) => row.id))
      cursor = next.nextCursor
      if (!cursor) break
    }
    assert.deepEqual(seen, all.comments.map((row) => row.id), `limit ${limit}`)
  }
  await refused('binder_comments', { cursor: 'not-a-cursor' }, /cursor/, 'a forged cursor')
  const paged = await list({ limit: 3 })
  assert(paged.nextCursor)

  // ---- read-only: sources, binder state, history and marks are unchanged
  assert.deepEqual(sources.map(digest), sourceDigests, 'listing changed a source')
  assert.deepEqual(await snapshot(), before, 'listing changed the binder, its history or its marks')

  // ---- reordering and rotation: same rows and ids, new binder order and display
  await ok('binder_move_pages', { pageIds: [pages[5]], beforeIndex: 0 })
  const moved = await list()
  assert.deepEqual(moved.comments.map((row) => row.id), [turned.id, ...all.comments.slice(0, 9).map((row) => row.id)])
  assert.deepEqual(moved.comments.map((row) => row.binderPage), [1, 2, 2, 3, 3, 3, 4, 5, 6, 6])
  assert.equal(moved.comments[0].sourcePage, 3)
  await refused('binder_comments', { limit: 3, cursor: paged.nextCursor }, /stale/, 'a cursor from before the reorder')
  await ok('binder_rotate_pages', { pageIds: [pages[3]], degrees: 90 })
  const spun = (await list({ pageId: pages[3] })).comments[0]
  assert.equal(spun.id, cropped.id)
  near(spun.rect, [10 / 300, 10 / 300, 34 / 300, 34 / 300], 'binder rotation')
  await ok('binder_rotate_pages', { pageIds: [pages[3]], degrees: -90 })

  // ---- the same source imported again lists per page instance
  await ok('binder_add_pdfs', { paths: [comments] })
  const doubled = await list()
  assert.equal(doubled.count, 16)
  const again = doubled.comments.filter((row) => row.source === 'comments.pdf' && row.binderPage > 6)
  assert.deepEqual(again.map((row) => row.sourceCommentId).sort(),
    [first, second, cross, highlight, strike, underline].map((row) => row.sourceCommentId).sort())
  assert(again.every((row) => !all.comments.some((old) => old.id === row.id)), 'a repeated page instance reused an identity')

  // ---- comment summary CSV: every listed row, new file only, .csv only, no comment text in the reply
  const summary = path.join(root, 'summary.csv')
  const exported = JSON.parse(await ok('binder_comments_export', { output: summary }))
  assert.equal(exported.count, 16)
  assert(!JSON.stringify(exported).includes('Review this amount'), 'the reply carried comment text')
  const csv = readFileSync(summary, 'utf8')
  assert(csv.startsWith('﻿Binder page,Source,Source page,Type,Author,Comment,Replies\r\n'))
  assert.equal(csv.trimEnd().split('\r\n').length, 17)
  assert(csv.includes(',comments.pdf,2,Strikethrough,Pat,Strike this,'), 'strike-out row missing')
  assert(!csv.includes('Hidden comment'), 'an unlisted comment was exported')
  await refused('binder_comments_export', { output: summary }, /overwrite/i, 'an existing summary')
  await refused('binder_comments_export', { output: path.join(root, 'summary.txt') }, /\.csv/, 'a non-CSV name')

  // ---- one kind across every page; an unknown kind is refused before anything is written
  const marked = path.join(root, 'highlights.csv')
  const markedReply = JSON.parse(await ok('binder_comments_export', { output: marked, kind: 'Highlight' }))
  const markedCount = (await list({ kind: 'Highlight' })).count
  assert.equal(markedReply.count, markedCount)
  assert.equal(markedReply.kind, 'Highlight')
  const markedCsv = readFileSync(marked, 'utf8')
  assert.equal(markedCsv.trimEnd().split('\r\n').length, markedCount + 1)
  assert(!markedCsv.includes('Review this amount') && !markedCsv.includes('Strike this'), 'a filtered export carried another kind')
  const squiggly = path.join(root, 'squiggly.csv')
  assert((await call('binder_comments_export', { output: squiggly, kind: 'Squiggly' })).error, 'an unknown kind was accepted')
  assert(!existsSync(squiggly), 'a refused export wrote a file')

  // ---- approved roots still gate every read
  const roots = readFileSync(access.rootsFile, 'utf8')
  writeFileSync(access.rootsFile, `${JSON.stringify({ roots: [] })}\n`)
  await refused('binder_comments', {}, /approv|MCP file access/i, 'a withdrawn folder approval')
  writeFileSync(access.rootsFile, roots)
  assert.equal((await list()).count, 16)

  // ---- a source that changed after import is refused, not read
  appendFileSync(comments, '\n% edited after import\n')
  await refused('binder_comments', {}, /changed/, 'a source edited after import')
  await client.close()
  client = null
  await checkLiveReports(geometry)
  console.log('PASS public binder_comments: visible Text/Highlight only, distinct equal notes, rotated and cropped geometry, reorder and repeated pages, cursors, approved roots, stale source refusal, read-only')
} finally {
  if (client) await client.close()
  if (!process.env.WPT_KEEP_TEST_OUTPUT) rmSync(root, { recursive: true, force: true })
  else console.log(`Evidence retained at ${root}`)
}
