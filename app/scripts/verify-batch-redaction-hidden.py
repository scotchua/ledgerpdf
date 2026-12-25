"""Hidden desktop/touch acceptance for reviewed multi-area redaction copies."""

import time
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import json
import subprocess

from PIL import Image
from playwright.sync_api import expect
from lib.binder_toolbar import click_pdf_tool
from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE = REPO / 'engine'
PYTHON = ENGINE / '.venv/bin/python'
SHOTS = REPO / 'spike/out/batch-redaction'


def native(code, *args):
    result = subprocess.run([str(PYTHON), '-c', code, *(str(arg) for arg in args)],
        text=True, capture_output=True, cwd=ENGINE, timeout=90)
    assert result.returncode == 0, result.stderr or result.stdout
    return result.stdout.strip()


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def fixture(root):
    source, binder = root / 'areas.pdf', root / 'open-binder.pdf'
    native('''
import sys,pikepdf
from reportlab.pdfgen.canvas import Canvas
source,binder=sys.argv[1:3]
c=Canvas(source,pagesize=(420,640),invariant=1)
c.setFillColorRGB(.08,.34,.78)
for y in (430,170): c.rect(95,y,100,60,fill=1,stroke=0)
c.setFillColorRGB(.82,.12,.15); c.rect(280,85,65,48,fill=1,stroke=0)
c.showPage()
c.setFillColorRGB(.08,.34,.78); c.rect(95,170,100,60,fill=1,stroke=0)
c.setFillColorRGB(.82,.12,.15); c.rect(280,400,65,48,fill=1,stroke=0)
c.showPage()
c.setFillColorRGB(.82,.12,.15); c.rect(180,280,65,48,fill=1,stroke=0)
c.showPage(); c.save()
with pikepdf.open(source,allow_overwriting_input=True) as pdf:
    pdf.pages[0].obj.CropBox=[10,20,410,620]
    pdf.pages[0].obj.Rotate=90
    pdf.Root.PageLabels=pikepdf.Dictionary(Nums=pikepdf.Array([
        0,pikepdf.Dictionary(P=pikepdf.String('Rotated original')),
        1,pikepdf.Dictionary(P=pikepdf.String('Second original')),
        2,pikepdf.Dictionary(P=pikepdf.String('Unchanged control'))]))
    pdf.save(source,deterministic_id=True)
b=Canvas(binder,pagesize=(612,792),invariant=1)
b.drawString(70,700,'Separate open binder'); b.save()
''', source, binder)
    return source, binder


def image(element):
    src = element.get_attribute('src')
    assert src.startswith('data:image/png;base64,'), src[:60]
    return Image.open(BytesIO(b64decode(src.split(',', 1)[1]))).convert('RGB')


def color_boxes(picture, color):
    points = []
    for y in range(0, picture.height, 3):
        for x in range(0, picture.width, 3):
            r, g, b = picture.getpixel((x, y))
            if color == 'blue' and r < 70 and 50 < g < 145 and b > 145:
                points.append((x, y))
            if color == 'red' and r > 145 and g < 90 and b < 100:
                points.append((x, y))
    assert len(points) > 80, (color, len(points))
    if color == 'red':
        return [(min(x for x, _ in points), min(y for _, y in points),
                 max(x for x, _ in points), max(y for _, y in points))]
    # The two page-one blue rectangles are separated along the rotated x axis.
    xs = sorted({x for x, _ in points})
    gaps = [(b - a, a, b) for a, b in zip(xs, xs[1:])]
    gap, left, right = max(gaps, default=(0, 0, 0))
    groups = ([p for p in points if p[0] <= left], [p for p in points if p[0] >= right]) if gap > 15 else [points]
    return [(min(x for x, _ in group), min(y for _, y in group),
             max(x for x, _ in group), max(y for _, y in group)) for group in groups]


def rect_for(box, picture):
    x0, y0, x1, y1 = box
    pad = 8
    return [(x0 - pad) / picture.width, (y0 - pad) / picture.height,
            (x1 + pad) / picture.width, (y1 + pad) / picture.height]


def center(box):
    return ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)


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
    panel.locator('.redaction-surface img').wait_for(timeout=30000)
    panel.get_by_role('button', name='Add more areas or pages…').click()
    panel.get_by_role('region', name='Batch redaction plan').wait_for(timeout=30000)
    return panel


def fill_rect(panel, rect):
    edges = panel.locator('.redaction-edges input')
    assert edges.count() == 4
    for field, value in zip(edges.all(), rect):
        field.fill(f'{value * 100:.3f}')
    assert panel.locator('.redaction-rectangle--draft').count() == 1


def drag_rect(page, panel, rect):
    box = panel.locator('.redaction-surface').bounding_box()
    assert box
    x0, y0 = box['x'] + rect[0] * box['width'], box['y'] + rect[1] * box['height']
    x1, y1 = box['x'] + rect[2] * box['width'], box['y'] + rect[3] * box['height']
    page.mouse.move(x0, y0)
    page.mouse.down()
    page.mouse.move(x1, y1, steps=8)
    page.mouse.up()
    assert panel.locator('.redaction-rectangle--draft').count() == 1


def add_area(panel):
    panel.get_by_role('button', name='Add this area to batch').click()
    panel.get_by_text('An unadded draft is pending.', exact=False).wait_for(state='hidden', timeout=30000)


def page_preview(panel, number):
    panel.get_by_role('button', name=f'Preview redacted physical page {number}').click()
    result = panel.get_by_role('region', name='Batch redaction preview')
    result.wait_for(timeout=30000)
    after = result.locator('figure').nth(1).locator('img')
    after.wait_for(timeout=30000)
    expect(result.get_by_role('button', name='Mark this page reviewed')).to_be_enabled(timeout=30000)
    return result, image(after)


def mark_reviewed(result):
    result.get_by_role('button', name='Mark this page reviewed').click()
    result.get_by_role('button', name='Page reviewed').wait_for(timeout=30000)


def verify_result(output, source, page_zero_masks, page_one_mask, controls):
    data = json.loads(native('''
import sys,json,pikepdf,pypdfium2 as pdfium
path=sys.argv[1]
with pikepdf.open(path) as pdf:
    assert len(pdf.pages)==3
    assert not hasattr(pdf.Root,'Metadata') and not hasattr(pdf.Root,'PageLabels')
    for page in pdf.pages:
        assert not hasattr(page.obj,'Annots')
        assert len(page.Resources.XObject)==1 and not hasattr(page.Resources,'Font')
d=pdfium.PdfDocument(path)
print(json.dumps({'text':[d[i].get_textpage().get_text_range() for i in range(3)]}))
''', output))
    assert data['text'] == ['', '', ''], data
    native('''
import sys,pypdfium2 as pdfium
from PIL import ImageChops
source,out=sys.argv[1:3]
a=pdfium.PdfDocument(source); b=pdfium.PdfDocument(out)
old=a[2].render(scale=2).to_pil().convert('RGB')
new=b[2].render(scale=2).to_pil().convert('RGB')
assert old.size==new.size and ImageChops.difference(old,new).getbbox() is None
''', source, output)
    # The saved PDF must contain the reviewed black pixels while red controls survive.
    pixels = json.loads(native('''
import sys,json,pypdfium2 as pdfium
d=pdfium.PdfDocument(sys.argv[1]); points=json.loads(sys.argv[2])
print(json.dumps([[d[p].render(scale=2).to_pil().convert('RGB').getpixel((x,y))
                   for x,y in locations] for p,locations in enumerate(points)]))
''', output, json.dumps([page_zero_masks + [controls[0]], [page_one_mask, controls[1]]])))
    assert all(pixel == [0, 0, 0] for pixel in pixels[0][:2]), pixels
    assert pixels[1][0] == [0, 0, 0], pixels
    assert pixels[0][-1][0] > 140 and pixels[1][-1][0] > 140, pixels


def flow(page, source, binder, output, touch):
    page.set_viewport_size({'width': 768 if touch else 1280, 'height': 1024 if touch else 800})
    touch_session = None
    if touch:
        touch_session = page.context.new_cdp_session(page)
        touch_session.send('Emulation.setTouchEmulationEnabled',
                           {'enabled': True, 'maxTouchPoints': 1})
        assert page.evaluate("matchMedia('(pointer: coarse)').matches"), 'touch emulation did not set coarse pointer'
    source_hash, binder_hash = digest(source), digest(binder)
    panel = open_panel(page, not touch)
    first_image = image(panel.locator('.redaction-surface img'))
    assert first_image.size == (1200, 800)
    blues = color_boxes(first_image, 'blue')
    assert len(blues) == 2
    first, second = [rect_for(box, first_image) for box in blues]
    if touch: fill_rect(panel, first)
    else: drag_rect(page, panel, first)
    add_area(panel)
    fill_rect(panel, second)
    add_area(panel)
    assert panel.locator('.redaction-mask-list li').count() == 2
    expect(panel.get_by_role('button', name='Clear this page’s draft and masks')).to_be_enabled(timeout=30000)
    assert 'Rotated original' in panel.locator('.redaction-mask-list').inner_text()
    result, after = page_preview(panel, 1)
    for box in blues: assert after.getpixel(center(box)) == (0, 0, 0)
    red0 = center(color_boxes(first_image, 'red')[0])
    assert first_image.getpixel(red0) == after.getpixel(red0)
    mark_reviewed(result)
    assert '1 of 1' in panel.locator('.redaction-batch-save').inner_text()

    panel.get_by_role('combobox', name='Physical page').select_option('1')
    panel.locator('.redaction-surface img').wait_for(timeout=30000)
    second_image = image(panel.locator('.redaction-surface img'))
    assert 'Second original' in panel.get_by_role('combobox', name='Physical page').inner_text()
    panel.locator('.redaction-edges input').first.fill('12')
    panel.get_by_role('combobox', name='Physical page').select_option('0')
    panel.get_by_role('button', name='Go to draft on page 2').wait_for(timeout=30000)
    assert 'physical page 2' in panel.locator('.redaction-pending-drafts').inner_text().lower()
    assert panel.get_by_role('button', name='Preview redacted physical page 1').is_disabled()
    panel.get_by_role('button', name='Go to draft on page 2').click()
    panel.locator('.redaction-surface img').wait_for(timeout=30000)
    one_blue = color_boxes(second_image, 'blue')
    assert len(one_blue) == 1
    fill_rect(panel, rect_for(one_blue[0], second_image))
    add_area(panel)
    assert panel.locator('.redaction-mask-list li').count() == 3
    assert '0 of 2' in panel.locator('.redaction-batch-save').inner_text()
    assert panel.get_by_role('button', name='Save image-only redacted PDF…').is_disabled()

    # Remove and restore the same ordered third area: prior receipts stay invalid.
    panel.get_by_role('button', name='Edit area 3').click()
    assert panel.locator('.redaction-mask-list li').count() == 2
    assert panel.locator('.redaction-rectangle--draft').count() == 1
    add_area(panel)
    assert panel.locator('.redaction-mask-list li').count() == 3
    assert '0 of 2' in panel.locator('.redaction-batch-save').inner_text()

    first_result, first_after = page_preview(panel, 1)
    mark_reviewed(first_result)
    second_result, second_after = page_preview(panel, 2)
    assert second_after.getpixel(center(one_blue[0])) == (0, 0, 0)
    red1 = center(color_boxes(second_image, 'red')[0])
    assert second_after.getpixel(red1) == second_image.getpixel(red1)
    mark_reviewed(second_result)
    assert '2 of 2' in panel.locator('.redaction-batch-save').inner_text()
    save = panel.get_by_role('button', name='Save image-only redacted PDF…')
    assert save.is_enabled()
    if touch:
        for control in panel.locator('button:visible, input:visible, select:visible').all():
            box = control.bounding_box()
            assert box and box['height'] >= 44, (control.get_attribute('aria-label'), box)
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / ('touch-reviewed.png' if touch else 'desktop-reviewed.png')))
    save.click()
    panel.get_by_text('Saved redacted copy to', exact=False).wait_for(timeout=60000)
    assert output.exists() and digest(source) == source_hash and digest(binder) == binder_hash
    verify_result(output, source, [center(box) for box in blues], center(one_blue[0]), [red0, red1])
    panel.get_by_role('button', name='Close').click()
    panel.wait_for(state='hidden')
    if touch_session:
        touch_session.detach()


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
    panel = open_panel(page, False)
    picture = image(panel.locator('.redaction-surface img'))
    fill_rect(panel, rect_for(color_boxes(picture, 'blue')[0], picture))
    add_area(panel)
    result, _ = page_preview(panel, 1)
    mark_reviewed(result)
    with source.open('ab') as stream:
        stream.write(b'\n% changed after human review\n')
    panel.get_by_role('button', name='Save image-only redacted PDF…').click()
    error = panel.locator('p[role="status"]').filter(has_text='changed')
    error.wait_for(timeout=30000)
    assert not output.exists()
    close_unsaved(page, panel)


def close_pending_preview(page, output):
    panel = open_panel(page, False)
    picture = image(panel.locator('.redaction-surface img'))
    fill_rect(panel, rect_for(color_boxes(picture, 'blue')[0], picture))
    add_area(panel)
    # Every click happens in one renderer task. The IPC promise cannot settle
    # before Close invalidates the component's generation and source grant.
    page.evaluate('''async () => {
      const panel = document.querySelector('.redaction-workspace');
      panel.querySelector('[aria-label="Preview redacted physical page 1"]').click();
      panel.querySelector('.extract-pages-header button').click();
      // Microtasks only: the question is drawn, and no IPC answer can arrive in between.
      for (let i = 0; i < 20 && !panel.querySelector('.discard-prompt'); i++) await Promise.resolve();
      panel.querySelector('.discard-prompt button:last-of-type').click();
    }''')
    panel.wait_for(state='hidden', timeout=30000)
    assert not output.exists()
    reopened = open_panel(page, False)
    assert reopened.locator('.redaction-mask-list li').count() == 0
    assert reopened.locator('.redaction-batch-result').count() == 0
    reopened.get_by_role('button', name='Close').click()


def main():
    with hidden_test_directory('wpt-batch-redaction-') as root:
        source, binder = fixture(root)
        for touch, name in ((False, 'desktop'), (True, 'touch')):
            output = root / f'batch-{name}.pdf'
            with hidden_electron(APP, None, root / f'profile-{name}', {
                **({'WPT_DEV_OPEN': str(binder)} if not touch else {}),
                'WPT_DEV_REDACTION_SOURCE': str(source),
                'WPT_DEV_REDACTION_SAVE': str(output)
            }) as page:
                flow(page, source, binder, output, touch)
        stale = root / 'stale-source.pdf'
        stale.write_bytes(source.read_bytes())
        with hidden_electron(APP, None, root / 'profile-stale', {
            'WPT_DEV_REDACTION_SOURCE': str(stale),
            'WPT_DEV_REDACTION_SAVE': str(root / 'stale-output.pdf')
        }) as page:
            stale_and_cancel(page, stale, root / 'stale-output.pdf')
        with hidden_electron(APP, None, root / 'profile-pending', {
            'WPT_DEV_REDACTION_SOURCE': str(source),
            'WPT_DEV_REDACTION_SAVE': str(root / 'pending-output.pdf')
        }) as page:
            close_pending_preview(page, root / 'pending-output.pdf')
    print(f'PASS reviewed batch redaction desktop/touch, source preserved; screenshots {SHOTS}')


if __name__ == '__main__':
    main()
