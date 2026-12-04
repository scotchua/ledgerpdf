"""Hidden Electron touch-emulation check for the evidence review layout.

This measures Chromium touch emulation at three viewport sizes, plus desktop
pointer layout. It does not claim physical iPad or Pencil coverage.
"""
from hashlib import sha256
from pathlib import Path
import os
import re
import shutil
import subprocess

from lib.hidden_cdp import hidden_electron, hidden_test_directory

APP = Path(__file__).resolve().parents[1]
FIXTURE_OVERRIDE = os.environ.get('WPT_TOUCH_REVIEW_FIXTURE')
SCREENSHOTS = APP.parent / 'spike/out/touch-review'
TAP_CDP = None


def tap(page, selector, index=0):
    node = page.locator(selector).nth(index)
    in_pad = node.evaluate("el => !!el.closest('.keypad')")
    if in_pad:
        page.locator('.keypad').evaluate('el => el.scrollTop = 0')
    else:
        node.scroll_into_view_if_needed()
    if node.evaluate("el => !!el.closest('.kp-tape, .kp-source-picker')"):
        node.evaluate('''el => { const pane = el.closest('.kp-tape, .kp-source-picker');
          const target = el.getBoundingClientRect(); const view = pane.getBoundingClientRect();
          pane.scrollTop += target.top - view.top - (view.height - target.height) / 2;
        }''')
        page.wait_for_timeout(80)
    box = node.bounding_box()
    assert box, selector
    x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
    cdp = TAP_CDP or page.context.new_cdp_session(page)
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y, 'id': 1}]})
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    page.wait_for_timeout(100)
    if TAP_CDP is None:
        cdp.detach()


SAVED = """() => { const text = document.querySelector('.statusbar .muted')?.textContent || '';
  return / · saved(?: ·|$)/.test(text) && !text.includes('unsaved'); }"""
UNSAVED = """() => (document.querySelector('.statusbar .muted')?.textContent || '').includes('unsaved changes')"""


def wait_saved(page, binder=None, before=None):
    # 'unsaved changes' and 'unsaved binder' both contain the word 'saved', so
    # match the exact saved state, then wait for the file itself to change.
    page.wait_for_function(SAVED, timeout=30000)
    if binder is not None:
        deadline = 150
        while sha256(binder.read_bytes()).hexdigest() == before and deadline:
            page.wait_for_timeout(100)
            deadline -= 1
        assert sha256(binder.read_bytes()).hexdigest() != before, 'status says saved but the binder was not written'


def band(page):
    """The part of the keypad a finger can actually reach without scrolling."""
    return page.evaluate('''() => {
      const pad = document.querySelector('.keypad').getBoundingClientRect();
      const title = document.querySelector('.kp-title').getBoundingClientRect();
      const memory = document.querySelector('.kp-memory');
      const pinned = memory && getComputedStyle(memory).position === 'sticky';
      return {top: Math.max(pad.top, title.bottom), left: pad.left, right: pad.right,
        bottom: Math.min(pad.bottom, pinned ? memory.getBoundingClientRect().top : pad.bottom)}; }''')


def fully_in_band(page, node):
    box, view = node.bounding_box(), band(page)
    return bool(box) and box['y'] >= view['top'] - 1 and box['y'] + box['height'] <= view['bottom'] + 1


def touch_scroll(page, cdp, distance):
    """A real finger swipe on the keypad. Positive distance scrolls back up."""
    view = band(page)
    cdp.send('Input.synthesizeScrollGesture', {'x': (view['left'] + view['right']) / 2,
        'y': (view['top'] + view['bottom']) / 2, 'yDistance': distance,
        'gestureSourceType': 'touch', 'speed': 700, 'preventFling': True})
    page.wait_for_timeout(120)


def owns_center(node):
    return node.evaluate('''el => { const r = el.getBoundingClientRect();
      const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
      return !!hit && el.contains(hit); }''')


def assert_february(page):
    page.locator('.page-slot[data-page-id="pg_6"] .source-highlight').wait_for()
    page.wait_for_function("() => document.querySelector('.pagenum')?.value === '2'")
    highlight = page.locator('.page-slot[data-page-id="pg_6"] .source-highlight')
    assert 'February receipt' in (highlight.get_attribute('data-source-label') or ''), 'source needs the verified row label'
    assert highlight.evaluate("""node => Math.abs(parseFloat(node.style.left) - 67.463) < .02 &&
      Math.abs(parseFloat(node.style.top) - 70.063) < .02"""), 'selected comparative figure instead of February receipt'
    page.wait_for_function("""() => { const hit=document.querySelector('.source-highlight')?.getBoundingClientRect();
      const view=document.querySelector('.sheet-scroll')?.getBoundingClientRect();
      if (!hit || !view) return false;
      const x=(hit.left+hit.right)/2, y=(hit.top+hit.bottom)/2;
      return x>=view.left && x<=view.right && y>=view.top && y<=view.bottom; }""", timeout=10000)


def check_offscreen_touch(page, cdp):
    """Reach the February row by finger scrolling, prove it owns its coordinates, then tap it."""
    for width, height in [(600, 900), (600, 520)]:
        page.set_viewport_size({'width': width, 'height': height})
        cdp.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height,
            'deviceScaleFactor': 1, 'mobile': False})
        page.wait_for_timeout(150)
        if page.locator('.keypad.show-footed-details').count():
            tap(page, '.kp-details-toggle')
        rows = page.locator('.kp-review-source')
        assert rows.count() == 3
        feb = rows.nth(1)
        page.locator('.keypad').evaluate('el => el.scrollTop = 0')
        # Two rows are visible before any scrolling at the portrait size.
        if height >= 900:
            assert fully_in_band(page, rows.nth(0)) and fully_in_band(page, feb), (width, height, band(page))
        # Finger-scroll down until the February row has left the visible band.
        for _ in range(6):
            if not fully_in_band(page, feb):
                break
            touch_scroll(page, cdp, -400)
        assert not fully_in_band(page, feb), (width, height, 'February row never left the band')
        before_top = page.locator('.keypad').evaluate('el => el.scrollTop')
        assert before_top > 0, 'finger scroll did not move the keypad'
        # Finger-scroll back until it is reachable; the keypad, not a script, moves.
        for _ in range(20):
            if fully_in_band(page, feb):
                break
            touch_scroll(page, cdp, 60)
        assert fully_in_band(page, feb), (width, height, band(page), feb.bounding_box())
        box = feb.bounding_box()
        assert box['height'] >= 44, box
        assert owns_center(feb), (width, height, 'another control owns the February row coordinates')
        x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y, 'id': 1}]})
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
        page.wait_for_timeout(100)
        assert_february(page)
        back = boxes(page)['back']
        assert back and back['height'] >= 44, back
        tap(page, '.kp-title button[title="Return to this tape"]')
        page.wait_for_function("() => document.querySelector('.pagenum')?.value === '4'", timeout=10000)
        assert page.locator('.source-highlight').count() == 0


def boxes(page):
    return page.evaluate('''() => {
      const box = selector => { const node = document.querySelector(selector); if (!node) return null;
        const r = node.getBoundingClientRect(); return {x:r.x,y:r.y,width:r.width,height:r.height,right:r.right,bottom:r.bottom}; };
      return {pdf:box('.pageview'), sheet:box('.sheet-scroll'), keypad:box('.keypad'),
        nav:box('.touch-review-nav'), source:box('.kp-review-source'),
        back:box('.kp-title button[title="Return to this tape"]'), review:box('.touch-review-nav button[aria-haspopup="dialog"]')};
    }''')


def open_tape(page):
    page.locator('.pagenum').fill('4')
    page.wait_for_function("() => document.querySelector('.pagenum')?.value === '4'")
    page.locator('.page-slot[data-page-id="pg_2"] .tape').wait_for()
    tap(page, '.page-slot[data-page-id="pg_2"] .tape')
    page.locator('.keypad').wait_for()


def touch_mode(page, width, height, cdp):
    page.set_viewport_size({'width': width, 'height': height})
    cdp.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height,
        'deviceScaleFactor': 1, 'mobile': False})
    cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
    cdp.send('Emulation.setEmulatedMedia', {'features': [
        {'name': 'pointer', 'value': 'coarse'}, {'name': 'hover', 'value': 'none'}]})
    assert page.evaluate("matchMedia('(pointer: coarse)').matches"), 'coarse pointer media did not apply'
    assert page.evaluate('innerWidth') == width and page.evaluate('innerHeight') == height, 'viewport dimensions changed by emulation'
    page.wait_for_timeout(150)
    layout = boxes(page)
    assert layout['pdf'] and layout['keypad'] and layout['nav']
    assert layout['source']['height'] >= 44, layout
    assert page.locator('.kp-review-source').count() == 3
    assert all(page.locator('.kp-review-source').nth(i).is_visible() for i in range(3))
    assert layout['review']['height'] >= 44, layout
    if width > height and width > 820:
        assert layout['pdf']['right'] <= layout['keypad']['x'] + 2, layout
        assert layout['pdf']['width'] >= 500, layout
    else:
        assert layout['pdf']['bottom'] <= layout['keypad']['y'] + 2, layout
        assert layout['sheet']['height'] >= 180, layout
    return layout


def check(page, binder, original_hash):
    global TAP_CDP
    wait_saved(page)
    open_tape(page)
    cdp = page.context.new_cdp_session(page)
    TAP_CDP = cdp
    measurements = {}
    for width, height in [(1024, 768), (768, 1024), (600, 900)]:
        layout = touch_mode(page, width, height, cdp)
        measurements[f'{width}x{height}'] = {key: value for key, value in layout.items() if key in ('pdf','keypad','source','review')}
        tap(page, '.kp-review-source', 1)
        assert_february(page)
        if width in (1024, 768):
            SCREENSHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SCREENSHOTS / ('february-landscape.png' if width == 1024 else 'february-portrait.png')))
        back = boxes(page)['back']
        assert back and back['height'] >= 44, back
        tap(page, '.kp-title button[title="Return to this tape"]')
        page.wait_for_function("() => document.querySelector('.pagenum')?.value === '4'", timeout=10000)
        assert page.locator('.source-highlight').count() == 0
        if width in (1024, 768):
            SCREENSHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SCREENSHOTS / ('landscape.png' if width == 1024 else 'portrait.png')))
    # Two rows must be reachable at the tested portrait size without scrolling.
    touch_mode(page, 768, 1024, cdp)
    page.locator('.keypad').evaluate('el => el.scrollTop = 0')
    first_rows = page.locator('.kp-review-source')
    assert fully_in_band(page, first_rows.nth(0)) and fully_in_band(page, first_rows.nth(1)), band(page)
    assert owns_center(first_rows.nth(1)), 'another control owns the second evidence row'
    check_offscreen_touch(page, cdp)
    touch_mode(page, 600, 900, cdp)
    assert sha256(binder.read_bytes()).hexdigest() == original_hash, 'layout or source navigation changed the binder'
    tap(page, '.kp-details-toggle')
    assert page.locator('.kp-tape').is_visible() and page.locator('.kp-source-button').count() == 3
    tap(page, '.kp-details-toggle')
    assert page.locator('.kp-review-list').is_visible() and page.locator('.kp-foot button').is_visible()
    tap(page, '.kp-details-toggle')
    tap(page, '.kp-source-controls button[title="Unlink this line"]', 1)
    tap(page, '.kp-details-toggle')
    assert 'Link source' in page.locator('.kp-review-source').nth(1).inner_text()
    tap(page, '.kp-review-source', 1)
    picker = page.locator('.kp-source-picker')
    picker.wait_for()
    assert picker.is_visible() and picker.locator('.kp-source-head button').is_visible()
    assert picker.bounding_box()['y'] >= page.locator('.keypad').bounding_box()['y']
    picker.locator('select').select_option('pg_6')
    page.wait_for_function("() => document.querySelectorAll('.kp-source-list button').length === 2")
    assert 'February receipt' in picker.locator('.kp-source-list button').nth(1).inner_text()
    tap(page, '.kp-source-list button', 1)
    assert picker.count() == 0 and 'View source' in page.locator('.kp-review-source').nth(1).inner_text()
    tap(page, '.touch-review-nav button', 1)  # Outline
    assert page.locator('.side').is_visible()
    tap(page, '.touch-outline-head button')
    tap(page, '.touch-review-nav button', 2)  # Pages
    assert page.locator('.rail').is_visible()
    tap(page, '.touch-review-nav button', 2)
    tap(page, '.touch-review-nav button', 0)  # All desktop tools remain available.
    assert page.locator('.toolbar').is_visible()
    tap(page, '.touch-review-nav button', 0)
    tap(page, '.touch-review-nav button[aria-haspopup="dialog"]')
    drawer = page.locator('.review-drawer')
    drawer.wait_for()
    assert '250.00' in drawer.locator('.footing-exception').inner_text()
    assert '2\nOPEN ITEMS' in drawer.locator('.review-overview').inner_text()
    tap(page, '.review-actions button', 1)  # Reviewed on flagged summary
    assert '1\nOPEN ITEMS' in drawer.locator('.review-overview').inner_text()
    assert '250.00' in drawer.locator('.footing-exception').inner_text()
    assert page.locator('.touch-review-nav button[aria-haspopup="dialog"]').inner_text() == 'Review · 1 open'
    tap(page, '.review-close')
    tap(page, '.touch-review-nav button', 0)
    # Marking Reviewed leaves unsaved changes until the explicit Save lands.
    page.wait_for_function(UNSAVED, timeout=10000)
    assert not page.evaluate(SAVED), 'status claims saved while changes are pending'
    tap(page, '.savemenu .sm-main')
    wait_saved(page, binder, original_hash)
    assert not page.evaluate(UNSAVED)
    tap(page, '.touch-review-nav button', 0)
    # A narrow fine-pointer desktop uses the same compact controls; the normal
    # full-width desktop still keeps its three-column pointer layout.
    cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
    cdp.send('Emulation.setEmulatedMedia', {'features': []})
    for width in (1099, 1000, 900, 821, 820):
        page.set_viewport_size({'width': width, 'height': 700})
        cdp.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': 700,
            'deviceScaleFactor': 1, 'mobile': False})
        page.wait_for_timeout(100)
        layout = boxes(page)
        assert page.locator('.touch-review-nav').is_visible(), width
        assert page.locator('.kp-review-source').count() == 3
        assert layout['pdf']['width'] >= 490 or width == 820, layout
        if width > 820:
            assert layout['pdf']['right'] <= layout['keypad']['x'] + 2, layout
            assert layout['source']['height'] >= 44, layout
        else:
            assert layout['pdf']['bottom'] <= layout['keypad']['y'] + 2, layout
        measurements[f'fine-{width}x700'] = {'pdf':layout['pdf'], 'keypad':layout['keypad']}
    page.set_viewport_size({'width': 1000, 'height': 700})
    cdp.send('Emulation.setDeviceMetricsOverride', {'width': 1000, 'height': 700,
        'deviceScaleFactor': 1, 'mobile': False})
    page.locator('.touch-review-nav button').nth(0).click()
    page.locator('.statusmenu > button').click()
    menu = page.locator('.st-menu')
    assert menu.is_visible()
    assert menu.evaluate("node => { const r=node.getBoundingClientRect(); return r.left>=0 && r.top>=0 && r.right<=innerWidth && r.top<innerHeight }")
    page.locator('.statusmenu > button').click()
    page.locator('.savemenu .sm-main').click()
    wait_saved(page)
    page.locator('.touch-review-nav button').nth(0).click()
    page.set_viewport_size({'width': 600, 'height': 900})
    cdp.send('Emulation.setDeviceMetricsOverride', {'width': 600, 'height': 900,
        'deviceScaleFactor': 1, 'mobile': False})
    page.wait_for_timeout(150)
    assert page.locator('.touch-review-nav').is_visible()
    assert page.locator('.kp-review-list').is_visible()
    assert page.locator('.pageview').bounding_box()['height'] >= 300
    page.set_viewport_size({'width': 1440, 'height': 900})
    cdp.send('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 900,
        'deviceScaleFactor': 1, 'mobile': False})
    cdp.detach()
    page.wait_for_timeout(150)
    assert page.locator('.touch-review-nav').is_hidden()
    assert page.locator('.side').is_visible() and page.locator('.rail').is_visible()
    desktop = boxes(page)
    assert desktop['pdf']['x'] > 200 and desktop['keypad']['x'] > desktop['pdf']['x']
    title = page.locator('.kp-title').bounding_box()
    start = boxes(page)['keypad']
    x, y = title['x'] + 25, title['y'] + title['height'] / 2
    pen = page.context.new_cdp_session(page)
    pen.send('Input.dispatchMouseEvent', {'type':'mousePressed','x':x,'y':y,
        'button':'left','buttons':1,'pointerType':'pen','clickCount':1})
    pen.send('Input.dispatchMouseEvent', {'type':'mouseMoved','x':x-45,'y':y+25,
        'button':'left','buttons':1,'pointerType':'pen'})
    pen.send('Input.dispatchMouseEvent', {'type':'mouseReleased','x':x-45,'y':y+25,
        'button':'left','buttons':0,'pointerType':'pen','clickCount':1})
    pen.detach()
    page.wait_for_timeout(100)
    moved = boxes(page)['keypad']
    assert moved['x'] < start['x'] - 20 and moved['y'] > start['y'] + 10, (start,moved)
    return measurements


if __name__ == '__main__':
    fixture = Path(FIXTURE_OVERRIDE).expanduser() if FIXTURE_OVERRIDE else None
    generated = None
    if fixture and not fixture.is_file():
        raise FileNotFoundError(f'WPT_TOUCH_REVIEW_FIXTURE does not exist: {fixture}')
    if fixture is None:
        # The existing evidence regression generates the same rotated,
        # repaginated four-page binder with the correct February duplicate.
        subprocess.run(['npm', 'run', 'build:mcp'], cwd=APP, check=True, capture_output=True)
        result = subprocess.run(['node', str(APP / 'scripts/verify-evidence-tapes.mjs')],
            cwd=APP, check=True, capture_output=True, text=True,
            env={**os.environ, 'WPT_KEEP_EVIDENCE_FIXTURE': '1'})
        match = re.search(r'Synthetic binder directory: (.+)', result.stdout)
        assert match, result.stdout
        generated = Path(match.group(1).strip())
        fixture = generated / 'editable.pdf'
    try:
        with hidden_test_directory('ledgerpdf-touch-review-') as root:
            binder = root / 'touch-review.pdf'
            shutil.copyfile(fixture, binder)
            before = sha256(binder.read_bytes()).hexdigest()
            with hidden_electron(APP, binder, root / 'profile') as page:
                observed = check(page, binder, before)
            assert sha256(binder.read_bytes()).hexdigest() != before, 'explicit Save did not persist review status'
            with hidden_electron(APP, binder, root / 'reopened-profile') as page:
                wait_saved(page)
                page.get_by_role('button', name='Review binder', exact=True).click()
                drawer = page.locator('.review-drawer')
                drawer.wait_for()
                assert '250.00' in drawer.locator('.footing-exception').inner_text()
                assert '1\nOPEN ITEMS' in drawer.locator('.review-overview').inner_text()
                drawer.locator('.review-tabs button').nth(1).click()
                reviewed = drawer.locator('.review-status-list > div').filter(has_text='Reviewed').first
                assert int(reviewed.locator('b').inner_text()) >= 1
            print('Touch emulation measurements:', observed)
            print('Touch emulation screenshots:', SCREENSHOTS / 'landscape.png', SCREENSHOTS / 'portrait.png',
                SCREENSHOTS / 'february-landscape.png', SCREENSHOTS / 'february-portrait.png')
    finally:
        if generated:
            shutil.rmtree(generated, ignore_errors=True)
    print('PASS hidden touch emulation: landscape, portrait, split, desktop pointer, exact February source and return, Reviewed with $250 open after save/reopen')
