"""Hidden desktop and emulated-touch acceptance for bounded document comparison.

Run under spike/check_background_verification.py. Only disposable synthetic PDFs
are selected; the binder and both PDFs must remain byte-for-byte unchanged.
"""

from hashlib import sha256
from pathlib import Path

from playwright.sync_api import expect
from reportlab.pdfgen.canvas import Canvas

from lib.binder_toolbar import click_command
from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
SHOTS = REPO / 'spike/out/compare-document'


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def make_pdf(path, pages):
    canvas = Canvas(str(path), pagesize=(612, 792))
    for title, amount in pages:
        if title:
            canvas.setFont('Helvetica-Bold', 18)
            canvas.drawString(72, 720, title)
            canvas.setFont('Helvetica', 15)
            canvas.drawString(85, 615, amount)
        canvas.showPage()
    canvas.save()


def chosen(workspace, side, name):
    button = workspace.get_by_role('button', name=f'Choose {side} PDF…')
    button.click()
    workspace.locator(f'section[aria-label="{side.title()} PDF"] .compare-file strong').get_by_text(name).wait_for()
    expect(button).to_be_enabled(timeout=30000)


def open_workspace(page, trigger):
    click_command(page, trigger)
    workspace = page.locator('.compare-workspace')
    workspace.wait_for()
    chosen(workspace, 'before', 'before.pdf')
    chosen(workspace, 'after', 'after.pdf')
    workspace.get_by_role('button', name='Document overview').click()
    return workspace


def begin(workspace):
    workspace.get_by_role('button', name='Compare this range').click()
    expect(workspace.locator('.compare-overview-rows li')).to_have_count(10, timeout=30000)
    assert 'Examined physical positions 1–10 of 10' in workspace.inner_text()
    assert 'All positions through the end were examined' in workspace.inner_text()
    assert 'an inserted page can shift later rows' in workspace.inner_text()
    expect(workspace.get_by_role('button', name='Stop current batch')).to_have_count(0)


def check_desktop(page, before, after):
    hashes = (digest(before), digest(after))
    page.wait_for_function("() => document.querySelectorAll('.page-slot').length === 9", timeout=30000)
    binder_pages = page.locator('.page-slot').count()
    workspace = open_workspace(page, '.compare-trigger')
    begin(workspace)
    rows = workspace.locator('.compare-overview-rows')
    assert 'No sampled change found' in rows.locator('[data-compare-position="0"]').inner_text()
    assert 'Change found' in rows.locator('[data-compare-position="1"]').inner_text()
    assert 'Native text changed' in rows.locator('[data-compare-position="1"]').inner_text()
    assert 'Sampled appearance changed' in rows.locator('[data-compare-position="1"]').inner_text()
    assert rows.locator('[data-compare-position="0"]').bounding_box()['height'] >= 44
    workspace.screenshot(path=str(SHOTS / 'desktop-overview.png'))

    rows.locator('[data-compare-position="1"]').click()
    detail = workspace.locator('.compare-range-detail-head')
    detail.wait_for()
    assert 'Physical position 2: Change found' in detail.inner_text()
    result = workspace.locator('.compare-result')
    result.wait_for(timeout=30000)
    assert 'physical page 2' in result.locator('.compare-images figcaption').nth(0).inner_text()
    assert 'physical page 2' in result.locator('.compare-images figcaption').nth(1).inner_text()
    assert 'Workpaper' in result.locator('section[aria-label="Removed native text lines"]').inner_text()
    assert 'Inserted schedule' in result.locator('section[aria-label="Added native text lines"]').inner_text()
    workspace.screenshot(path=str(SHOTS / 'desktop-detail.png'))
    workspace.get_by_role('button', name='Back to document overview').click()
    rows.locator('[data-compare-position="1"]').wait_for()
    assert rows.locator('[data-compare-position="1"]').evaluate('node => document.activeElement === node'), \
        'Back did not restore focus to the inspected overview row'

    # Leaving overview detail restores the independent physical-page inputs.
    rows.locator('[data-compare-position="1"]').click()
    workspace.locator('.compare-result').wait_for(timeout=30000)
    workspace.get_by_role('button', name='Page pair').click()
    assert workspace.locator('.compare-range-detail-head').count() == 0
    left = workspace.locator('input[aria-label="Before physical page number"]')
    right = workspace.locator('input[aria-label="After physical page number"]')
    left.fill('2')
    left.press('Enter')
    right.fill('3')
    right.press('Enter')
    workspace.get_by_role('button', name='Compare selected pages').click()
    manual = workspace.locator('.compare-result')
    manual.wait_for(timeout=30000)
    assert 'physical page 2' in manual.locator('.compare-images figcaption').nth(0).inner_text()
    assert 'physical page 3' in manual.locator('.compare-images figcaption').nth(1).inner_text()
    workspace.get_by_role('button', name='Document overview').click()
    expect(rows.locator('li')).to_have_count(10)

    assert 'After only' in rows.locator('[data-compare-position="9"]').inner_text()
    rows.locator('[data-compare-position="9"]').click()
    assert 'Only the After PDF has a page' in workspace.locator('.compare-range-detail-head').inner_text()
    assert workspace.locator('.compare-result').count() == 0
    workspace.get_by_role('button', name='Back to document overview').click()

    # A new grant, even for the same path, discards rows tied to its old source ID.
    chosen(workspace, 'after', 'after.pdf')
    assert rows.locator('li').count() == 0
    assert 'Compare this range' in workspace.inner_text()
    begin(workspace)

    # Both controls exist before React applies the first click. The pending
    # restarted range cannot settle until this renderer task returns.
    page.evaluate('''() => {
      document.querySelector('.compare-overview-start .primary').click();
      document.querySelector('.compare-overview-actions button:last-child').click();
    }''')
    page.wait_for_timeout(750)
    assert rows.locator('li').count() == 0, 'late batch repopulated a discarded overview'
    assert digest(before) == hashes[0] and digest(after) == hashes[1]
    assert page.locator('.page-slot').count() == binder_pages
    workspace.get_by_role('button', name='Close Compare pages').click()
    workspace.wait_for(state='hidden')


def touch(cdp, box):
    x = box['x'] + box['width'] / 2
    y = box['y'] + box['height'] / 2
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})


def check_touch(page):
    cdp = page.context.new_cdp_session(page)
    try:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
        for width, height, name in ((1024, 768, 'touch-landscape.png'), (768, 1024, 'touch-portrait.png')):
            page.set_viewport_size({'width': width, 'height': height})
            tools = page.locator('.touch-review-nav button').filter(has_text='Tools')
            touch(cdp, tools.bounding_box())
            menu = page.locator('.touch-compare-menu')
            menu.wait_for(state='visible')
            touch(cdp, menu.bounding_box())
            workspace = page.locator('.compare-workspace')
            workspace.wait_for()
            chosen(workspace, 'before', 'before.pdf')
            chosen(workspace, 'after', 'after.pdf')
            mode = workspace.get_by_role('button', name='Document overview')
            assert mode.bounding_box()['height'] >= 44
            touch(cdp, mode.bounding_box())
            start = workspace.get_by_role('button', name='Compare this range')
            assert start.bounding_box()['height'] >= 44
            touch(cdp, start.bounding_box())
            expect(workspace.locator('.compare-overview-rows li')).to_have_count(10, timeout=30000)
            row = workspace.locator('[data-compare-position="1"]')
            row.scroll_into_view_if_needed()
            assert row.bounding_box()['height'] >= 44
            touch(cdp, row.bounding_box())
            workspace.locator('.compare-result').wait_for(timeout=30000)
            back = workspace.get_by_role('button', name='Back to document overview')
            assert back.bounding_box()['height'] >= 44
            touch(cdp, back.bounding_box())
            row.wait_for()
            assert workspace.evaluate('node => node.scrollWidth <= node.clientWidth + 2'), \
                'document overview overflows horizontally'
            workspace.screenshot(path=str(SHOTS / name))
            workspace.get_by_role('button', name='Close Compare pages').click()
            workspace.wait_for(state='hidden')
    finally:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
        cdp.detach()


def check_stop_resume_window(page, before, after):
    original = (digest(before), digest(after))
    workspace = open_workspace(page, '.compare-empty-trigger')
    stopped_at = page.evaluate('''async () => {
      const root = document.querySelector('.compare-workspace');
      return await new Promise((resolve, reject) => {
        const timeout = setTimeout(() => { observer.disconnect(); reject(new Error('No completed batch to stop')); }, 30000);
        const observer = new MutationObserver(() => {
          const count = root.querySelectorAll('.compare-overview-rows li').length;
          const stop = [...root.querySelectorAll('button')].find(button => button.textContent === 'Stop current batch');
          if (count >= 8 && count < 200 && stop && !stop.disabled) {
            stop.click(); observer.disconnect(); clearTimeout(timeout); resolve(count);
          }
        });
        observer.observe(root, {childList: true, subtree: true});
        root.querySelector('.compare-overview-start .primary').click();
      });
    }''')
    assert stopped_at >= 8 and stopped_at < 200 and stopped_at % 8 == 0, stopped_at
    rows = workspace.locator('.compare-overview-rows li')
    expect(rows).to_have_count(stopped_at)
    assert 'Current scan stopped' in workspace.inner_text()
    page.wait_for_timeout(500)
    assert rows.count() == stopped_at, 'late reply joined a stopped overview'
    resume = workspace.get_by_role('button', name='Resume remaining positions')
    assert resume.bounding_box()['height'] >= 34
    resume.click()
    expect(rows).to_have_count(200, timeout=120000)
    assert 'Examined physical positions 1–200 of 205' in workspace.inner_text()
    assert '5 later positions not examined here' in workspace.inner_text()
    assert workspace.get_by_role('button', name='Start next 200 positions').is_visible()
    assert workspace.locator('[data-compare-position]').evaluate_all(
        '(nodes) => nodes.map(node => Number(node.dataset.comparePosition)).every((n, i) => n === i)')
    workspace.get_by_role('button', name='Start next 200 positions').click()
    expect(rows).to_have_count(5, timeout=30000)
    assert 'Examined physical positions 201–205 of 205' in workspace.inner_text()
    assert 'After only' in workspace.locator('[data-compare-position="204"]').inner_text()
    assert digest(before) == original[0] and digest(after) == original[1]
    workspace.get_by_role('button', name='Close Compare pages').click()
    workspace.wait_for(state='hidden')


def main():
    SHOTS.mkdir(parents=True, exist_ok=True)
    with hidden_test_directory('wpt-compare-document-') as root:
        before = root / 'before.pdf'
        after = root / 'after.pdf'
        fillers = [(f'Control {i}', str(i)) for i in range(6, 10)]
        make_pdf(before, [('Cover', '100.00'), ('Workpaper', '8,175.00'), ('End', '50.00'),
                          (None, ''), ('Order', 'Alpha Beta'), *fillers])
        make_pdf(after, [('Cover', '100.00'), ('Inserted schedule', '7.00'),
                         ('Workpaper', '8,125.00'), ('End', '50.00'), (None, ''),
                         ('Order', 'Beta Alpha'), *fillers])
        env = {'WPT_DEV_COMPARE_BEFORE': str(before), 'WPT_DEV_COMPARE_AFTER': str(after)}
        with hidden_electron(APP, None, root / 'profile', {**env, 'WPT_DEV_OPEN': str(before)}) as page:
            check_desktop(page, before, after)
            check_touch(page)
        long_root = root / 'long'
        long_root.mkdir()
        long_before = long_root / 'before.pdf'
        long_after = long_root / 'after.pdf'
        make_pdf(long_before, [(None, '')] * 204)
        make_pdf(long_after, [(None, '')] * 205)
        long_env = {'WPT_DEV_COMPARE_BEFORE': str(long_before), 'WPT_DEV_COMPARE_AFTER': str(long_after),
                    'WPT_DEV_COMPARE_RANGE_DELAY_MS': '250'}
        with hidden_electron(APP, None, root / 'profile-long', long_env) as page:
            check_stop_resume_window(page, long_before, long_after)
    print(f'Document comparison hidden acceptance passed; screenshots: {SHOTS}')


if __name__ == '__main__':
    main()
