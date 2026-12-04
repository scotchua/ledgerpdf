/** Native page labels through the model, two PDF save generations and MCP status. */
import assert from 'node:assert/strict'
import { spawnSync, execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { mkdirSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
// Existing test helper is JavaScript and intentionally has no shipped types.
// @ts-expect-error test-only helper has no declaration file
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'
import {
  DEFAULT_NUMBERING, addSource, deletePages, formatBinderPageLabel, movePages,
  newSession, parseSession, rebindToBinder, recoverBinderAutosave, rotatePages, toExportSpec, toSaved,
  type ProbeWire
} from '../src/renderer/src/session'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const REPO = path.dirname(APP)
const ENGINE = path.join(REPO, 'engine')
const PYTHON = process.env.WPT_BUILD_PYTHON ?? path.join(ENGINE, '.venv',
  ...(process.platform === 'win32' ? ['Scripts', 'python.exe'] : ['bin', 'python']))
const outRoot = path.join(REPO, 'spike', 'out')
mkdirSync(outRoot, { recursive: true })
const out = mkdtempSync(path.join(outRoot, 'page-labels-'))
const dualViewer = process.argv.includes('--dual-viewer')
const sourceA = path.join(out, 'labeled.pdf')
const sourceB = path.join(out, 'plain.pdf')
const sourceC = path.join(out, 'imperfect-labels.pdf')
const editable1 = path.join(out, 'editable-1.pdf')
const clean = path.join(out, 'clean.pdf')
const editable2 = path.join(out, 'editable-2.pdf')
const bates = path.join(out, 'bates-share.pdf')
const pageOfTotal = path.join(out, 'page-of-total-share.pdf')

function python(args: string[], input?: string): string {
  const run = spawnSync(PYTHON, args, { cwd: ENGINE, input, encoding: 'utf8', timeout: 60_000 })
  assert.equal(run.status, 0, String(run.error ?? run.stderr ?? run.stdout))
  return run.stdout
}
function engine(cmd: Record<string, unknown>): any {
  const result = JSON.parse(python(['-m', 'workpaper_engine.cli'], JSON.stringify(cmd)))
  assert.equal(result.ok, true, result.error)
  return result
}
const sha = (file: string): string => createHash('sha256').update(readFileSync(file)).digest('hex')

python(['-c', `
import sys, pikepdf
from reportlab.pdfgen.canvas import Canvas
from pikepdf import Dictionary, Name, NumberTree, String
root = sys.argv[1]
for name, count in [('labeled', 5), ('plain', 2), ('imperfect-labels', 2)]:
    c = Canvas(f'{root}/{name}.pdf', pagesize=(612, 792))
    for i in range(count):
        c.drawString(70, 600, f'CONTENT-{name.upper()}-{i}')
        c.showPage()
    c.save()
with pikepdf.open(f'{root}/labeled.pdf') as pdf:
    pdf.pages[2].Rotate = 90
    tree = NumberTree.new(pdf)
    pdf.Root.PageLabels = tree.obj
    tree[0] = Dictionary(S=Name.r)
    tree[1] = Dictionary(P=String('📄' * 600))
    tree[2] = Dictionary(P=String('重複'))
    tree[4] = Dictionary(S=Name.D, P=String('Σ-'), St=7)
    pdf.save(f'{root}/labeled.tmp.pdf')
import os
os.replace(f'{root}/labeled.tmp.pdf', f'{root}/labeled.pdf')
with pikepdf.open(f'{root}/plain.pdf') as pdf:
    pdf.pages[1].Rotate = 270
    pdf.save(f'{root}/plain.tmp.pdf')
os.replace(f'{root}/plain.tmp.pdf', f'{root}/plain.pdf')
with pikepdf.open(f'{root}/imperfect-labels.pdf') as pdf:
    tree = NumberTree.new(pdf)
    pdf.Root.PageLabels = tree.obj
    tree[0] = Dictionary(S=Name.Foo)
    tree[1] = Dictionary(S=Name.r)
    pdf.save(f'{root}/imperfect.tmp.pdf')
os.replace(f'{root}/imperfect.tmp.pdf', f'{root}/imperfect-labels.pdf')
`, out])
const sourceHashes = [sha(sourceA), sha(sourceB), sha(sourceC)]
const a = engine({ cmd: 'probe', path: sourceA }).probe as ProbeWire
const b = engine({ cmd: 'probe', path: sourceB }).probe as ProbeWire
assert.deepEqual(a.pages.map((page) => page.source_label), ['i', '📄'.repeat(600), '重複', '重複', 'Σ-7'])
const unicodeBinder = parseSession(JSON.parse(JSON.stringify(toSaved(addSource(newSession(), a)))))
assert.ok('session' in unicodeBinder)
assert.equal(unicodeBinder.session.pages[1].sourceLabel, '📄'.repeat(600))
assert.deepEqual(b.pages.map((page) => page.source_label), [undefined, undefined])
const c = engine({ cmd: 'probe', path: sourceC }).probe as ProbeWire
assert.equal(c.n_pages, 2)
assert.deepEqual(c.pages.map((page) => page.source_label), [undefined, 'i'])
assert.match(c.warnings?.[0] ?? '', /Unusable PDF page-label range/)
let session = addSource(addSource(newSession(), a), b)
const ids = session.pages.map((page) => page.id)
session = deletePages(session, [ids[1]])
session = movePages(session, [ids[5]], 1)
session = movePages(session, [ids[6]], 4)
session = rotatePages(session, [ids[2]], 90)
assert.deepEqual(session.pages.map((page) => page.id), [ids[0], ids[5], ids[2], ids[3], ids[6], ids[4]])
const sourceLabels = ['i', '2', '重複', '重複', '5', 'Σ-7']
assert.deepEqual(session.pages.map((_, index) => formatBinderPageLabel(session, index)), sourceLabels)
const saved = toSaved(session)
assert.deepEqual(saved.pages.map((page) => page.sourceLabel), ['i', undefined, '重複', '重複', undefined, 'Σ-7'])
const parsed = parseSession(JSON.parse(JSON.stringify(saved)))
assert.ok('session' in parsed)
const firstSpec = toExportSpec(parsed.session, editable1, { embedSession: true })
assert.deepEqual(firstSpec.pages.map((page) => page.label), sourceLabels)
engine({ cmd: 'export', binder: firstSpec })

function inspect(file: string, expected: string[]): string[] {
  const got = JSON.parse(python(['-c', `
import json, sys, pikepdf, pypdfium2 as pdfium, subprocess, tempfile
from pathlib import Path
from PIL import Image, ImageChops
from pikepdf import Name, NumberTree
path = sys.argv[1]
dual = sys.argv[2] == '1'
with pikepdf.open(path) as pdf:
    native = [str(NumberTree(pdf.Root.PageLabels)[i].P) for i in range(len(pdf.pages))]
    rotations = [int(page.obj.get(Name.Rotate, 0)) for page in pdf.pages]
with pdfium.PdfDocument(path) as reader:
    independent = [reader.get_page_label(i) for i in range(len(reader))]
    sizes = [tuple(round(v) for v in reader.get_page(i).get_size()) for i in range(len(reader))]
    texts = [reader.get_page(i).get_textpage().get_text_range() for i in range(len(reader))]
    pdfium_image = reader.get_page(4).render(scale=1).to_pil().convert('RGB')
white = Image.new('RGB', pdfium_image.size, 'white')
rendered = ImageChops.difference(pdfium_image, white).getbbox() is not None
if dual:
    with tempfile.TemporaryDirectory() as root:
        target = str(Path(root) / 'rotated')
        subprocess.run(['pdftoppm', '-f', '5', '-l', '5', '-r', '72', '-singlefile', '-png',
                        path, target], check=True, capture_output=True)
        poppler_image = Image.open(target + '.png').convert('RGB')
        rendered = (rendered and pdfium_image.size == poppler_image.size and
                    ImageChops.difference(poppler_image, white).getbbox() is not None)
print(json.dumps({'native':native,'pdfium':independent,'rotations':rotations,
                  'sizes':sizes,'texts':texts,'rotated_rendered':rendered}))
`, file, dualViewer ? '1' : '0']))
  assert.deepEqual(got.native, expected, 'pikepdf native PageLabels')
  assert.deepEqual(got.pdfium, expected, 'independent PDFium label reader')
  assert.equal(got.sizes.length, expected.length, 'PDFium reopens and renders all pages')
  assert.ok(got.rotations.some((rotation: number) => rotation === 180), 'user rotation is materialized')
  assert.equal(got.rotated_rendered, true, dualViewer
    ? 'PDFium and Poppler both render the reordered rotated page' : 'PDFium renders the reordered rotated page')
  const markers = (got.texts as string[]).map((part) => part.match(/CONTENT-(?:LABELED|PLAIN)-\d/)?.[0]).filter(Boolean)
  assert.deepEqual(markers, ['CONTENT-LABELED-0', 'CONTENT-PLAIN-0', 'CONTENT-LABELED-2',
    'CONTENT-LABELED-3', 'CONTENT-PLAIN-1', 'CONTENT-LABELED-4'], 'PDFium reads the final physical page order')
  if (dualViewer) {
    const text = execFileSync('pdftotext', ['-layout', file, '-'], { encoding: 'utf8' })
    const popplerMarkers = text.split('\f').map((part) => part.match(/CONTENT-(?:LABELED|PLAIN)-\d/)?.[0]).filter(Boolean)
    assert.deepEqual(popplerMarkers, markers, 'Poppler agrees on the physical page order')
  }
  return got.texts as string[]
}
inspect(editable1, sourceLabels)
const embedded = engine({ cmd: 'open_binder', path: editable1 }).binder.session
assert.ok(embedded)
engine({ cmd: 'clean_copy', path: editable1, output: clean })
const cleanProbe = engine({ cmd: 'probe', path: clean }).probe as ProbeWire
const embeddedSession = parseSession(embedded)
assert.ok('session' in embeddedSession)
const reopened = rebindToBinder(embeddedSession.session, cleanProbe, clean, 'editable-1.pdf')
assert.ok(!reopened.error, reopened.error ?? '')
assert.deepEqual(reopened.session.pages.map((page) => page.sourceLabel),
  ['i', undefined, '重複', '重複', undefined, 'Σ-7'])
const legacyAutosave = { ...saved, pages: saved.pages.map(({ sourceLabel: _label, ...page }) => page) }
const recovered = recoverBinderAutosave({ session: legacyAutosave }, saved, reopened.session,
  cleanProbe, clean, 'editable-1.pdf')
assert.ok('session' in recovered, 'a pre-label autosave retains its pages and review work')
assert.deepEqual(recovered.session.pages.map((page) => page.sourceLabel),
  ['i', undefined, '重複', '重複', undefined, 'Σ-7'])
engine({ cmd: 'export', binder: toExportSpec(reopened.session, editable2, { embedSession: true }) })
inspect(editable2, sourceLabels)
assert.deepEqual(engine({ cmd: 'open_binder', path: editable2 }).binder.session.pages.map(
  (page: { id: string; sourceLabel?: string }) => [page.id, page.sourceLabel]),
  saved.pages.map((page) => [page.id, page.sourceLabel]))

const batesSession = { ...reopened.session, numbering: { ...DEFAULT_NUMBERING,
  enabled: true, style: 'bates' as const, prefix: 'B-', start: 7, digits: 4 } }
const batesLabels = Array.from({ length: 6 }, (_, i) => `B-${String(i + 7).padStart(4, '0')}`)
engine({ cmd: 'export', binder: toExportSpec(batesSession, bates, { flatten: true }) })
const batesText = inspect(bates, batesLabels).join('\n')
for (const label of batesLabels) assert.ok(batesText.includes(label), `missing printed Bates ${label}`)
assert.ok(!engine({ cmd: 'open_binder', path: bates }).binder.session, 'flattened share carries no editable session')

const numberedSource = path.join(out, 'numbered-source.pdf')
const cleanNumberedSource = path.join(out, 'clean-numbered-source.pdf')
const restoredSource = path.join(out, 'restored-source.pdf')
engine({ cmd: 'export', binder: toExportSpec(batesSession, numberedSource, { embedSession: true }) })
engine({ cmd: 'clean_copy', path: numberedSource, output: cleanNumberedSource })
const numberedEmbedded = parseSession(engine({ cmd: 'open_binder', path: numberedSource }).binder.session)
assert.ok('session' in numberedEmbedded)
const numberedReopened = rebindToBinder(numberedEmbedded.session,
  engine({ cmd: 'probe', path: cleanNumberedSource }).probe as ProbeWire,
  cleanNumberedSource, 'numbered-source.pdf')
assert.ok(!numberedReopened.error)
const sourceAgain = { ...numberedReopened.session,
  numbering: { ...numberedReopened.session.numbering!, enabled: false } }
engine({ cmd: 'export', binder: toExportSpec(sourceAgain, restoredSource, { embedSession: true }) })
const restoredText = inspect(restoredSource, sourceLabels).join('\n')
assert.ok(!restoredText.includes('B-0007'), 'disabling Bates restores source labels and removes its printed number')

const totalSession = { ...reopened.session, numbering: { ...DEFAULT_NUMBERING,
  enabled: true, style: 'pageOfTotal' as const, start: 3 } }
const totalLabels = Array.from({ length: 6 }, (_, i) => `Page ${i + 3} of 8`)
engine({ cmd: 'export', binder: toExportSpec(totalSession, pageOfTotal, { flatten: true }) })
const totalText = inspect(pageOfTotal, totalLabels).join('\n')
for (const label of totalLabels) assert.ok(totalText.includes(label), `missing printed page-of-total ${label}`)
assert.deepEqual([sha(sourceA), sha(sourceB), sha(sourceC)], sourceHashes, 'source PDF bytes remain unchanged')

const noLabels = { ...session, pages: session.pages.map(({ sourceLabel: _label, ...page }) => page) }
assert.ok(toExportSpec(noLabels, path.join(out, 'old.pdf')).pages.every((page) => page.label === undefined))
assert.ok('session' in parseSession(JSON.parse(JSON.stringify(toSaved(noLabels)))), 'old unlabeled binder remains valid')

// A numbered editable file without recorded source labels must return to
// physical page indices when numbering is disabled after reopen.
const numberedLegacy = path.join(out, 'numbered-legacy.pdf')
const cleanLegacy = path.join(out, 'clean-legacy.pdf')
const physicalAgain = path.join(out, 'physical-again.pdf')
const legacyNumbered = { ...noLabels, numbering: { ...DEFAULT_NUMBERING,
  enabled: true, style: 'bates' as const, prefix: 'LEG-', start: 1, digits: 3 } }
engine({ cmd: 'export', binder: toExportSpec(legacyNumbered, numberedLegacy, { embedSession: true }) })
engine({ cmd: 'clean_copy', path: numberedLegacy, output: cleanLegacy })
const legacyEmbedded = parseSession(engine({ cmd: 'open_binder', path: numberedLegacy }).binder.session)
assert.ok('session' in legacyEmbedded)
const legacyReopened = rebindToBinder(legacyEmbedded.session,
  engine({ cmd: 'probe', path: cleanLegacy }).probe as ProbeWire, cleanLegacy, 'numbered-legacy.pdf')
assert.ok(!legacyReopened.error)
assert.ok(legacyReopened.session.pages.every((page) => page.sourceLabel === undefined),
  'prior Bates labels are not mistaken for source labels')
const disabled = { ...legacyReopened.session,
  numbering: { ...legacyReopened.session.numbering!, enabled: false } }
assert.deepEqual(disabled.pages.map((_, index) => formatBinderPageLabel(disabled, index)),
  ['1', '2', '3', '4', '5', '6'])
engine({ cmd: 'export', binder: toExportSpec(disabled, physicalAgain, { embedSession: true }) })
const physicalMetadata = JSON.parse(python(['-c', `
import json,sys,pikepdf,pypdfium2 as pdfium
with pikepdf.open(sys.argv[1]) as pdf:
    native = '/PageLabels' in pdf.Root
with pdfium.PdfDocument(sys.argv[1]) as reader:
    labels = [reader.get_page_label(i) for i in range(len(reader))]
    text = [reader.get_page(i).get_textpage().get_text_range() for i in range(len(reader))]
print(json.dumps({'native':native,'labels':labels,'text':text}))
`, physicalAgain]))
assert.equal(physicalMetadata.native, false)
assert.deepEqual(physicalMetadata.labels, ['', '', '', '', '', ''])
assert.ok(physicalMetadata.text.every((part: string) => !part.includes('LEG-')),
  'previous printed Bates numbers were removed with the editable generation')

const transport = new StdioClientTransport({ command: process.execPath,
  args: [path.join(APP, 'out', 'mcp-server.cjs')],
  env: { ...process.env, ...isolatedAgentAccess(path.join(out, 'profile'), [out]).env, WPT_NO_LIVE: '1' } })
const client = new Client({ name: 'page-label-check', version: '1' })
try {
  await client.connect(transport)
  const call = async (name: string, args: Record<string, unknown> = {}): Promise<string> => {
    const response = await client.callTool({ name, arguments: args })
    const output = ((response.content ?? []) as Array<{ text?: string }>).map((part) => part.text ?? '').join('\n')
    assert.equal(!!response.isError, false, `${name}: ${output}`)
    return output
  }
  await call('binder_new')
  await call('binder_add_pdfs', { paths: [sourceA, sourceB] })
  const status = await call('binder_status')
  assert.match(status, /1\s+pg_\d+\s+label "i"/)
  assert.equal((status.match(/label "重複"/g) ?? []).length, 2)
  assert.match(status, /label "Σ-7"/)
  assert.ok(status.includes('plain.pdf  p.1'), 'unlabeled source retains physical binder position')
  const mcpPageIds = status.match(/pg_\d+/g) ?? []
  assert.equal(mcpPageIds.length, 7)
  await call('binder_move_pages', { pageIds: [mcpPageIds[0]], beforeIndex: 7 })
  await call('binder_delete_pages', { pageIds: [mcpPageIds[1]] })
  const after = await call('binder_status')
  assert.match(after, new RegExp(`6\\s+${mcpPageIds[0]}\\s+label "i"`),
    'the same stable ID and logical label moved to a new physical position')
  assert.equal((after.match(/label "重複"/g) ?? []).length, 2)
  assert.ok(after.includes('plain.pdf  p.1'), 'unlabeled pages still use physical binder positions')
  assert.match(await call('probe_pdf', { path: sourceC }), /Warnings: Unusable PDF page-label range/)
  const importedWithWarning = await call('binder_add_pdfs', { paths: [sourceC] })
  assert.match(importedWithWarning, /Added 1 file\(s\)/)
  assert.match(importedWithWarning, /Warnings: imperfect-labels.pdf: Unusable PDF page-label range/)
  const finalStatus = await call('binder_status')
  assert.ok(finalStatus.includes('imperfect-labels.pdf  p.1') && finalStatus.includes('imperfect-labels.pdf  p.2'),
    'unusable label metadata did not discard either visible page')
} finally {
  await transport.close()
}
rmSync(out, { recursive: true, force: true })
console.log(`PASS native page labels, two saved generations, both flattened numbering styles, PDFium${dualViewer ? '/Poppler' : ''} and MCP`)
