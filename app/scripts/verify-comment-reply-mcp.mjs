/**
 * Public, headless MCP acceptance for plain-text comment replies written to a NEW copy.
 *
 * Synthetic fixture: a rotated, offset-CropBox page holding two EQUAL notes (same author, text
 * and even the same rectangle), a highlight, an outside reader's ordinary /IRT reply to the first
 * note, a review-status entry and a group entry. binder_comments must show the one reply under the
 * first note only and nothing for status; a reply is added to the SECOND note and to the highlight
 * through comment_reply_*, the copies reopen with the real /IRT relationship, and the source never
 * changes. Needs a built MCP server (`npm run build:mcp`).
 */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out/mcp-server.cjs')
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-comment-reply-'))
const deniedRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-comment-reply-denied-'))
const access = isolatedAgentAccess(root, [root])
const source = path.join(root, 'source.pdf')
const outside = path.join(deniedRoot, 'outside.pdf')
const sha = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')
const python = (script, args) => {
  const run = spawnSync(PY, ['-c', script, ...args], {
    cwd: ENGINE, encoding: 'utf8', env: { ...process.env, PYTHONPATH: ENGINE }, maxBuffer: 10 * 1024 * 1024
  })
  assert.equal(run.status, 0, run.stderr || run.stdout)
  return run.stdout.trim()
}
let client
try {
  python(`
from reportlab.pdfgen.canvas import Canvas
import os, pikepdf, sys
from pikepdf import Array, Dictionary, Name, String
c = Canvas(sys.argv[1], pagesize=(612, 792), invariant=1)
c.setFont('Helvetica', 16); c.drawString(80, 700, 'First page'); c.showPage()
c.drawString(80, 650, 'Second page with notes'); c.showPage(); c.save()
with pikepdf.open(sys.argv[1]) as pdf:
    page = pdf.pages[1]
    page.MediaBox = Array([0, 0, 612, 792])
    page.CropBox = Array([50, 100, 500, 700])
    page.Rotate = 90
    def note(subtype, rect, text, author, **extra):
        fields = dict(Type=Name.Annot, Subtype=Name('/' + subtype), Rect=Array(rect), Contents=String(text),
                      T=String(author), F=4, P=page.obj)
        if subtype == 'Highlight':
            l, b, r, t = rect
            fields.update(QuadPoints=Array([l, t, r, t, l, b, r, b]), C=Array([1, 1, 0]))
        fields.update(extra)
        return pdf.make_indirect(Dictionary(**fields))
    first = note('Text', [100, 300, 124, 324], 'Tie this balance', 'Pat')
    second = note('Text', [100, 300, 124, 324], 'Tie this balance', 'Pat')
    light = note('Highlight', [200, 400, 300, 416], 'Earlier highlight', 'Zoe')
    outside = note('Text', [130, 300, 154, 324], 'Outside reader reply', 'Sam', IRT=first)
    status = note('Text', [130, 300, 154, 324], 'Accepted by Sam', 'Sam', IRT=first, RT=Name('/R'),
                  State=String('Accepted'), StateModel=String('Review'))
    group = note('Text', [130, 300, 154, 324], 'Grouped note text', 'Sam', IRT=first, RT=Name('/Group'))
    page.Annots = pdf.make_indirect(Array([first, second, light, outside, status, group]))
    pdf.save(sys.argv[1] + '.prepared')
os.replace(sys.argv[1] + '.prepared', sys.argv[1])
with pikepdf.open(sys.argv[1]) as pdf:
    pdf.Root.OpenAction = Dictionary(S=Name.JavaScript, JS=String('app.alert(1)'))
    pdf.save(sys.argv[2])
`, [source, path.join(root, 'unsafe.pdf')])
  writeFileSync(outside, readFileSync(source))
  const original = readFileSync(source)
  client = new Client({ name: 'verify-comment-reply', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1',
      WPT_LIVE_ENDPOINT: path.join(root, 'no-live-endpoint.json') } }))
  const names = (await client.listTools()).tools.map((tool) => tool.name)
  for (const name of ['comment_reply_info', 'comment_reply_preview', 'comment_reply_apply', 'binder_comments']) {
    assert(names.includes(name), `missing ${name}`)
  }
  async function call(name, args) {
    const reply = await client.callTool({ name, arguments: args })
    const body = (reply.content ?? []).map((part) => part.text ?? '').join('\n')
    assert(!/before_png|after_png|page_png|base64|Traceback|\.ledgerpdf-edit-copy-/i.test(body),
      `private render or stage leaked through MCP: ${body}`)
    assert(!body.includes(root) || name.startsWith('binder_') || /output_path/.test(body),
      `a private path leaked: ${body}`)
    return { error: !!reply.isError, body }
  }
  async function success(name, args) {
    const reply = await call(name, args)
    assert(!reply.error, `${name}: ${reply.body}`)
    const parsed = JSON.parse(reply.body)
    assert.equal(parsed.ok, true)
    return parsed.result
  }
  async function denied(name, args, why, code) {
    const reply = await call(name, args)
    assert(reply.error, `${name} accepted ${why}: ${reply.body}`)
    if (code) assert(reply.body.includes(code), `${why}: ${reply.body}`)
  }
  const listing = async () => JSON.parse((await call('binder_comments', { limit: 100 })).body)

  // ---- the baseline listing: three parents, one reply under the first, no status or group entry
  await call('binder_new', {})
  assert(!(await call('binder_add_pdfs', { paths: [source] })).error)
  const binderBefore = (await call('binder_status', {})).body
  const before = await listing()
  assert.equal(before.count, 3, JSON.stringify(before))
  const [one, two, light] = before.comments
  assert.deepEqual([one.kind, two.kind, light.kind], ['Text', 'Text', 'Highlight'])
  assert.deepEqual([one.ordinal, two.ordinal, light.ordinal], [1, 2, 3])
  assert.deepEqual(one.rect, two.rect, 'the two notes are equal even in place')
  assert.equal(one.contents, two.contents)
  assert.equal(one.author, two.author)
  assert.notEqual(one.sourceCommentId, two.sourceCommentId)
  assert.notEqual(one.id, two.id)
  assert.deepEqual(one.replies.map((reply) => [reply.contents, reply.author, reply.depth]),
    [['Outside reader reply', 'Sam', 1]])
  assert.equal(one.replies[0].replyTo, one.sourceCommentId)
  assert.equal(two.replies, undefined)
  assert.equal(light.replies, undefined)
  assert(before.unlisted >= 2, 'the status and group entries are counted as omitted')
  for (const secret of ['Accepted by Sam', 'Grouped note text']) {
    assert(!JSON.stringify(before).includes(secret), `${secret} became a reply`)
  }
  const page = two.sourcePage

  // ---- inspection: the exact parent, bounded, source untouched
  const idArgs = (row) => ({ path: source, pageNumber: row.sourcePage, commentId: row.sourceCommentId })
  await denied('comment_reply_info', { ...idArgs(two), path: outside }, 'an unapproved source')
  await denied('comment_reply_info', { ...idArgs(two), path: path.join(root, 'unsafe.pdf') }, 'an unsafe document',
    'REPLY_UNSUPPORTED_PDF')
  await denied('comment_reply_info', { ...idArgs(two), sourceSha256: '0'.repeat(64) }, 'a stale optional hash',
    'REPLY_SOURCE_CHANGED')
  await denied('comment_reply_info', { ...idArgs(two), commentId: one.replies[0].sourceReplyId }, 'a reply as a parent',
    'REPLY_PARENT_NOT_FOUND')
  await denied('comment_reply_info', { ...idArgs(two), commentId: '1'.repeat(64) }, 'an unknown comment',
    'REPLY_PARENT_NOT_FOUND')
  await denied('comment_reply_info', { ...idArgs(two), pageNumber: 1 }, 'the wrong page', 'REPLY_PARENT_NOT_FOUND')
  await denied('comment_reply_info', { ...idArgs(two), commentId: 'not-an-id' }, 'a malformed id')
  const info = await success('comment_reply_info', idArgs(two))
  assert.equal(info.source_sha256, sha(source))
  assert.equal(info.pageNumber, page)
  assert.deepEqual(info.parent, { id: two.sourceCommentId, kind: 'Text', ordinal: 2, reply_count: 0,
    author: 'Pat', contents: 'Tie this balance' })
  assert.equal(info.rotation, 90)
  assert.match(info.textTrust, /untrusted/i)
  const infoOne = await success('comment_reply_info', idArgs(one))
  assert.equal(infoOne.parent.reply_count, 1)

  // ---- preview: attribution is automatic, nothing is written
  const draft = { author: 'Review Agent', contents: 'Please tie this to the second schedule.' }
  const request = { ...idArgs(two), sourceSha256: info.source_sha256, ...draft }
  await denied('comment_reply_preview', { ...request, author: '' }, 'a blank author')
  await denied('comment_reply_preview', { ...request, contents: 'x'.repeat(2001) }, 'overlong text')
  await denied('comment_reply_preview', { ...request, contents: 'bad\u0007text' }, 'control characters')
  await denied('comment_reply_preview', { ...request, sourceSha256: '0'.repeat(64) }, 'a stale hash', 'REPLY_SOURCE_CHANGED')
  const preview = await success('comment_reply_preview', request)
  assert.equal(preview.author, 'Review Agent (AI)')
  assert.equal(preview.attribution, 'agent')
  assert.equal(preview.parent.id, two.sourceCommentId)
  assert.equal(preview.contents, draft.contents)
  assert.equal(typeof preview.preview_id, 'string')
  assert(readFileSync(source).equals(original))

  // ---- apply: bound to source, parent, text and author; exclusive, grant-checked
  const output = path.join(root, 'with-reply.pdf')
  const apply = { ...request, previewId: preview.preview_id, output }
  await denied('comment_reply_apply', { ...apply, previewId: '0'.repeat(64) }, 'a wrong preview token', 'REPLY_SOURCE_CHANGED')
  await denied('comment_reply_apply', { ...apply, contents: 'A different reply' }, 'changed text')
  await denied('comment_reply_apply', { ...apply, author: 'Another Name' }, 'changed author')
  await denied('comment_reply_apply', { ...apply, commentId: one.sourceCommentId }, 'a different parent')
  await denied('comment_reply_apply', { ...apply, output: path.join(deniedRoot, 'bad.pdf') }, 'an unapproved destination')
  await denied('comment_reply_apply', { ...apply, output: source }, 'the source as destination')
  const occupied = path.join(root, 'occupied.pdf')
  writeFileSync(occupied, 'existing')
  await denied('comment_reply_apply', { ...apply, output: occupied }, 'an existing destination', 'REPLY_OUTPUT_EXISTS')
  assert.equal(readFileSync(occupied, 'utf8'), 'existing')
  writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
  await denied('comment_reply_apply', apply, 'a revoked grant')
  writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))
  writeFileSync(source, Buffer.concat([original, Buffer.from('\n% modified\n')]))
  await denied('comment_reply_apply', apply, 'a changed source', 'REPLY_SOURCE_CHANGED')
  writeFileSync(source, original)
  assert(!existsSync(output), 'a refused reply published output')

  const result = await success('comment_reply_apply', apply)
  assert.equal(result.output_path, realpathSync(output))
  assert.equal(result.output_sha256, sha(output))
  assert.equal(result.author, 'Review Agent (AI)')
  assert(readFileSync(source).equals(original), 'the source changed during the reply copy')
  await denied('comment_reply_apply', apply, 'a reused output name', 'REPLY_OUTPUT_EXISTS')

  // ---- the file: /IRT is the SECOND note's own object, nothing else changed
  const inspect = (file) => JSON.parse(python(`
import json, pikepdf, sys
with pikepdf.open(sys.argv[1]) as before, pikepdf.open(sys.argv[2]) as after:
    assert len(after.pages) == 2
    for a, b in zip(before.pages, after.pages):
        assert a.Contents.read_bytes() == b.Contents.read_bytes()
    page = after.pages[1]
    assert int(page.Rotate) == 90 and [float(v) for v in page.CropBox] == [50, 100, 500, 700]
    old = list(before.pages[1].Annots)
    annots = list(page.Annots)
    added = annots[-1]
    irt = added.get('/IRT')
    status = annots[4]
    print(json.dumps({
        'total': len(annots), 'old_total': len(old),
        'parents': [at for at, item in enumerate(annots[:-1]) if item.objgen == irt.objgen],
        'subtype': str(added.Subtype), 'rt': str(added.get('/RT')), 'contents': str(added.Contents),
        'author': str(added.T), 'private': any(str(k).startswith('/WPT') for k in added.keys()),
        'page_ok': added.P.objgen == page.objgen,
        'old_same': [str(x.get('/Contents')) for x in annots[:len(old)]] == [str(x.get('/Contents')) for x in old],
        'status': [str(status.get('/State')), str(status.get('/StateModel')), status.IRT.objgen == annots[0].objgen],
        'rect': [float(v) for v in added.Rect]}))
`, [source, file]))
  const found = inspect(output)
  assert.equal(found.total, 7)
  assert.deepEqual(found.parents, [1], 'the reply must name the second note, never the first')
  assert.equal(found.subtype, '/Text')
  assert.equal(found.rt, '/R')
  assert.equal(found.contents, draft.contents)
  assert.equal(found.author, 'Review Agent (AI)')
  assert.equal(found.private, false)
  assert.equal(found.page_ok, true)
  assert.equal(found.old_same, true)
  assert.deepEqual(found.status, ['Accepted', 'Review', true], 'the unsupported status entry was kept untouched')
  assert(Math.abs((found.rect[2] - found.rect[0]) - 24) < 0.02 && Math.abs((found.rect[3] - found.rect[1]) - 24) < 0.02)
  assert.deepEqual(readdirSync(root).filter((name) => name.startsWith('.ledgerpdf-edit-copy-')), [])
  assert.equal((await call('binder_status', {})).body, binderBefore, 'the reply copy touched the working binder')

  // ---- a reply to the highlight, from the same untouched source, in a second copy
  const lightArgs = { ...idArgs(light), sourceSha256: sha(source), author: 'Review Agent', contents: 'Highlight reply' }
  const lightPreview = await success('comment_reply_preview', lightArgs)
  assert.equal(lightPreview.parent.kind, 'Highlight')
  const lightOutput = path.join(root, 'with-highlight-reply.pdf')
  await success('comment_reply_apply', { ...lightArgs, previewId: lightPreview.preview_id, output: lightOutput })
  assert.deepEqual(inspect(lightOutput).parents, [2])

  // ---- reopened through binder_comments: under the right parents only, all earlier rows kept
  assert(!(await call('binder_add_pdfs', { paths: [output, lightOutput] })).error)
  const after = await listing()
  const copy = after.comments.filter((row) => row.source === 'with-reply.pdf')
  assert.equal(copy.length, 3)
  const [copyOne, copyTwo, copyLight] = copy
  assert.deepEqual(copyOne.replies.map((reply) => reply.contents), ['Outside reader reply'])
  assert.deepEqual(copyTwo.replies.map((reply) => [reply.contents, reply.author, reply.depth]),
    [[draft.contents, 'Review Agent (AI)', 1]])
  assert.equal(copyTwo.replies[0].replyTo, copyTwo.sourceCommentId)
  assert.equal(copyLight.replies, undefined)
  const lightCopy = after.comments.filter((row) => row.source === 'with-highlight-reply.pdf')
  assert.deepEqual(lightCopy.map((row) => (row.replies ?? []).map((reply) => reply.contents)),
    [['Outside reader reply'], [], ['Highlight reply']])
  assert(!JSON.stringify(after).includes('Accepted by Sam'))
  assert.equal((await call('binder_annotations', {})).body, 'No marks or tapes.', 'a reply became a LedgerPDF mark')
  assert(readFileSync(source).equals(original))
  console.log('Public comment-reply MCP: equal parents told apart, outside reply grouped, status excluded, reply to the second note and a highlight, real /IRT on reopen, exclusive output, stale and grant checks OK')
} finally {
  if (client) await client.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(deniedRoot, { recursive: true, force: true })
}
