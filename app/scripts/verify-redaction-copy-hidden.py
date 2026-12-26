"""Monitored hidden Electron redaction copy acceptance, desktop and emulated touch."""

import time
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import json
import subprocess

from PIL import Image
from lib.binder_toolbar import click_pdf_tool
from lib.hidden_cdp import hidden_electron, hidden_test_directory

APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE = REPO / 'engine'
PYTHON = ENGINE / '.venv/bin/python'
SHOTS = REPO / 'spike/out/redaction-copy'


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def native(code, *args):
    result = subprocess.run([str(PYTHON), '-c', code, *(str(arg) for arg in args)],
        text=True, capture_output=True, cwd=ENGINE, timeout=90)
    assert result.returncode == 0, result.stderr or result.stdout
    return result.stdout.strip()


def make_fixture(root):
    source, binder = root / 'source.pdf', root / 'binder.pdf'
    native('''
import sys,pikepdf
from reportlab.pdfgen.canvas import Canvas
source,binder=sys.argv[1:3]
c=Canvas(source,pagesize=(420,640),invariant=1)
for y in (430,170):
    c.setFillColorRGB(.1,.35,.8)
    c.rect(95,y,100,60,fill=1,stroke=0)
    c.setFillColorRGB(1,1,1)
    c.setFont('Helvetica-Bold',11)
    c.drawString(103,y+26,'8,175.00')
c.showPage()
c.setFillColorRGB(.1,.35,.8)
c.rect(95,170,100,60,fill=1,stroke=0)
c.setFillColorRGB(0,0,0)
c.drawString(50,500,'Second page remains visible')
c.save()
with pikepdf.open(source,allow_overwriting_input=True) as pdf:
    pdf.pages[0].obj.CropBox=[10,20,410,620]
    pdf.pages[0].obj.Rotate=90
    pdf.Root.PageLabels=pikepdf.Dictionary(Nums=pikepdf.Array([
        0,pikepdf.Dictionary(P=pikepdf.String('Rotated source')),
        1,pikepdf.Dictionary(P=pikepdf.String('Control'))]))
    pdf.save(source)
b=Canvas(binder,pagesize=(612,792),invariant=1)
b.drawString(70,700,'Separate open binder')
b.save()
''', source, binder)
    return source, binder


def image_from_dom(element):
    src = element.get_attribute('src')
    assert src.startswith('data:image/png;base64,')
    return Image.open(BytesIO(b64decode(src.split(',', 1)[1]))).convert('RGB')


def blue_boxes(image):
    """Find two identical large blue rectangles, independent of CropBox rotation."""
    samples = []
    for y in range(0, image.height, 3):
        for x in range(0, image.width, 3):
            r, g, b = image.getpixel((x, y))
            if r < 70 and 55 < g < 145 and b > 160:
                samples.append((x, y))
    assert samples, 'source has no visible blue ink'
    x_values, y_values = [sorted(set(p[axis] for p in samples)) for axis in (0, 1)]
    axis = 0 if max((b - a for a, b in zip(x_values, x_values[1:])), default=0) > 15 else 1
    values = x_values if axis == 0 else y_values
    gaps = [(b - a, a, b) for a, b in zip(values, values[1:])]
    gap, left, right = max(gaps)
    assert gap > 15, ('colored copies overlap', gap)
    groups = [[p for p in samples if p[axis] <= left], [p for p in samples if p[axis] >= right]]
    boxes = []
    for group in groups:
        assert len(group) > 100, len(group)
        boxes.append((min(x for x, _ in group), min(y for _, y in group),
                      max(x for x, _ in group), max(y for _, y in group)))
    return boxes


def selected_box_rect(box, image):
    x0, y0, x1, y1 = box
    pad = 12
    return [(x0 - pad) / image.width, (y0 - pad) / image.height,
            (x1 + pad) / image.width, (y1 + pad) / image.height]


def inspect_preview(before, after, selected, untouched):
    assert before.size == after.size
    sx = (selected[0] + selected[2]) // 2
    sy = (selected[1] + selected[3]) // 2
    ux = (untouched[0] + untouched[2]) // 2
    uy = (untouched[1] + untouched[3]) // 2
    assert before.getpixel((sx, sy))[2] > 150, before.getpixel((sx, sy))
    assert after.getpixel((sx, sy)) == (0, 0, 0), after.getpixel((sx, sy))
    assert before.getpixel((ux, uy)) == after.getpixel((ux, uy)), 'outside repeat changed'
    return sx, sy, ux, uy


def inspect_output(output, before, selected, untouched):
    values = json.loads(native('''
import sys,json,pikepdf,pypdfium2 as pdfium
from PIL import Image
path=sys.argv[1]
with pikepdf.open(path) as pdf:
    assert len(pdf.pages)==2
    assert not hasattr(pdf.Root,'Metadata')
    assert not hasattr(pdf.Root,'PageLabels')
    assert not hasattr(pdf.Root,'Outlines')
    assert all(not hasattr(page.obj,'Annots') for page in pdf.pages)
    assert all(len(page.Resources.XObject)==1 for page in pdf.pages)
    assert all(not hasattr(page.Resources,'Font') for page in pdf.pages)
doc=pdfium.PdfDocument(path)
print(json.dumps({'text':[doc[i].get_textpage().get_text_range() for i in range(len(doc))],
                  'size':list(doc[0].render(scale=2,rotation=0).to_pil().size)}))
''', output))
    assert values['text'] == ['', ''], values
    # Saved image is exact mask source; the person-facing before/after crop already
    # checks the repeated outside-region ink. A fresh PDFium read checks publication.
    rendered = json.loads(native('''
import sys,json,pypdfium2 as pdfium
d=pdfium.PdfDocument(sys.argv[1]); im=d[0].render(scale=2).to_pil().convert('RGB')
points=json.loads(sys.argv[2]); print(json.dumps([im.getpixel(tuple(p)) for p in points]))
''', output, json.dumps([[int((selected[0]+selected[2])/2), int((selected[1]+selected[3])/2)],
                         [int((untouched[0]+untouched[2])/2), int((untouched[1]+untouched[3])/2)]])))
    assert rendered[0] == [0, 0, 0], rendered
    assert rendered[1][2] > 150, rendered


def open_panel(page, binder_open):
    if binder_open:
        page.locator('.pdf-tools-trigger').wait_for(timeout=30000)
        click_pdf_tool(page, '.redaction-copy-trigger')
    else:
        trigger = page.locator('.redaction-copy-empty-trigger')
        trigger.wait_for(timeout=30000)
        trigger.click()
    panel = page.locator('.redaction-workspace')
    panel.wait_for(timeout=30000)
    panel.get_by_role('button', name='Choose source PDF…').click()
    surface = panel.locator('.redaction-surface')
    surface.wait_for(timeout=30000)
    assert 'Rotated source' in panel.get_by_role('combobox').inner_text()
    assert image_from_dom(surface.locator('img')).size == (1200, 800)
    return panel, surface


def touch_drag(page, x0, y0, x1, y1):
    cdp = page.context.new_cdp_session(page)
    try:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
        for kind, x, y in [('touchStart', x0, y0), ('touchMove', x1, y1), ('touchEnd', x1, y1)]:
            cdp.send('Input.dispatchTouchEvent', {'type': kind, 'touchPoints': [] if kind == 'touchEnd'
                else [{'x': x, 'y': y, 'radiusX': 5, 'radiusY': 5, 'force': 1}]})
    finally:
        cdp.detach()


def draw_box(page, surface, rect, touch):
    box = surface.bounding_box()
    assert box and box['width'] > 0 and box['height'] > 0
    x0, y0 = box['x'] + rect[0] * box['width'], box['y'] + rect[1] * box['height']
    x1, y1 = box['x'] + rect[2] * box['width'], box['y'] + rect[3] * box['height']
    if touch:
        touch_drag(page, x0, y0, x1, y1)
    else:
        page.mouse.move(x0, y0)
        page.mouse.down()
        page.mouse.move(x1, y1, steps=8)
        page.mouse.up()


def flow(page, source, binder, output, touch):
    if touch:
        page.set_viewport_size({'width': 768, 'height': 1024})
    original_hash = digest(source)
    binder_hash = digest(binder)
    panel, surface = open_panel(page, not touch)
    before = image_from_dom(surface.locator('img'))
    surface.click(position={'x': 11, 'y': 13})
    assert panel.get_by_role('button', name='Preview redacted copy').is_disabled()
    assert panel.locator('.redaction-rectangle').count() == 0
    boxes = blue_boxes(before)
    selected, untouched = boxes[0], boxes[1]
    rect = selected_box_rect(selected, before)
    draw_box(page, surface, rect, touch)
    edges = panel.locator('.redaction-edges input')
    assert edges.count() == 4
    assert all(float(edges.nth(i).input_value()) >= 0 for i in range(4))
    if touch:
        # The fields remain an accessible, precise alternative to a gesture.
        for field, value in zip(edges.all(), [str(round(v * 100, 3)) for v in rect]):
            field.fill(value)
            field.press('Tab')
        for control in panel.locator('button:visible, input:visible, select:visible').all():
            box = control.bounding_box()
            assert box and box['height'] >= 44, (control.get_attribute('aria-label'), box)
    assert panel.locator('.redaction-rectangle').count() == 1
    panel.get_by_role('button', name='Preview redacted copy').click()
    result = panel.get_by_role('region', name='Redaction preview')
    result.wait_for(timeout=30000)
    after = image_from_dom(result.locator('img'))
    inspect_preview(before, after, selected, untouched)
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / ('touch-preview.png' if touch else 'desktop-preview.png')))
    surface.screenshot(path=str(SHOTS / ('touch-original-page.png' if touch else 'desktop-original-page.png')))
    result.screenshot(path=str(SHOTS / ('touch-redacted-page.png' if touch else 'desktop-redacted-page.png')))
    result.get_by_role('button', name='Save image-only redacted PDF…').click()
    panel.get_by_text('Saved redacted copy to', exact=False).wait_for(timeout=60000)
    assert output.exists()
    assert digest(source) == original_hash and digest(binder) == binder_hash
    inspect_output(output, before, selected, untouched)
    panel.get_by_role('button', name='Close').click()
    panel.wait_for(state='hidden')


def close_unsaved(page, panel):
    """Escape asks before dropping a marked area; a second Escape keeps it."""
    ask = panel.get_by_role('alertdialog', name='Unsaved work')
    page.keyboard.press('Escape')
    ask.wait_for(timeout=10000)
    assert '1 marked area is not saved in a redacted copy yet.' in ask.inner_text()
    # Keys only, with nothing read from the page in between: reading it counts as a
    # click to the browser, and hides a dialog that closes itself on a later Escape.
    for _ in range(5):
        page.keyboard.press('Escape')
        time.sleep(.15)
    assert page.locator('.redaction-dialog').evaluate('node => node.open'), 'Escape closed the window by itself'
    assert ask.count() == 0 and panel.is_visible(), 'Escape did not put the question away'
    page.keyboard.press('Escape')
    ask.wait_for(timeout=10000)
    assert '1 marked area is not saved' in ask.inner_text(), 'the marked area was lost'
    ask.get_by_role('button', name='Close without saving').click()
    panel.wait_for(state='hidden')


def stale_and_cancel(page, source, output):
    panel, surface = open_panel(page, False)
    before = image_from_dom(surface.locator('img'))
    rect = selected_box_rect(blue_boxes(before)[0], before)
    draw_box(page, surface, rect, False)
    panel.get_by_role('button', name='Preview redacted copy').click()
    panel.get_by_role('region', name='Redaction preview').wait_for(timeout=30000)
    with source.open('ab') as stream:
        stream.write(b'\n% source changed after review\n')
    panel.get_by_role('button', name='Save image-only redacted PDF…').click()
    panel.get_by_text('changed', exact=False).wait_for(timeout=30000)
    assert not output.exists()
    close_unsaved(page, panel)
    assert not output.exists()


def cancel_before_save(page, output):
    panel, surface = open_panel(page, False)
    original = image_from_dom(surface.locator('img'))
    draw_box(page, surface, selected_box_rect(blue_boxes(original)[0], original), False)
    panel.get_by_role('button', name='Preview redacted copy').click()
    panel.get_by_role('region', name='Redaction preview').wait_for(timeout=30000)
    close_unsaved(page, panel)
    assert not output.exists(), 'closing a preview published an output'


def main():
    with hidden_test_directory('wpt-redaction-copy-') as root:
        source, binder = make_fixture(root)
        for touch, name in ((False, 'desktop'), (True, 'touch')):
            output = root / f'redacted-{name}.pdf'
            with hidden_electron(APP, None, root / f'profile-{name}', {
                **({'WPT_DEV_OPEN': str(binder)} if not touch else {}),
                'WPT_DEV_REDACTION_SOURCE': str(source), 'WPT_DEV_REDACTION_SAVE': str(output)
            }) as page:
                flow(page, source, binder, output, touch)
        stale = root / 'stale.pdf'
        stale.write_bytes(source.read_bytes())
        with hidden_electron(APP, None, root / 'profile-stale', {
            'WPT_DEV_REDACTION_SOURCE': str(stale),
            'WPT_DEV_REDACTION_SAVE': str(root / 'stale-refused.pdf')
        }) as page:
            stale_and_cancel(page, stale, root / 'stale-refused.pdf')
        with hidden_electron(APP, None, root / 'profile-cancel', {
            'WPT_DEV_REDACTION_SOURCE': str(source),
            'WPT_DEV_REDACTION_SAVE': str(root / 'cancel-refused.pdf')
        }) as page:
            cancel_before_save(page, root / 'cancel-refused.pdf')
    print(f'PASS redaction desktop drag/touch fields/rotated CropBox/stale/cancel; screenshots {SHOTS}')


if __name__ == '__main__':
    main()
