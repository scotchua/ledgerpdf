/** File-scoped edit-copy acceptance through the public MCP tools and a real PDF. */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { appendFileSync, chmodSync, copyFileSync, existsSync, mkdtempSync,
  readFileSync, readdirSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { buildSync } from 'esbuild'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const REPO = path.resolve(APP, '..')
const ENGINE = path.join(REPO, 'engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const SERVER = path.join(APP, 'out', 'mcp-server.cjs')
assert(existsSync(SERVER), 'run npm run build:mcp first')

const root = mkdtempSync(path.join(os.tmpdir(), 'wpt-edit-copy-'))
const outside = mkdtempSync(path.join(os.tmpdir(), 'wpt-edit-copy-denied-'))
const access = isolatedAgentAccess(path.join(root, 'agent-profile'), [root])
const source = path.join(root, 'duplicate-amounts.pdf')
const changed = path.join(root, 'edited-copy.pdf')
const restored = path.join(root, 'restored-copy.pdf')
const removed = path.join(root, 'removed-copy.pdf')
const restoredRemoved = path.join(root, 'restored-removed-copy.pdf')
const liveEndpoint = path.join(root, 'live-endpoint.json')
const delayedEngine = path.join(root, 'delayed-engine.py')

function hash(file) { return createHash('sha256').update(readFileSync(file)).digest('hex') }
function makePdf(file, second = '8,175.00', embeddedFont = '') {
  const result = spawnSync(PY, ['-c', `
from reportlab.pdfgen.canvas import Canvas
from pathlib import Path
import sys
c=Canvas(sys.argv[1],pagesize=(612,792))
if sys.argv[3]:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    pdfmetrics.registerFont(TTFont('LedgerOriginal', sys.argv[3]))
c.setFont('LedgerOriginal' if sys.argv[3] else 'Helvetica',15)
c.drawString(72,700,'January invoice')
c.drawString(320,700,'8,175.00')
c.drawString(72,650,'February receipt')
c.drawString(320,650,sys.argv[2])
if sys.argv[3].endswith(('LiberationSans-Italic.ttf','LiberationSans-BoldItalic.ttf')):
    c.setFont('Helvetica',10)
    c.drawString(72,600,'Unrelated standard-font control')
    pdfmetrics.registerFont(TTFont('LedgerRegular', str(Path(sys.argv[3]).with_name('LiberationSans-Regular.ttf'))))
    c.setFont('LedgerRegular',15)
    c.drawString(72,550,'Regular control')
    c.drawString(320,550,'8,175.00')
if sys.argv[3].endswith('LiberationSans-BoldItalic.ttf'):
    for name,filename,y,label in (
        ('LedgerBoldControl','LiberationSans-Bold.ttf',500,'Bold control'),
        ('LedgerItalicControl','LiberationSans-Italic.ttf',450,'Italic control')):
        pdfmetrics.registerFont(TTFont(name,str(Path(sys.argv[3]).with_name(filename))))
        c.setFont(name,15)
        c.drawString(72,y,label+' 8,175.00')
    c.showPage()
    c.setFont('Helvetica',12)
    c.drawString(72,700,'Second page remains untouched')
else:
    c.showPage()
c.save()
`, file, second, embeddedFont], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(result.status, 0, result.stderr)
}

let client
try {
  if (process.platform !== 'win32') {
    writeFileSync(delayedEngine, `#!${PY}\n` + `
import json, pathlib, subprocess, sys, time
command = json.loads(sys.stdin.read())
replacement = command.get('replacement', '')
if command.get('cmd') == 'edit_copy_apply' and replacement in ('8,375.00', '8,475.00'):
    key = replacement.replace(',', '').replace('.', '')
    gate = pathlib.Path(${JSON.stringify(root)})
    (gate / ('gate-' + key + '.ready')).write_text('ready')
    deadline = time.monotonic() + 15
    while not (gate / ('gate-' + key + '.go')).exists():
        if time.monotonic() > deadline:
            raise TimeoutError('test did not release edit-copy engine gate')
        time.sleep(.02)
reply = subprocess.run([${JSON.stringify(PY)}, *sys.argv[1:]],
    input=json.dumps(command), text=True, capture_output=True)
sys.stdout.write(reply.stdout)
sys.stderr.write(reply.stderr)
sys.exit(reply.returncode)
`)
    chmodSync(delayedEngine, 0o700)
  }
  makePdf(source)
  const outsideSource = path.join(outside, 'hidden.pdf')
  makePdf(outsideSource)
  const sourceBytes = readFileSync(source)
  const originalSha = hash(source)
  const transport = new StdioClientTransport({
    command: process.execPath, args: [SERVER],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1', WPT_LIVE_ENDPOINT: liveEndpoint,
      ...(process.platform !== 'win32' ? { WPT_ENGINE_PYTHON: delayedEngine } : {}) }
  })
  client = new Client({ name: 'wpt-edit-copy-check', version: '1.0.0' })
  await client.connect(transport)
  const tools = (await client.listTools()).tools.map((tool) => tool.name)
  for (const name of ['edit_copy_targets', 'edit_copy_preview', 'edit_copy_apply', 'edit_copy_restore']) {
    assert(tools.includes(name), `missing public MCP operation ${name}`)
  }
  const call = async (name, args) => {
    const reply = await client.callTool({ name, arguments: args })
    return { error: !!reply.isError, text: (reply.content ?? []).map((item) => item.text ?? '').join('\n') }
  }
  const success = async (name, args) => {
    const reply = await call(name, args)
    assert(!reply.error, `${name}: ${reply.text}`)
    const parsed = JSON.parse(reply.text)
    assert.equal(parsed.ok, true)
    assert(!/beforeImage|afterImage|pageImage|pngBase64/.test(reply.text), 'preview image bytes crossed MCP text')
    return parsed.result
  }
  const denied = async (name, args, why) => {
    const reply = await call(name, args)
    assert(reply.error, `${name} accepted ${why}: ${reply.text}`)
    return reply.text
  }
  const waitForFile = async (file) => {
    for (let attempt = 0; attempt < 500 && !existsSync(file); attempt++) {
      await new Promise((resolve) => setTimeout(resolve, 20))
    }
    assert(existsSync(file), `timed out waiting for engine gate ${file}`)
  }

  const statusBefore = (await call('binder_status', {})).text
  let priorItalicShapes
  for (const [weight, replacementFont] of [
    ['Regular', 'Bitstream Vera Sans'],
    ['Bold', 'Bitstream Vera Sans Bold'],
    ['Italic', 'Bitstream Vera Sans Oblique'],
    ['BoldItalic', 'Bitstream Vera Sans Bold Oblique']
  ]) {
    const subset = path.join(root, `subset-${weight}.pdf`)
    const veraCopy = path.join(root, `subset-edited-${weight}.pdf`)
    makePdf(subset, '8,175.00', path.join(APP, 'node_modules', 'pdfjs-dist', 'standard_fonts', `LiberationSans-${weight}.ttf`))
    const subsetSha = hash(subset)
    const fontRequest = { path: subset, pageNumber: 1, expectedSha256: subsetSha }
    const plainList = await success('edit_copy_targets', fontRequest)
    if (weight === 'Italic' || weight === 'BoldItalic') {
      assert.deepEqual(plainList.targets.map(target => target.text),
        ['Unrelated standard-font control'],
        'default italic discovery included embedded subset text')
    } else {
      assert.equal(plainList.targets.length, 0,
        'default regular/bold discovery offered embedded subset text')
    }
    const fontStrategy = 'substitute-vera'
    const expanded = await success('edit_copy_targets', { ...fontRequest, fontStrategy })
    const subsetAmounts = expanded.targets.filter(t => t.text === '8,175.00')
    assert.equal(subsetAmounts.length,
      weight === 'Italic' || weight === 'BoldItalic' ? 3 : 2)
    const selectedSubset = subsetAmounts.find(t => t.row.includes('February'))
    assert.equal(selectedSubset?.fontStrategy, fontStrategy)
    assert.equal(selectedSubset.replacementFont, replacementFont)
    assert.match(selectedSubset.sourceFont, /LiberationSans/i)
    if (weight === 'BoldItalic') {
      assert.deepEqual(Object.keys(selectedSubset).sort(), priorItalicShapes.target,
        'bold-italic discovery added a new public field')
    }
    const substitute = { ...fontRequest, targetId: selectedSubset.id, replacement: '8,275.00' }
    await denied('edit_copy_preview', substitute, 'embedded-font replacement without opt-in')
    await denied('edit_copy_preview', { ...fontRequest, targetId: selectedSubset.id,
      operation: 'remove', fontStrategy }, 'substitution with a remove operation')
    const subPreview = await success('edit_copy_preview', { ...substitute, fontStrategy })
    assert.equal(subPreview.sourceFont, selectedSubset.sourceFont)
    assert.equal(subPreview.replacementFont, selectedSubset.replacementFont)
    assert.match(subPreview.appearanceNotice, /spacing/)
    assert.ok(subPreview.appearanceNotice.includes(replacementFont))
    if (weight === 'BoldItalic') {
      assert.deepEqual(Object.keys(subPreview).sort(), priorItalicShapes.preview,
        'bold-italic preview added a new public field')
    }
    const saveSub = { ...substitute, output: veraCopy, previewId: subPreview.previewId }
    await denied('edit_copy_apply', saveSub, 'saving the reviewed replacement without its font strategy')
    const januaryTarget = subsetAmounts.find(t => t.row.includes('January'))
    await denied('edit_copy_apply', { ...saveSub, fontStrategy, targetId: januaryTarget.id },
      'applying the February preview to the January occurrence')
    if (weight === 'Italic' || weight === 'BoldItalic') {
      const regularTarget = subsetAmounts.find(t => t.row.includes('Regular control'))
      assert.equal(regularTarget?.replacementFont, 'Bitstream Vera Sans')
      await denied('edit_copy_apply', { ...saveSub, fontStrategy, targetId: regularTarget.id },
        'using a styled preview for the regular face in the same source')
      await denied('edit_copy_apply', { ...saveSub, fontStrategy,
        replacement: '8,375.00' }, 'using the styled preview for a different replacement')
      const noStrategyPreview = await call('edit_copy_preview', substitute)
      assert(noStrategyPreview.error, 'styled subset was offered without explicit strategy')
    }
    assert(!existsSync(veraCopy))
    const subSaved = await success('edit_copy_apply', { ...saveSub, fontStrategy })
    assert.equal(subSaved.fontStrategy, fontStrategy)
    assert.equal(subSaved.sourceFont, subPreview.sourceFont)
    if (weight === 'Italic') {
      priorItalicShapes = { target: Object.keys(selectedSubset).sort(),
        preview: Object.keys(subPreview).sort(), apply: Object.keys(subSaved).sort() }
    } else if (weight === 'BoldItalic') {
      assert.deepEqual(Object.keys(subSaved).sort(), priorItalicShapes.apply,
        'bold-italic save added a new public field')
    }
    assert.equal(hash(veraCopy), subSaved.outputSha256)
    assert.equal(hash(subset), subsetSha)
    const recovered = await success('edit_copy_restore', { path: veraCopy,
      expectedSha256: subSaved.outputSha256, originalPath: subset, output: path.join(root, `subset-restored-${weight}.pdf`) })
    assert.equal(hash(recovered.output), subsetSha, 'restored PDF differs from original subset-font source')
    if (weight === 'Italic') {
      const regularTarget = subsetAmounts.find(t => t.row.includes('Regular control'))
      const regularEdit = { ...fontRequest, targetId: regularTarget.id,
        replacement: '8,275.00', fontStrategy }
      const regularPreview = await success('edit_copy_preview', regularEdit)
      assert.equal(regularPreview.replacementFont, 'Bitstream Vera Sans')
      assert.notEqual(regularPreview.previewId, subPreview.previewId)
      const regularCopy = path.join(root, 'mixed-regular-edited.pdf')
      const regularSaved = await success('edit_copy_apply', { ...regularEdit,
        previewId: regularPreview.previewId, output: regularCopy })
      assert.equal(regularSaved.replacementFont, 'Bitstream Vera Sans')
      assert.equal(hash(subset), subsetSha)
      const regularRestored = await success('edit_copy_restore', { path: regularCopy,
        expectedSha256: regularSaved.outputSha256, originalPath: subset,
        output: path.join(root, 'mixed-regular-restored.pdf') })
      assert.equal(hash(regularRestored.output), subsetSha)
      const check = spawnSync(PY, ['-c', `
import ctypes
from hashlib import sha256
from pathlib import Path
import pikepdf,pypdfium2,reportlab,subprocess,sys
from pypdfium2 import raw
from PIL import Image,ImageChops
from pikepdf import Name,Dictionary
source,edited,regular_edit=map(Path,sys.argv[1:])
with pikepdf.open(edited) as pdf:
    fonts=pdf.pages[0].Resources.Font
    candidates=[]
    for font in fonts.values():
        if not isinstance(font,Dictionary): continue
        name=str(font.get(Name('/BaseFont'),''))
        descendants=font.get(Name('/DescendantFonts'))
        base=descendants[0] if descendants is not None and len(descendants)==1 else font
        desc=base.get(Name('/FontDescriptor'))
        stream=desc.get(Name('/FontFile2')) if isinstance(desc,Dictionary) else None
        if 'BitstreamVeraSans' in name and stream is not None:
            candidates.append(sha256(stream.read_bytes()).hexdigest())
    expected=sha256((Path(reportlab.__file__).parent/'fonts'/'VeraIt.ttf').read_bytes()).hexdigest()
    assert expected in candidates,(expected,candidates)
def active_runs(path):
    with pypdfium2.PdfDocument(str(path)) as pdf:
        page=pdf[0]
        textpage=page.get_textpage()
        runs=[]
        for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT],max_depth=1):
            length=raw.FPDFTextObj_GetText(obj.raw,textpage.raw,None,0)
            chars=(ctypes.c_ushort*length)()
            assert raw.FPDFTextObj_GetText(obj.raw,textpage.raw,chars,length)==length
            text=bytes(chars).decode('utf-16-le').rstrip(chr(0))
            font=obj.get_font().raw
            size=ctypes.c_size_t(0)
            program=None
            if raw.FPDFFont_GetFontData(font,None,0,ctypes.byref(size)) and size.value:
                data=(ctypes.c_ubyte*size.value)()
                copied=ctypes.c_size_t(0)
                assert raw.FPDFFont_GetFontData(font,data,size.value,ctypes.byref(copied))
                assert copied.value==size.value
                program=sha256(bytes(data)).hexdigest()
            runs.append((text,obj.get_bounds(),program))
        return runs
old_runs,new_runs,regular_runs=map(active_runs,(source,edited,regular_edit))
def figure(runs,text,y):
    found=[item for item in runs if item[0]==text and y-10<item[1][1]<y+10]
    assert len(found)==1,(text,y,found)
    return found[0]
assert figure(new_runs,'8,275.00',650)[2]==expected
assert figure(old_runs,'8,175.00',650)[2] not in (None,expected)
for y in (700,550):
    old_program=figure(old_runs,'8,175.00',y)[2]
    assert old_program is not None
    assert old_program==figure(new_runs,'8,175.00',y)[2]
assert figure(regular_runs,'8,275.00',550)[2]==sha256(
    (Path(reportlab.__file__).parent/'fonts'/'Vera.ttf').read_bytes()).hexdigest()
assert not any(text=='8,175.00' and 540<bounds[1]<560 for text,bounds,_ in regular_runs)
with pypdfium2.PdfDocument(str(regular_edit)) as pdf:
    regular_text=pdf[0].get_textpage().get_text_range()
    assert regular_text.count('8,175.00')==2 and regular_text.count('8,275.00')==1
for y in (700,650):
    old_program=figure(old_runs,'8,175.00',y)[2]
    assert old_program is not None
    assert old_program==figure(regular_runs,'8,175.00',y)[2]
def render(path):
    with pypdfium2.PdfDocument(str(path)) as pdf:
        return pdf[0].render(scale=2,draw_annots=True).to_pil().convert('RGB')
before,after=render(source),render(edited)
box=ImageChops.difference(before,after).getbbox()
assert box and 630<=box[0]<box[2]<=850 and 240<=box[1]<box[3]<=340,box
with pypdfium2.PdfDocument(str(edited)) as pdf:
    text=pdf[0].get_textpage().get_text_range()
    assert text.count('8,175.00')==2 and text.count('8,275.00')==1
    assert 'Unrelated standard-font control' in text
    assert 'Regular control' in text
def poppler(path,tag):
    prefix=source.parent/('italic-'+tag)
    subprocess.run(['pdftoppm','-f','1','-l','1','-r','144','-singlefile','-png',
                    str(path),str(prefix)],check=True,capture_output=True)
    return Image.open(str(prefix)+'.png').convert('RGB')
popbox=ImageChops.difference(poppler(source,'before'),poppler(edited,'after')).getbbox()
assert popbox and 630<=popbox[0]<popbox[2]<=850 and 240<=popbox[1]<popbox[3]<=340,popbox
`, subset, veraCopy, regularCopy], { cwd: ENGINE, encoding: 'utf8' })
      assert.equal(check.status, 0, check.stderr || check.stdout)
    }
    if (weight === 'BoldItalic') {
      const check = spawnSync(PY, ['-c', `
import ctypes,subprocess,sys
from hashlib import sha256
from pathlib import Path
import pikepdf,pypdfium2 as pdfium,reportlab
from pypdfium2 import raw
from pikepdf import Name,Dictionary
from PIL import Image,ImageChops
source,edited=map(Path,sys.argv[1:])
expected=sha256((Path(reportlab.__file__).parent/'fonts'/'VeraBI.ttf').read_bytes()).hexdigest()
with pikepdf.open(edited) as pdf:
    programs=[]
    for font in pdf.pages[0].Resources.Font.values():
        for descendant in font.get(Name('/DescendantFonts'),[font]):
            descriptor=descendant.get(Name('/FontDescriptor'))
            if isinstance(descriptor,Dictionary) and Name('/FontFile2') in descriptor:
                programs.append(sha256(descriptor.FontFile2.read_bytes()).hexdigest())
    assert expected in programs,(expected,programs)
def page_text_and_pixels(path,page_index):
    with pdfium.PdfDocument(str(path)) as doc:
        page=doc[page_index]
        return page.get_textpage().get_text_range(),page.render(scale=2).to_pil().convert('RGB')
before_text,before=page_text_and_pixels(source,0)
after_text,after=page_text_and_pixels(edited,0)
assert before_text.count('8,175.00')==5,before_text
assert after_text.count('8,175.00')==4 and after_text.count('8,275.00')==1,after_text
for control in ('January invoice','Regular control','Bold control','Italic control',
                'Unrelated standard-font control'):
    assert control in before_text and control in after_text,control
with pdfium.PdfDocument(str(edited)) as doc:
    page=doc[0]
    textpage=page.get_textpage()
    used=[]; replacement_bounds=[]
    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT],max_depth=1):
        length=raw.FPDFTextObj_GetText(obj.raw,textpage.raw,None,0)
        chars=(ctypes.c_ushort*length)()
        assert raw.FPDFTextObj_GetText(obj.raw,textpage.raw,chars,length)==length
        text=bytes(chars).decode('utf-16-le').rstrip(chr(0))
        if text!='8,275.00': continue
        replacement_bounds.append(obj.get_bounds())
        font=obj.get_font().raw
        size=ctypes.c_size_t(0)
        assert raw.FPDFFont_GetFontData(font,None,0,ctypes.byref(size)) and size.value
        data=(ctypes.c_ubyte*size.value)(); copied=ctypes.c_size_t(0)
        assert raw.FPDFFont_GetFontData(font,data,size.value,ctypes.byref(copied))
        assert copied.value==size.value
        used.append(sha256(bytes(data)).hexdigest())
    assert used==[expected] and len(replacement_bounds)==1,used
    left,bottom,right,top=replacement_bounds[0]
    new_rect=[left/612,(792-top)/792,right/612,(792-bottom)/792]
def only_selected_change(before,after):
    assert before.size==after.size
    difference=ImageChops.difference(before,after)
    assert difference.getbbox() is not None
    width,height=before.size
    old_rect=${JSON.stringify(selectedSubset.rect)}
    box=(max(0,int(min(old_rect[0],new_rect[0])*width)-8),
         max(0,int(min(old_rect[1],new_rect[1])*height)-8),
         min(width,int(max(old_rect[2],new_rect[2])*width)+9),
         min(height,int(max(old_rect[3],new_rect[3])*height)+9))
    assert difference.crop(box).getbbox() is not None,box
    difference.paste((0,0,0),box)
    assert difference.getbbox() is None,(box,difference.getbbox())
only_selected_change(before,after)
second_before_text,second_before=page_text_and_pixels(source,1)
second_after_text,second_after=page_text_and_pixels(edited,1)
assert second_before_text==second_after_text
assert ImageChops.difference(second_before,second_after).getbbox() is None
def poppler(path,tag,page):
    prefix=source.parent/('bold-italic-'+tag+'-'+str(page))
    subprocess.run(['pdftoppm','-f',str(page),'-l',str(page),'-r','144',
                    '-singlefile','-png',str(path),str(prefix)],check=True,capture_output=True)
    return Image.open(str(prefix)+'.png').convert('RGB')
only_selected_change(poppler(source,'before',1),poppler(edited,'after',1))
assert ImageChops.difference(poppler(source,'before',2),poppler(edited,'after',2)).getbbox() is None
`, subset, veraCopy], { cwd: ENGINE, encoding: 'utf8' })
      assert.equal(check.status, 0, check.stderr || check.stdout)
    }
  }

  await denied('edit_copy_targets', { path: outsideSource, pageNumber: 1 }, 'an unapproved source')
  await denied('edit_copy_targets', { path: source, pageNumber: 0 }, 'a zero page number')
  await denied('edit_copy_targets', { path: source, pageNumber: 2 }, 'an out-of-range page')
  const first = await success('edit_copy_targets', { path: source, pageNumber: 1, targetLimit: 1 })
  assert.equal(first.sha256, originalSha)
  const upperHashPage = await success('edit_copy_targets', { path: source, pageNumber: 1,
    expectedSha256: originalSha.toUpperCase(), targetLimit: 1 })
  assert.equal(upperHashPage.sha256, originalSha, 'uppercase expected SHA was not normalized')
  assert.equal(first.pageNumber, 1)
  assert.equal(first.pageIndex, 0)
  assert(first.targetCount >= 4 && first.capped && Number.isInteger(first.nextOffset))
  const targets = [...first.targets]
  let window = first
  while (window.capped) {
    const nextOffset = window.nextOffset
    assert(Number.isInteger(nextOffset), 'capped targets omitted nextOffset')
    const part = await success('edit_copy_targets', { path: source, pageNumber: 1,
      expectedSha256: originalSha, targetOffset: nextOffset, targetLimit: 1 })
    targets.push(...part.targets)
    if (part.capped) assert(part.nextOffset > nextOffset, 'target pagination did not advance')
    window = part
  }
  assert.equal(targets.length, first.targetCount, 'target pagination omitted or duplicated a run')
  const duplicates = targets.filter((target) => target.text === '8,175.00')
  assert.equal(duplicates.length, 2, JSON.stringify(targets))
  assert.notEqual(duplicates[0].id, duplicates[1].id, 'duplicate text lacks independent opaque ids')
  assert.notDeepEqual(duplicates[0].rect, duplicates[1].rect, 'duplicate text lacks distinct bounds')
  assert(duplicates.every((target) => Number.isFinite(target.center.nx) &&
    Number.isFinite(target.center.ny)), 'target center is missing')
  const february = duplicates.find((target) => target.row?.includes('February receipt')) ??
    duplicates.reduce((lower, target) => target.rect[1] > lower.rect[1] ? target : lower)
  assert(february.row?.includes('February receipt 8,175.00'),
    `printed row does not identify the duplicate: ${JSON.stringify(duplicates)}`)

  const choice = { path: source, pageNumber: 1, targetId: february.id,
    expectedSha256: originalSha, replacement: '8,275.00' }
  await denied('edit_copy_preview', { ...choice, expectedSha256: '0'.repeat(64) }, 'a stale source hash')
  await denied('edit_copy_preview', { ...choice, targetId: 'missing' }, 'an unknown target id')
  const preview = await success('edit_copy_preview', choice)
  const upperHashPreview = await success('edit_copy_preview', {
    ...choice, expectedSha256: originalSha.toUpperCase() })
  assert.equal(upperHashPreview.previewId, preview.previewId)
  assert.equal(preview.sha256, originalSha)
  assert.equal(preview.pageNumber, 1)
  assert.equal(preview.targetId, february.id)
  assert.equal(preview.before, '8,175.00')
  assert.equal(preview.after, '8,275.00')
  assert.deepEqual(preview.rect, february.rect)
  assert(Number.isInteger(preview.affectedLinks) && preview.affectedLinks >= 0)
  assert(preview.previewId)
  const january = duplicates.find((target) => target.id !== february.id)
  const januaryPreview = await success('edit_copy_preview', { ...choice, targetId: january.id,
    replacement: '8,275.00' })
  assert.equal(januaryPreview.before, '8,175.00')
  assert.equal(januaryPreview.after, '8,275.00')

  const removal = { path: source, pageNumber: 1, targetId: february.id,
    expectedSha256: originalSha, operation: 'remove' }
  await denied('edit_copy_preview', { ...removal, replacement: '8,275.00' },
    'remove with replacement text')
  await denied('edit_copy_preview', { ...removal, operation: 'replace' },
    'replace without replacement text')
  await denied('edit_copy_preview', { ...removal, operation: undefined },
    'omitted operation without replacement text')
  const removalPreview = await success('edit_copy_preview', removal)
  assert.equal(removalPreview.operation, 'remove')
  assert.equal(removalPreview.sha256, originalSha)
  assert.equal(removalPreview.targetId, february.id)
  assert.equal(removalPreview.before, '8,175.00')
  assert.equal(removalPreview.after, '')
  assert.deepEqual(removalPreview.rect, february.rect)
  assert.match(removalPreview.removalNotice, /not confidential redaction/i)
  assert.match(removalPreview.removalNotice, /edit history/i)
  assert.notEqual(removalPreview.previewId, preview.previewId,
    'replace and remove received the same preview token')
  const removeApply = { ...removal, previewId: removalPreview.previewId, output: removed }
  await denied('edit_copy_apply', { ...removeApply, operation: 'replace',
    replacement: '8,275.00' }, 'remove token used for replacement')
  await denied('edit_copy_apply', { ...removeApply, previewId: preview.previewId },
    'replace token used for removal')
  await denied('edit_copy_apply', { ...removeApply, replacement: '8,275.00' },
    'remove apply with replacement')
  assert(!existsSync(removed), 'mismatched remove plan created an output')
  const removedResult = await success('edit_copy_apply', removeApply)
  assert.equal(removedResult.operation, 'remove')
  assert.equal(removedResult.previewId, removalPreview.previewId)
  assert.equal(removedResult.sha256, originalSha)
  assert.equal(removedResult.output, realpathSync(removed))
  assert.equal(removedResult.outputSha256, hash(removed))
  assert.equal(removedResult.before, '8,175.00')
  assert.equal(removedResult.after, '')
  assert.match(removedResult.removalNotice, /not confidential redaction/i)
  const removedTargets = await success('edit_copy_targets', { path: removed, pageNumber: 1 })
  assert.equal(removedTargets.parentSha256, originalSha)
  assert.equal(removedTargets.targets.filter((target) => target.text === '8,175.00').length, 1,
    'removal withdrew more than the selected duplicate')
  assert(removedTargets.targets.some((target) => target.row?.includes('January invoice 8,175.00')))
  const textCheck = spawnSync(PY, ['-c',
    "import pypdfium2 as p, pikepdf, sys; from workpaper_engine.edit_copy import read_edit_provenance; d=p.PdfDocument(sys.argv[1]); s=d[0].get_textpage().get_text_range(); assert s.count('8,175.00') == 1; assert 'January invoice' in s; assert 'February receipt' in s; pdf=pikepdf.open(sys.argv[1]); record=read_edit_provenance(pdf); assert record['before'] == '8,175.00' and record['after'] == '' and record['actor'] == 'agent'; pdf.close()",
    removed], { cwd: ENGINE, encoding: 'utf8' })
  assert.equal(textCheck.status, 0, textCheck.stderr)
  const restoredRemoval = await success('edit_copy_restore', { path: removed,
    expectedSha256: hash(removed), originalPath: source, output: restoredRemoved })
  assert.equal(restoredRemoval.parentSha256, originalSha)
  assert.equal(restoredRemoval.outputSha256, originalSha)
  assert(readFileSync(restoredRemoved).equals(sourceBytes),
    'removal restore was not byte-identical to the parent')
  assert(readFileSync(source).equals(sourceBytes), 'removal modified the source PDF')

  const staleSource = path.join(root, 'stale-source.pdf')
  copyFileSync(source, staleSource)
  const staleTargets = await success('edit_copy_targets', { path: staleSource, pageNumber: 1 })
  const staleTarget = staleTargets.targets.find((target) => target.text === '8,175.00' &&
    target.row?.includes('February receipt'))
  assert(staleTarget)
  const staleChoice = { path: staleSource, pageNumber: 1, targetId: staleTarget.id,
    expectedSha256: staleTargets.sha256, replacement: '8,275.00' }
  const stalePreview = await success('edit_copy_preview', staleChoice)
  appendFileSync(staleSource, '\n% changed after preview\n')
  const staleOutput = path.join(root, 'stale-output.pdf')
  await denied('edit_copy_apply', { ...staleChoice, previewId: stalePreview.previewId,
    output: staleOutput }, 'a source changed after preview')
  assert(!existsSync(staleOutput), 'stale preview created an output')

  const apply = { ...choice, previewId: preview.previewId, output: changed }
  await denied('edit_copy_apply', { ...apply, output: source }, 'same-file output')
  const collision = path.join(root, 'collision.pdf')
  writeFileSync(collision, 'sentinel')
  await denied('edit_copy_apply', { ...apply, output: collision }, 'an existing destination')
  assert.equal(readFileSync(collision, 'utf8'), 'sentinel')
  await denied('edit_copy_apply', { ...apply, output: path.join(outside, 'denied.pdf') }, 'an unapproved destination')
  assert(!existsSync(changed))
  const applied = await success('edit_copy_apply', apply)
  assert(existsSync(changed), 'apply did not create the new PDF')
  assert.equal(applied.output, realpathSync(changed))
  assert.equal(applied.outputSha256, hash(changed))
  assert.equal(applied.sha256, originalSha)
  assert.equal(applied.before, '8,175.00')
  assert.equal(applied.after, '8,275.00')
  assert(readFileSync(source).equals(sourceBytes), 'apply modified the original PDF')
  await denied('edit_copy_apply', apply, 'reusing an existing output')

  const editedTargets = await success('edit_copy_targets', { path: changed, pageNumber: 1 })
  assert.equal(editedTargets.parentSha256, originalSha, 'edited PDF lost parent provenance')
  assert(!('provenance' in editedTargets), 'private edit metadata crossed MCP tool text')
  const wrongParent = path.join(root, 'wrong-parent.pdf')
  makePdf(wrongParent, '9,999.00')
  const wrongRestore = path.join(root, 'wrong-restore.pdf')
  await denied('edit_copy_restore', { path: changed, expectedSha256: hash(changed),
    originalPath: wrongParent, output: wrongRestore }, 'a mismatched original parent')
  assert(!existsSync(wrongRestore))
  const restoredResult = await success('edit_copy_restore', { path: changed,
    expectedSha256: hash(changed), originalPath: source, output: restored })
  assert.equal(restoredResult.parentSha256, originalSha)
  assert.equal(restoredResult.outputSha256, originalSha)
  assert(readFileSync(restored).equals(sourceBytes), 'restore was not the verified original PDF')

  // A Windows busy-file cleanup failure after the exclusive link must still
  // report the real published success, with a generic warning and no hidden
  // stage path in MCP text. Exercise the same helpers the server uses.
  const require = createRequire(import.meta.url)
  const fileHelper = path.join(root, 'edit-copy-file.cjs')
  const responseHelper = path.join(root, 'edit-copy-response.cjs')
  buildSync({ entryPoints: [path.join(APP, 'src/mcp/edit-copy-file.ts')], bundle: true,
    platform: 'node', format: 'cjs', outfile: fileHelper, logLevel: 'silent' })
  buildSync({ entryPoints: [path.join(APP, 'src/mcp/edit-copy.ts')], bundle: true,
    platform: 'node', format: 'cjs', outfile: responseHelper, logLevel: 'silent' })
  const { createEditCopyStage, publishEditCopyStage, cleanupEditCopyStage } = require(fileHelper)
  const { editCopySuccess } = require(responseHelper)
  const cleanupOutput = path.join(root, 'cleanup-busy.pdf')
  const stage = createEditCopyStage(cleanupOutput)
  writeFileSync(stage.file, sourceBytes)
  publishEditCopyStage(stage, cleanupOutput, originalSha, () => {})
  const busy = cleanupEditCopyStage(stage, () => {
    const error = new Error('synthetic busy file')
    error.code = 'EBUSY'
    throw error
  })
  assert.equal(busy, false)
  const publishedReply = editCopySuccess({ output: cleanupOutput, outputSha256: originalSha }, busy)
  assert.equal(publishedReply.ok, true)
  assert.equal(publishedReply.result.outputSha256, hash(cleanupOutput))
  assert.match(publishedReply.warning, /private temporary copy could not be removed/)
  assert(!JSON.stringify(publishedReply).includes(stage.directory), 'cleanup warning leaked private stage path')
  assert(cleanupEditCopyStage(stage), 'retry could not remove the private stage')

  if (process.platform !== 'win32') {
    // Pause the real engine process after MCP has authorized and staged the
    // operation. Revoking the grant before its reply must prevent publication.
    const revokeChoice = { ...choice, replacement: '8,375.00' }
    const revokePreview = await success('edit_copy_preview', revokeChoice)
    const revokeOutput = path.join(root, 'revoke-race.pdf')
    const revokePending = call('edit_copy_apply', { ...revokeChoice,
      previewId: revokePreview.previewId, output: revokeOutput })
    await waitForFile(path.join(root, 'gate-837500.ready'))
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [] }))
    writeFileSync(path.join(root, 'gate-837500.go'), 'go')
    const revoked = await revokePending
    assert(revoked.error, `mid-flight grant revoke published a PDF: ${revoked.text}`)
    assert(!existsSync(revokeOutput))
    assert(!readdirSync(root).some((name) => name.startsWith('.ledgerpdf-edit-copy-')),
      'private stage remained after revoked grant')
    writeFileSync(access.rootsFile, JSON.stringify({ roots: [root] }))

    // A live endpoint appearing while the engine works also blocks the final
    // link, even though this MCP process started in standalone mode.
    const liveChoice = { ...choice, replacement: '8,475.00' }
    const livePreview = await success('edit_copy_preview', liveChoice)
    const liveOutput = path.join(root, 'live-race.pdf')
    const livePending = call('edit_copy_apply', { ...liveChoice,
      previewId: livePreview.previewId, output: liveOutput })
    await waitForFile(path.join(root, 'gate-847500.ready'))
    const socketPath = path.join(root, 'live.sock')
    const liveServer = createServer((socket) => {
      socket.once('data', () => socket.write('{"id":1,"ok":true}\n'))
    })
    try {
      await new Promise((resolve, reject) => {
        liveServer.once('error', reject)
        liveServer.listen(socketPath, resolve)
      })
      writeFileSync(liveEndpoint, JSON.stringify({ socketPath, token: 'synthetic-token' }))
      writeFileSync(path.join(root, 'gate-847500.go'), 'go')
      const blocked = await livePending
      assert(blocked.error, `mid-flight live connection published a PDF: ${blocked.text}`)
      assert(!existsSync(liveOutput))
      assert(!readdirSync(root).some((name) => name.startsWith('.ledgerpdf-edit-copy-')),
        'private stage remained after live connection')
    } finally {
      rmSync(liveEndpoint, { force: true })
      await new Promise((resolve) => liveServer.close(resolve))
    }
  }
  assert.equal((await call('binder_status', {})).text, statusBefore, 'file-scoped operations changed the binder session')
  console.log('PASS MCP edit copy: exact duplicate, paginated targets, preview, new PDF, stale/collision/root checks, restore, mid-flight revoke/live, unchanged session')
} finally {
  await client?.close()
  rmSync(root, { recursive: true, force: true })
  rmSync(outside, { recursive: true, force: true })
}
