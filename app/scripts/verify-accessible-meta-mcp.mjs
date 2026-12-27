/**
 * Public stdio MCP check for A11Y-02: binder_export accessibleMeta (headings, tables, title, lang).
 *
 * Drives the built MCP server through a real MCP client against a synthetic,
 * embedded-font financial PDF. Reads the exported PDF back and checks the actual
 * H1, Table, scoped TH and TD text (including a parenthesized negative), then
 * checks that wrong values, bad pages and bad shapes fail with no output written,
 * no change to the binder record, and the source bytes unchanged.
 *
 * This is a structural readback only. It does not run veraPDF and asserts no
 * PDF/UA compliance; that needs separate independent validation.
 *
 * A table caption is optional; an explicit one must match an unclaimed adjacent printed
 * line or the export is refused (TABLE_CAPTION_MISMATCH) with a fixed message.
 *
 * Run: npm run build:mcp && node scripts/verify-accessible-meta-mcp.mjs   (from app/)
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = path.join(ENGINE, '.venv', ...(process.platform === 'win32' ? ['Scripts', 'python.exe'] : ['bin', 'python']))
const SERVER = path.join(APP, 'out/mcp-server.cjs')
const FONT = path.resolve(ENGINE, '../tools/document-intelligence/assets/fonts/LiberationSans-Regular.ttf')
const PY_ENV = { ...process.env, PYTHONPATH: ENGINE }

const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-accessible-meta-'))
const outDir = path.join(root, 'out')
mkdirSync(outDir)
const source = path.join(root, 'synthetic-financial-source.pdf')
const access = isolatedAgentAccess(root, [root])
let client

const FIXED_MISMATCH = 'Accessible export refused: a heading or table in accessibleMeta does not match the printed text on its binder page. Text must match a printed line exactly, and table rows must match printed rows cell by cell, in order. Check the page numbers and the exact text, then retry. No output was written; any existing export is unchanged.'
const FIXED_CAPTION = 'Accessible export refused: a table caption in accessibleMeta does not match an unclaimed printed line directly above the first row or directly below the last row of its table. Correct the caption to the printed text, or omit it to tag the table without a caption, then retry. No output was written; any existing export is unchanged.'
const FIXED_HIERARCHY = 'Accessible export refused: heading levels in accessibleMeta must start at level 1 for the first heading in binder order and must not skip a level. Adjust the levels, then retry. No output was written; any existing export is unchanged.'
const NO_CLAIM = /certified (as|to)|is compliant|PDF\/UA-1 compliant|validation (passed|complete)|validated (as|against)|conforms/i

// -------------------------------------------------------------------- fixtures
// Synthetic only. Page 1 is a plain cover. Page 2 carries the heading, a printed
// table caption, a header row and two data rows (one parenthesized negative).
function writeSource() {
  const run = spawnSync(PY, ['-c', `
import sys
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
out, font = sys.argv[1:3]
pdfmetrics.registerFont(TTFont('MetaFixture', font))
c = Canvas(out, pagesize=(612, 792), initialFontName='MetaFixture', pageCompression=0)
c.setFont('MetaFixture', 11)
c.drawString(72, 720, 'Synthetic cover page for the accessible metadata check.')
c.showPage()
c.setFont('MetaFixture', 14)
c.drawString(72, 740, 'Lead Sheet A-1')
c.setFont('MetaFixture', 11)
c.drawString(72, 700, 'Trial Balance')
for x, text in ((72, 'Account'), (240, 'Current Year'), (390, 'Prior Year')):
    c.drawString(x, 676, text)
for y, cells in ((656, ('Cash', '12,345.00', '(1,234.56)')), (636, ('Accounts payable', '(250.00)', '0.00'))):
    for x, text in zip((72, 240, 390), cells):
        c.drawString(x, y, text)
c.drawString(72, 600, 'Prepared for synthetic review only.')
c.showPage()
c.save()
`, source, FONT], { cwd: ENGINE, encoding: 'utf8', env: PY_ENV })
  assert.equal(run.status, 0, run.stderr || run.stdout)
}

const GOOD_META = Object.freeze({
  title: 'Synthetic Accessible Workpaper',
  lang: 'en-US',
  headings: [{ page: 2, level: 1, text: 'Lead Sheet A-1' }],
  tables: [{
    page: 2,
    caption: 'Trial Balance',
    headers: ['Account', 'Current Year', 'Prior Year'],
    rows: [['Cash', '12,345.00', '(1,234.56)'], ['Accounts payable', '(250.00)', '0.00']]
  }]
})
const meta = (change = meta0 => meta0) => change(structuredClone(GOOD_META))

// -------------------------------------------------------------------- readback
// Reads the written PDF the way a reader would: marked-content text is decoded
// with the font's own Unicode mapping and attached to the structure element that
// owns it, so the text below comes from the file, not from the request.
const READBACK_PY = String.raw`
import json, sys
import pikepdf
from pikepdf import Array, Dictionary, Name
from workpaper_engine.accessible_export import _decode_pdf_string, _extract_tounicode_map, _simple_encoding_table

def items(value):
    return list(value) if isinstance(value, Array) else ([] if value is None else [value])

texts = {}
page_no = {}
untagged = 0
with pikepdf.open(sys.argv[1]) as pdf:
    root = pdf.Root.get("/StructTreeRoot")
    for index, page in enumerate(pdf.pages):
        page_gen = page.obj.objgen
        page_no[page_gen] = index + 1
        resources = page.obj.get("/Resources")
        fonts = resources.get("/Font") if isinstance(resources, Dictionary) else None
        stack, cache, font_name = [], {}, ""
        for inst in pikepdf.parse_content_stream(page):
            if not hasattr(inst, "operator"):
                continue
            operands, operator = inst
            op = str(operator)
            if op == "BDC":
                prop = operands[1] if len(operands) > 1 else None
                mcid = int(prop["/MCID"]) if isinstance(prop, Dictionary) and "/MCID" in prop else None
                if mcid is not None:
                    texts.setdefault((page_gen, mcid), [])
                stack.append(mcid)
            elif op == "BMC":
                stack.append(None)
            elif op == "EMC":
                if stack:
                    stack.pop()
            elif op == "Tf" and operands:
                font_name = str(operands[0])
            elif op in ("Tj", "TJ", "'", '"'):
                current = next((m for m in reversed(stack) if m is not None), None)
                if current is None:
                    untagged += 1
                    continue
                strings = ([el for el in operands[0] if isinstance(el, pikepdf.String)]
                           if op == "TJ" and operands and isinstance(operands[0], Array)
                           else [operands[-1]] if operands and isinstance(operands[-1], pikepdf.String) else [])
                fobj = fonts.get(font_name) if isinstance(fonts, Dictionary) else None
                if font_name not in cache:
                    cache[font_name] = (_extract_tounicode_map(fobj), _simple_encoding_table(fobj))
                (cmap, code_len), simple = cache[font_name]
                for el in strings:
                    decoded, _ = _decode_pdf_string(bytes(el), fobj, cmap, code_len, simple)
                    texts[(page_gen, current)].append(decoded)

    def walk(node, page_gen):
        pg = node.get("/Pg")
        if isinstance(pg, Dictionary):
            page_gen = pg.objgen
        out = {"role": str(node.get("/S")), "page": page_no.get(page_gen), "kids": []}
        attrs = node.get("/A")
        if isinstance(attrs, Dictionary):
            out["scope"] = str(attrs.get("/Scope")) if "/Scope" in attrs else None
            out["attrOwner"] = str(attrs.get("/O")) if "/O" in attrs else None
        if "/T" in node:
            out["title"] = str(node["/T"])
        text = ""
        for kid in items(node.get("/K")):
            if isinstance(kid, int):
                text += "".join(texts.get((page_gen, int(kid)), []))
            elif isinstance(kid, Dictionary):
                kind = kid.get("/Type")
                if kind == Name("/MCR"):
                    kid_pg = kid.get("/Pg")
                    key = (kid_pg.objgen if isinstance(kid_pg, Dictionary) else page_gen, int(kid.get("/MCID")))
                    text += "".join(texts.get(key, []))
                elif kind != Name("/OBJR"):
                    out["kids"].append(walk(kid, page_gen))
        out["text"] = text.strip()
        return out

    tree = [walk(top, None) for top in items(root.get("/K")) if isinstance(top, Dictionary)] if isinstance(root, Dictionary) else None
    info = pdf.docinfo
    print(json.dumps({
        "tree": tree,
        "pages": len(pdf.pages),
        "untaggedText": untagged,
        "title": str(info.get("/Title", "")),
        "lang": str(pdf.Root.get("/Lang", "")),
        "marked": bool(pdf.Root.get("/MarkInfo", {}).get("/Marked", False)),
    }))
`

function readBack(file) {
  const run = spawnSync(PY, ['-c', READBACK_PY, file], { cwd: ENGINE, encoding: 'utf8', env: PY_ENV })
  assert.equal(run.status, 0, run.stderr || run.stdout)
  const result = JSON.parse(run.stdout)
  assert(result.tree, 'no structure tree in the exported file')
  assert.equal(result.untaggedText, 0, 'text painted outside any marked-content sequence')
  assert.equal(result.marked, true)
  return result
}

function collect(nodes, role, found = []) {
  for (const node of nodes) {
    if (node.role === role) found.push(node)
    collect(node.kids, role, found)
  }
  return found
}

// ---------------------------------------------------------------------- client
async function call(name, args = {}) {
  try {
    const reply = await client.callTool({ name, arguments: args })
    return { error: !!reply.isError, body: (reply.content ?? []).map(part => part.text ?? '').join('\n') }
  } catch (error) {
    // A schema refusal may surface as a protocol error rather than a tool result.
    return { error: true, body: String(error?.message ?? error) }
  }
}

async function ok(name, args = {}) {
  const result = await call(name, args)
  assert(!result.error, `${name}: ${result.body}`)
  return result.body
}

const sha256 = file => createHash('sha256').update(readFileSync(file)).digest('hex')
// The per-binder lock directory is hidden, holds no content and is removed on release.
const listing = dir => readdirSync(dir).filter(name => !name.endsWith('.wpt-lock')).sort()

let sourceHash
let sourceBytes

async function snapshot() {
  return {
    history: await ok('binder_history'),
    status: await ok('binder_status'),
    files: listing(outDir)
  }
}

/** A refused call: error, expected text, nothing written or changed anywhere. */
async function assertRefused(label, args, expected, { checkNoLeak = [], pathsAllowed = false } = {}) {
  const before = await snapshot()
  const result = await call('binder_export', args)
  assert(result.error, `${label}: was not refused: ${result.body}`)
  if (typeof expected === 'string') assert.equal(result.body, expected, label)
  else if (expected) assert.match(result.body, expected, label)
  assert.doesNotMatch(result.body, NO_CLAIM, label)
  // The existing path and approved-folder refusals name the path by design; the new ones never do.
  if (!pathsAllowed) assert(!result.body.includes(root), `${label}: refusal leaked a path`)
  for (const leak of checkNoLeak) assert(!result.body.includes(leak), `${label}: refusal echoed supplied text ${leak}`)
  const after = await snapshot()
  assert.deepEqual(after, before, `${label}: a refused export changed the binder record or wrote a file`)
  assert(readFileSync(source).equals(sourceBytes), `${label}: source bytes changed`)
  assert.equal(sha256(source), sourceHash, `${label}: source hash changed`)
}

// ---------------------------------------------------------------------- checks
async function checkSchemaAndFallback() {
  const tool = (await client.listTools()).tools.find(item => item.name === 'binder_export')
  assert(tool, 'binder_export is not listed')
  const metaSchema = tool.inputSchema.properties?.accessibleMeta
  assert(metaSchema, 'binder_export does not expose accessibleMeta')
  assert.equal(metaSchema.additionalProperties, false, 'accessibleMeta must refuse unknown keys')
  assert.deepEqual(Object.keys(metaSchema.properties).sort(), ['headings', 'lang', 'tables', 'title'])
  assert.equal(metaSchema.properties.headings.items.additionalProperties, false)
  assert.equal(metaSchema.properties.tables.items.additionalProperties, false)
  assert.match(tool.description, /caption is optional/i)
  assert.match(tool.description, /must match an unclaimed printed line/i)
  assert.match(tool.description, /caption that does not match is refused with nothing written/i)
  assert.doesNotMatch(tool.description, /always recorded as the table title/i)
  const captionHelp = metaSchema.properties.tables.items.properties.caption.description
  assert.match(captionHelp, /unclaimed printed line directly above the first row or directly below the last row/i)
  assert.match(captionHelp, /does not match is refused/i)
  assert.match(captionHelp, /Omit it/i)
  assert.match(tool.description, /separate independent validation/i)
  assert.doesNotMatch(tool.description, NO_CLAIM)
  assert(!tool.inputSchema.required?.includes('accessibleMeta'), 'accessibleMeta must be optional')

  // Omitted: today's behavior. Tags are built, with no heading or table roles.
  const base = path.join(outDir, 'fallback.pdf')
  const body = await ok('binder_export', { output: base, flatten: true, accessible: true })
  assert.match(body, /structure tags written/i)
  assert.match(body, /new tags built/)
  assert.doesNotMatch(body, /Requested heading and table tags/)
  assert.match(body, /separate independent veraPDF validation/)
  assert.doesNotMatch(body, NO_CLAIM)
  const back = readBack(base)
  assert.equal(back.pages, 2)
  assert.equal(collect(back.tree, '/H1').length, 0)
  assert.equal(collect(back.tree, '/Table').length, 0)
  assert.equal(collect(back.tree, '/TH').length, 0)
  console.log('PASS accessibleMeta schema is optional, strict and documented; omitting it keeps the existing tagging')
}

async function checkWrittenTags() {
  const output = path.join(outDir, 'tagged.pdf')
  const body = await ok('binder_export', { output, flatten: true, accessible: true, accessibleMeta: meta() })
  assert.match(body, /structure tags written/i)
  assert.match(body, /Requested heading and table tags: 1 heading\(s\), 1 table\(s\)\./)
  assert.match(body, /No PDF\/UA validation was run here/)
  assert.match(body, /separate independent veraPDF validation/)
  assert.doesNotMatch(body, NO_CLAIM)
  assert.match(body, /qpdf validation: clean/)

  const back = readBack(output)
  assert.equal(back.title, 'Synthetic Accessible Workpaper')
  assert.equal(back.lang, 'en-US')

  const h1 = collect(back.tree, '/H1')
  assert.equal(h1.length, 1, 'exactly one H1')
  assert.equal(h1[0].text, 'Lead Sheet A-1')
  assert.equal(h1[0].page, 2, 'one-based binder page 2 must tag the second page')
  assert.equal(collect(back.tree, '/H2').length, 0)

  const tables = collect(back.tree, '/Table')
  assert.equal(tables.length, 1, 'exactly one Table')
  const [table] = tables
  assert.equal(table.page, 2)
  assert.equal(table.title, 'Trial Balance', 'caption is recorded as the table title')
  const captions = table.kids.filter(kid => kid.role === '/Caption')
  assert.equal(captions.length, 1, 'matching adjacent printed text is tagged as the caption')
  assert.equal(captions[0].text, 'Trial Balance')
  const rows = table.kids.filter(kid => kid.role === '/TR')
  assert.equal(rows.length, 3)
  assert.deepEqual(rows.map(row => row.kids.map(cell => cell.role)),
    [['/TH', '/TH', '/TH'], ['/TD', '/TD', '/TD'], ['/TD', '/TD', '/TD']])
  for (const th of rows[0].kids) {
    assert.equal(th.scope, '/Column', 'header cells are scoped')
    assert.equal(th.attrOwner, '/Table')
  }
  for (const row of rows.slice(1)) for (const td of row.kids) assert.equal(td.scope ?? null, null, 'data cells carry no header scope')
  assert.deepEqual(rows.map(row => row.kids.map(cell => cell.text)), [
    ['Account', 'Current Year', 'Prior Year'],
    ['Cash', '12,345.00', '(1,234.56)'],
    ['Accounts payable', '(250.00)', '0.00']
  ])
  // Page 1 was not touched by the page 2 request.
  assert.equal(collect(back.tree, '/Table').filter(node => node.page === 1).length, 0)
  assert.equal(sha256(source), sourceHash, 'source hash changed by a successful export')

  // Language test with the caption omitted: table is tagged with no Caption element and no title.
  const titleOnly = path.join(outDir, 'title-only.pdf')
  const uncaptioned = meta(m => {
    m.lang = 'fr-CA'
    delete m.tables[0].caption
    return m
  })
  await ok('binder_export', { output: titleOnly, flatten: true, accessible: true, accessibleMeta: uncaptioned })
  const second = readBack(titleOnly)
  assert.equal(second.lang, 'fr-CA')
  const [secondTable] = collect(second.tree, '/Table')
  assert.equal(secondTable.title, undefined, 'omitted caption records no table title')
  assert.equal(secondTable.kids.filter(kid => kid.role === '/Caption').length, 0)
  assert.deepEqual(secondTable.kids.filter(kid => kid.role === '/TR').map(row => row.kids.map(cell => cell.text)).slice(1), [
    ['Cash', '12,345.00', '(1,234.56)'],
    ['Accounts payable', '(250.00)', '0.00']
  ])

  // Replacing this binder's own prior export still works and is still journaled.
  const replaced = await ok('binder_export', { output, flatten: true, accessible: true, accessibleMeta: meta() })
  assert.match(replaced, /^Replaced prior export/)
  assert.equal(readBack(output).lang, 'en-US')
  console.log('PASS public binder_export accessibleMeta: H1, Table, scoped TH and TD text (including "(1,234.56)") read back from the file; matching caption tagged, omitted caption and lang as documented')
}

async function checkToolLevelRefusals() {
  const fresh = path.join(outDir, 'never-written.pdf')
  const base = { output: fresh, flatten: true, accessible: true }
  const noWrite = () => assert(!existsSync(fresh), 'a refused export created the destination')

  // Combination rules.
  await assertRefused('meta without accessible', { output: fresh, flatten: true, accessibleMeta: meta() },
    /accessibleMeta requires accessible: true and flatten: true/)
  await assertRefused('meta with accessible false', { output: fresh, flatten: true, accessible: false, accessibleMeta: meta() },
    /accessibleMeta requires accessible: true and flatten: true/)
  await assertRefused('meta without flatten', { output: fresh, accessible: true, accessibleMeta: meta() }, /require flatten: true/i)
  await assertRefused('meta with flatten false', { output: fresh, accessible: true, flatten: false, accessibleMeta: meta() }, /require flatten: true/i)
  await assertRefused('empty meta', { ...base, accessibleMeta: {} }, /provide at least one of title, lang, headings or tables/)

  // Page numbers: one-based binder pages 1..2. Nothing is coerced.
  for (const [label, page] of [['zero', 0], ['past the end', 3], ['negative', -1], ['fractional', 1.5], ['string', '2'],
    ['null', null], ['unsafe integer', 2 ** 53], ['one-based confusion (pageIndex value)', 3]]) {
    const heading = meta(m => { m.headings[0].page = page; return m })
    const table = meta(m => { m.tables[0].page = page; return m })
    await assertRefused(`heading page ${label}`, { ...base, accessibleMeta: heading }, null)
    await assertRefused(`table page ${label}`, { ...base, accessibleMeta: table }, null)
  }
  await assertRefused('heading page out of range names the binder range',
    { ...base, accessibleMeta: meta(m => { m.headings[0].page = 3; return m }) }, /page 3 is outside this binder's pages 1 to 2\./)
  await assertRefused('table page out of range with a printable index',
    { ...base, bookmarkIndexPreviewId: 'a'.repeat(64), accessibleMeta: meta(m => { m.tables[0].page = 3; return m }) },
    /printable index pages cannot carry headings or tables/)

  // Strict shape: unknown keys anywhere.
  const withKey = (change) => ({ ...base, accessibleMeta: meta(change) })
  await assertRefused('unknown top-level key', withKey(m => ({ ...m, extra: true })), null)
  await assertRefused('pageIndex key on a heading', withKey(m => { m.headings[0].pageIndex = 1; return m }), null)
  await assertRefused('pageIndex key on a table', withKey(m => { m.tables[0].pageIndex = 1; return m }), null)
  await assertRefused('reading_order key', withKey(m => ({ ...m, reading_order: ['Page 1'] })), null)
  await assertRefused('unknown table key', withKey(m => { m.tables[0].colspan = 2; return m }), null)
  await assertRefused('meta not an object', { ...base, accessibleMeta: 'headings' }, null)
  await assertRefused('meta an array', { ...base, accessibleMeta: [] }, null)
  await assertRefused('meta null', { ...base, accessibleMeta: null }, null)

  // Headings.
  for (const [label, level] of [['zero', 0], ['seven', 7], ['fractional', 1.5], ['string', '1'], ['null', null]]) {
    await assertRefused(`heading level ${label}`, withKey(m => { m.headings[0].level = level; return m }), null)
  }
  for (const [label, text] of [['blank', '   '], ['empty', ''], ['number', 250], ['null', null],
    ['control character', 'Lead\nSheet A-1'], ['too long', 'x'.repeat(501)]]) {
    await assertRefused(`heading text ${label}`, withKey(m => { m.headings[0].text = text; return m }), null)
  }
  await assertRefused('empty headings array', withKey(m => { m.headings = []; return m }), null)
  await assertRefused('too many headings', withKey(m => { m.headings = Array.from({ length: 51 }, () => m.headings[0]); return m }), null)

  // Tables: exact strings only, rectangular, nothing coerced (amounts and signs stay text).
  for (const [label, cell] of [['number', 250], ['negative number', -1234.56], ['null', null], ['boolean', false],
    ['nested array', ['(1,234.56)']], ['empty string', ''], ['blank string', '   '], ['control character', '(1,234\u0000.56)']]) {
    await assertRefused(`table data cell ${label}`, withKey(m => { m.tables[0].rows[0][2] = cell; return m }), null)
    await assertRefused(`table header cell ${label}`, withKey(m => { m.tables[0].headers[1] = cell; return m }), null)
  }
  await assertRefused('short row', withKey(m => { m.tables[0].rows[1] = ['Accounts payable', '(250.00)']; return m }), /row 2 has 2 cell\(s\) but there are 3 header\(s\)/)
  await assertRefused('long row', withKey(m => { m.tables[0].rows[0].push('extra'); return m }), /row 1 has 4 cell\(s\) but there are 3 header\(s\)/)
  await assertRefused('no headers', withKey(m => { m.tables[0].headers = []; return m }), null)
  await assertRefused('no rows', withKey(m => { m.tables[0].rows = []; return m }), null)
  await assertRefused('headers missing', withKey(m => { delete m.tables[0].headers; return m }), null)
  await assertRefused('rows missing', withKey(m => { delete m.tables[0].rows; return m }), null)
  await assertRefused('rows not a list of lists', withKey(m => { m.tables[0].rows = ['Cash', '12,345.00', '(1,234.56)']; return m }), null)
  await assertRefused('blank caption', withKey(m => { m.tables[0].caption = '  '; return m }), null)
  await assertRefused('too many columns', withKey(m => {
    m.tables[0].headers = Array.from({ length: 21 }, (_, i) => `H${i}`)
    m.tables[0].rows = [Array.from({ length: 21 }, (_, i) => `${i}`)]
    return m
  }), null)
  await assertRefused('too many rows', withKey(m => {
    m.tables[0].rows = Array.from({ length: 201 }, () => ['Cash', '1', '2'])
    return m
  }), null)
  await assertRefused('too many cells', withKey(m => {
    const wide = { page: 2, headers: Array.from({ length: 20 }, (_, i) => `H${i}`), rows: Array.from({ length: 200 }, () => Array.from({ length: 20 }, () => '1')) }
    m.tables = [wide, wide]
    return m
  }), /limit is 4000/)

  // Title and language.
  await assertRefused('blank title', withKey(m => { m.title = '   '; return m }), null)
  await assertRefused('numeric title', withKey(m => { m.title = 7; return m }), null)
  for (const lang of ['', 'en US!', 'en_US', 'x'.repeat(9), 7]) {
    await assertRefused(`language ${JSON.stringify(lang)}`, withKey(m => { m.lang = lang; return m }), null)
  }
  noWrite()
  console.log('PASS accessibleMeta refusals before any write: wrong combinations, bad or out-of-range pages, unknown keys, levels, non-string or ragged cells, bounds; record and source unchanged')
}

async function checkEngineRefusals() {
  // A prior export this binder owns, a stranger file, and a fresh path.
  const prior = path.join(outDir, 'tagged.pdf')
  const priorBytes = readFileSync(prior)
  const stranger = path.join(outDir, 'stranger.pdf')
  writeFileSync(stranger, '%PDF-1.4\n% synthetic stranger file\n')
  const strangerBytes = readFileSync(stranger)
  const fresh = path.join(outDir, 'wrong-values.pdf')
  const listingBefore = listing(outDir)

  const cases = [
    ['heading text differs', m => { m.headings[0].text = 'Lead Sheet A-2'; return m }, FIXED_MISMATCH, ['Lead Sheet A-2']],
    ['heading on the wrong page', m => { m.headings[0].page = 1; return m }, FIXED_MISMATCH],
    ['table on the wrong page', m => { m.tables[0].page = 1; return m }, FIXED_MISMATCH],
    ['amount differs by a cent', m => { m.tables[0].rows[0][2] = '(1,234.57)'; return m }, FIXED_MISMATCH, ['1,234.57']],
    ['parentheses replaced by a minus sign', m => { m.tables[0].rows[0][2] = '-1,234.56'; return m }, FIXED_MISMATCH, ['-1,234.56']],
    ['parentheses dropped', m => { m.tables[0].rows[0][2] = '1,234.56'; return m }, FIXED_MISMATCH],
    ['currency sign added', m => { m.tables[0].rows[0][1] = '$12,345.00'; return m }, FIXED_MISMATCH],
    ['header text differs', m => { m.tables[0].headers[1] = 'Current Yr'; return m }, FIXED_MISMATCH],
    ['row not printed', m => { m.tables[0].rows[1] = ['Notes payable', '(250.00)', '0.00']; return m }, FIXED_MISMATCH],
    ['rows in the wrong order', m => { m.tables[0].rows.reverse(); return m }, FIXED_MISMATCH],
    ['cells in the wrong order', m => { m.tables[0].rows[0] = ['Cash', '(1,234.56)', '12,345.00']; return m }, FIXED_MISMATCH],
    ['caption text not printed', m => { m.tables[0].caption = 'Quarter-end balances'; return m }, FIXED_CAPTION, ['Quarter-end balances']],
    ['caption printed but not adjacent', m => { m.tables[0].caption = 'Lead Sheet A-1'; return m }, FIXED_CAPTION],
    ['caption already claimed by a heading', m => {
      m.headings.push({ page: 2, level: 2, text: 'Trial Balance' })
      return m
    }, FIXED_CAPTION],
    ['first heading is not level 1', m => { m.headings[0].level = 2; return m }, FIXED_HIERARCHY]
  ]
  for (const [label, change, expected, leaks = []] of cases) {
    for (const output of [fresh, prior, stranger]) {
      // An unrelated existing file is refused by the existing replace-only-own-export guard first.
      const unrelated = output === stranger
      await assertRefused(`${label} -> ${path.basename(output)}`,
        { output, flatten: true, accessible: true, accessibleMeta: meta(change) },
        unrelated ? null : expected, { checkNoLeak: leaks, pathsAllowed: unrelated })
    }
    assert(!existsSync(fresh), `${label}: wrote a new file`)
    assert(readFileSync(prior).equals(priorBytes), `${label}: replaced the prior export`)
    assert(readFileSync(stranger).equals(strangerBytes), `${label}: touched an unrelated file`)
  }
  assert.deepEqual(listing(outDir), listingBefore, 'refused exports left files behind')
  console.log(`PASS accessibleMeta wrong values refused by the engine (${cases.length} cases x 3 destinations): fixed text, no output, prior and unrelated files and source hash unchanged`)
}

async function checkExistingProtections() {
  // The source itself, a stranger file with valid metadata, and a path outside the approved folder.
  await assertRefused('source as output', { output: source, flatten: true, accessible: true, accessibleMeta: meta() },
    null, { pathsAllowed: true })
  const outside = path.join(os.tmpdir(), `wpt-accessible-meta-outside-${process.pid}.pdf`)
  await assertRefused('outside approved folder', { output: outside, flatten: true, accessible: true, accessibleMeta: meta() },
    /outside the approved folders/, { pathsAllowed: true })
  assert(!existsSync(outside), 'an export escaped the approved folder')
  const stranger = path.join(outDir, 'stranger.pdf')
  const strangerBytes = readFileSync(stranger)
  const refused = await call('binder_export', { output: stranger, flatten: true, accessible: true, accessibleMeta: meta() })
  assert(refused.error, 'valid metadata replaced an unrelated file')
  assert(readFileSync(stranger).equals(strangerBytes))
  console.log('PASS accessibleMeta keeps the source, approved-folder and replace-only-own-export protections')
}

try {
  assert(existsSync(SERVER), 'Build MCP before running this check (npm run build:mcp)')
  writeSource()
  sourceBytes = readFileSync(source)
  sourceHash = sha256(source)
  client = new Client({ name: 'accessible-meta-acceptance', version: '1.0.0' })
  await client.connect(new StdioClientTransport({
    command: process.execPath,
    args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' }
  }))
  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [source] })
  await checkSchemaAndFallback()
  await checkWrittenTags()
  await checkToolLevelRefusals()
  await checkEngineRefusals()
  await checkExistingProtections()
  assert(readFileSync(source).equals(sourceBytes), 'source bytes changed during the run')
  assert.equal(sha256(source), sourceHash)
  console.log('accessible-meta MCP check: ok (structural readback only; no PDF/UA compliance is asserted)')
} finally {
  if (client) await client.close()
  if (!process.env.WPT_KEEP_TEST_OUTPUT) rmSync(root, { recursive: true, force: true })
  else console.log(`Evidence retained at ${root}`)
}
