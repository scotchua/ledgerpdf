"""Guarded Electron coverage using the synthetic output from npm run smoke."""
from pathlib import Path
import shutil

from lib.hidden_cdp import hidden_electron, hidden_test_directory

APP = Path(__file__).resolve().parents[1]


def check(page):
    page.set_default_timeout(7000)
    thumbs = page.locator('.thumb')
    thumbs.nth(2).wait_for()
    thumbs.first.click()
    # The rail virtualizes thumbnails. Check physical count and stable neighbors.
    def first_ids(n):
        return [page.locator(f'.thumb[aria-posinset="{i+1}"]').get_attribute('data-page-id')
                for i in range(n)]

    count = int(thumbs.first.get_attribute('aria-setsize'))
    ids = first_ids(4)
    for trigger, panel in [('.shortcuts-trigger', '.shortcuts-dialog'),
                           ('.review-binder-button', '.review-drawer')]:
        page.locator(trigger).click()
        page.locator(panel).wait_for()
        for key in ['Delete', 'Backspace', '[', ']', 'v', 'ControlOrMeta+z']:
            page.keyboard.press(key)
        page.keyboard.press('Escape')
        page.locator(panel).wait_for(state='hidden')
        assert int(thumbs.first.get_attribute('aria-setsize')) == count
        assert first_ids(4) == ids
        assert not page.locator('.thumb-badge').count()
        print('PASS overlay isolation', panel)

    thumbs.first.click()
    thumbs.nth(1).click(modifiers=['Shift'])
    thumbs.nth(1).click(button='right')
    menu = page.locator('.thumb-context-menu')
    menu.wait_for()
    assert 'Delete 2 pages' in menu.inner_text()
    page.keyboard.press('ArrowDown')
    page.keyboard.press('Enter')
    menu.wait_for(state='hidden')
    for i in (0, 1):
        assert thumbs.nth(i).locator('.thumb-badge').inner_text() == '90°'
    assert not thumbs.nth(2).locator('.thumb-badge').count()
    page.keyboard.press('ControlOrMeta+z')
    page.locator('.thumb-badge').first.wait_for(state='hidden')
    print('PASS selected two pages, rotate and undo')
    thumbs.nth(2).click(button='right')
    menu.wait_for()
    assert 'Delete page' in menu.inner_text()
    page.keyboard.press('End')
    page.keyboard.press('Enter')
    menu.wait_for(state='hidden')
    page.locator(f'.thumb[aria-setsize="{count-1}"]').first.wait_for()
    assert first_ids(3) == ids[:2] + ids[3:]
    page.keyboard.press('ControlOrMeta+z')
    page.locator(f'.thumb[aria-setsize="{count}"]').first.wait_for()
    assert first_ids(4) == ids
    print('PASS single page delete and undo')


if __name__ == '__main__':
    with hidden_test_directory('ledgerpdf-usability-') as root:
        binder = root / 'working.pdf'
        fixture = APP.parent / 'spike/out/app_smoke_binder.pdf'
        shutil.copyfile(fixture, binder)
        with hidden_electron(APP, binder, root / 'profile') as page:
            check(page)
        assert binder.read_bytes() == fixture.read_bytes()
