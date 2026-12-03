"""Hidden Electron acceptance for the separate Edit a copy workspace.

Run under spike/check_background_verification.py. The source and open binder are
disposable; the only outputs are new PDFs and screenshots in spike/out/edit-copy.
"""

from hashlib import sha256
from pathlib import Path
import shutil
import sys

from reportlab.pdfgen.canvas import Canvas
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
SCREENSHOTS = REPO / 'spike/out/edit-copy'


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def make_source(path):
    canvas = Canvas(str(path), pagesize=(612, 792))
    canvas.setFont('Helvetica-Bold', 18)
    canvas.drawString(72, 730, 'SCHEDULE OF RECEIPTS')
    canvas.setFont('Helvetica', 14)
    canvas.drawString(80, 660, 'February receipt')
    canvas.drawString(330, 660, '8,175.00')
    canvas.drawString(80, 610, 'Prior year comparative')
    canvas.drawString(330, 610, '8,175.00')
    canvas.showPage()
    canvas.setFont('Helvetica', 14)
    canvas.drawString(80, 660, 'Second page')
    canvas.drawString(330, 660, '42.00')
    canvas.drawString(80, 620, 'Adjacent amounts')
    canvas.drawString(330, 620, '1.00')
    canvas.drawString(365, 620, '1.00')
    canvas.showPage()
    canvas.setFont('Helvetica', 9)
    for i in range(201):
        canvas.drawString(28 + (i % 10) * 54, 740 - (i // 10) * 26, f'{i + 1}.00')
    canvas.save()


def open_workspace(page, trigger):
    page.locator(trigger).click()
    workspace = page.locator('.edit-copy-workspace')
    workspace.wait_for()
    assert page.locator('.app').evaluate('node => node.inert'), 'open binder was not inert'
    workspace.get_by_role('button', name='Choose a PDF…').click()
    workspace.locator('.edit-copy-target-list button').first.wait_for(timeout=30000)
    assert workspace.locator('input[aria-label="Edit copy page number"]').input_value() == '1'
    assert 'of 3' in workspace.locator('.edit-copy-page-nav').inner_text()
    assert workspace.locator('.edit-copy-page img').count() == 1, 'native page image missing'
    return workspace


def duplicate_amounts(workspace):
    amounts = workspace.locator('.edit-copy-target-list button strong').get_by_text('8,175.00', exact=True)
    amounts.nth(1).wait_for(timeout=30000)
    assert amounts.count() >= 2, f'duplicate native runs missing: {workspace.locator(".edit-copy-target-list").inner_text()}'
    choices = amounts.evaluate_all('''nodes => nodes.map(node => ({
      id: node.parentElement.dataset.targetId, top: Number(node.parentElement.dataset.targetTop), text: node.parentElement.innerText
    })).sort((a, b) => a.top - b.top)''')
    assert choices[0]['id'] != choices[1]['id'] and choices[0]['top'] < choices[1]['top']
    return choices


def adjacent_amounts(workspace):
    amounts = workspace.locator('.edit-copy-target-list button strong').get_by_text('1.00', exact=True)
    amounts.nth(1).wait_for(timeout=30000)
    choices = amounts.evaluate_all('''nodes => nodes.map(node => ({
      id: node.parentElement.dataset.targetId, x: Number(node.parentElement.dataset.targetLeft)
    })).sort((a, b) => a.x - b.x)''')
    assert len(choices) == 2 and choices[0]['id'] != choices[1]['id']
    return choices


def printed_box(workspace, target_id):
    return workspace.locator(f'.edit-copy-target-box[data-target-id="{target_id}"]')


def touch_at(cdp, x, y):
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})


def assert_overlay_aligned(workspace, target_id):
    alignment = workspace.evaluate('''(workspace, id) => {
      const image = document.querySelector('.edit-copy-page img');
      const box = [...document.querySelectorAll('.edit-copy-target-box')].find(node => node.dataset.targetId === id);
      if (!image || !box) return null;
      const a = image.getBoundingClientRect(), b = box.getBoundingClientRect();
      const left = Number(box.style.left.slice(0, -1)) / 100;
      const top = Number(box.style.top.slice(0, -1)) / 100;
      return {dx: b.left - (a.left + left * a.width),
              dy: b.top - (a.top + top * a.height),
              image: {x:a.left, y:a.top, width:a.width, height:a.height},
              box: {x:b.left, y:b.top}};
    }''', target_id)
    assert alignment and abs(alignment['dx']) <= 2 and abs(alignment['dy']) <= 2, \
        f'exact text overlay does not align with page image: {alignment}'


def wait_preview(workspace):
    preview = workspace.locator('.edit-copy-preview')
    try:
        preview.wait_for(timeout=20000)
    except PlaywrightTimeout as error:
        message = workspace.locator('.edit-copy-error').all_text_contents()
        raise AssertionError(f'preview did not appear; UI error: {message}') from error
    return preview


def check_desktop(page, binder, source, edited, ui_only=False):
    binder_hash = digest(binder)
    source_hash = digest(source)
    page.locator('.edit-copy-trigger').wait_for(timeout=30000)
    before_page = page.locator('.pagenum').input_value()
    workspace = open_workspace(page, '.edit-copy-trigger')
    assert 'Unsaved binder changes are not included' in workspace.inner_text()
    choices = duplicate_amounts(workspace)
    assert workspace.locator('.edit-copy-target-hit').count() == 0, 'filled canvas markers remained'
    assert_overlay_aligned(workspace, choices[0]['id'])
    workspace.screenshot(path=str(SCREENSHOTS / 'desktop-targets.png'))

    # Navigate to a different page and back through actual workspace controls.
    workspace.get_by_role('button', name='Next page').click()
    workspace.locator('.edit-copy-target-list strong').filter(has_text='Second page').first.wait_for()
    assert workspace.locator('input[aria-label="Edit copy page number"]').input_value() == '2'
    next_button = workspace.get_by_role('button', name='Next page')
    next_button.focus()
    page.keyboard.press('Enter')
    page.keyboard.press('Enter')
    load_more = workspace.get_by_role('button', name='Load more text runs')
    load_more.wait_for(timeout=30000)
    sample = workspace.locator('.edit-copy-target-box').first.bounding_box()
    assert sample
    page.mouse.click(sample['x'] + sample['width'] / 2, sample['y'] + sample['height'] / 2)
    assert not workspace.locator('#edit-copy-replacement').count(), 'partial target list guessed a run from a page tap'
    load_more.click()
    workspace.get_by_text('Showing 201 of 201 native runs.').wait_for(timeout=30000)
    ink = workspace.locator('.edit-copy-target-box').first
    ink.scroll_into_view_if_needed()
    sample = ink.bounding_box()
    assert sample
    page.mouse.click(sample['x'] + sample['width'] / 2, sample['y'] + sample['height'] / 2)
    workspace.locator('#edit-copy-replacement').wait_for()
    workspace.get_by_role('button', name='Previous page').click()
    workspace.locator('.edit-copy-target-list strong').filter(has_text='Second page').first.wait_for()
    workspace.get_by_role('button', name='Previous page').click()
    duplicate_amounts(workspace)

    box = printed_box(workspace, choices[0]['id'])
    bounds = box.bounding_box()
    assert bounds
    page.mouse.click(bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2)
    selected = workspace.locator(f'.edit-copy-target-list button[data-target-id="{choices[0]["id"]}"]')
    assert selected.get_attribute('aria-pressed') == 'true', 'tapping printed text did not select its run'
    assert 'is-selected' in box.get_attribute('class')
    assert abs(float(box.get_attribute('data-target-top')) - choices[0]['top']) < 0.0001
    assert_overlay_aligned(workspace, choices[0]['id'])
    field = workspace.locator('#edit-copy-replacement')
    page.wait_for_function("() => document.activeElement?.id === 'edit-copy-replacement'", timeout=5000)
    field.fill('8,125.00')
    field.evaluate("""el => el.dispatchEvent(new KeyboardEvent('keydown',
        {key:'Escape', bubbles:true, cancelable:true, isComposing:true}))""")
    assert workspace.is_visible(), 'IME composition dismissal closed the edit workspace'
    workspace.screenshot(path=str(SCREENSHOTS / 'desktop-selected.png'))
    if ui_only:
        workspace.get_by_role('button', name='Preview edit').click()
        page.wait_for_function("() => document.querySelector('.edit-copy-preview, .edit-copy-error') !== null", timeout=30000)
        workspace.screenshot(path=str(SCREENSHOTS / 'desktop-preview-state.png'))
        field.fill('8,120.00')
        assert workspace.locator('.edit-copy-preview').count() == 0, 'stale preview survived text change'
        page.keyboard.press('Escape')
        workspace.wait_for(state='hidden')
        assert not page.locator('.app').evaluate('node => node.inert')
        assert digest(source) == source_hash and digest(binder) == binder_hash
        return
    workspace.get_by_role('button', name='Preview edit').click()
    preview = wait_preview(workspace)
    assert '8,175.00' in preview.inner_text() and '8,125.00' in preview.inner_text()
    assert 'February receipt' in preview.inner_text() and 'Run' in preview.inner_text()
    assert preview.locator('img').count() == 2, 'before and after images missing'
    workspace.screenshot(path=str(SCREENSHOTS / 'desktop-preview.png'))

    # Editing after a preview invalidates it; Save must disappear until a new preview.
    field.fill('8,120.00')
    assert preview.count() == 0, 'stale preview remained after replacement changed'
    workspace.get_by_role('button', name='Preview edit').click()
    wait_preview(workspace)
    preview.get_by_role('button', name='Edit replacement').click()
    assert preview.count() == 0, 'Back did not undo the pending preview'
    workspace.get_by_role('button', name='Preview edit').click()
    wait_preview(workspace)
    preview.get_by_role('button', name='Save edited copy…').click()
    workspace.get_by_text('Edited copy saved').wait_for(timeout=30000)
    assert edited.is_file() and digest(edited) != source_hash
    assert digest(source) == source_hash and digest(binder) == binder_hash, 'original source or open binder changed'
    workspace.get_by_role('button', name='Done').click()
    workspace.wait_for(state='hidden')
    assert not page.locator('.app').evaluate('node => node.inert')
    assert page.locator('.pagenum').input_value() == before_page, 'editing copy moved the binder page'
    assert page.locator('.edit-copy-trigger').evaluate('node => document.activeElement === node'), 'focus did not return to File control'


def check_touch(page):
    cdp = page.context.new_cdp_session(page)
    try:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
        for width, height, screenshot in ((1024, 768, 'touch-landscape.png'), (768, 1024, 'touch-portrait.png')):
            page.set_viewport_size({'width': width, 'height': height})
            workspace = open_workspace(page, '.touch-edit-copy-trigger')
            choices = duplicate_amounts(workspace)
            assert page.evaluate("matchMedia('(pointer: coarse)').matches"), 'touch pointer emulation inactive'
            assert workspace.evaluate('node => node.scrollWidth <= node.clientWidth + 2'), 'workspace overflows horizontally'
            assert_overlay_aligned(workspace, choices[0]['id'])
            assert workspace.locator('.edit-copy-target-hit').count() == 0
            box = printed_box(workspace, choices[0]['id'])
            bounds = box.bounding_box()
            assert bounds
            workspace.screenshot(path=str(SCREENSHOTS / screenshot))
            x, y = bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2
            touch_at(cdp, x, y)
            page.wait_for_function('''id => document.querySelector(`.edit-copy-target-box[data-target-id="${id}"]`)?.classList.contains('is-selected')''',
                                   arg=choices[0]['id'])
            # The invisible minimum touch area also accepts a tap just above
            # the printed box without putting a filled control over the ink.
            box.scroll_into_view_if_needed()
            bounds = box.bounding_box()
            assert bounds
            x = bounds['x'] + bounds['width'] / 2
            touch_at(cdp, x, bounds['y'] - 10)
            assert printed_box(workspace, choices[0]['id']).get_attribute('class').endswith('is-selected')
            workspace.get_by_role('button', name='Next page').click()
            adjacent = adjacent_amounts(workspace)
            for choice in adjacent:
                target_box = printed_box(workspace, choice['id'])
                target_box.scroll_into_view_if_needed()
                rect = target_box.bounding_box()
                assert rect
                touch_at(cdp, rect['x'] + rect['width'] / 2, rect['y'] + rect['height'] / 2)
                page.wait_for_function('''id => document.querySelector(`.edit-copy-target-list button[data-target-id="${id}"]`)?.getAttribute('aria-pressed') === 'true' ''',
                                       arg=choice['id'])
            first_box = printed_box(workspace, adjacent[0]['id'])
            first_box.scroll_into_view_if_needed()
            first = first_box.bounding_box()
            second = printed_box(workspace, adjacent[1]['id']).bounding_box()
            assert first and second and first['x'] + first['width'] < second['x'], 'adjacent printed amounts overlap'
            gap_x = (first['x'] + first['width'] + second['x']) / 2
            gap_y = first['y'] + first['height'] / 2
            touch_at(cdp, gap_x, gap_y)
            workspace.locator('.edit-copy-ambiguity').wait_for(timeout=5000)
            assert workspace.locator('.edit-copy-target-list button.is-nearby').count() >= 2
            workspace.get_by_role('button', name='Close Edit a copy').click()
            workspace.wait_for(state='hidden')
    finally:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
        cdp.detach()


def check_restore(page, source, edited, restored):
    edited_hash = digest(edited)
    workspace = open_workspace(page, '.edit-copy-trigger')
    workspace.get_by_role('button', name='Restore original as a new copy…').wait_for(timeout=30000)
    workspace.get_by_role('button', name='Restore original as a new copy…').click()
    assert 'choose a new destination and name' in workspace.inner_text()
    workspace.get_by_role('button', name='Choose prior PDF and save new copy…').click()
    workspace.get_by_text('Original restored as a new copy').wait_for(timeout=30000)
    assert restored.is_file() and digest(restored) == digest(source), 'restore did not copy the selected original'
    assert digest(edited) == edited_hash, 'restore modified the edited source'
    workspace.get_by_role('button', name='Done').click()


def check_failed_page_read(page, source):
    workspace = open_workspace(page, '.edit-copy-trigger')
    # Invalid typed pages are rejected without lying about the page displayed.
    field = workspace.locator('input[aria-label="Edit copy page number"]')
    field.fill('99')
    field.press('Enter')
    assert field.input_value() == '1', 'invalid page input was left as the displayed page'
    with source.open('ab') as output:
        output.write(b'\n% changed after page 1 was listed\n')
    workspace.get_by_role('button', name='Next page').click()
    workspace.locator('.edit-copy-error').wait_for(timeout=30000)
    assert field.input_value() == '2'
    assert workspace.get_by_role('button', name='Previous page').is_enabled(), 'read failure trapped page navigation'
    assert workspace.get_by_role('button', name='Restore original as a new copy…').is_visible(), 'read failure hid restore action'
    page.evaluate('document.activeElement?.blur()')
    page.keyboard.press('Tab')
    assert workspace.evaluate('node => node.contains(document.activeElement)'), 'Tab did not return focus to modal'
    page.evaluate('document.activeElement?.blur()')
    page.keyboard.press('Escape')
    workspace.wait_for(state='hidden')
    assert not page.locator('.app').evaluate('node => node.inert')


def check_empty_binder_entry(page):
    assert page.locator('.page-slot').count() == 0
    page.locator('.edit-copy-empty-trigger').click()
    workspace = page.locator('.edit-copy-workspace')
    workspace.wait_for()
    workspace.get_by_role('button', name='Choose a PDF…').click()
    workspace.locator('.edit-copy-target-list button').first.wait_for(timeout=30000)
    page.keyboard.press('Escape')
    workspace.wait_for(state='hidden')
    page.keyboard.press('ControlOrMeta+Shift+e')
    workspace.wait_for()
    workspace.get_by_role('button', name='Close Edit a copy').click()


def main():
    ui_only = '--ui-only' in sys.argv[1:]
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    fixture = REPO / 'spike/out/workpaper-review-demo.pdf'
    assert fixture.is_file(), f'Missing repo-local binder fixture: {fixture}'
    with hidden_test_directory('wpt-edit-copy-') as root:
        binder = root / 'open-binder.pdf'
        shutil.copy2(fixture, binder)
        source = root / 'duplicate-receipts.pdf'
        edited = root / 'duplicate-receipts-edited.pdf'
        restored = root / 'duplicate-receipts-restored.pdf'
        make_source(source)
        with hidden_electron(APP, binder, root / 'profile-edit', {
            'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_EDIT_COPY_SAVE': str(edited)
        }) as page:
            check_desktop(page, binder, source, edited, ui_only)
            check_touch(page)
        with hidden_electron(APP, None, root / 'profile-empty', {
            'WPT_DEV_EDIT_COPY_SOURCE': str(source)
        }) as page:
            check_empty_binder_entry(page)
        if not ui_only:
            with hidden_electron(APP, binder, root / 'profile-restore', {
                'WPT_DEV_EDIT_COPY_SOURCE': str(edited), 'WPT_DEV_EDIT_COPY_ORIGINAL': str(source),
                'WPT_DEV_EDIT_COPY_RESTORE': str(restored)
            }) as page:
                check_restore(page, source, edited, restored)
            changed = root / 'changed-derived.pdf'
            shutil.copy2(edited, changed)
            with hidden_electron(APP, binder, root / 'profile-error', {
                'WPT_DEV_EDIT_COPY_SOURCE': str(changed)
            }) as page:
                check_failed_page_read(page, changed)
    print(f'Edit a copy hidden {"UI-only" if ui_only else "full"} acceptance passed; screenshots: {SCREENSHOTS}')


if __name__ == '__main__':
    main()
