"""Hidden desktop/touch acceptance for replacing one PDF image use in Edit a copy.

Run through spike/check_background_verification.py. All PDFs, PNGs and profiles
are disposable. The test never opens a native dialog or activates a window.
"""

from hashlib import sha256
from pathlib import Path
import json
import re
import shutil
import subprocess
import sys

from PIL import Image
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from lib.binder_toolbar import click_command, click_pdf_tool
from lib.edit_copy_fixture import make_edit_binder
from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE_PY = REPO / 'engine/.venv/bin/python'
SHOTS = REPO / 'spike/out/image-copy'


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def fixtures(root):
    binder = make_edit_binder(APP, root)
    source = root / 'three-image-uses.pdf'
    created = subprocess.run([str(ENGINE_PY), '-c', '''
import sys
import pikepdf
from pikepdf import Dictionary, Name
with pikepdf.new() as pdf:
    page = pdf.add_blank_page(page_size=(500, 400))
    pdf.add_blank_page(page_size=(500, 400))
    image = pdf.make_stream(bytes((210, 25, 25)) * (100 * 50))
    image[Name('/Type')] = Name('/XObject')
    image[Name('/Subtype')] = Name('/Image')
    image[Name('/Width')] = 100
    image[Name('/Height')] = 50
    image[Name('/ColorSpace')] = Name('/DeviceRGB')
    image[Name('/BitsPerComponent')] = 8
    page.obj[Name('/Resources')] = Dictionary(XObject=Dictionary(ImA=image))
    page.obj[Name('/Contents')] = pdf.make_stream(''.join(
        f'q 100 0 0 50 {x} 250 cm /ImA Do Q\\n' for x in (40, 200, 360)).encode())
    pdf.save(sys.argv[1])
''', str(source)], cwd=REPO / 'engine', text=True, capture_output=True, timeout=30)
    assert created.returncode == 0, created.stderr or created.stdout
    png = root / 'replacement.png'
    Image.new('RGB', (200, 100), (20, 60, 215)).save(png)
    return binder, source, png


def workspace(page, touch=False):
    click_command(page, '.touch-edit-copy-trigger' if touch else '.edit-copy-trigger')
    panel = page.locator('.edit-copy-workspace')
    panel.get_by_role('button', name='Choose a PDF…').click()
    panel.get_by_text('No editable native text runs on this page.').wait_for(timeout=30000)
    panel.get_by_role('button', name='Image', exact=True).click()
    panel.locator('.edit-copy-image-target-list button').first.wait_for(timeout=30000)
    assert panel.locator('.edit-copy-image-target-list button').count() == 3
    assert panel.locator('.edit-copy-page img').count() == 1
    assert page.locator('.app').evaluate('node => node.inert')
    return panel


def choose_second(page, panel, touch=False):
    target = panel.locator('.edit-copy-target-box').nth(1)
    cdp = page.context.new_cdp_session(page) if touch else None
    try:
        if cdp:  # Enable before measuring so touch layout cannot shift the target.
            cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
        target.scroll_into_view_if_needed()
        box = target.bounding_box()
        assert box and box['width'] > 20 and box['height'] > 20, box
        x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
        if cdp:
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y, 'id': 1}]})
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
        else:
            page.mouse.click(x, y)
    finally:
        if cdp:
            cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
            cdp.detach()
    assert panel.locator('.edit-copy-image-target-list button[aria-pressed="true"]').count() == 1
    assert panel.locator('.edit-copy-image-target-list button[aria-pressed="true"]').get_attribute('data-target-id') == target.get_attribute('data-target-id')


def edited_pixels(source, edited, index=0):
    checked = subprocess.run([str(ENGINE_PY), '-c', '''
import json, sys
import pypdfium2 as pdfium
def pixels(name):
    with pdfium.PdfDocument(name) as doc:
        image = doc[int(sys.argv[3])].render(scale=2).to_pil().convert('RGB')
        return [image.getpixel((2*x, 250)) for x in (90, 250, 410)]
print(json.dumps({'before': pixels(sys.argv[1]), 'after': pixels(sys.argv[2])}))
''', str(source), str(edited), str(index)], cwd=REPO / 'engine', text=True, capture_output=True, timeout=30)
    assert checked.returncode == 0, checked.stderr or checked.stdout
    result = json.loads(checked.stdout)
    assert result['before'][0] == result['after'][0]
    assert result['before'][1] != result['after'][1]
    assert result['before'][2] == result['after'][2], result


def moved_pixels(source, moved):
    checked = subprocess.run([str(ENGINE_PY), '-c', '''
import json, sys
import pypdfium2 as pdfium
def pixels(name):
    with pdfium.PdfDocument(name) as doc:
        image = doc[0].render(scale=2).to_pil().convert('RGB')
        # Centers (PDF points): left, old middle, right, new middle at x=210 y=150.
        return [image.getpixel((2*x, 2*(400-y))) for x, y in ((90, 275), (250, 275), (410, 275), (260, 175))]
print(json.dumps({'before': pixels(sys.argv[1]), 'after': pixels(sys.argv[2])}))
''', str(source), str(moved)], cwd=REPO / 'engine', text=True, capture_output=True, timeout=30)
    assert checked.returncode == 0, checked.stderr or checked.stdout
    result = json.loads(checked.stdout)
    before, after = result['before'], result['after']
    red = lambda p: p[0] > 150 and p[1] < 90 and p[2] < 90
    white = lambda p: min(p) > 235
    assert red(before[1]) and white(before[3]), result
    assert white(after[1]), f'old image center not cleared: {result}'
    assert red(after[3]), f'moved image missing at x=210 y=150: {result}'
    assert before[0] == after[0] and before[2] == after[2] and red(after[0]) and red(after[2]), result


NUDGES = {'left': 'Nudge left', 'right': 'Nudge right', 'up': 'Nudge up', 'down': 'Nudge down'}
# Scroll offsets of the element, every ancestor and the window; arrow nudges must not change them.
SCROLLS = '''el => { const s = [];
    for (let n = el; n; n = n.parentElement) s.push(n.scrollTop, n.scrollLeft);
    return [...s, scrollX, scrollY] }'''


def tidy(field, want):
    """A nudged axis holds want as plain text: no float artifacts, exponent or negative zero."""
    value = field.input_value()
    assert re.fullmatch(r'-?(0|[1-9]\d*)(\.\d{1,2})?', value) and float(value) == want \
        and not (want == 0 and value.startswith('-')), f'nudged value {value!r} is not {want}'


def focused(locator):
    return locator.evaluate('el => el === document.activeElement')


def distances_changed(page, before):
    page.wait_for_function('''b => ['edit-copy-move-x', 'edit-copy-move-y']
        .map(id => document.getElementById(id)?.value).some((v, i) => v !== b[i])''', arg=list(before), timeout=10000)


def nudge_controls(panel, move_x, move_y):
    buttons = {key: panel.get_by_role('button', name=name, exact=True) for key, name in NUDGES.items()}
    buttons['right'].wait_for(timeout=30000)
    for key, name in NUDGES.items():
        assert buttons[key].count() == 1 and buttons[key].get_attribute('aria-label') == name, f'missing {name}'
    group = buttons['right'].locator('xpath=ancestor::*[@role="group" or self::fieldset][1]')
    assert all(group.get_by_role('button', name=n, exact=True).count() == 1 for n in NUDGES.values()), \
        'nudge buttons are not one group'
    assert not group.locator('input').count() and group.evaluate('''g => !!(g.getAttribute('aria-label') ||
        g.getAttribute('aria-labelledby') || g.querySelector(':scope > legend'))'''), 'nudge group is not its own named group'
    hint = move_x.locator('xpath=ancestor::fieldset[1]').inner_text()
    assert re.search('arrow', hint, re.I) and 'Shift' in hint, f'no visible keyboard nudge hint: {hint}'
    assert (move_x.input_value(), move_y.input_value()) == ('', ''), 'move distances did not start blank'
    return buttons, group


def tap(page, button):
    """Touch-tap one nudge button; it must be at least 44 px, on screen and uncovered."""
    cdp = page.context.new_cdp_session(page)
    try:  # Enable before measuring so touch layout cannot shift the button.
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
        button.scroll_into_view_if_needed()
        box = stable_box(page, button)
        assert box['width'] >= 44 and box['height'] >= 44, f'nudge touch target too small: {box}'
        assert box['x'] >= 0 and box['x'] + box['width'] <= page.evaluate('innerWidth') + .5, f'nudge off screen: {box}'
        x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
        hit = page.evaluate('([x, y]) => document.elementFromPoint(x, y)?.closest("button")?.getAttribute("aria-label")', [x, y])
        assert hit == button.get_attribute('aria-label'), f'nudge covered by {hit}'
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y, 'id': 1}]})
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    finally:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
        cdp.detach()


def check_nudge_keyboard(page, panel, move_x, move_y, preview, save, moved):
    b, _ = nudge_controls(panel, move_x, move_y)
    fields = {'x': move_x, 'y': move_y}
    xy = lambda: (move_x.input_value(), move_y.input_value())
    b['right'].focus()
    page.keyboard.press('Enter')
    tidy(move_x, 1)
    assert move_y.input_value() == '' and focused(b['right']), 'Enter nudge rewrote y or lost focus'
    page.keyboard.press('Space')
    tidy(move_x, 2)
    last = 'right'
    # Arrows act on any nudge button, keep focus there and never scroll; blank y starts at zero.
    for name, key, axis, want in (('right', 'Shift+ArrowDown', 'y', 10), ('up', 'ArrowLeft', 'x', 1),
                                  ('left', 'ArrowLeft', 'x', 0), ('left', 'ArrowLeft', 'x', -1),
                                  ('left', 'ArrowRight', 'x', 0), ('down', 'Shift+ArrowUp', 'y', 0)):
        if name != last:
            b[name].focus()
            last = name
        other = fields['y' if axis == 'x' else 'x']
        kept, scrolls = other.input_value(), b[name].evaluate(SCROLLS)
        page.keyboard.press(key)
        tidy(fields[axis], want)
        assert other.input_value() == kept, f'{key} rewrote the untouched axis'
        assert focused(b[name]), f'{key} moved focus off {NUDGES[name]}'
        assert b[name].evaluate(SCROLLS) == scrolls, f'{key} scrolled the page'
    zero = xy()
    assert preview.is_disabled(), 'returning to zero offered a preview'
    for key in ('Control+ArrowRight', 'Alt+ArrowDown', 'Meta+ArrowUp', 'Control+Shift+ArrowRight'):
        page.keyboard.press(key)
        assert xy() == zero, f'{key} nudged'
    page.keyboard.press('Tab')
    assert not focused(b['down']) and xy() == zero, 'Tab was captured by the nudge buttons'

    # Text fields keep their caret keys; no global arrow shortcut.
    move_x.fill('0.07')
    move_y.fill('-5.50')
    # Start at an exact caret position independent of the platform's End binding.
    move_x.focus()
    move_x.evaluate('el => el.setSelectionRange(4, 4)')
    move_x.press('ArrowLeft')
    assert move_x.evaluate('el => [el.selectionStart, el.selectionEnd]') == [3, 3]
    move_x.press('Shift+ArrowLeft')
    assert move_x.evaluate('el => [el.selectionStart, el.selectionEnd]') == [2, 3]
    move_x.press('ArrowUp')
    move_y.press('ArrowDown')
    assert xy() == ('0.07', '-5.50'), 'arrow keys in a distance field nudged'

    for name, mods, want in (('right', [], 1.07), ('left', [], .07), ('left', ['Shift'], -9.93), ('right', ['Shift'], .07)):
        b[name].click(modifiers=mods)
        tidy(move_x, want)
        assert move_y.input_value() == '-5.50', 'nudge rewrote the untouched axis'
    b['up'].click()
    tidy(move_y, -6.5)
    for text in ('abc', '1.234', '1e2', '1.2.3'):
        move_x.fill(text)
        b['right'].click()
        assert move_x.input_value() == text, f'nudge replaced malformed or overprecise {text!r}'
    for text, name, mods in (('1440', 'right', []), ('-1440', 'left', ['Shift']), ('1435', 'right', ['Shift'])):
        move_x.fill(text)
        b[name].click(modifiers=mods)
        value = move_x.input_value()
        assert abs(float(value)) <= 1440 and (value == text or text == '1435'), \
            f'nudge from {text} passed the distance limit: {value}'

    # Inactive while placing; a nudge after placing clears the place summary.
    move_x.fill('0')
    move_y.fill('0')
    toggle = place_toggle(panel)
    arm(toggle)
    held = xy()
    for button in b.values():  # Disabled or hidden is fine; a direct activation must not nudge.
        if button.count():
            button.evaluate('el => el.click()')
    assert xy() == held, 'nudge acted while placing'
    arm(toggle)
    got = place_on_page(page, panel, move_x, move_y, .50, .62)
    status = panel.locator('.edit-copy-place-status').filter(has_text='Centered')
    assert status.count() == 1 and not armed(toggle), 'placement summary missing'
    kept = move_y.input_value()
    b['right'].click()
    tidy(move_x, round(got[0] + 1, 2))
    assert move_y.input_value() == kept, 'nudge rewrote the placed vertical distance'
    assert not status.count(), 'stale place summary survived a nudge'

    # A nudge racing a preview never leaves a preview of other distances.
    move_x.fill('20')
    move_y.fill('100')
    preview.evaluate('(p, n) => { p.click(); n.click() }', b['right'].element_handle())
    page.wait_for_function('''() => ![...document.querySelectorAll('.edit-copy-workspace button')]
        .some(b => b.textContent.trim() === 'Previewing…')''', timeout=30000)
    if save.count() and save.is_enabled():
        assert move_x.input_value() == '20', 'nudge during preview kept a stale preview'
    else:
        tidy(move_x, 21)
        preview.click()
        save.wait_for(timeout=30000)
    x = move_x.input_value()
    region = panel.get_by_role('region', name='Image move preview')
    assert f'Moves {x} points right and 100 points down' in region.inner_text(), region.inner_text()
    b['right'].focus()
    page.keyboard.press('ArrowRight')
    tidy(move_x, float(x) + 1)
    assert focused(b['right']), 'nudge after preview moved focus'
    assert not save.count() or save.is_disabled(), 'nudge kept a stale move preview'
    assert not moved.exists(), 'nudge wrote a copy'
    print('PASS image move nudge keyboard/mouse, limits, placing, race and stale preview', flush=True)


def check_nudge_touch(page, panel, move_x, move_y, preview, save, moved):
    b, group = nudge_controls(panel, move_x, move_y)
    xy = lambda: (move_x.input_value(), move_y.input_value())

    def tapped(name, field, want, other):
        kept, before = other.input_value(), xy()
        tap(page, b[name])
        distances_changed(page, before)
        tidy(field, want)
        assert other.input_value() == kept, f'{NUDGES[name]} rewrote the untouched axis'

    for name, field, want, other in (('right', move_x, 1, move_y), ('down', move_y, 1, move_x),
                                     ('up', move_y, 0, move_x), ('left', move_x, 0, move_y)):
        tapped(name, field, want, other)
    assert preview.is_disabled(), 'returning to zero offered a preview'
    page.set_viewport_size({'width': 660, 'height': 300})
    try:
        overflow = group.evaluate('''g => { const f = g.closest('fieldset'), d = document.scrollingElement,
            r = g.getBoundingClientRect(), o = f.getBoundingClientRect();
            return [d.scrollWidth - d.clientWidth, f.scrollWidth - f.clientWidth,
                    r.right - Math.min(o.right, innerWidth), o.left - r.left] }''')
        assert max(overflow) <= 1, f'horizontal overflow at 660x300: {overflow}'
        tapped('right', move_x, 1, move_y)
        tapped('left', move_x, 0, move_y)
        b['down'].scroll_into_view_if_needed()
        b['down'].focus()
        for key, field, want, other in (('ArrowDown', move_y, 1, move_x), ('ArrowUp', move_y, 0, move_x),
                                        ('ArrowRight', move_x, 1, move_y), ('ArrowLeft', move_x, 0, move_y)):
            kept, scrolls = other.input_value(), b['down'].evaluate(SCROLLS)
            page.keyboard.press(key)
            tidy(field, want)
            assert other.input_value() == kept and focused(b['down']), f'{key} rewrote y or lost focus'
            assert b['down'].evaluate(SCROLLS) == scrolls, f'{key} scrolled at 660x300'
    finally:
        page.set_viewport_size({'width': 768, 'height': 1024})
    move_x.fill('20')
    move_y.fill('100')
    preview.click()
    save.wait_for(timeout=30000)
    tapped('down', move_y, 101, move_x)
    assert not save.count() or save.is_disabled(), 'touch nudge kept a stale move preview'
    assert not moved.exists(), 'nudge wrote a copy'
    print('PASS image move nudge touch, 660x300 and stale preview', flush=True)


# Visible page center is 250,200 pt and the middle use's center 250,125 pt: centering is 0 right, 75 down.
CENTERS = {'Center horizontally': (0, None), 'Center vertically': (None, 75), 'Center on page': (0, 75)}


def check_center(page, panel, move_x, move_y, preview, save, moved, touch=False):
    group = panel.get_by_role('group', name='Align to visible page', exact=True)
    c = {name: group.get_by_role('button', name=name, exact=True) for name in CENTERS}
    assert group.count() == 1 and all(b.count() == 1 for b in c.values()), 'missing Align to visible page actions'
    assert re.search(r'\b100(\.0+)?\s*(×|x|by)\s*50(\.0+)?\s*(pt|points)\b', panel.inner_text()), \
        'selected image printed size in points is not visible'
    xy, stale = lambda: (move_x.input_value(), move_y.input_value()), lambda: not save.count() or save.is_disabled()

    def activate(name, start=None, key='Enter'):
        if start:  # Without start, act on the current distances (no input event).
            move_x.fill(start[0])
            move_y.fill(start[1])
        start = xy()
        if touch:
            tap(page, c[name])
        else:
            c[name].focus()
            page.keyboard.press(key)
        distances_changed(page, start)
        for field, want, kept in zip((move_x, move_y), CENTERS[name], start):
            if want is None:
                assert field.input_value() == kept, f'{name} rewrote the untouched axis'
            else:
                tidy(field, want)
        assert touch or focused(c[name]), f'{name} moved focus'

    if touch:  # Every center action stays a reachable 44 px target without overflow at 660x300.
        page.set_viewport_size({'width': 660, 'height': 300})
    try:
        assert group.evaluate('g => document.scrollingElement.scrollWidth - document.scrollingElement.clientWidth') <= 1, \
            'center actions overflow horizontally'
        activate('Center horizontally', ('-3', 'abc'))
        activate('Center vertically', ('1.234', ''), 'Space')
        activate('Center on page', ('-0.5', '9'))
    finally:
        if touch:
            page.set_viewport_size({'width': 768, 'height': 1024})
    move_x.fill('20')
    move_y.fill('100')
    preview.click()
    save.wait_for(timeout=30000)
    activate('Center vertically', ('20', '100'))
    assert stale(), 'centering kept a stale move preview'
    if not touch:  # A center racing an in-flight preview never leaves a preview of other distances.
        move_y.fill('100')
        preview.evaluate('(p, n) => { p.click(); n.click() }', c['Center on page'].element_handle())
        page.wait_for_function('''() => ![...document.querySelectorAll('.edit-copy-workspace button')]
            .some(b => b.textContent.trim() === 'Previewing…')''', timeout=30000)
        if save.count() and save.is_enabled():
            assert xy() == ('20', '100'), f'center during preview left a stale preview at {xy()}'
        else:
            tidy(move_x, 0)
            tidy(move_y, 75)
        toggle = place_toggle(panel)
        arm(toggle)
        held = xy()
        for button in c.values():  # Disabled or hidden is fine; a direct activation must not center.
            if button.count():
                button.evaluate('el => el.click()')
        assert xy() == held, 'center acted while placing'
        page.keyboard.press('Escape')
        assert not armed(toggle) and panel.is_visible(), 'Escape did not cancel only placement'
        arm(toggle)
        place_on_page(page, panel, move_x, move_y, .50, .62)
        status = panel.locator('.edit-copy-place-status').filter(has_text='Centered')
        assert status.count() == 1, 'placement summary missing'
        before = status.inner_text()
        activate('Center on page')
        after = status.inner_text()
        assert before != after and 'where you clicked' not in after
        assert 'on the visible page' in after and '75 points down' in after, after
        assert xy() == ('0', '75'), 'centering did not replace the earlier placement'
    assert not moved.exists(), 'centering wrote a copy'
    print(f'PASS image move center on visible page {"touch" if touch else "keyboard"}', flush=True)


def check_move(page, binder, source, moved, touch=False):
    binder_hash, source_hash = digest(binder), digest(source)
    if touch:
        page.set_viewport_size({'width': 768, 'height': 1024})
    panel = workspace(page, touch)
    uses = panel.locator('.edit-copy-image-target-list button')
    pressed = panel.locator('.edit-copy-image-target-list button[aria-pressed="true"]')
    if touch:
        choose_second(page, panel, True)
    else:
        uses.nth(1).focus()
        page.keyboard.press('Enter')
        assert uses.nth(1).get_attribute('aria-pressed') == 'true', 'keyboard did not select middle use'
        assert pressed.count() == 1
    panel.get_by_role('button', name='Move image', exact=True).click()
    move_x, move_y = panel.locator('#edit-copy-move-x'), panel.locator('#edit-copy-move-y')
    preview = panel.get_by_role('button', name='Preview image move')
    save = panel.get_by_role('button', name='Save moved image as a new PDF…')
    (check_nudge_touch if touch else check_nudge_keyboard)(page, panel, move_x, move_y, preview, save, moved)
    check_center(page, panel, move_x, move_y, preview, save, moved, touch)
    move_x.fill('20')
    move_y.fill('100')
    preview.click()
    save.wait_for(timeout=30000)
    move_x.fill('10')
    assert not save.count() or save.is_disabled(), 'edited distance kept a stale save'
    assert not moved.exists(), 'stale move preview published a copy'
    preview.click()
    save.click(timeout=30000)
    resume = panel.get_by_role('button', name='Continue editing this copy')
    resume.wait_for(timeout=30000)
    assert moved.is_file() and digest(moved) != source_hash
    assert digest(source) == source_hash and digest(binder) == binder_hash
    moved_pixels(source, moved)
    if not touch:
        resume.press('Enter')
        panel.locator('.edit-copy-source').filter(has_text=moved.name).wait_for(timeout=30000)
        page.wait_for_function('''() => {
            const b = [...document.querySelectorAll('.edit-copy-workspace .edit-copy-target-box')]
                .map(e => e.getBoundingClientRect()).sort((p, q) => p.x - q.x);
            return b.length === 3 && b[1].y - b[0].y > 10 && Math.abs(b[2].y - b[0].y) < 2;
        }''', timeout=30000)
        assert uses.count() == 3, 'continue did not refresh all three image targets'
        assert not pressed.count(), 'stale image selection survived continue'
        assert not preview.count() and not save.count(), 'stale move controls survived continue'
    print(f'PASS image move {"touch" if touch else "desktop keyboard"} with fresh preview', flush=True)


# Fixture page is 500 by 400 pt; the middle use's center is 250,125 pt from top-left.
PAGE_PT, MIDDLE_CENTER = (500, 400), (250, 125)


def place_toggle(panel):
    name = 'Place on page'
    return panel.get_by_role('button', name=name, exact=True) \
        .or_(panel.get_by_role('checkbox', name=name, exact=True)) \
        .or_(panel.get_by_role('switch', name=name, exact=True))


def armed(toggle):
    return toggle.evaluate('''el => el.getAttribute('aria-pressed') === 'true' ||
        el.getAttribute('aria-checked') === 'true' || el.checked === true''')


def arm(toggle):
    if not armed(toggle):
        toggle.click()
    assert armed(toggle), 'Place on page did not arm'


def stable_box(page, locator):
    last = None
    for _ in range(60):
        box = locator.bounding_box()
        if box and last and all(abs(box[k] - last[k]) < .01 for k in ('x', 'y', 'width', 'height')):
            return box
        last = box
        page.evaluate('() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
    raise AssertionError(f'page image did not settle after scrolling: {last}')


def place_on_page(page, panel, move_x, move_y, fx, fy):
    """Click the rendered page image at fraction fx, fy; return the expected offsets."""
    img = panel.locator('.edit-copy-page img')
    assert img.count() == 1, 'expected one rendered page image'
    img.evaluate("el => el.scrollIntoView({block: 'center', inline: 'center'})")
    box = stable_box(page, img)
    assert box['width'] > 100 and box['height'] > 80, box
    x, y = box['x'] + fx * box['width'], box['y'] + fy * box['height']
    hit = page.evaluate('''([x, y]) => {
        const hit = document.elementFromPoint(x, y);
        return !!hit && !!hit.closest('.edit-copy-workspace .edit-copy-page');
    }''', [x, y])
    assert hit, f'placement point {x:.1f},{y:.1f} is off screen or covered'
    before = (move_x.input_value(), move_y.input_value())
    page.mouse.click(x, y)
    for _ in range(150):
        if (move_x.input_value(), move_y.input_value()) != before:
            break
        page.wait_for_timeout(20)
    else:
        raise AssertionError(f'placement click did not update offsets from {before}')
    want = ((x - box['x']) / box['width'] * PAGE_PT[0] - MIDDLE_CENTER[0],
            (y - box['y']) / box['height'] * PAGE_PT[1] - MIDDLE_CENTER[1])
    # One CSS pixel of click roundoff, in points, plus the two-decimal field.
    tolerance = (PAGE_PT[0] / box['width'] + .01, PAGE_PT[1] / box['height'] + .01)
    got = (float(move_x.input_value()), float(move_y.input_value()))
    assert all(abs(g - w) <= t for g, w, t in zip(got, want, tolerance)), \
        f'offsets {got} not relative to original center; expected {want} +/- {tolerance}'
    return got


def check_place(page, binder, source, placed):
    binder_hash, source_hash = digest(binder), digest(source)
    panel = workspace(page)
    uses = panel.locator('.edit-copy-image-target-list button')
    pressed = panel.locator('.edit-copy-image-target-list button[aria-pressed="true"]')
    uses.nth(1).focus()
    page.keyboard.press('Enter')
    middle = uses.nth(1).get_attribute('data-target-id')
    assert middle and pressed.count() == 1 and pressed.get_attribute('data-target-id') == middle

    def kept_selection():
        assert pressed.count() == 1 and pressed.get_attribute('data-target-id') == middle, \
            'placement changed the selected image use'

    panel.get_by_role('button', name='Move image', exact=True).click()
    move_x, move_y = panel.locator('#edit-copy-move-x'), panel.locator('#edit-copy-move-y')
    preview = panel.get_by_role('button', name='Preview image move')
    save = panel.get_by_role('button', name='Save moved image as a new PDF…')
    toggle = place_toggle(panel)
    stale = lambda: not save.count() or save.is_disabled()

    # First point: preview it, so the next point must invalidate that preview.
    arm(toggle)
    first = place_on_page(page, panel, move_x, move_y, .50, .62)
    kept_selection()
    assert stale(), 'placement offered save before preview'
    preview.click()
    save.wait_for(timeout=30000)
    assert not placed.exists(), 'preview published a copy'

    arm(toggle)
    second = place_on_page(page, panel, move_x, move_y, .52, .56)
    assert second != first
    kept_selection()
    assert stale(), 'new placement point kept the previous preview'
    assert not placed.exists(), 'stale placement preview published a copy'

    # Escape while armed cancels only placement mode.
    arm(toggle)
    page.keyboard.press('Escape')
    assert not armed(toggle), 'Escape did not cancel placement'
    assert panel.is_visible() and page.locator('.app').evaluate('node => node.inert'), \
        'Escape during placement closed Edit a copy'
    assert move_x.is_visible() and (float(move_x.input_value()), float(move_y.input_value())) == second
    kept_selection()
    assert stale() and not placed.exists()

    preview.click()
    save.wait_for(timeout=30000)
    assert not placed.exists(), 'placement published before Save'
    save.click(timeout=30000)
    panel.get_by_role('button', name='Continue editing this copy').wait_for(timeout=30000)
    assert placed.is_file() and digest(placed) != source_hash
    assert digest(source) == source_hash and digest(binder) == binder_hash
    moved_pixels(source, placed)
    print('PASS image move desktop Place on page with fresh preview and Escape', flush=True)


def resized_bounds(source, resized, percent):
    """PDFium image bounds (PDF points, bottom-up) plus pixel probes at the old/new edges."""
    checked = subprocess.run([str(ENGINE_PY), '-c', '''
import json, sys
import pypdfium2 as pdfium
from pypdfium2 import raw
def scan(name):
    with pdfium.PdfDocument(name) as doc:
        page = doc[0]
        boxes = sorted([round(v, 2) for v in o.get_bounds()]
                       for o in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE]))
        image = page.render(scale=2).to_pil().convert('RGB')
        probe = lambda x, y: image.getpixel((round(2*x), round(2*(400-y))))
        return boxes, probe
old, old_probe = scan(sys.argv[1])
new, new_probe = scan(sys.argv[2])
s = int(sys.argv[3]) / 100
l, b, r, t = 250 - 50*s, 275 - 25*s, 250 + 50*s, 275 + 25*s
print(json.dumps({'old': old, 'new': new, 'want': [l, b, r, t],
    'old_corner': old_probe(202, 252), 'new_inside': new_probe(l + 2, b + 2),
    'new_outside': new_probe(l - 2, 275), 'old_centers': [old_probe(x, 275) for x in (90, 410)],
    'new_centers': [new_probe(x, 275) for x in (90, 250, 410)]}))
''', str(source), str(resized), str(percent)], cwd=REPO / 'engine', text=True, capture_output=True, timeout=30)
    assert checked.returncode == 0, checked.stderr or checked.stdout
    result = json.loads(checked.stdout)
    red = lambda p: p[0] > 150 and p[1] < 90 and p[2] < 90
    white = lambda p: min(p) > 235
    left, right = [40, 250, 140, 300], [360, 250, 460, 300]
    assert result['old'] == [left, [200, 250, 300, 300], right], f'unexpected source placements: {result}'
    new = result['new']
    assert len(new) == 3, f'resize changed the image count: {result}'
    assert new[0] == left and new[2] == right, f'other placements changed: {result}'
    assert all(abs(g - w) <= .05 for g, w in zip(new[1], result['want'])), \
        f'middle bounds {new[1]} not {result["want"]} at {percent}%: {result}'
    assert red(result['old_corner']), result
    assert red(result['new_inside']) and white(result['new_outside']), f'rendered edge mismatch: {result}'
    assert result['old_centers'] == [result['new_centers'][0], result['new_centers'][2]], result
    assert all(red(p) for p in result['new_centers']), result


def check_resize(page, binder, source, resized, touch=False):
    binder_hash, source_hash = digest(binder), digest(source)
    percent, stale_percent = ('150', '120') if touch else ('50', '60')
    if touch:
        page.set_viewport_size({'width': 768, 'height': 1024})
    panel = workspace(page, touch)
    uses = panel.locator('.edit-copy-image-target-list button')
    pressed = panel.locator('.edit-copy-image-target-list button[aria-pressed="true"]')
    if touch:
        choose_second(page, panel, True)
        panel.get_by_role('button', name='Resize image', exact=True).click()
    else:
        uses.nth(1).focus()
        page.keyboard.press('Enter')
        assert uses.nth(1).get_attribute('aria-pressed') == 'true' and pressed.count() == 1
        panel.get_by_role('button', name='Resize image', exact=True).focus()
        page.keyboard.press('Enter')
    scale = panel.locator('#edit-copy-scale')
    preview = panel.get_by_role('button', name='Preview image resize', exact=True)
    save = panel.get_by_role('button', name='Save resized image as a new PDF…', exact=True)
    stale = lambda: not save.count() or save.is_disabled()
    scale.wait_for(timeout=30000)
    assert stale(), 'resize offered save before preview'
    for bad in ('', '0', '9', '100', '401', '1000', '-50', '50.5', '5e1', 'abc'):
        scale.fill(bad)
        if preview.is_enabled():
            preview.click()
            panel.locator('.edit-copy-error, #edit-copy-scale[aria-invalid="true"]').first.wait_for(timeout=30000)
        assert stale() and not resized.exists(), f'invalid scale {bad!r} reached save'
    scale.fill(stale_percent)
    preview.click()
    save.wait_for(timeout=30000)
    assert save.is_enabled() and not resized.exists(), 'preview published a resized copy'
    scale.fill(percent)
    assert stale(), 'changed scale kept a stale save'
    assert not resized.exists(), 'stale resize preview published a copy'
    preview.click()
    save.wait_for(timeout=30000)
    if touch:
        save.click(timeout=30000)
    else:
        save.focus()
        page.keyboard.press('Enter')
    resume = panel.get_by_role('button', name='Continue editing this copy')
    resume.wait_for(timeout=30000)
    assert resized.is_file() and digest(resized) != source_hash
    assert digest(source) == source_hash and digest(binder) == binder_hash
    resized_bounds(source, resized, int(percent))
    if not touch:
        resume.press('Enter')
        panel.locator('.edit-copy-source').filter(has_text=resized.name).wait_for(timeout=30000)
        page.wait_for_function('''() => {
            const b = [...document.querySelectorAll('.edit-copy-workspace .edit-copy-target-box')]
                .map(e => e.getBoundingClientRect()).sort((p, q) => p.x - q.x);
            return b.length === 3 && Math.abs(b[1].width / b[0].width - .5) < .1 &&
                Math.abs(b[2].width - b[0].width) < 2;
        }''', timeout=30000)
        assert uses.count() == 3, 'continue did not refresh all three image targets'
        assert not pressed.count(), 'stale image selection survived continue'
        assert not scale.count() and not preview.count() and not save.count(), 'stale resize controls survived continue'
    print(f'PASS image resize {percent}% {"touch" if touch else "desktop keyboard"} with fresh preview', flush=True)


def check_run(page, binder, source, png, edited, touch=False):
    binder_hash, source_hash = digest(binder), digest(source)
    if touch:
        page.set_viewport_size({'width': 768, 'height': 1024})
    panel = workspace(page, touch)
    panel.get_by_role('button', name='Next page').click()
    try:
        panel.get_by_text('No replaceable image uses on this page.').wait_for(timeout=30000)
    except PlaywrightTimeout as error:
        raise AssertionError(f'Image page 2 did not settle: {panel.inner_text()}') from error
    panel.get_by_role('button', name='Previous page').click()
    panel.locator('.edit-copy-image-target-list button').first.wait_for(timeout=30000)
    if not touch:
        first = panel.locator('.edit-copy-image-target-list button').first
        first.focus()
        page.keyboard.press('Enter')
        assert first.get_attribute('aria-pressed') == 'true', 'keyboard did not select image use'
    else:
        for control in panel.locator('.edit-copy-image-target-list button').all():
            box = control.bounding_box()
            assert box and box['height'] >= 44, box
    choose_second(page, panel, touch)
    panel.get_by_role('button', name='Choose replacement PNG…').click()
    panel.get_by_text(png.name).wait_for()
    assert str(png) not in panel.inner_text(), 'replacement path leaked to renderer'
    panel.get_by_role('button', name='Preview image replacement').click()
    preview = panel.get_by_role('region', name='Image edit preview')
    preview.wait_for(timeout=30000)
    assert preview.locator('.edit-copy-preview-images img').count() == 2
    assert preview.locator('.edit-copy-preview-images img').nth(0).get_attribute('src') != \
        preview.locator('.edit-copy-preview-images img').nth(1).get_attribute('src')
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / ('touch-preview.png' if touch else 'desktop-preview.png')))
    repick = panel.get_by_role('button', name='Choose another PNG…')
    repick.click()
    if not touch:
        panel.locator('.edit-copy-error').wait_for(timeout=30000)
    page.wait_for_function('() => !document.querySelector(".edit-copy-image-replacement button").disabled')
    assert preview.is_visible(), 'cancelled or invalid PNG lost the reviewed edit'
    assert repick.evaluate('el => el === document.activeElement')
    save_button = preview.get_by_role('button', name='Save image edited copy…')
    if touch:
        save_button.click()
    else:
        # Two same-task activations reach React before a disabled render.
        save_button.evaluate('button => { button.click(); button.click() }')
    panel.get_by_text('Image edited copy saved').wait_for(timeout=30000)
    assert edited.is_file() and digest(edited) != source_hash
    assert digest(source) == source_hash and digest(binder) == binder_hash
    edited_pixels(source, edited)
    panel.get_by_role('button', name='Done').click()
    assert not page.locator('.app').evaluate('node => node.inert')


def check_stale_png(page, png, edited):
    panel = workspace(page)
    choose_second(page, panel)
    panel.get_by_role('button', name='Choose replacement PNG…').click()
    Image.new('RGB', (200, 100), (0, 200, 50)).save(png)
    panel.get_by_role('button', name='Preview image replacement').click()
    panel.locator('.edit-copy-error').wait_for(timeout=30000)
    assert 'PNG changed' in panel.locator('.edit-copy-error').inner_text()
    assert not edited.exists(), 'stale PNG published an edited copy'
    panel.get_by_role('button', name='Choose another PNG…').click()
    panel.get_by_role('button', name='Preview image replacement').click()
    panel.get_by_role('region', name='Image edit preview').wait_for(timeout=30000)
    Image.new('RGB', (200, 100), (80, 100, 120)).save(png)
    panel.get_by_role('button', name='Save image edited copy…').click()
    panel.locator('.edit-copy-error').wait_for(timeout=30000)
    assert 'PNG changed' in panel.locator('.edit-copy-error').inner_text()
    assert not edited.exists(), 'PNG changed after preview was published'
    page.keyboard.press('Escape')
    panel.wait_for(state='hidden')


def check_stale_source(page, source, edited):
    panel = workspace(page)
    choose_second(page, panel)
    panel.get_by_role('button', name='Choose replacement PNG…').click()
    panel.get_by_role('button', name='Preview image replacement').click()
    panel.get_by_role('region', name='Image edit preview').wait_for(timeout=30000)
    with source.open('ab') as file:
        file.write(b'\n% source revision changed after preview\n')
    panel.get_by_role('button', name='Save image edited copy…').click()
    panel.locator('.edit-copy-error').wait_for(timeout=30000)
    assert 'PDF or replacement PNG changed' in panel.locator('.edit-copy-error').inner_text()
    assert not edited.exists(), 'stale source published an edited copy'
    page.keyboard.press('Escape')
    panel.wait_for(state='hidden')


def check_refusals(page, png, existing):
    panel = workspace(page)
    choose_second(page, panel)
    panel.get_by_role('button', name='Choose replacement PNG…').click()
    Image.new('RGBA', (200, 100), (20, 60, 215, 100)).save(png)
    panel.get_by_role('button', name='Choose another PNG…').click()
    panel.get_by_role('button', name='Preview image replacement').click()
    try:
        panel.locator('.edit-copy-error').filter(has_text='opaque 8-bit RGB PNG').wait_for(timeout=30000)
    except PlaywrightTimeout as error:
        raise AssertionError(f'Opacity refusal: {panel.inner_text()}') from error
    Image.new('RGB', (100, 100), (20, 60, 215)).save(png)
    panel.get_by_role('button', name='Choose another PNG…').click()
    panel.get_by_role('button', name='Preview image replacement').click()
    panel.locator('.edit-copy-error').filter(has_text='aspect ratio').wait_for(timeout=30000)
    Image.new('RGB', (200, 100), (20, 60, 215)).save(png)
    panel.get_by_role('button', name='Choose another PNG…').click()
    panel.get_by_role('button', name='Preview image replacement').click()
    panel.get_by_role('region', name='Image edit preview').wait_for(timeout=30000)
    existing.write_bytes(b'preexisting destination must survive')
    panel.get_by_role('button', name='Save image edited copy…').click()
    panel.locator('.edit-copy-error').filter(has_text='destination already exists').wait_for(timeout=30000)
    assert existing.read_bytes() == b'preexisting destination must survive'
    page.keyboard.press('Escape')
    panel.wait_for(state='hidden')


def check_restore(page, source, restored):
    click_pdf_tool(page, '.edit-copy-trigger')
    panel = page.locator('.edit-copy-workspace')
    panel.get_by_role('button', name='Choose a PDF…').click()
    panel.get_by_role('button', name='Restore original as a new copy…').wait_for(timeout=30000)
    panel.get_by_role('button', name='Restore original as a new copy…').click()
    assert 'choose a new destination and name' in panel.inner_text()
    panel.get_by_role('button', name='Choose prior PDF and save new copy…').click()
    panel.get_by_text('Original restored as a new copy').wait_for(timeout=30000)
    assert restored.is_file() and digest(restored) == digest(source)
    panel.get_by_role('button', name='Done').click()


def check_continue_image(root, binder, source, png):
    later, output = root / 'later.pdf', root / 'later-edited.pdf'
    subprocess.run([str(ENGINE_PY), '-c', '''
import sys, pikepdf
with pikepdf.open(sys.argv[1]) as pdf:
    pdf.pages.reverse()
    pdf.save(sys.argv[2])
''', str(source), str(later)], check=True)
    original = digest(later)
    with hidden_electron(APP, binder, root / 'profile-later', {
        'WPT_DEV_EDIT_COPY_SOURCE': str(later), 'WPT_DEV_IMAGE_COPY_PNG': str(png),
        'WPT_DEV_IMAGE_COPY_SAVE': str(output)
    }) as page:
        click_pdf_tool(page, '.edit-copy-trigger')
        panel = page.locator('.edit-copy-workspace')
        panel.get_by_role('button', name='Choose a PDF…').click()
        panel.get_by_role('button', name='Next page').click()
        panel.get_by_role('button', name='Image', exact=True).click()
        uses = panel.locator('.edit-copy-image-target-list button')
        uses.nth(2).wait_for(timeout=30000)
        choose_second(page, panel)
        panel.get_by_role('button', name='Choose replacement PNG…').click()
        panel.get_by_role('button', name='Preview image replacement').click()
        panel.get_by_role('button', name='Save image edited copy…').click()
        panel.get_by_role('button', name='Continue editing this copy').press('Enter')
        panel.locator('.edit-copy-source').filter(has_text=output.name).wait_for(timeout=30000)
        uses.nth(2).wait_for(timeout=30000)
        assert panel.get_by_label('Edit copy page number').input_value() == '2'
        for i, size in enumerate(['100 by 50', '200 by 100', '100 by 50']):
            assert size in uses.nth(i).get_attribute('aria-label')
        edited_pixels(later, output, index=1)
        assert not panel.locator('.edit-copy-image-target-list button[aria-pressed=true]').count()
        assert not panel.get_by_role('button', name='Preview image replacement').count()
        assert uses.first.evaluate('el => el === document.activeElement')
        assert digest(later) == original and digest(output) != original
        print('PASS continue image edit on saved page 2 with fresh image targets', flush=True)


def main():
    with hidden_test_directory('wpt-image-copy-') as root:
        binder, source, png = fixtures(root)
        if '--refusals-only' in sys.argv[1:]:
            with hidden_electron(APP, binder, root / 'profile-refusals', {
                'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_IMAGE_COPY_PNG': str(png),
                'WPT_DEV_IMAGE_COPY_SAVE': str(root / 'destination-exists.pdf')
            }) as page:
                check_refusals(page, png, root / 'destination-exists.pdf')
            print('PASS image copy refusal messages')
            return
        check_continue_image(root, binder, source, png)
        for name, touch in (('moved-desktop.pdf', False), ('moved-touch.pdf', True)):
            with hidden_electron(APP, binder, root / f'profile-{name[:-4]}', {
                'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_IMAGE_COPY_SAVE': str(root / name)
            }) as page:
                check_move(page, binder, source, root / name, touch)
        with hidden_electron(APP, binder, root / 'profile-placed-desktop', {
            'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_IMAGE_COPY_SAVE': str(root / 'placed-desktop.pdf')
        }) as page:
            check_place(page, binder, source, root / 'placed-desktop.pdf')
        with hidden_electron(APP, binder, root / 'profile-move-restore', {
            'WPT_DEV_EDIT_COPY_SOURCE': str(root / 'moved-desktop.pdf'),
            'WPT_DEV_EDIT_COPY_ORIGINAL': str(source),
            'WPT_DEV_EDIT_COPY_RESTORE': str(root / 'move-restored.pdf')
        }) as page:
            check_restore(page, source, root / 'move-restored.pdf')
        for name, touch in (('resized-desktop.pdf', False), ('resized-touch.pdf', True)):
            with hidden_electron(APP, binder, root / f'profile-{name[:-4]}', {
                'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_IMAGE_COPY_SAVE': str(root / name)
            }) as page:
                check_resize(page, binder, source, root / name, touch)
        with hidden_electron(APP, binder, root / 'profile-resize-restore', {
            'WPT_DEV_EDIT_COPY_SOURCE': str(root / 'resized-desktop.pdf'),
            'WPT_DEV_EDIT_COPY_ORIGINAL': str(source),
            'WPT_DEV_EDIT_COPY_RESTORE': str(root / 'resize-restored.pdf')
        }) as page:
            check_restore(page, source, root / 'resize-restored.pdf')
        bad_png = root / 'broken.png'
        bad_png.write_bytes(b'not a png')
        with hidden_electron(APP, binder, root / 'profile-desktop', {
            'WPT_DEV_IMAGE_COPY_REPICK': str(bad_png),
            'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_IMAGE_COPY_PNG': str(png),
            'WPT_DEV_IMAGE_COPY_SAVE': str(root / 'image-edited.pdf')
        }) as page:
            check_run(page, binder, source, png, root / 'image-edited.pdf')
        with hidden_electron(APP, binder, root / 'profile-touch', {
            'WPT_DEV_IMAGE_COPY_REPICK': 'cancel',
            'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_IMAGE_COPY_PNG': str(png),
            'WPT_DEV_IMAGE_COPY_SAVE': str(root / 'touch-edited.pdf')
        }) as page:
            check_run(page, binder, source, png, root / 'touch-edited.pdf', touch=True)
        with hidden_electron(APP, binder, root / 'profile-restore', {
            'WPT_DEV_EDIT_COPY_SOURCE': str(root / 'image-edited.pdf'),
            'WPT_DEV_EDIT_COPY_ORIGINAL': str(source),
            'WPT_DEV_EDIT_COPY_RESTORE': str(root / 'restored.pdf')
        }) as page:
            check_restore(page, source, root / 'restored.pdf')
        with hidden_electron(APP, binder, root / 'profile-stale', {
            'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_IMAGE_COPY_PNG': str(png),
            'WPT_DEV_IMAGE_COPY_SAVE': str(root / 'stale-refused.pdf')
        }) as page:
            check_stale_png(page, png, root / 'stale-refused.pdf')
        stale_source = root / 'stale-source.pdf'
        shutil.copyfile(source, stale_source)
        with hidden_electron(APP, binder, root / 'profile-stale-source', {
            'WPT_DEV_EDIT_COPY_SOURCE': str(stale_source), 'WPT_DEV_IMAGE_COPY_PNG': str(png),
            'WPT_DEV_IMAGE_COPY_SAVE': str(root / 'stale-source-refused.pdf')
        }) as page:
            check_stale_source(page, stale_source, root / 'stale-source-refused.pdf')
        with hidden_electron(APP, binder, root / 'profile-refusals', {
            'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_IMAGE_COPY_PNG': str(png),
            'WPT_DEV_IMAGE_COPY_SAVE': str(root / 'destination-exists.pdf')
        }) as page:
            check_refusals(page, png, root / 'destination-exists.pdf')
    print(f'PASS image Edit a copy desktop/touch/exact-use/move/resize/races/refusals; screenshots {SHOTS}')


if __name__ == '__main__':
    main()
