"""Hidden desktop/touch acceptance for read-only Compare pages.

Run under spike/check_background_verification.py. All PDFs and profiles are
synthetic and disposable; screenshots remain in spike/out/compare-pages.
"""

from hashlib import sha256
from pathlib import Path

from reportlab.pdfgen.canvas import Canvas
from playwright.sync_api import expect

from lib.binder_toolbar import click_command
from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
SHOTS = REPO / 'spike/out/compare-pages'


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def make_pdf(path, pages):
    canvas = Canvas(str(path), pagesize=(612, 792))
    for title, amount in pages:
        if title is not None:
            canvas.setFont('Helvetica-Bold', 18)
            canvas.drawString(72, 720, title)
            canvas.setFont('Helvetica', 15)
            if isinstance(amount, tuple):
                for index, line in enumerate(amount):
                    canvas.drawString(85, 615 - index * 24, line)
            else:
                canvas.drawString(85, 615, f'Operating revenue {amount}')
        canvas.showPage()
    canvas.save()


def open_compare(page, trigger):
    click_command(page, trigger)
    workspace = page.locator('.compare-workspace')
    workspace.wait_for()
    assert page.locator('.app').evaluate('node => node.inert'), 'open binder was not inert'
    workspace.get_by_role('button', name='Choose before PDF…').click()
    workspace.locator('section[aria-label="Before PDF"] .compare-file strong').get_by_text('before.pdf').wait_for(timeout=30000)
    workspace.get_by_role('button', name='Choose after PDF…').click()
    workspace.locator('section[aria-label="After PDF"] .compare-file strong').get_by_text('after.pdf').wait_for(timeout=30000)
    assert 'Different PDF revisions selected' in workspace.inner_text()
    return workspace


def set_pages(workspace, before, after):
    left = workspace.locator('input[aria-label="Before physical page number"]')
    right = workspace.locator('input[aria-label="After physical page number"]')
    left.fill(str(before))
    left.press('Enter')
    right.fill(str(after))
    right.press('Enter')
    assert left.input_value() == str(before) and right.input_value() == str(after)


def compare(workspace):
    workspace.get_by_role('button', name='Compare selected pages').click()
    result = workspace.locator('.compare-result')
    result.wait_for(timeout=30000)
    expect(workspace.locator('.compare-primary')).to_be_enabled(timeout=30000)
    assert not workspace.locator('.compare-primary').evaluate('node => node.disabled')
    return result


def page_images(result, stacked=False):
    figures = result.locator('.compare-images figure')
    assert figures.count() == 2
    left = figures.nth(0).bounding_box()
    right = figures.nth(1).bounding_box()
    if stacked:
        assert left and right and left['y'] + left['height'] <= right['y'] + 2, 'portrait pages did not stack'
        assert left['width'] >= 600 and right['width'] >= 600, 'portrait pages are too narrow to read'
    else:
        assert left and right and left['x'] + left['width'] <= right['x'] + 2, 'before/after pages overlap or are not side by side'
    assert result.locator('.compare-images img').count() == 2


def check_desktop(page, before, after):
    before_hash, after_hash = digest(before), digest(after)
    page.wait_for_function("() => document.querySelectorAll('.page-slot').length === 5", timeout=30000)
    binder_pages = page.locator('.page-slot').count()
    workspace = open_compare(page, '.compare-trigger')
    page.keyboard.press('ControlOrMeta+Shift+e')
    assert workspace.is_visible() and not page.locator('.edit-copy-workspace').count()
    assert 'of 5' in workspace.locator('section[aria-label="Before PDF"] .compare-page-control').inner_text()
    assert 'of 6' in workspace.locator('section[aria-label="After PDF"] .compare-page-control').inner_text()

    # Different PDF hashes can still render the same selected physical pages.
    initial = compare(workspace)
    assert 'No native text change found' in initial.inner_text()
    assert 'No sampled appearance change found' in initial.inner_text()
    assert 'Different PDF revisions selected' in workspace.inner_text()

    # An inserted after-page shifts the matching workpaper from page 2 to 3.
    set_pages(workspace, 2, 3)
    workspace.locator('.compare-primary').click()
    page.keyboard.press('Enter')
    assert workspace.is_visible(), 'Enter during comparison closed the workspace'
    result = workspace.locator('.compare-result')
    result.wait_for(timeout=30000)
    expect(workspace.locator('.compare-primary')).to_be_enabled(timeout=30000)
    assert workspace.evaluate('node => node.contains(document.activeElement)'), 'focus left the workspace during comparison'
    assert not workspace.get_by_role('button', name='Close Compare pages').evaluate('node => node === document.activeElement'), 'fallback focus landed on Close'
    assert 'Native text changed' in result.inner_text()
    assert 'Sampled appearance changed' in result.inner_text()
    assert 'Page geometry unchanged' in result.inner_text()
    assert '8,175.00' in result.locator('section[aria-label="Removed native text lines"]').inner_text()
    assert '8,125.00' in result.locator('section[aria-label="Added native text lines"]').inner_text()
    assert 'physical page 2' in result.locator('.compare-images figcaption').nth(0).inner_text()
    assert 'physical page 3' in result.locator('.compare-images figcaption').nth(1).inner_text()
    page_images(result)
    assert result.locator('.compare-findings span').count() == 5
    assert 'ink/transparency' in result.inner_text().lower()
    workspace.screenshot(path=str(SHOTS / 'desktop.png'))
    result.get_by_role('button', name='Show difference view').click()
    result.locator('.compare-diff-control img').wait_for()
    workspace.screenshot(path=str(SHOTS / 'difference.png'))

    # Blank layers remain a complete native-text comparison, with visible pages compared.
    set_pages(workspace, 4, 5)
    blank = compare(workspace)
    assert 'Neither page has native text' in blank.inner_text()
    assert 'No native text on either page' in blank.inner_text()
    assert 'No OCR was run' in blank.inner_text()
    assert 'No sampled appearance change found' in blank.inner_text()
    set_pages(workspace, 4, 3)
    one_blank = compare(workspace)
    assert 'Before page has no native text' in one_blank.inner_text()
    assert 'Native text changed' in one_blank.inner_text()
    set_pages(workspace, 5, 6)
    reordered = compare(workspace)
    assert 'Line order changed' in reordered.inner_text()
    assert reordered.locator('section[aria-label="Removed native text lines"]').count() == 0
    assert reordered.locator('section[aria-label="Added native text lines"]').count() == 0
    set_pages(workspace, 2, 3)
    compare(workspace)

    # Same JS task: comparison IPC cannot settle before the later page choice.
    page.evaluate('''() => {
      document.querySelector('.compare-primary').click();
      document.querySelector('section[aria-label="After PDF"] .compare-page-control button:last-child').click();
    }''')
    page.wait_for_function("() => document.querySelector('input[aria-label=\"After physical page number\"]')?.value === '4'")
    page.wait_for_timeout(650)
    assert result.count() == 0, 'late comparison replaced a newer page selection'
    set_pages(workspace, 2, 3)
    compare(workspace)
    assert digest(before) == before_hash and digest(after) == after_hash, 'comparison wrote a selected PDF'
    assert page.locator('.page-slot').count() == binder_pages, 'comparison changed the open binder'
    page.evaluate('document.activeElement?.blur()')
    page.keyboard.press('Tab')
    assert workspace.evaluate('node => node.contains(document.activeElement)'), 'Tab did not return focus to comparison'
    workspace.focus()
    page.keyboard.press('Shift+Tab')
    assert workspace.evaluate('''node => {
      const controls = [...node.querySelectorAll('button:not(:disabled), input:not(:disabled)')]
        .filter(item => item.offsetParent !== null)
      return document.activeElement === controls.at(-1)
    }'''), 'Shift+Tab from the neutral dialog did not reach its last control'
    page.evaluate('document.activeElement?.blur()')
    page.keyboard.press('Escape')
    workspace.wait_for(state='hidden')
    assert not page.locator('.app').evaluate('node => node.inert')
    assert page.locator('.binder-review-bar .pdf-tools-trigger').evaluate('node => document.activeElement === node'), 'focus did not return to the PDF tools control'
    assert page.locator('.pdf-tools-menu').count() == 0, 'PDF tools menu stayed open'


def touch_at(cdp, bounds):
    x, y = bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})


def check_touch(page):
    cdp = page.context.new_cdp_session(page)
    try:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
        for width, height, name in ((1024, 768, 'touch-landscape.png'), (768, 1024, 'touch-portrait.png')):
            page.set_viewport_size({'width': width, 'height': height})
            tools = page.locator('.touch-review-nav button').filter(has_text='Tools')
            touch_at(cdp, tools.bounding_box())
            menu = page.locator('.touch-compare-menu')
            menu.wait_for(state='visible')
            touch_at(cdp, menu.bounding_box())
            workspace = page.locator('.compare-workspace')
            workspace.wait_for()
            assert page.evaluate("matchMedia('(pointer: coarse)').matches"), 'touch emulation inactive'
            for selector in ('button[aria-label="Close Compare pages"]', '.compare-file button', '.compare-page-control button'):
                assert workspace.locator(selector).first.bounding_box()['height'] >= 43, selector
            workspace.get_by_role('button', name='Choose before PDF…').click()
            workspace.locator('section[aria-label="Before PDF"] .compare-file strong').get_by_text('before.pdf').wait_for(timeout=30000)
            workspace.get_by_role('button', name='Choose after PDF…').click()
            workspace.locator('section[aria-label="After PDF"] .compare-file strong').get_by_text('after.pdf').wait_for(timeout=30000)
            set_pages(workspace, 2, 3)
            result = compare(workspace)
            assert 'Native text changed' in result.inner_text()
            page_images(result, stacked=height > width)
            assert workspace.evaluate('node => node.scrollWidth <= node.clientWidth + 2'), 'touch comparison overflows horizontally'
            workspace.screenshot(path=str(SHOTS / name))
            if height > width:
                result.locator('.compare-images figure').nth(1).scroll_into_view_if_needed()
                workspace.screenshot(path=str(SHOTS / 'touch-portrait-after.png'))
            workspace.get_by_role('button', name='Close Compare pages').click()
            workspace.wait_for(state='hidden')
    finally:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
        cdp.detach()


def check_empty(page):
    assert page.locator('.page-slot').count() == 0
    workspace = open_compare(page, '.compare-empty-trigger')
    result = compare(workspace)
    assert 'No sampled appearance change found' in result.inner_text()
    workspace.get_by_role('button', name='Close Compare pages').click()
    workspace.wait_for(state='hidden')


def main():
    SHOTS.mkdir(parents=True, exist_ok=True)
    with hidden_test_directory('wpt-compare-pages-') as root:
        before = root / 'before.pdf'
        after = root / 'after.pdf'
        make_pdf(before, [('Cover', '100.00'), ('Workpaper', '8,175.00'), ('End', '50.00'),
                          (None, None), ('Order pair', ('Alpha', 'Beta'))])
        make_pdf(after, [('Cover', '100.00'), ('Inserted schedule', '7.00'),
                         ('Workpaper', '8,125.00'), ('End', '50.00'), (None, None),
                         ('Order pair', ('Beta', 'Alpha'))])
        with hidden_electron(APP, None, root / 'profile-binder', {
            'WPT_DEV_OPEN': str(before), 'WPT_DEV_COMPARE_BEFORE': str(before), 'WPT_DEV_COMPARE_AFTER': str(after)
        }) as page:
            check_desktop(page, before, after)
            check_touch(page)
        with hidden_electron(APP, None, root / 'profile-empty', {
            'WPT_DEV_COMPARE_BEFORE': str(before), 'WPT_DEV_COMPARE_AFTER': str(after)
        }) as page:
            check_empty(page)
    print(f'Compare pages hidden acceptance passed; screenshots: {SHOTS}')


if __name__ == '__main__':
    main()
