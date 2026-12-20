/** Public stdio MCP checks for binder_export source guards and accessibility tagging. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { chmodSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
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
const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-export-changed-source-'))
// The engine shim lives outside the approved folder and outside the fixtures.
const shimRoot = mkdtempSync(path.join(os.tmpdir(), 'wpt-export-engine-shim-'))
const sourceName = 'changed-source-fixture.pdf'
const source = path.join(root, sourceName)
const access = isolatedAgentAccess(root, [root])
const FONT = path.resolve(ENGINE, '../tools/document-intelligence/assets/fonts/LiberationSans-Regular.ttf')
const PY_ENV = { ...process.env, PYTHONPATH: ENGINE }
let client

// accessible_export.apply_accessible_tagging returns two genuine shapes. A
// preserved tree has the nine base keys. Newly built tags also carry
// annotationCount (native notes tagged; zero when there are none). The shim
// derives every malformed case from the engine's real report, and the real
// report is compared to these lists, so a schema change in the engine fails here.
const PRESERVED_KEYS = ['complianceVerified', 'fontsVerifiedEmbedded', 'lang', 'mcidCount', 'pageCount',
  'preservedExistingTree', 'profile', 'standard', 'title']
const NEW_KEYS = [...PRESERVED_KEYS, 'annotationCount'].sort()

const FIXED = {
  unembedded: 'Accessible export refused: a font in the selected pages is not embedded. Re-export or recreate the source PDF with every font embedded, then retry. No output was written; any existing export is unchanged.',
  toUnicode: 'Accessible export refused: a font in the selected pages has no Unicode text mapping. Recreate the source PDF with fonts that embed a Unicode (ToUnicode) mapping, then retry. No output was written; any existing export is unchanged.',
  structure: 'Accessible export refused: the tags already in the selected pages cannot be kept together with this binder (new marks, links, a printable index, a mix of tagged and untagged pages, or unsupported structure). Export the tagged pages alone, or use untagged sources, then retry. No output was written; any existing export is unchanged.',
  generic: 'Accessible export refused: the selected pages cannot be tagged safely. Check the source pages for scanned images, vector graphics, annotations or unusual content, then retry. No output was written; any existing export is unchanged.'
}
const PRIVATE_DETAIL = /SecretClientFont|ACME-Ledger|client-secret|Helvetica|ZapfDingbats|PDFUA_|AccessibleExportRefusal|ISO 14289|page\(s\)|font reference|[0-9a-f]{64}|\.pdf|Traceback|Error:/

function writeSource(text) {
  const run = spawnSync(PY, ['-c', `
import sys
from reportlab.pdfgen.canvas import Canvas
c=Canvas(sys.argv[1],pagesize=(612,792),invariant=1)
c.setFont('Helvetica',15)
c.drawString(72,700,sys.argv[2])
c.showPage()
c.save()
`, source, text], { cwd: ENGINE, encoding: 'utf8', env: PY_ENV })
  assert.equal(run.status, 0, run.stderr || run.stdout)
}

async function call(name, args = {}) {
  const reply = await client.callTool({ name, arguments: args })
  return { error: !!reply.isError,
    body: (reply.content ?? []).map(part => part.text ?? '').join('\n') }
}

async function ok(name, args = {}) {
  const result = await call(name, args)
  assert(!result.error, `${name}: ${result.body}`)
  return result.body
}

async function pageIds() {
  return [...new Set((await ok('binder_status')).match(/\bpg_\d+\b/g) ?? [])]
}

// ------------------------------------------------------------------ engine shim
// A pass-through launcher for the REAL engine. Per export it can rewrite only
// the accessibility report (or replace the reply with a refusal), so malformed
// report shapes and refusal text are exercised through the public tool while
// the file the engine really wrote stays real. Posix only (shell launcher).
const SHIM_PY = String.raw`
import json, os, subprocess, sys

here = os.path.dirname(os.path.abspath(__file__))
real_python = sys.argv[1]
payload = sys.stdin.buffer.read()
try:
    command = json.loads(payload.decode("utf-8"))
except ValueError:
    command = {}
try:
    with open(os.path.join(here, "shim.json"), encoding="utf-8") as handle:
        config = json.load(handle)
except (OSError, ValueError):
    config = {}
tamper = isinstance(command, dict) and command.get("cmd") == "export" and bool(config)
if tamper and "fail" in config:
    sys.stdout.write(json.dumps({"ok": False, "error": config["fail"]}) + "\n")
    sys.stdout.flush()
    sys.exit(1)
child = subprocess.run([real_python] + sys.argv[2:], input=payload,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
sys.stderr.buffer.write(child.stderr)
sys.stderr.flush()
data = child.stdout
if tamper:
    reply = json.loads(data.decode("utf-8"))
    if reply.get("ok") is True:
        result = reply["result"]
        if config.get("capture"):
            with open(config["capture"], "w", encoding="utf-8") as handle:
                json.dump({"accessible": result.get("accessible"), "pages": result.get("pages")}, handle)
        if config.get("drop"):
            result.pop("accessible", None)
        if "replace" in config:
            result["accessible"] = config["replace"]
        report = result.get("accessible")
        if isinstance(report, dict):
            report.update(config.get("merge", {}))
            for key in config.get("remove", []):
                report.pop(key, None)
        result.update(config.get("result", {}))
    data = (json.dumps(reply) + "\n").encode("utf-8")
sys.stdout.buffer.write(data)
sys.stdout.flush()
sys.exit(child.returncode)
`

const shimSupported = process.platform !== 'win32'
const shimConfig = path.join(shimRoot, 'shim.json')

function setShim(config) {
  writeFileSync(shimConfig, JSON.stringify(config))
}

function installShim() {
  if (!shimSupported) return undefined
  const script = path.join(shimRoot, 'engine_shim.py')
  const launcher = path.join(shimRoot, 'engine-shim.sh')
  const quote = value => `'${value.replaceAll("'", "'\\''")}'`
  writeFileSync(script, SHIM_PY)
  writeFileSync(launcher, `#!/bin/sh\nexec ${quote(PY)} ${quote(script)} ${quote(PY)} "$@"\n`)
  chmodSync(launcher, 0o700)
  setShim({})
  return launcher
}

// ------------------------------------------------------------ content association
// Walks the written PDF the way a reader would: every text operation must sit
// inside a marked-content sequence, each MCID must resolve through the page's
// ParentTree to a StructElem reachable from the root, and that element's /K
// must reference the same page and MCID. Nothing is judged by root existence.
const INSPECT_PY = String.raw`
import json, sys
import pikepdf
from pikepdf import Array, Dictionary, Name
from workpaper_engine.accessible_export import (
    _decode_pdf_string, _extract_tounicode_map, _read_number_tree, _simple_encoding_table)

def items(value):
    return list(value) if isinstance(value, Array) else ([] if value is None else [value])

errors = []
pages_out = []
untagged = 0
with pikepdf.open(sys.argv[1]) as pdf:
    root = pdf.Root.get("/StructTreeRoot")
    if not isinstance(root, Dictionary):
        print(json.dumps({"errors": ["no structure tree"], "pages": [], "untaggedText": -1}))
        sys.exit(0)
    parent_tree = {}
    _read_number_tree(root.get("/ParentTree"), parent_tree, set())
    elements = {}

    def walk(node, parent_gen, page_gen):
        gen = node.objgen
        if gen in elements:
            errors.append("structure element reached twice")
            return
        pg = node.get("/Pg")
        if isinstance(pg, Dictionary):
            page_gen = pg.objgen
        parent = node.get("/P")
        if not isinstance(parent, Dictionary) or parent.objgen != parent_gen:
            errors.append("structure element /P does not point at its parent")
        record = {"role": str(node.get("/S")), "mcrs": []}
        elements[gen] = record
        for kid in items(node.get("/K")):
            if isinstance(kid, int):
                record["mcrs"].append((page_gen, int(kid)))
            elif isinstance(kid, Dictionary) and kid.get("/Type") == Name("/MCR"):
                kid_pg = kid.get("/Pg")
                record["mcrs"].append((kid_pg.objgen if isinstance(kid_pg, Dictionary) else page_gen, int(kid.get("/MCID"))))
            elif isinstance(kid, Dictionary):
                walk(kid, gen, page_gen)

    for top in items(root.get("/K")):
        if isinstance(top, Dictionary):
            walk(top, root.objgen, None)

    claimed = set()
    for index, page in enumerate(pdf.pages):
        page_gen = page.obj.objgen
        resources = page.obj.get("/Resources")
        fonts = resources.get("/Font") if isinstance(resources, Dictionary) else None
        stack = []
        texts = {}
        cache = {}
        font_name = ""
        for inst in pikepdf.parse_content_stream(page):
            if not hasattr(inst, "operator"):
                continue
            operands, operator = inst
            op = str(operator)
            if op == "BDC":
                prop = operands[1] if len(operands) > 1 else None
                mcid = int(prop["/MCID"]) if isinstance(prop, Dictionary) and "/MCID" in prop else None
                if mcid is not None:
                    if mcid in texts:
                        errors.append("duplicate MCID on page %d" % (index + 1))
                    texts.setdefault(mcid, [])
                stack.append(mcid)
            elif op == "BMC":
                stack.append(None)
            elif op == "EMC":
                if stack:
                    stack.pop()
                else:
                    errors.append("unbalanced EMC on page %d" % (index + 1))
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
                    texts[current].append(decoded)
        if stack:
            errors.append("unclosed marked content on page %d" % (index + 1))
        sp = page.obj.get("/StructParents")
        entries = parent_tree.get(int(sp)) if isinstance(sp, int) else None
        if texts and not isinstance(entries, Array):
            errors.append("page %d has marked content but no ParentTree array" % (index + 1))
        rows = []
        for mcid in sorted(texts):
            owner = entries[mcid] if isinstance(entries, Array) and mcid < len(entries) else None
            record = elements.get(owner.objgen) if isinstance(owner, Dictionary) else None
            role = None
            if record is None:
                errors.append("page %d MCID %d has no reachable structure owner" % (index + 1, mcid))
            else:
                role = record["role"]
                if (page_gen, mcid) not in record["mcrs"]:
                    errors.append("page %d MCID %d is not referenced by its owner" % (index + 1, mcid))
                claimed.add((page_gen, mcid))
            rows.append({"mcid": mcid, "role": role, "text": "".join(texts[mcid])})
        pages_out.append(rows)
    for record in elements.values():
        for pair in record["mcrs"]:
            if pair not in claimed:
                errors.append("a structure element references an MCID that marks no content")
print(json.dumps({"errors": errors, "pages": pages_out, "untaggedText": untagged}))
`

function inspectTags(file) {
  const run = spawnSync(PY, ['-c', INSPECT_PY, file], { cwd: ENGINE, encoding: 'utf8', env: PY_ENV })
  assert.equal(run.status, 0, run.stderr || run.stdout)
  const tags = JSON.parse(run.stdout)
  assert.deepEqual(tags.errors, [], `content association errors: ${tags.errors.join('; ')}`)
  assert.equal(tags.untaggedText, 0, 'text painted outside any marked-content sequence')
  return tags
}

function makeTaggedSource(raw, tagged, titles) {
  const run = spawnSync(PY, ['-c', `
import sys
import pikepdf
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from workpaper_engine.accessible_export import apply_accessible_tagging
raw, tagged, font = sys.argv[1:4]
titles = sys.argv[4:]
pdfmetrics.registerFont(TTFont('TaggedFixture', font))
c = Canvas(raw, pagesize=(612, 792), initialFontName='TaggedFixture', pageCompression=0)
for title in titles:
    c.drawString(72, 720, title)
    c.drawString(72, 680, 'Trial Balance')
    for x, header, value in zip((72, 190, 310), ('Account', 'Debit', 'Credit'), ('Cash', '120.00', '0.00')):
        c.drawString(x, 650, header)
        c.drawString(x, 620, value)
    c.showPage()
c.save()
with pikepdf.open(raw) as pdf:
    apply_accessible_tagging(
        pdf, lang='en-US',
        headings=[dict(pageIndex=i, level=1, text=t) for i, t in enumerate(titles)],
        tables=[dict(pageIndex=i, caption='Trial Balance', headers=['Account', 'Debit', 'Credit'],
                     rows=[['Cash', '120.00', '0.00']]) for i in range(len(titles))])
    pdf.save(tagged)
`, raw, tagged, FONT, ...titles], { cwd: ENGINE, encoding: 'utf8', env: PY_ENV })
  assert.equal(run.status, 0, run.stderr || run.stdout)
}

function assertTaggedPage(entries, title) {
  assert.deepEqual(entries.map(entry => entry.mcid), [0, 1, 2, 3, 4, 5, 6, 7])
  assert.deepEqual(entries.map(entry => entry.role),
    ['/H1', '/Caption', '/TH', '/TH', '/TH', '/TD', '/TD', '/TD'])
  assert.deepEqual(entries.map(entry => entry.text.trim()),
    [title, 'Trial Balance', 'Account', 'Debit', 'Credit', 'Cash', '120.00', '0.00'])
}

function assertFixedRefusal(result, expected) {
  assert(result.error, result.body)
  assert.equal(result.body, expected)
  assert.doesNotMatch(result.body, PRIVATE_DETAIL)
  for (const leak of [root, shimRoot, os.tmpdir(), sourceName]) {
    assert(!result.body.includes(leak), `refusal leaked ${leak}`)
  }
}

// ---------------------------------------------------------------------- checks
// Real source with an embedded font and one ordinary native /Text note, built
// with the engine's own note code (the same shape the engine tests use).
function makeNoteSource(file) {
  const run = spawnSync(PY, ['-c', `
import sys
import pikepdf
from pikepdf import Array, Name
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from workpaper_engine import appearance
from workpaper_engine.geometry import page_geom
out, font = sys.argv[1:3]
raw = out + '.raw'
pdfmetrics.registerFont(TTFont('NoteFixture', font))
c = Canvas(raw, pagesize=(612, 792), initialFontName='NoteFixture', pageCompression=0)
c.drawString(72, 700, 'Synthetic page with one reviewer note.')
c.showPage()
c.save()
with pikepdf.open(raw) as pdf:
    page = pdf.pages[0].obj
    page.Annots = pdf.make_indirect(Array([]))
    note = appearance.make_native_note(pdf, page_geom(page),
        {'nx': 0.5, 'ny': 0.5, 'author': 'Fixture Reviewer', 'contents': 'Synthetic note'}, 'fixture-note-0')
    note[Name('/P')] = page
    page.Annots.append(note)
    pdf.save(out)
`, file, FONT], { cwd: ENGINE, encoding: 'utf8', env: PY_ENV })
  assert.equal(run.status, 0, run.stderr || run.stdout)
}

function reportCases(real, pageTotal, preserved) {
  const cases = [
    ['report missing', { drop: true }],
    ['report null', { replace: null }],
    ['report array', { replace: [] }],
    ['report string', { replace: 'tagged' }],
    ['report empty object', { replace: {} }],
    ...Object.keys(real).map(key => [`${key} missing`, { remove: [key] }]),
    ['unexpected key', { merge: { verifiedCompliant: true } }],
    ['wrong profile', { merge: { profile: 'PDF/UA-2' } }],
    ['wrong standard', { merge: { standard: 'ISO 14289-2:2024' } }],
    ['blank title', { merge: { title: '   ' } }],
    ['numeric title', { merge: { title: 7 } }],
    ['empty language', { merge: { lang: '' } }],
    ['malformed language', { merge: { lang: 'en US!' } }],
    ['string preserved flag', { merge: { preservedExistingTree: 'false' } }],
    ['page count differs from request', { merge: { pageCount: pageTotal + 1 } }],
    ['string page count', { merge: { pageCount: String(pageTotal) } }],
    ['fractional page count', { merge: { pageCount: pageTotal + 0.5 } }],
    ['engine page total differs from report', { result: { pages: pageTotal + 1 } }],
    ['unrequested index pages', { result: { bookmark_index_pages: 1 } }],
    ['no marked content', { merge: { mcidCount: 0 } }],
    ['negative marked content', { merge: { mcidCount: -1 } }],
    ['string marked content', { merge: { mcidCount: '1' } }],
    ['fonts not verified', { merge: { fontsVerifiedEmbedded: false } }],
    ['certification claimed', { merge: { complianceVerified: true } }],
    ['string certification', { merge: { complianceVerified: 'false' } }]
  ]
  if (preserved) {
    // A preserved tree never carries annotationCount, and the flag selects the shape.
    cases.push(
      ['preserved tree with annotationCount', { merge: { annotationCount: 0 } }],
      ['preserved flag flipped to new tags', { merge: { preservedExistingTree: false } }])
  } else {
    cases.push(
      ['negative annotation count', { merge: { annotationCount: -1 } }],
      ['fractional annotation count', { merge: { annotationCount: 0.5 } }],
      ['string annotation count', { merge: { annotationCount: '0' } }],
      ['null annotation count', { merge: { annotationCount: null } }],
      ['boolean annotation count', { merge: { annotationCount: false } }],
      ['unsafe annotation count', { merge: { annotationCount: 9007199254740992 } }],
      ['new tags flipped to preserved', { merge: { preservedExistingTree: true } }],
      // Flipping the flag to boolean true while removing annotationCount is NOT
      // listed: that is a well-formed preserved-tree report, and the response
      // carries no independent origin bit, so schema validation alone cannot
      // tell it from a genuine one. This pair is invalid on both fields.
      ['nonboolean preserved flag without count', { merge: { preservedExistingTree: 'true' }, remove: ['annotationCount'] }])
  }
  return cases
}

async function checkReportScenario(name, sourceFile, expected, wantedKeys) {
  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [sourceFile] })

  // The genuine engine output, through the public tool. With the shim the raw
  // report is captured and its exact shape and values are compared.
  const realOutput = path.join(root, `real-${name}.pdf`)
  const capture = path.join(shimRoot, `capture-${name}.json`)
  if (shimSupported) setShim({ capture })
  const real = await call('binder_export', { output: realOutput, flatten: true, accessible: true })
  if (shimSupported) setShim({})
  assert(!real.error, `${name}: genuine engine output was rejected: ${real.body}`)
  assert.match(real.body, /structure tags written/i, name)
  assert.match(real.body, new RegExp(`\\(${expected.mcids} marked-content item\\(s\\) across ${expected.pages} page\\(s\\); ${expected.preserved ? 'existing tags preserved' : 'new tags built'}\\)`), name)
  assert.match(real.body, /No PDF\/UA validation was run here/, name)
  assert.match(real.body, /separate independent veraPDF validation/, name)
  assert.doesNotMatch(real.body, /certified (as|to)|is compliant|PDF\/UA-1 compliant|validation (passed|complete)|validated (as|against)|being validated|pending/i, name)
  if (expected.inspect) inspectTags(realOutput)
  assert(!shimSupported || existsSync(capture), `${name}: the engine report was not captured`)
  if (!shimSupported) {
    console.log(`SKIP ${name} malformed report checks: they need the posix engine shim`)
    return
  }
  const { accessible: report, pages } = JSON.parse(readFileSync(capture, 'utf8'))
  assert.deepEqual(Object.keys(report).sort(), wantedKeys, `${name}: engine report keys`)
  assert.equal(report.preservedExistingTree, expected.preserved, name)
  assert.equal(report.pageCount, expected.pages, name)
  assert.equal(pages, expected.pages, name)
  assert.equal(report.mcidCount, expected.mcids, name)
  assert.equal(report.complianceVerified, false, name)
  if (expected.preserved) assert(!('annotationCount' in report), `${name}: preserved report carries annotationCount`)
  else {
    assert(Number.isSafeInteger(report.annotationCount) && report.annotationCount >= 0, `${name}: annotationCount`)
    assert.equal(report.annotationCount, expected.notes, `${name}: annotationCount value`)
  }

  const malformed = reportCases(report, expected.pages, expected.preserved)
  const written = []
  for (const [caseName, tamper] of malformed) {
    const label = `${name}: ${caseName}`
    const output = path.join(root, `unconfirmed-${name}-${written.length}.pdf`)
    setShim(tamper)
    const result = await call('binder_export', { output, flatten: true, accessible: true })
    setShim({})
    assert(result.error, `${label}: an unconfirmed accessible export reported success: ${result.body}`)
    assert.match(result.body, /^Accessible export not confirmed:/, label)
    assert.match(result.body, /already written to .*unconfirmed-[\w-]+-\d+\.pdf and has been left in place/, label)
    assert.match(result.body, /not confirmed as tagged/i, label)
    assert.match(result.body, /No PDF\/UA conformance is claimed/, label)
    assert.doesNotMatch(result.body, /structure tags written|certified|compliant/i, label)
    // The engine committed the file before control returned; it must be kept, never deleted.
    assert(existsSync(output), `${label}: the written file was removed`)
    written.push([output, readFileSync(output)])
  }
  // Disclosed bytes are the engine's real tagged output, and stay untouched.
  const [firstOutput, firstBytes] = written[0]
  assert.equal(firstBytes.subarray(0, 5).toString('latin1'), '%PDF-')
  if (expected.inspect) inspectTags(firstOutput)
  for (const [output, bytes] of written) assert(readFileSync(output).equals(bytes), 'unconfirmed output was altered')

  // Provenance is retained: the journal names each unconfirmed file, so the same
  // path can be replaced by a later export (a stranger's file could not be).
  const history = await ok('binder_history')
  assert.equal(history.match(/accessibility tagging NOT confirmed/g)?.length, malformed.length, name)
  const retry = await ok('binder_export', { output: firstOutput, flatten: true, accessible: true })
  assert.match(retry, /^Replaced prior export/)
  assert.match(retry, /structure tags written/i)
  if (expected.inspect) inspectTags(firstOutput)
  console.log(`PASS public binder_export accessible report (${name}): ${malformed.length} missing, malformed or mismatched reports rejected, file kept and disclosed, provenance retained`)
}

// Three genuine engine shapes: new tags with zero notes, new tags with a native
// note, and a preserved tree. Each is real output of the public tool.
async function checkReportShapes(embedded) {
  const noteSource = path.join(root, 'note-source.pdf')
  makeNoteSource(noteSource)
  const rawTagged = path.join(root, 'shape-tagged-raw.pdf')
  const taggedSource = path.join(root, 'shape-tagged.pdf')
  makeTaggedSource(rawTagged, taggedSource, ['First', 'Second'])
  await checkReportScenario('new-zero-notes', embedded,
    { preserved: false, pages: 1, mcids: 1, notes: 0, inspect: true }, NEW_KEYS)
  await checkReportScenario('new-native-note', noteSource,
    // The note's /Annot structure is checked by the engine; the page-content walker here does not model /OBJR.
    { preserved: false, pages: 1, mcids: 1, notes: 1, inspect: false }, NEW_KEYS)
  await checkReportScenario('preserved-tree', taggedSource,
    { preserved: true, pages: 2, mcids: 16, inspect: true }, [...PRESERVED_KEYS].sort())
}

async function checkRefusalSanitization(embedded) {
  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [embedded] })
  const prior = path.join(root, 'sanitize-prior.pdf')
  await ok('binder_export', { output: prior, flatten: true, accessible: true })
  const priorBytes = readFileSync(prior)
  const detail = `Cannot export PDF/UA-1: 2 font reference(s) are not embedded (SecretClientFont-Bold, ACME-Ledger on page(s) 3, 4) ` +
    `in ${root}/client-secret.pdf digest ${'0123456789abcdef'.repeat(4)} (ISO 14289-1 clause 7.21.4.1).`
  const cases = [
    ['UNEMBEDDED_FONT', FIXED.unembedded],
    ['MISSING_TOUNICODE', FIXED.toUnicode],
    ['UNSUPPORTED_SOURCE_STRUCTURE', FIXED.structure],
    ['HEADING_CONTENT_MISMATCH', FIXED.generic],
    ['CODE_ADDED_LATER', FIXED.generic]
  ]
  for (const [code, expected] of cases) {
    const fresh = path.join(root, `sanitize-${code}.pdf`)
    setShim({ fail: `AccessibleExportRefusal: PDFUA_${code}: ${detail}` })
    for (const output of [fresh, prior]) {
      assertFixedRefusal(await call('binder_export', { output, flatten: true, accessible: true }), expected)
    }
    setShim({})
    assert(!existsSync(fresh), `${code}: refusal created a destination`)
    assert(readFileSync(prior).equals(priorBytes), `${code}: refusal replaced the prior export`)
  }
  // Only PDF/UA refusals are rewritten; other engine failures keep their existing path.
  setShim({ fail: 'ValueError: ordinary failure' })
  const ordinary = await call('binder_export', { output: path.join(root, 'sanitize-ordinary.pdf'), flatten: true, accessible: true })
  setShim({})
  assert(ordinary.error)
  assert.match(ordinary.body, /^export failed: ValueError: ordinary failure/)
  console.log('PASS public binder_export PDFUA refusals: fixed font and structure text, no font name, path, digest or raw error, prior export preserved')
}

async function checkMarksAndTaggedRecipients() {
  const rawTagged = path.join(root, 'tagged-source-raw.pdf')
  const taggedSource = path.join(root, 'tagged-source.pdf')
  makeTaggedSource(rawTagged, taggedSource, ['First', 'Second'])
  const taggedSourceBytes = readFileSync(taggedSource)

  // Preservation: existing tags survive page reordering, content stays associated.
  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [taggedSource] })
  const ids = await pageIds()
  assert.equal(ids.length, 2)
  await ok('binder_move_pages', { pageIds: [ids[1]], beforeIndex: 0 })
  const preserved = path.join(root, 'preserved.pdf')
  const body = await ok('binder_export', { output: preserved, flatten: true, accessible: true, pageCounts: true })
  assert.match(body, /\(16 marked-content item\(s\) across 2 page\(s\); existing tags preserved\)/)
  assert.match(body, /No PDF\/UA validation was run here/)
  assert.match(body, /separate independent veraPDF validation/)
  assert.doesNotMatch(body, /certified (as|to)|is compliant|PDF\/UA-1 compliant/i)
  const tags = inspectTags(preserved)
  assert.equal(tags.pages.length, 2)
  assertTaggedPage(tags.pages[0], 'Second')
  assertTaggedPage(tags.pages[1], 'First')
  assert(readFileSync(taggedSource).equals(taggedSourceBytes), 'tagged source was modified')
  const preservedBytes = readFileSync(preserved)

  // Safe refusal: a real review mark on tagged pages cannot be merged into the
  // preserved structure, so nothing is written or replaced.
  await ok('binder_place_mark', { pageId: ids[0], kind: 'text', text: 'TB', nx: 0.5, ny: 0.5 })
  const markedFresh = path.join(root, 'tagged-marked.pdf')
  for (const output of [markedFresh, preserved]) {
    assertFixedRefusal(
      await call('binder_export', { output, flatten: true, accessible: true }), FIXED.structure)
  }
  assert(!existsSync(markedFresh))
  assert(readFileSync(preserved).equals(preservedBytes), 'refused export replaced the preserved copy')

  // A real mark on untagged pages: the flattened mark paints a Form XObject and a
  // standard font, which this engine will not tag blindly. Either the export is
  // refused with fixed text and writes nothing, or every painted item is
  // associated with structure (checked in the file, not assumed).
  const embedded = path.join(root, 'embedded.pdf')
  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [embedded] })
  const [pageId] = await pageIds()
  await ok('binder_place_mark', { pageId, kind: 'text', text: 'TB', nx: 0.5, ny: 0.5 })
  const markedOut = path.join(root, 'untagged-marked.pdf')
  const marked = await call('binder_export', { output: markedOut, flatten: true, accessible: true })
  if (marked.error) {
    assert(Object.values(FIXED).includes(marked.body), `unexpected refusal text: ${marked.body}`)
    assert.doesNotMatch(marked.body, PRIVATE_DETAIL)
    assert(!existsSync(markedOut), 'refused marked export wrote a file')
  } else {
    assert.match(marked.body, /structure tags written/i)
    const markedTags = inspectTags(markedOut)
    assert(markedTags.pages[0].some(entry => entry.text.includes('TB')), 'mark text is not associated with structure')
  }
  console.log('PASS public binder_export accessible recipients: tagged pages preserved through reorder with content association read back, marks refused or associated, nothing clobbered')
}

async function checkAccessibleExport() {
  const embedded = path.join(root, 'embedded.pdf')
  const tagged = path.join(root, 'tagged.pdf')
  const ordinary = path.join(root, 'ordinary.pdf')
  const refused = path.join(root, 'refused.pdf')
  const fixture = spawnSync(PY, ['-c', `
import sys
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
pdfmetrics.registerFont(TTFont('EmbeddedFixture', sys.argv[2]))
c = Canvas(sys.argv[1], pagesize=(612, 792), initialFontName='EmbeddedFixture')
c.drawString(72, 700, 'Synthetic source with an embedded font.')
c.save()
`, embedded, FONT], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(fixture.status, 0, fixture.stderr || fixture.stdout)
  const embeddedBytes = readFileSync(embedded)
  const unsupportedBytes = readFileSync(source)

  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [embedded] })
  for (const flatten of [undefined, false]) {
    const args = { output: refused, accessible: true, ...(flatten === undefined ? {} : { flatten }) }
    const rejection = await call('binder_export', args)
    assert(rejection.error, rejection.body)
    assert.match(rejection.body, /require flatten: true/i)
    assert(!existsSync(refused))
  }
  const wrongType = await call('binder_export', { output: refused, flatten: true, accessible: 'true' })
  assert(wrongType.error, 'accessible must be a boolean')
  assert(!existsSync(refused))

  const body = await ok('binder_export', { output: tagged, flatten: true, accessible: true })
  assert.match(body, /structure tags written/i)
  assert.match(body, /\(1 marked-content item\(s\) across 1 page\(s\); new tags built\)/)
  assert.match(body, /No PDF\/UA validation was run here/)
  assert.match(body, /separate independent veraPDF validation/)
  assert.doesNotMatch(body, /certified (as|to)|is compliant|PDF\/UA-1 compliant/i)
  const taggedBytes = readFileSync(tagged)
  const ordinaryBody = await ok('binder_export', { output: ordinary, flatten: true, accessible: false })
  assert.doesNotMatch(ordinaryBody, /structure tags written|PDF\/UA/i)
  const readback = spawnSync(PY, ['-c', `
import sys
import pikepdf
with pikepdf.open(sys.argv[1]) as source, pikepdf.open(sys.argv[2]) as ordinary:
    for pdf in (source, ordinary):
        assert '/StructTreeRoot' not in pdf.Root
with pikepdf.open(sys.argv[3]) as tagged:
    assert len(tagged.pages) == 1
    assert tagged.Root.MarkInfo.Marked is True
    assert '/ParentTree' in tagged.Root.StructTreeRoot
    assert '/StructParents' in tagged.pages[0].obj
    assert tagged.Root.WPT_Flattened is True
`, embedded, ordinary, tagged], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(readback.status, 0, readback.stderr || readback.stdout)
  // Root existence is not enough: the painted text itself must resolve to structure.
  const tags = inspectTags(tagged)
  assert.deepEqual(tags.pages.map(rows => rows.map(({ mcid, role, text }) => [mcid, role, text.trim()])),
    [[[0, '/P', 'Synthetic source with an embedded font.']]])

  // Real output shapes run everywhere; malformed-report tampering needs the posix shim.
  await checkReportShapes(embedded)
  if (shimSupported) await checkRefusalSanitization(embedded)
  await checkMarksAndTaggedRecipients()

  // A Standard-14-only fixture cannot receive tags from this engine. Exercise
  // both a new output and a digest-matched prior export this binder can replace.
  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [embedded] })
  const replaceable = path.join(root, 'replaceable.pdf')
  await ok('binder_export', { output: replaceable, flatten: true, accessible: true })
  const replaceableBytes = readFileSync(replaceable)
  await ok('binder_add_pdfs', { paths: [source] })
  const history = await ok('binder_history')
  for (const output of [refused, replaceable]) {
    const rejection = await call('binder_export', { output, flatten: true, accessible: true })
    assertFixedRefusal(rejection, FIXED.unembedded)
  }
  assert(!existsSync(refused))
  assert(readFileSync(replaceable).equals(replaceableBytes), 'failed tagged export replaced its prior output')
  assert(readFileSync(tagged).equals(taggedBytes), 'failed tagged export altered an earlier output')
  assert(readFileSync(embedded).equals(embeddedBytes))
  assert(readFileSync(source).equals(unsupportedBytes))
  assert.equal(await ok('binder_history'), history)
  console.log('PASS public binder_export accessibility: tags read back, invalid options refused, unsupported export atomic')
}

try {
  writeSource('Original control figure 250.00')
  assert(existsSync(SERVER), 'Build MCP before running this check (npm run build:mcp)')
  const launcher = installShim()
  client = new Client({ name: 'export-changed-source-acceptance', version: '1.0.0' })
  await client.connect(new StdioClientTransport({ command: process.execPath,
    args: [SERVER], env: { ...process.env, ...access.env, WPT_NO_LIVE: '1',
      ...(launcher ? { WPT_ENGINE_PYTHON: launcher } : {}) } }))
  const tools = (await client.listTools()).tools.map(item => item.name)
  assert(tools.includes('binder_export'))
  await ok('binder_new')
  await ok('binder_add_pdfs', { paths: [source] })
  const prior = path.join(root, 'prior-export.pdf')
  await ok('binder_export', { output: prior, flatten: true })
  const priorBytes = readFileSync(prior)

  writeSource('Modified control figure 999.00')

  const names = ['binder_status', 'binder_history', 'binder_bookmarks', 'binder_review_queue']
  const before = Object.fromEntries(await Promise.all(names.map(async n => [n, await ok(n)])))
  const fresh = path.join(root, 'fresh-export.pdf')
  for (const [output, label] of [[prior, 'prior destination'], [fresh, 'fresh destination']]) {
    const refusal = await call('binder_export', { output, flatten: true })
    assert(refusal.error, `changed source was exported to the ${label}: ${refusal.body}`)
    assert.match(refusal.body, /a source file changed after it was imported/i)
    assert.doesNotMatch(refusal.body, /source PDF/i)
    assert.match(refusal.body, /restore the originally imported file/i)
    assert.match(refusal.body, /reload and review the changed file/i)
    assert.doesNotMatch(refusal.body, /[0-9a-f]{64}|expected|got |ValueError|source changed (since|during)/i)
    for (const leak of [root, sourceName, 'prior-export', 'fresh-export', os.tmpdir()]) {
      assert(!refusal.body.includes(leak), `refusal leaked ${leak}`)
    }
  }
  assert(readFileSync(prior).equals(priorBytes), 'prior export was altered by a refused export')
  assert(!existsSync(fresh), 'refused export created a fresh destination')
  for (const n of names) assert.equal(await ok(n), before[n], `refused export changed ${n}`)
  console.log('PASS public binder_export changed-source refusal: fixed text, no path or digest, prior export preserved, fresh destination absent, history unchanged')
  await checkAccessibleExport()
} finally {
  if (client) await client.close()
  rmSync(shimRoot, { recursive: true, force: true })
  if (!process.env.WPT_KEEP_TEST_OUTPUT) rmSync(root, { recursive: true, force: true })
  else console.log(`Evidence retained at ${root}`)
}
