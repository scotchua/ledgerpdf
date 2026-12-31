"""Hidden desktop/touch acceptance for explicit Bitstream Vera Sans substitution."""

from hashlib import sha256
from pathlib import Path
import shutil
import subprocess

from playwright.sync_api import expect

from lib.binder_toolbar import click_command
from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
FONTS = APP / 'node_modules/pdfjs-dist/standard_fonts'
SHOTS = REPO / 'spike/out/subset-font-copy'
PYTHON = REPO / 'engine/.venv/bin/python'


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def native(code, *args):
    result = subprocess.run([str(PYTHON), '-c', code, *(str(arg) for arg in args)],
                            cwd=REPO / 'engine', capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stderr or result.stdout
    return result.stdout.strip()


def make_source(path, weight):
    font = FONTS / f'LiberationSans-{weight}.ttf'
    assert font.is_file(), f'Missing installed free test font: {font}'
    native('''
import sys
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
pdfmetrics.registerFont(TTFont('LedgerSubsetLiberation',sys.argv[2]))
c=Canvas(sys.argv[1],pagesize=(612,792),invariant=1)
c.setFont('Helvetica',15); c.drawString(72,730,'Unchanged control heading')
c.setFillColorRGB(.9,.1,.12); c.rect(70,580,60,24,fill=1,stroke=0)
c.setFillColorRGB(0,0,0); c.setFont('LedgerSubsetLiberation',14)
c.drawString(80,690,'January receipt'); c.drawString(340,690,'8,175.00')
c.drawString(80,640,'February receipt'); c.drawString(340,640,'8,175.00')
c.save()
''', path, font)


def verify_output(source, output, face):
    native('''
import ctypes,sys,pypdfium2 as pdfium
from hashlib import sha256
from pathlib import Path
import pikepdf,reportlab
from pypdfium2 import raw
from PIL import ImageChops
from workpaper_engine.edit_copy_restore import restore_edit_copy
a=pdfium.PdfDocument(sys.argv[1]); b=pdfium.PdfDocument(sys.argv[2])
old=a[0].get_textpage().get_text_range(); new=b[0].get_textpage().get_text_range()
assert old.count('8,175.00')==2 and new.count('8,175.00')==1,(old,new)
assert new.count('8,275.00')==1 and 'January receipt' in new,new
before=a[0].render(scale=2).to_pil().convert('RGB')
after=b[0].render(scale=2).to_pil().convert('RGB')
assert before.size==after.size
w,h=before.size
for control in ((50,45,500,130),(50,180,160,225)):
    area=tuple(int(value/(612 if i%2==0 else 792)*(w if i%2==0 else h)) for i,value in enumerate(control))
    assert ImageChops.difference(before.crop(area),after.crop(area)).getbbox() is None,control
if sys.argv[3]=='Bitstream Vera Sans Bold Oblique':
    expected=sha256((Path(reportlab.__file__).parent/'fonts'/'VeraBI.ttf').read_bytes()).hexdigest()
    page=b[0]; textpage=page.get_textpage(); used=[]
    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT],max_depth=1):
        count=raw.FPDFTextObj_GetText(obj.raw,textpage.raw,None,0)
        chars=(ctypes.c_ushort*count)()
        assert raw.FPDFTextObj_GetText(obj.raw,textpage.raw,chars,count)==count
        text=bytes(chars).decode('utf-16-le').rstrip(chr(0))
        if text!='8,275.00': continue
        font=obj.get_font().raw; size=ctypes.c_size_t(0)
        assert raw.FPDFFont_GetFontData(font,None,0,ctypes.byref(size)) and size.value
        data=(ctypes.c_ubyte*size.value)(); copied=ctypes.c_size_t(0)
        assert raw.FPDFFont_GetFontData(font,data,size.value,ctypes.byref(copied))
        assert copied.value==size.value
        used.append(sha256(bytes(data)).hexdigest())
    assert used==[expected],used
restored=Path(sys.argv[2]).with_name(Path(sys.argv[2]).stem+'-restored.pdf')
restore_edit_copy({'path':sys.argv[2], 'expectedSha256':sha256(Path(sys.argv[2]).read_bytes()).hexdigest(),
                   'originalPath':sys.argv[1], 'output':str(restored)})
assert restored.read_bytes()==Path(sys.argv[1]).read_bytes()
''', source, output, face)


def touch_at(cdp, x, y):
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})


def exercise(page, source, output, touch, face):
    original_hash = digest(source)
    if touch:
        page.set_viewport_size({'width': 768, 'height': 1024})
        cdp = page.context.new_cdp_session(page)
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
        trigger = '.touch-edit-copy-trigger'
    else:
        cdp = None
        trigger = '.edit-copy-trigger'
    try:
        click_command(page, trigger)
        panel = page.locator('.edit-copy-workspace')
        panel.get_by_role('button', name='Choose a PDF…').click()
        panel.locator('.edit-copy-target-list').wait_for(timeout=30000)
        assert panel.locator('.edit-copy-target-list button strong').get_by_text('8,175.00', exact=True).count() == 0
        discovery = panel.get_by_role('checkbox', name='Show text runs that can be replaced using Bitstream Vera Sans')
        assert not discovery.is_checked()
        discovery.check()
        amounts = panel.locator('.edit-copy-target-list button strong').get_by_text('8,175.00', exact=True).locator('..')
        expect(amounts).to_have_count(2, timeout=30000)
        discovery.uncheck()
        expect(amounts).to_have_count(0, timeout=30000)
        assert panel.locator('.edit-copy-preview').count() == 0
        discovery.check()
        expect(amounts).to_have_count(2, timeout=30000)
        assert 'Font substitution available' in amounts.nth(1).inner_text()
        target_id = amounts.nth(1).get_attribute('data-target-id')
        assert target_id and target_id != amounts.nth(0).get_attribute('data-target-id')
        if touch:
            box = panel.locator(f'.edit-copy-target-box[data-target-id="{target_id}"]')
            box.scroll_into_view_if_needed()
            bounds = box.bounding_box()
            assert bounds
            touch_at(cdp, bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2)
            expect(amounts.nth(1)).to_have_attribute('aria-pressed', 'true')
        else:
            amounts.nth(1).click()
        choice = panel.get_by_role('region', name='Font substitution choice')
        assert 'Original font:' in choice.inner_text()
        assert face in choice.inner_text()
        assert panel.get_by_role('button', name='Remove text run').is_disabled()
        field = panel.locator('#edit-copy-replacement')
        field.fill('8,275.00')
        preview_button = panel.get_by_role('button', name='Preview edit')
        assert preview_button.is_disabled(), 'substitution was not explicitly chosen'
        use_font = panel.get_by_role('checkbox', name=f'Use {face} for this run')
        if touch:
            for control in (discovery.locator('..'), use_font.locator('..'), preview_button):
                box = control.bounding_box()
                assert box and box['height'] >= 44, box
        use_font.check()
        assert preview_button.is_enabled()
        preview_button.click()
        preview = panel.locator('.edit-copy-preview')
        preview.wait_for(timeout=30000)
        assert 'changes from' in preview.inner_text() and face in preview.inner_text()
        expect(preview.locator('img')).to_have_count(2)
        assert preview.locator('img').nth(0).get_attribute('src') != preview.locator('img').nth(1).get_attribute('src')
        expect(panel.get_by_role('button', name='Save edited copy…')).to_be_enabled()
        SHOTS.mkdir(parents=True, exist_ok=True)
        panel.screenshot(path=str(SHOTS / f'{source.stem}-{"touch" if touch else "desktop"}-preview.png'))
        # Even an ABA edit must require a fresh preview token.
        field.fill('8,276.00')
        field.fill('8,275.00')
        assert panel.locator('.edit-copy-preview').count() == 0
        if not touch:
            panel.get_by_role('button', name='Image', exact=True).click()
            assert panel.locator('.edit-copy-preview').count() == 0
            panel.get_by_role('button', name='Text', exact=True).click()
            discovery = panel.get_by_role('checkbox', name='Show text runs that can be replaced using Bitstream Vera Sans')
            assert not discovery.is_checked(), 'mode switch retained an unreviewed font choice'
            panel.get_by_role('button', name='Choose a different PDF…').click()
            assert panel.locator('.edit-copy-preview').count() == 0
            discovery = panel.get_by_role('checkbox', name='Show text runs that can be replaced using Bitstream Vera Sans')
            assert not discovery.is_checked(), 'source choice retained an unreviewed font choice'
            discovery.check()
            amounts = panel.locator('.edit-copy-target-list button strong').get_by_text('8,175.00', exact=True).locator('..')
            expect(amounts).to_have_count(2, timeout=30000)
            amounts.nth(1).click()
            panel.locator('#edit-copy-replacement').fill('8,275.00')
            panel.get_by_role('checkbox', name=f'Use {face} for this run').check()
        preview_button.click()
        panel.locator('.edit-copy-preview').wait_for(timeout=30000)
        panel.get_by_role('button', name='Save edited copy…').click()
        panel.get_by_text('Edited copy saved').wait_for(timeout=30000)
        assert output.is_file() and digest(source) == original_hash
        # Independent PDFium text/pixel checks keep the first duplicate and
        # colored control untouched while the selected February run changes.
        verify_output(source, output, face)
        panel.get_by_role('button', name='Done').click()
    finally:
        if cdp:
            cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
            cdp.detach()


def main():
    with hidden_test_directory('wpt-subset-font-') as root:
        for weight, face in [('Regular', 'Bitstream Vera Sans'), ('Bold', 'Bitstream Vera Sans Bold'),
                             ('Italic', 'Bitstream Vera Sans Oblique'),
                             ('BoldItalic', 'Bitstream Vera Sans Bold Oblique')]:
            source = root / f'subset-{weight}.pdf'
            make_source(source, weight)
            binder = root / f'open-binder-{weight}.pdf'
            shutil.copyfile(source, binder)
            binder_hash = digest(binder)
            for name, touch in (('desktop', False), ('touch', True)):
                output = root / f'{name}-{weight}-copy.pdf'
                with hidden_electron(APP, None, root / f'profile-{name}-{weight}', {
                    'WPT_DEV_OPEN': str(binder),
                    'WPT_DEV_EDIT_COPY_SOURCE': str(source),
                    'WPT_DEV_EDIT_COPY_SAVE': str(output)
                }) as page:
                    page.locator('.native-editor-trigger').wait_for(timeout=30000)
                    exercise(page, source, output, touch, face)
                assert digest(binder) == binder_hash, 'The open binder changed during separate-copy editing'
    print(f'PASS subset font substitution desktop/touch, screenshots {SHOTS}')


if __name__ == '__main__':
    main()
