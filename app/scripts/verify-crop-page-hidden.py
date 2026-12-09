"""Background-only desktop/touch crop-copy acceptance; no visible window."""

from hashlib import sha256
from pathlib import Path
import subprocess

from lib.binder_toolbar import click_pdf_tool, focus_pdf_tool
from lib.hidden_cdp import hidden_electron, hidden_test_directory

APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE = REPO / 'engine'
PYTHON = ENGINE / '.venv/bin/python'
SHOTS = REPO / 'spike/out/crop-page'


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def make_fixture(root):
    code = '''
import sys,os,pikepdf
from reportlab.pdfgen.canvas import Canvas
source,binder=sys.argv[1:3]
c=Canvas(source,pagesize=(420,640),invariant=1)
for index,title in enumerate(('Crop this page','Unchanged control'),1):
    c.setFont('Helvetica',18)
    c.drawString(70,500,title)
    c.setFillColorRGB(.2,.42,.7)
    c.rect(70,150,100,75,fill=1,stroke=0)
    c.showPage()
c.save()
with pikepdf.open(source,allow_overwriting_input=True) as pdf:
    page=pdf.pages[0]
    page.obj.CropBox=[10,20,410,620]
    page.obj.Rotate=90
    pdf.Root.PageLabels=pikepdf.Dictionary(Nums=pikepdf.Array([
        0,pikepdf.Dictionary(P=pikepdf.String('Workpaper')),
        1,pikepdf.Dictionary(P=pikepdf.String('Control'))
    ]))
    pdf.save(source)
b=Canvas(binder,pagesize=(612,792),invariant=1)
b.drawString(72,700,'Open binder is separate')
b.save()
'''
    source, binder = root / 'source.pdf', root / 'binder.pdf'
    result = subprocess.run([str(PYTHON), '-c', code, str(source), str(binder)],
        text=True, capture_output=True, cwd=ENGINE, timeout=30)
    assert result.returncode == 0, result.stderr or result.stdout
    return source, binder


def inspect_output(source, output):
    code = '''
import pikepdf,sys,json
with pikepdf.open(sys.argv[1]) as original,pikepdf.open(sys.argv[2]) as copied:
    print(json.dumps({'count':len(copied.pages),
      'crop':[float(value) for value in copied.pages[0].CropBox],
      'rotation':int(copied.pages[0].Rotate),
      'control_same':copied.pages[1].Contents.read_bytes()==original.pages[1].Contents.read_bytes(),
      'first_same':copied.pages[0].Contents.read_bytes()==original.pages[0].Contents.read_bytes()}))
'''
    result = subprocess.run([str(PYTHON), '-c', code, str(source), str(output)],
        text=True, capture_output=True, cwd=ENGINE, timeout=30)
    assert result.returncode == 0, result.stderr or result.stdout
    import json
    data = json.loads(result.stdout)
    assert data == {'count': 2, 'crop': [30, 70, 370, 608], 'rotation': 90,
                    'control_same': True, 'first_same': True}, data


def open_crop(page, touch):
    if touch:
        page.set_viewport_size({'width': 768, 'height': 1024})
        page.get_by_role('button', name='Tools', exact=True).click()
        page.locator('.touch-extract-pages-menu').click()
    else:
        focus_pdf_tool(page, '.extract-pages-trigger')
        page.keyboard.press('Enter')
    panel = page.locator('.extract-pages-workspace')
    panel.wait_for(timeout=30000)
    assert page.locator('.app').evaluate('node => node.inert')
    panel.get_by_role('button', name='Crop a page').click()
    panel.get_by_role('button', name='Choose a PDF…').click()
    panel.get_by_role('combobox', name='Physical page to crop').wait_for(timeout=30000)
    panel.get_by_text('Visible size 600 × 400 pt').wait_for(timeout=30000)
    assert 'Workpaper' in panel.get_by_role('combobox', name='Physical page to crop').inner_text()
    return panel


def fill_crop(panel):
    for edge, value in {'left': '50', 'top': '20', 'right': '12', 'bottom': '40'}.items():
        panel.get_by_role('textbox', name=f'{edge} crop margin in points').fill(value)
    assert 'not redaction' in panel.inner_text().lower()
    panel.get_by_role('button', name='Preview cropped page').click()
    preview = panel.get_by_role('region', name='Crop preview')
    preview.wait_for(timeout=30000)
    images = panel.locator('.extract-pages-crop-images img')
    assert images.count() == 2
    assert all(image.evaluate('node => node.complete && node.naturalWidth > 0') for image in images.all())
    assert '538 × 340 pt' in panel.inner_text()
    return preview


def check_flow(page, source, binder, output, touch=False):
    source_hash, binder_hash = digest(source), digest(binder)
    panel = open_crop(page, touch)
    one = panel.get_by_role('textbox', name='left crop margin in points')
    one.fill('0.0001')
    assert panel.get_by_role('button', name='Preview cropped page').is_disabled()
    one.fill('50')
    preview = fill_crop(panel)
    if touch:
        for control in panel.locator('button:visible, input:visible, select:visible').all():
            box = control.bounding_box()
            assert box and box['height'] >= 44, (control.get_attribute('aria-label'), box)
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / ('touch-preview.png' if touch else 'desktop-preview.png')))
    preview.get_by_role('button', name='Save cropped PDF…').click()
    panel.get_by_text('Cropped PDF saved').wait_for(timeout=30000)
    assert output.exists() and digest(source) == source_hash and digest(binder) == binder_hash
    inspect_output(source, output)
    panel.get_by_role('button', name='Done').click()
    assert not page.locator('.app').evaluate('node => node.inert')


def check_stale(page, source, output):
    panel = open_crop(page, False)
    preview = fill_crop(panel)
    with source.open('ab') as stream:
        stream.write(b'\n% changed after crop preview\n')
    preview.get_by_role('button', name='Save cropped PDF…').click()
    panel.locator('.extract-pages-error').wait_for(timeout=30000)
    assert 'changed' in panel.locator('.extract-pages-error').inner_text().lower()
    assert not output.exists()
    page.keyboard.press('Escape')
    panel.wait_for(state='hidden')


def check_retry_and_focus(page):
    click_pdf_tool(page, '.extract-pages-trigger')
    panel = page.locator('.extract-pages-workspace')
    panel.wait_for(timeout=30000)
    panel.get_by_role('button', name='Crop a page').click()
    panel.get_by_role('button', name='Choose a PDF…').click()
    selector = panel.get_by_role('combobox', name='Physical page to crop')
    selector.wait_for(timeout=30000)
    retry = panel.get_by_role('button', name='Retry reading physical page 1')
    retry.wait_for(timeout=30000)
    assert 'could not be read' in panel.get_by_role('alert').inner_text().lower()
    retry.click()
    panel.get_by_text('Visible size 600 × 400 pt').wait_for(timeout=30000)
    assert retry.count() == 0
    # The physical-page selector must be part of the modal's actual Tab cycle.
    panel.get_by_role('button', name='Close Extract or crop pages').focus()
    visited = []
    for _ in range(20):
        page.keyboard.press('Tab')
        visited.append(page.evaluate('''() => {
          const el = document.activeElement;
          return { inside: !!el?.closest?.('.extract-pages-workspace'),
            label: el?.getAttribute('aria-label') || el?.textContent?.trim() || '' };
        }'''))
    assert all(item['inside'] for item in visited), visited
    assert any(item['label'] == 'Physical page to crop' for item in visited), visited
    selector.focus()
    page.keyboard.press('Shift+Tab')
    assert page.evaluate("document.activeElement?.textContent?.includes('Choose another PDF')")
    page.keyboard.press('Escape')
    panel.wait_for(state='hidden')


def main():
    with hidden_test_directory('wpt-crop-page-') as root:
        source, binder = make_fixture(root)
        for touch, name in ((False, 'desktop'), (True, 'touch')):
            output = root / f'cropped-{name}.pdf'
            with hidden_electron(APP, None, root / f'profile-{name}', {
                'WPT_DEV_OPEN': str(binder), 'WPT_DEV_CROP_SOURCE': str(source),
                'WPT_DEV_CROP_SAVE': str(output)
            }) as page:
                check_flow(page, source, binder, output, touch)
        stale = root / 'stale.pdf'
        stale.write_bytes(source.read_bytes())
        with hidden_electron(APP, None, root / 'profile-stale', {
            'WPT_DEV_OPEN': str(binder), 'WPT_DEV_CROP_SOURCE': str(stale),
            'WPT_DEV_CROP_SAVE': str(root / 'stale-refused.pdf')
        }) as page:
            check_stale(page, stale, root / 'stale-refused.pdf')
        with hidden_electron(APP, None, root / 'profile-retry', {
            'WPT_DEV_OPEN': str(binder), 'WPT_DEV_CROP_SOURCE': str(source),
            'WPT_DEV_CROP_INFO_FAIL_ONCE': '1'
        }) as page:
            check_retry_and_focus(page)
    print(f'PASS crop page desktop/touch/rotated geometry/stale source/retry/focus; screenshots {SHOTS}')


if __name__ == '__main__':
    main()
