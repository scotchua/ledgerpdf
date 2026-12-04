"""Black-box hidden Electron check for binder Find over a synthetic reviewed binder.

Run from the repository root under spike/check_background_verification.py.
The fixture is copied; neither the original nor the disposable editable binder
may change as a result of searching.
"""

from hashlib import sha256
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import sys

from lib.hidden_cdp import hidden_electron, hidden_test_directory
from lib.binder_find_zoom import check_far_rotations


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
PYTHON = REPO / 'engine/.venv/bin/python'
SCREENSHOTS = os.environ.get('WPT_BINDER_FIND_SCREENSHOTS')


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def capture(page, name):
    if not SCREENSHOTS:
        return
    output = Path(SCREENSHOTS).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(output / name))


def saved_session(path):
    result = subprocess.run(
        [str(PYTHON), '-m', 'workpaper_engine.cli'],
        input=json.dumps({'cmd': 'open_binder', 'path': str(path)}),
        text=True, capture_output=True, cwd=REPO / 'engine', timeout=30,
        check=True,
    )
    payload = json.loads(result.stdout)
    assert payload['ok'] and payload['binder']['found'] and payload['binder']['payload_intact']
    return payload['binder']['session']


def fixture():
    """Use the existing four-receipt evidence generator, or an explicit example."""
    override = os.environ.get('WPT_BINDER_FIND_FIXTURE')
    if override:
        selected = Path(override).expanduser().resolve()
        assert selected.is_file(), selected
        return selected, None, []
    build = subprocess.run(['npm', 'run', 'build:mcp'], cwd=APP, text=True,
                           capture_output=True, timeout=60)
    assert build.returncode == 0, build.stdout + build.stderr
    generated = subprocess.run(['node', 'scripts/verify-evidence-tapes.mjs'], cwd=APP,
        env={**os.environ, 'WPT_KEEP_EVIDENCE_FIXTURE': '1'}, text=True,
        capture_output=True, timeout=180)
    assert generated.returncode == 0, generated.stdout + generated.stderr
    match = re.search(r'^Synthetic binder directory: (.+)$', generated.stdout, re.MULTILINE)
    assert match, generated.stdout
    directory = Path(match.group(1)).resolve()
    binder = directory / 'editable.pdf'
    sources = [directory / f'{name}.pdf' for name in ('summary', 'jan', 'feb', 'mar')]
    assert binder.is_file() and all(source.is_file() for source in sources)
    return binder, directory, sources


def raw_image_fixture(root):
    """Make a standalone PNG with no text layer, not a scanned PDF binder."""
    image = root / 'raw-image-receipt.png'
    code = '''
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
import pypdfium2 as pdfium
import sys
target = Path(sys.argv[1])
seed = target.with_suffix('.seed.pdf')
c = Canvas(str(seed), pagesize=(612, 792))
c.setFont('Helvetica-Bold', 30)
c.drawString(80, 620, 'RAW IMAGE RECEIPT')
c.setFont('Helvetica', 32)
c.drawString(310, 520, '4827.63')
c.save()
with pdfium.PdfDocument(seed) as document:
    document[0].render(scale=2.5).to_pil().convert('RGB').save(target)
seed.unlink()
'''
    made = subprocess.run([str(PYTHON), '-c', code, str(image)],
                          cwd=REPO / 'engine', text=True, capture_output=True, timeout=30)
    assert made.returncode == 0, made.stdout + made.stderr
    return image


def centered(page, selector):
    return page.evaluate('''selector => {
      const node = document.querySelector(selector);
      const view = document.querySelector('.sheet-scroll');
      if (!node || !view) return false;
      const a = node.getBoundingClientRect(), b = view.getBoundingClientRect();
      const x = (a.left + a.right) / 2, y = (a.top + a.bottom) / 2;
      return x >= b.left + 2 && x <= b.right - 2 &&
        y >= b.top + 2 && y <= b.bottom - 2;
    }''', selector)


def hit_position(page):
    return page.locator('.binder-find-highlight').evaluate('''node => ({
      left: parseFloat(node.style.left), top: parseFloat(node.style.top)
    })''')


def tap(page, selector):
    target = page.locator(selector)
    target.scroll_into_view_if_needed()
    box = target.bounding_box()
    assert box, selector
    x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
    cdp = page.context.new_cdp_session(page)
    try:
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart',
            'touchPoints': [{'x': x, 'y': y, 'id': 1}]})
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    finally:
        cdp.detach()


def check_native_find(page):
    page.wait_for_function("() => { const status=document.querySelector('.statusbar')?.textContent || ''; return status.includes('reviewed-receipts.pdf') && status.includes('saved'); }", timeout=30000)
    assert 'Open binder access: off' in page.locator('.statusbar').inner_text(), \
        'Find must work while live agent access is closed'
    page.keyboard.press('ControlOrMeta+f')
    panel = page.locator('.binder-find-panel')
    panel.wait_for()
    query = panel.locator('input[aria-label="Find in binder"]')
    assert query.evaluate('node => document.activeElement === node'), 'Cmd/Ctrl+F did not focus Find'
    query.fill('8,175.00')
    results = panel.locator('.binder-find-result')
    page.wait_for_function("() => document.querySelectorAll('.binder-find-result').length >= 2", timeout=20000)
    february = results.filter(has_text='February receipt')
    assert february.count() == 1, 'duplicate February figures must be distinguishable by printed row'
    assert 'Prior-year comparative' in results.filter(has_text='Prior-year comparative').inner_text()
    assert 'February receipt 8,175.00' in february.inner_text(), 'literal printed row context is missing'
    assert 'Native text' in february.inner_text(), february.inner_text()
    assert 'Page 2' in february.inner_text(), 'current binder page number is missing'
    assert 'Schedule B-2' in february.inner_text(), 'native source label was lost after repagination'
    february.click()
    highlight = page.locator('.page-slot[data-page-id="pg_6"] .binder-find-highlight')
    highlight.wait_for()
    page.wait_for_function("() => document.querySelector('.pagenum')?.value === '2'")
    position = hit_position(page)
    assert abs(position['left'] - 67.463) < .03 and abs(position['top'] - 70.063) < .03, position
    assert 'February receipt' in (highlight.get_attribute('data-find-label') or '')
    assert centered(page, '.page-slot[data-page-id="pg_6"] .binder-find-highlight')
    capture(page, 'february-desktop.png')

    # Keyboard cycling must target the other printed occurrence, then return.
    query.focus()
    query.press('Enter')
    page.wait_for_function('left => Math.abs(parseFloat(document.querySelector(".binder-find-highlight")?.style.left) - left) > .05',
                           arg=position['left'])
    query.press('Shift+Enter')
    page.wait_for_function('left => Math.abs(parseFloat(document.querySelector(".binder-find-highlight")?.style.left) - left) < .03',
                           arg=position['left'])
    panel.get_by_role('button', name='Previous match').click()
    panel.get_by_role('button', name='Next match').click()
    page.wait_for_function('left => Math.abs(parseFloat(document.querySelector(".binder-find-highlight")?.style.left) - left) < .03',
                           arg=position['left'])
    query.focus()
    query.press('Enter')
    query.press('Enter')
    assert query.evaluate('node => document.activeElement === node'), \
        'result reveal stole focus from the Find input after repeated Enter'
    page.keyboard.type('x')
    assert query.input_value().endswith('x'), 'typing after Enter did not continue in Find'

    query.fill('no such receipt marker anywhere')
    page.wait_for_function("() => document.querySelector('.binder-find-status')?.textContent?.includes('0 matches across')", timeout=20000)
    assert results.count() == 0
    query.press('Escape')
    panel.wait_for(state='hidden')
    assert page.locator('.binder-find-highlight').count() == 0
    page.locator('.review-count').click()
    drawer = page.locator('.review-drawer')
    drawer.wait_for()
    close = drawer.locator('.review-close')
    close.focus()
    page.keyboard.press('ControlOrMeta+f')
    assert drawer.is_visible() and panel.count() == 0, 'Find opened over a product modal'
    assert close.evaluate('node => document.activeElement === node'), 'Find stole modal keyboard focus'
    page.keyboard.press('Escape')
    drawer.wait_for(state='hidden')
    assert panel.count() == 0, 'Review Center Escape opened Find'


def check_result_validation_navigation_race(page):
    """A later manual page click wins over an in-flight single-hit recheck."""
    assert page.locator('.pagenum').input_value() == '2'
    page.keyboard.press('ControlOrMeta+f')
    panel = page.locator('.binder-find-panel')
    panel.wait_for()
    query = panel.locator('input[aria-label="Find in binder"]')
    query.fill('8,175.00')
    panel.locator('.binder-find-result').filter(has_text='February receipt').wait_for(timeout=20000)
    assert page.locator('.pagenav button[title^="Previous page"]').is_enabled()
    # Both normal click handlers run in one JS task. The first starts real IPC
    # validation; its Promise cannot resume until after the page button has
    # cancelled that selection and chosen page 1.
    page.evaluate('''() => {
      const result = [...document.querySelectorAll('.binder-find-result')]
        .find(node => node.textContent?.includes('February receipt'));
      const previous = document.querySelector('.pagenav button[title^="Previous page"]');
      if (!result || !previous || previous.disabled) throw new Error('Find race controls unavailable');
      result.click();
      previous.click();
    }''')
    page.wait_for_function("() => document.querySelector('.pagenum')?.value === '1'")
    page.wait_for_timeout(500)  # Let the real single-page IPC validation settle.
    assert page.locator('.pagenum').input_value() == '1', 'late Find result displaced manual navigation'
    assert page.locator('.binder-find-highlight').count() == 0, 'late Find result restored an old highlight'
    assert query.evaluate('node => document.activeElement === node'), 'late Find validation stole keyboard focus'
    assert panel.locator('.binder-find-result').count() >= 2, 'manual navigation unexpectedly closed Find'
    panel.locator('.binder-find-close').click()


def check_late_response_cancellation(page):
    # Only the dev renderer reads this opt-in seam. Packaged code ignores it.
    page.evaluate("window.__WPT_DEV_FIND_DELAY = {query: 'February receipt', ms: 800}")
    page.keyboard.press('ControlOrMeta+f')
    panel = page.locator('.binder-find-panel')
    panel.wait_for()
    query = panel.locator('input[aria-label="Find in binder"]')
    query.fill('February receipt')
    page.wait_for_timeout(260)  # Past the 180 ms debounce; the first reply waits in the dev seam.
    query.fill('no such receipt marker anywhere')
    page.wait_for_function("() => document.querySelector('.binder-find-status')?.textContent?.includes('0 matches across')", timeout=20000)
    page.wait_for_timeout(950)  # Past the first reply's 800 ms delay.
    assert panel.locator('.binder-find-result').count() == 0, 'a stale query displaced the newer empty result'
    assert page.locator('.binder-find-highlight').count() == 0

    query.fill('February receipt')
    page.wait_for_timeout(260)
    panel.locator('.binder-find-close').click()
    panel.wait_for(state='hidden')
    page.wait_for_timeout(950)
    assert panel.count() == 0 or not panel.is_visible(), 'a late result reopened Find after Close'
    assert page.locator('.binder-find-highlight').count() == 0
    page.evaluate('delete window.__WPT_DEV_FIND_DELAY')


def check_raw_image_ocr(page, image):
    try:
        page.wait_for_function("() => document.querySelectorAll('.page-slot').length === 1 && document.querySelector('.statusbar')?.textContent?.includes('1 page')", timeout=30000)
    except Exception as error:
        raise AssertionError(f'raw image did not import: {page.locator(".statusbar").inner_text()}') from error
    initial_status = page.locator('.statusbar').inner_text()
    assert 'Open binder access: off' in initial_status
    assert page.locator('.page-slot').count() == 1
    assert page.locator('.mark').count() == 0
    source_hash = digest(image)
    page.locator('.binder-find-trigger').click()
    panel = page.locator('.binder-find-panel')
    panel.wait_for()
    query = panel.locator('input[aria-label="Find in binder"]')
    query.fill('4827.63')
    panel.get_by_text(re.compile(r'1 image page requires? Include OCR\.')).wait_for()
    assert panel.locator('.binder-find-result').count() == 0
    assert 'No pages have a verified searchable source' in panel.locator('.binder-find-status').inner_text()

    panel.locator('input[aria-label="Include OCR"]').check()
    result = panel.locator('.binder-find-result').filter(has_text='4827.63')
    result.wait_for(timeout=30000)
    assert result.count() == 1, result.all_inner_texts()
    origin = result.locator('.binder-find-result-origin').inner_text()
    confidence = re.search(r'OCR\s*·\s*(\d+)% confidence', origin)
    assert confidence and 0 <= int(confidence.group(1)) <= 100, origin
    assert 'raw-image-receipt.png' in origin
    result.click()
    highlight = page.locator('.binder-find-highlight')
    highlight.wait_for(timeout=30000)
    assert '4827.63' in (highlight.get_attribute('data-find-label') or '')
    position = hit_position(page)
    assert 45 < position['left'] < 75 and 20 < position['top'] < 43, position
    assert centered(page, '.binder-find-highlight'), 'OCR jump missed the visible amount'
    capture(page, 'raw-image-ocr.png')
    assert digest(image) == source_hash, 'Find OCR modified the raw PNG source'
    assert page.locator('.mark').count() == 0, 'Find OCR placed a review mark'
    current_status = page.locator('.statusbar').inner_text()
    without_selection = lambda value: re.sub(r'\d+ selected', '<selection> selected', value)
    assert without_selection(current_status) == without_selection(initial_status), \
        f'Find OCR changed the unsaved binder state: {initial_status!r} -> {current_status!r}'
    panel.locator('.binder-find-close').click()


def check_touch_find(page):
    cdp = page.context.new_cdp_session(page)
    try:
        for width, height in [(1024, 768), (768, 1024)]:
            page.set_viewport_size({'width': width, 'height': height})
            cdp.send('Emulation.setDeviceMetricsOverride', {
                'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': False})
            cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
            cdp.send('Emulation.setEmulatedMedia', {'features': [
                {'name': 'pointer', 'value': 'coarse'}, {'name': 'hover', 'value': 'none'}]})
            assert page.evaluate("matchMedia('(pointer: coarse)').matches")
            trigger = page.locator('.touch-find-trigger')
            trigger.wait_for()
            assert trigger.is_visible() and trigger.bounding_box()['height'] >= 44
            tap(page, '.touch-find-trigger')
            panel = page.locator('.binder-find-panel')
            panel.wait_for()
            box = panel.bounding_box()
            assert box and box['x'] >= 0 and box['y'] >= 0 and box['x'] + box['width'] <= width + 2 \
                and box['y'] + box['height'] <= height + 2, (width, height, box)
            query = panel.locator('input[aria-label="Find in binder"]')
            query.fill('8,175.00')
            february = panel.locator('.binder-find-result').filter(has_text='February receipt')
            february.wait_for(timeout=20000)
            assert february.bounding_box()['height'] >= 44
            february.click()
            page.locator('.binder-find-highlight').wait_for()
            position = hit_position(page)
            assert abs(position['left'] - 67.463) < .03 and abs(position['top'] - 70.063) < .03, \
                (width, height, position)
            assert centered(page, '.binder-find-highlight'), (width, height)
            if (width, height) == (768, 1024):
                capture(page, 'february-tablet-portrait.png')
            close = panel.locator('.binder-find-close')
            assert close.bounding_box()['height'] >= 44
            tap(page, '.binder-find-close')
            panel.wait_for(state='hidden')
    finally:
        cdp.detach()


def main():
    if '--zoom-only' in sys.argv:
        with hidden_test_directory('ledgerpdf-binder-find-zoom-') as directory:
            check_far_rotations(APP, Path(directory))
        print('PASS hidden binder Find far-page zoom and rotations')
        return
    if '--raw-only' in sys.argv:
        with hidden_test_directory('ledgerpdf-binder-find-image-') as directory:
            root = Path(directory)
            image = raw_image_fixture(root)
            with hidden_electron(APP, None, root / 'profile', {'WPT_DEV_OPEN': str(image)}) as page:
                check_raw_image_ocr(page, image)
        print('PASS hidden raw-image Find OCR')
        return
    example, generated_dir, source_files = fixture()
    source_hashes = {source: digest(source) for source in source_files}
    try:
        with hidden_test_directory('ledgerpdf-binder-find-') as directory:
            root = Path(directory)
            binder = root / 'reviewed-receipts.pdf'
            shutil.copyfile(example, binder)
            original = digest(binder)
            before = saved_session(binder)
            assert len(before['pages']) == 4
            assert any('250.00' in item['detail'] for item in before.get('footingExceptions', []))
            with hidden_electron(APP, binder, root / 'profile') as page:
                source = root / '.reviewed-receipts.wpt-working.pdf'
                page.wait_for_function("() => { const status=document.querySelector('.statusbar')?.textContent || ''; return status.includes('reviewed-receipts.pdf') && status.includes('saved'); }", timeout=30000)
                assert source.is_file(), 'desktop source working copy was not created'
                source_hash = digest(source)
                check_native_find(page)
                check_result_validation_navigation_race(page)
                check_late_response_cancellation(page)
                check_touch_find(page)
                assert 'unsaved changes' not in page.locator('.statusbar').inner_text()
                tap(page, '.touch-review-nav button[aria-haspopup="dialog"]')
                drawer = page.locator('.review-drawer')
                drawer.wait_for()
                assert '250.00' in drawer.locator('.footing-exception').inner_text(), \
                    'search changed the open footing exception in the live session'
                drawer.locator('.review-close').click()
                assert digest(source) == source_hash, 'Find modified the source PDF'
            assert digest(binder) == original, 'Find modified the editable binder'
            assert saved_session(binder) == before, 'Find changed the saved review session'
        assert {source: digest(source) for source in source_files} == source_hashes, \
            'Find modified an original receipt source'
        with hidden_test_directory('ledgerpdf-binder-find-image-') as directory:
            root = Path(directory)
            image = raw_image_fixture(root)
            with hidden_electron(APP, None, root / 'profile', {'WPT_DEV_OPEN': str(image)}) as page:
                check_raw_image_ocr(page, image)
        with hidden_test_directory('ledgerpdf-binder-find-zoom-') as directory:
            check_far_rotations(APP, Path(directory))
    finally:
        if generated_dir:
            shutil.rmtree(generated_dir, ignore_errors=True)
    print('PASS hidden binder Find: keyboard, native duplicate geometry, touch reachability, read-only binder/source and open $250')


if __name__ == '__main__':
    main()
