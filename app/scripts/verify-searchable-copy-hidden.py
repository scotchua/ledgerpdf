"""Background-only desktop/touch searchable-copy acceptance on synthetic pages."""

from hashlib import sha256
from pathlib import Path
import shutil
import subprocess

from lib.binder_toolbar import focus_pdf_tool
from lib.hidden_cdp import hidden_electron, hidden_test_directory

APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE = REPO / 'engine'
PYTHON = ENGINE / '.venv/bin/python'
SHOTS = REPO / 'spike/out/searchable-copy'


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def make_fixture(root):
    code = '''
import sys,pikepdf
from PIL import Image,ImageDraw,ImageFont
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from workpaper_engine.page_labels import write_page_labels
source,binder=sys.argv[1:3]
image=Image.new('RGB',(1400,1800),'white')
font=ImageFont.truetype('/System/Library/Fonts/Supplemental/Arial.ttf',58)
draw=ImageDraw.Draw(image)
draw.text((120,180),'February receipt 8,175.00',font=font,fill='black')
draw.text((120,360),'January invoice 4,250.00',font=font,fill='black')
c=Canvas(source,pagesize=(612,792),invariant=1)
c.drawImage(ImageReader(image),0,0,612,792)
c.showPage()
c.drawImage(ImageReader(Image.new('RGB',(1400,1800),(235,245,251))),0,0,612,792)
c.showPage()
c.save()
with pikepdf.open(source,allow_overwriting_input=True) as pdf:
    write_page_labels(pdf,['SCAN-α','Control'])
    pdf.save(source)
b=Canvas(binder,pagesize=(612,792),invariant=1)
b.drawString(72,700,'Open binder remains unchanged')
b.save()
'''
    source, binder = root / 'scan.pdf', root / 'binder.pdf'
    result = subprocess.run([str(PYTHON), '-c', code, str(source), str(binder)],
                            cwd=ENGINE, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr or result.stdout
    return source, binder


def inspect_output(source, output):
    code = '''
import sys,pikepdf,pypdfium2 as pdfium
from workpaper_engine.searchable_copy import MARKER
with pikepdf.open(sys.argv[1]) as old,pikepdf.open(sys.argv[2]) as new:
    assert len(new.pages)==len(old.pages)==2
    assert MARKER in new.pages[0].obj and MARKER not in new.pages[1].obj
    assert new.pages[1].Contents.read_bytes()==old.pages[1].Contents.read_bytes()
with pdfium.PdfDocument(sys.argv[2]) as pdf:
    assert '8,175.00' in pdf[0].get_textpage().get_text_range()
print('output verified')
'''
    result = subprocess.run([str(PYTHON), '-c', code, str(source), str(output)],
                            cwd=ENGINE, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr or result.stdout


def open_searchable(page, touch, backend='automatic'):
    if touch:
        page.set_viewport_size({'width': 768, 'height': 1024})
        page.get_by_role('button', name='Tools', exact=True).click()
        page.locator('.touch-searchable-copy-menu').click()
    else:
        focus_pdf_tool(page, '.searchable-copy-trigger')
        page.keyboard.press('Enter')
    panel = page.locator('.extract-pages-workspace')
    panel.wait_for(timeout=30000)
    assert panel.get_by_role('button', name='Make searchable copy').get_attribute('aria-pressed') == 'true'
    panel.get_by_role('button', name='Choose a PDF…').click()
    selector = panel.get_by_role('combobox', name='Physical scanned page')
    selector.wait_for(timeout=30000)
    assert 'SCAN-α' in selector.inner_text()
    panel.get_by_role('combobox', name='On-device recognition').select_option(backend)
    assert 'not verified evidence' in panel.inner_text().lower()
    return panel


def preview(page, panel, touch, log_path):
    panel.get_by_role('button', name='Preview searchable page').click()
    region = panel.get_by_role('region', name='Searchable page preview')
    panel.locator('.searchable-copy-preview, .extract-pages-error').first.wait_for(timeout=90000)
    if panel.locator('.extract-pages-error').count():
        log = log_path.read_text(errors='replace')[-3000:] if log_path.exists() else '(no Electron log)'
        raise AssertionError(panel.inner_text() + '\nElectron tail:\n' + log)
    region.wait_for(timeout=30000)
    assert 'Original label: SCAN-α' in region.inner_text()
    assert 'confidence floor' in region.inner_text()
    amount = region.get_by_role('listitem').filter(has_text='8,175.00').get_by_role('button')
    amount.wait_for(timeout=30000)
    amount.click()
    box = region.locator('.searchable-copy-word-box')
    assert box.count() == 1
    image = region.locator('.searchable-copy-image-stage img')
    assert image.evaluate('node => node.complete && node.naturalWidth > 0')
    assert region.locator('img').count() == 2
    left = float(box.evaluate("node => parseFloat(node.style.left)"))
    assert 0 < left < 100
    if touch:
        for control in panel.locator('button:visible, select:visible').all():
            bounds = control.bounding_box()
            assert bounds and bounds['height'] >= 44, (control.get_attribute('aria-label'), bounds)
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / ('touch-preview.png' if touch else 'desktop-preview.png')))
    return region


def check_flow(page, source, binder, output, touch, backend='automatic'):
    source_sha, binder_sha = digest(source), digest(binder)
    panel = open_searchable(page, touch, backend)
    region = preview(page, panel, touch, source.parent / 'electron.log')
    region.get_by_role('button', name='Save searchable PDF…').click()
    panel.get_by_text('Searchable PDF saved').wait_for(timeout=90000)
    assert output.exists() and digest(source) == source_sha and digest(binder) == binder_sha
    inspect_output(source, output)
    panel.get_by_role('button', name='Done').click()
    assert not page.locator('.app').evaluate('node => node.inert')


def check_stale(page, source, output):
    panel = open_searchable(page, False, 'tesseract')
    region = preview(page, panel, False, source.parent / 'electron.log')
    with source.open('ab') as stream:
        stream.write(b'\n% changed after OCR preview\n')
    region.get_by_role('button', name='Save searchable PDF…').click()
    panel.locator('.extract-pages-error').wait_for(timeout=30000)
    assert 'changed' in panel.locator('.extract-pages-error').inner_text().lower()
    assert not output.exists()


def main():
    with hidden_test_directory('wpt-searchable-copy-') as root:
        source, binder = make_fixture(root)
        SHOTS.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, SHOTS / 'fixture-scan.pdf')
        for touch, name in ((False, 'desktop'), (True, 'touch')):
            output = root / f'searchable-{name}.pdf'
            with hidden_electron(APP, None, root / f'profile-{name}', {
                'WPT_DEV_OPEN': str(binder), 'WPT_DEV_SEARCHABLE_SOURCE': str(source),
                'WPT_DEV_SEARCHABLE_SAVE': str(output)
            }) as page:
                check_flow(page, source, binder, output, touch,
                           'tesseract' if touch else 'automatic')
        stale_source = root / 'stale.pdf'
        stale_source.write_bytes(source.read_bytes())
        stale_output = root / 'stale-refused.pdf'
        with hidden_electron(APP, None, root / 'profile-stale', {
            'WPT_DEV_OPEN': str(binder), 'WPT_DEV_SEARCHABLE_SOURCE': str(stale_source),
            'WPT_DEV_SEARCHABLE_SAVE': str(stale_output)
        }) as page:
            check_stale(page, stale_source, stale_output)
    print(f'PASS searchable copy desktop/touch/stale; screenshots {SHOTS}')


if __name__ == '__main__':
    main()
