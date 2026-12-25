"""Hidden desktop acceptance for cropping pages of the open binder.

Run under spike/check_background_verification.py, like the other hidden checks.
The window is never shown or focused. Only a disposable synthetic PDF is used.

1. Crop opens on the page in view, without asking for a PDF.
2. Drawing a frame fills in the margins; typed margins move the frame.
3. A crop changes the page in the binder, keeps the mark on its spot, and is
   one Undo.
4. A crop that would cut the mark off changes nothing and says so.
5. The saved binder is cropped in any reader. Reopened here, the crop can still
   be removed, and the mark is back where it was.
"""
import json
from hashlib import sha256
from pathlib import Path

import pikepdf
from reportlab.pdfgen.canvas import Canvas

from lib.binder_toolbar import click_pdf_tool
from lib.hidden_cdp import hidden_electron, hidden_test_directory

APP = Path(__file__).resolve().parents[1]
SHOTS = APP.parent / 'spike/out/crop-pages'
WIDTH, HEIGHT = 612, 792
MARGINS = {'left': 100, 'top': 50, 'right': 20, 'bottom': 90}
MARK = (0.3, 0.4)


def fixture(path):
    c = Canvas(str(path), pagesize=(WIDTH, HEIGHT))
    for number in range(1, 4):
        c.setFont('Helvetica', 20)
        c.drawString(120, 700, f'SYNTHETIC PAGE {number}')
        c.setFont('Helvetica', 9)
        c.drawString(12, 775, 'Fax header to hide')
        c.rect(110, 100, 470, 630)
        c.showPage()
    c.save()


def rect(page, selector):
    return page.locator(selector).first.evaluate(
        'e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.width, r.height] }')


def shown(page):
    """Width over height of the page in view, and where its mark's middle sits on it."""
    layer = page.locator('.marklayer').filter(has=page.locator('.mark')).first
    layer.wait_for(timeout=30000)
    box = layer.evaluate('e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.width, r.height] }')
    mark = layer.locator('.mark').first.evaluate(
        'e => { const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2] }')
    return box[2] / box[3], ((mark[0] - box[0]) / box[2], (mark[1] - box[1]) / box[3])


def check_in_view(page, label):
    """The fitted page is not cut off sideways, though its neighbours are wider."""
    slot = page.locator('.page-slot').filter(has=page.locator('.mark')).first.evaluate(
        'e => { const r = e.getBoundingClientRect(); return [r.left, r.right] }')
    view = page.locator('.page-slot').first.evaluate('''e => { let n = e.parentElement
      while (n && getComputedStyle(n).overflowY !== 'auto') n = n.parentElement
      const r = n.getBoundingClientRect(); return [r.left, r.left + n.clientWidth] }''')
    assert slot[0] >= view[0] - 1 and slot[1] <= view[1] + 1, f'{label}: page {slot} is cut off by {view}'


def near(actual, wanted, label, slack=0.006):
    assert abs(actual - wanted) < slack, f'{label}: {actual} is not {wanted}'


def check_whole(page, label):
    ratio, mark = shown(page)
    near(ratio, WIDTH / HEIGHT, f'{label}: whole page')
    near(mark[0], MARK[0], f'{label}: mark across')
    near(mark[1], MARK[1], f'{label}: mark down')


def check_cropped(page, label):
    w = WIDTH - MARGINS['left'] - MARGINS['right']
    h = HEIGHT - MARGINS['top'] - MARGINS['bottom']
    ratio, mark = shown(page)
    near(ratio, w / h, f'{label}: cropped page')
    near(mark[0], (MARK[0] * WIDTH - MARGINS['left']) / w, f'{label}: mark across')
    near(mark[1], (MARK[1] * HEIGHT - MARGINS['top']) / h, f'{label}: mark down')


def open_binder(page):
    page.set_viewport_size({'width': 1440, 'height': 1000})
    page.locator('button[title^="Open a binder"]').first.click()
    page.locator('.thumb-num').first.wait_for(timeout=60000)
    page.wait_for_timeout(1200)
    page.locator('.thumb-frame').nth(1).click()
    page.wait_for_timeout(800)


def open_crop(page):
    click_pdf_tool(page, '.crop-pages-trigger')
    dialog = page.get_by_role('dialog', name='Crop page 2')
    dialog.wait_for(timeout=15000)
    page.wait_for_function("() => document.querySelector('.crop-pages-stage canvas').width > 300", timeout=15000)
    return dialog


def field(dialog, edge):
    return dialog.get_by_role('textbox', name=f'Points hidden on the {edge}')


def fill(dialog, margins):
    for edge, value in margins.items():
        field(dialog, edge).fill(str(value))


def main():
    SHOTS.mkdir(parents=True, exist_ok=True)
    with hidden_test_directory('ledgerpdf-crop-pages-') as root:
        source, saved = root / 'Synthetic three pages.pdf', root / 'Cropped binder.pdf'
        fixture(source)
        before = sha256(source.read_bytes()).hexdigest()
        env = {'WPT_DEV_BINDER_PICK': str(source), 'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(saved)])}
        with hidden_electron(APP, None, root / 'profile', env) as page:
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            open_binder(page)
            page.locator('button[title^="Tick"]').first.click()
            layers = page.locator('.marklayer')
            at = page.evaluate("""() => { const mid = innerHeight / 2; const hit = [...document.querySelectorAll('.marklayer')]
              .map(e => e.getBoundingClientRect()).find(r => r.top <= mid && r.bottom >= mid); return [hit.left, hit.top, hit.width, hit.height] }""")
            assert layers.count() >= 1
            page.mouse.click(at[0] + at[2] * MARK[0], at[1] + at[3] * MARK[1])
            page.get_by_placeholder('e.g. ABC').fill('QA')
            page.get_by_role('button', name='Place mark').click()
            page.locator('.mark').first.wait_for(timeout=10000)
            page.keyboard.press('Escape')
            check_whole(page, 'before')

            # Opens on this page. No other PDF is asked for.
            dialog = open_crop(page)
            words = dialog.inner_text()
            assert 'Choose a PDF' not in words and 'not redaction' in words, words
            assert page.locator('.app').evaluate('node => node.inert')
            stage = rect(page, '.crop-pages-stage canvas')
            page.mouse.move(stage[0] + stage[2] * .25, stage[1] + stage[3] * .2)
            page.mouse.down()
            page.mouse.move(stage[0] + stage[2] * .6, stage[1] + stage[3] * .5, steps=4)
            page.mouse.move(stage[0] + stage[2] * .75, stage[1] + stage[3] * .9, steps=4)
            page.mouse.up()
            near(float(field(dialog, 'left').input_value()), WIDTH * .25, 'drawn left', 3)
            near(float(field(dialog, 'top').input_value()), HEIGHT * .2, 'drawn top', 3)
            near(float(field(dialog, 'right').input_value()), WIDTH * .25, 'drawn right', 3)
            near(float(field(dialog, 'bottom').input_value()), HEIGHT * .1, 'drawn bottom', 3)

            # A frame that would cut the mark off changes nothing.
            fill(dialog, {'left': 250, 'top': 0, 'right': 0, 'bottom': 0})
            dialog.get_by_role('button', name='Crop', exact=True).click()
            alert = dialog.get_by_role('alert')
            alert.wait_for(timeout=5000)
            assert '1 mark on page 2 would be cut off or hidden' in alert.inner_text(), alert.inner_text()
            fill(dialog, {'left': 400, 'right': 400})
            assert dialog.get_by_role('button', name='Crop', exact=True).is_disabled()

            fill(dialog, MARGINS)
            frame, stage = rect(page, '.crop-pages-frame'), rect(page, '.crop-pages-stage canvas')
            near((frame[0] - stage[0]) / stage[2], MARGINS['left'] / WIDTH, 'the frame follows the fields')
            page.screenshot(path=str(SHOTS / 'dialog.png'))
            page.keyboard.press('Enter')
            dialog.wait_for(state='hidden', timeout=10000)
            page.wait_for_timeout(900)
            check_cropped(page, 'cropped')
            check_in_view(page, 'cropped')
            assert not page.locator('.touch-doc-intel-menu, .touch-form-author-menu, .touch-crop-pages-menu').filter(visible=True).count()
            page.screenshot(path=str(SHOTS / 'cropped.png'))

            page.keyboard.press('Meta+z')
            page.wait_for_timeout(900)
            check_whole(page, 'one undo')
            page.keyboard.press('Meta+Shift+z')
            page.wait_for_timeout(900)
            check_cropped(page, 'redo')

            page.keyboard.press('Meta+s')
            page.wait_for_function('() => /saved/i.test(document.body.innerText)', timeout=60000)
            page.wait_for_timeout(1500)
            assert not errors, errors

        with pikepdf.open(saved) as pdf:
            boxes = [[float(v) for v in p.obj.get('/CropBox', p.obj.MediaBox)] for p in pdf.pages]
        assert boxes[0] == [0, 0, WIDTH, HEIGHT], boxes
        assert all(abs(a - b) < .01 for a, b in zip(boxes[1], [100, 90, 592, 742])), boxes

        with hidden_electron(APP, None, root / 'profile2', {'WPT_DEV_BINDER_PICK': str(saved)}) as page:
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            open_binder(page)
            check_cropped(page, 'reopened')
            dialog = open_crop(page)
            near(float(field(dialog, 'left').input_value()), MARGINS['left'], 'margins are remembered', .01)
            page.screenshot(path=str(SHOTS / 'reopened-dialog.png'))
            dialog.get_by_role('button', name='Remove crop').click()
            dialog.wait_for(state='hidden', timeout=10000)
            page.wait_for_timeout(900)
            check_whole(page, 'crop removed after reopening')

            dialog = open_crop(page)
            dialog.get_by_role('button', name='Save a cropped copy instead…').click()
            page.get_by_role('dialog', name='Crop page 2').wait_for(state='hidden', timeout=5000)
            page.locator('.extract-pages-workspace').wait_for(timeout=10000)
            page.keyboard.press('Escape')
            assert not page.locator('.app').evaluate('node => node.inert')
            assert not errors, errors
        assert sha256(source.read_bytes()).hexdigest() == before
    print('PASS: crop pages in the open binder')


main()
