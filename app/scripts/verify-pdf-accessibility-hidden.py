"""Real hidden desktop and coarse-touch inspection of a saved synthetic PDF.

Run with engine/.venv/bin/python through spike/check_background_verification.py.
The selected source and binder are disposable; no PDF contents enter a log.
"""

from hashlib import sha256
from pathlib import Path

import pikepdf
from pikepdf import Dictionary, Name, String
from playwright.sync_api import expect
from reportlab.pdfgen.canvas import Canvas

from lib.binder_toolbar import click_pdf_tool
from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
SHOTS = APP.parent / 'spike/out/pdf-accessibility'


def digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def make_source(path: Path) -> None:
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    canvas.setTitle('Private audit title')
    for index in range(23):
        if index % 3 == 0:
            canvas.drawString(72, 700, f'Confidential workpaper figure {index + 1}')
        canvas.showPage()
    canvas.save()
    with pikepdf.open(path) as pdf:
        pdf.Root.Lang = String('fr-CA')
        pdf.Root.MarkInfo = Dictionary(Marked=True)
        child = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.P))
        tree = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot, K=child))
        child.P = tree
        pdf.Root.StructTreeRoot = tree
        amended = path.with_name('structured.pdf')
        pdf.save(amended)
    amended.replace(path)


def make_binder_source(path: Path) -> None:
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    for page in range(2):
        canvas.drawString(72, 700, f'Open binder page {page + 1}')
        canvas.showPage()
    canvas.save()


def choose(workspace) -> None:
    workspace.get_by_role('button', name='Choose PDF…').click()
    expect(workspace.locator('.pdf-accessibility-source strong')).to_contain_text('inspection.pdf', timeout=30000)
    expect(workspace.locator('.pdf-accessibility-range')).to_have_text('Pages 1–10 of 23')


def check_report(workspace) -> None:
    signals = workspace.locator('.pdf-accessibility-summary')
    for phrase in ('Information dictionary title', 'Catalog language', 'Nonblank value present',
                   'MarkInfo explicitly says marked', 'Structure tree entry found'):
        assert phrase in signals.inner_text(), phrase
    assert workspace.locator('.pdf-accessibility-page-list li').count() == 10
    assert 'Extractable text found' in workspace.locator('.pdf-accessibility-page-list li').first.inner_text()
    assert 'No extractable text found' in workspace.locator('.pdf-accessibility-page-list li').nth(1).inner_text()
    assert 'reading order or accessibility compliance' in workspace.inner_text()
    for private in ('Private audit title', 'fr-CA', 'Confidential workpaper figure'):
        assert private not in workspace.inner_text(), f'Raw PDF text or metadata leaked: {private}'


def touch_at(cdp, bounds):
    x = bounds['x'] + bounds['width'] / 2
    y = bounds['y'] + bounds['height'] / 2
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})


def check_desktop(page, binder: Path, source: Path) -> None:
    page.set_viewport_size({'width': 1280, 'height': 800})
    page.wait_for_function("() => document.querySelectorAll('.page-slot').length === 2", timeout=30000)
    binder_hash = digest(binder)
    source_hash = digest(source)
    review = page.get_by_role('button', name='Review binder')
    assert review.bounding_box()['x'] + review.bounding_box()['width'] <= 1280
    toolbar = page.locator('.toolbar-row').bounding_box()
    assert toolbar, 'desktop toolbar missing'
    tools = page.locator('.binder-review-bar .pdf-tools-trigger')  # focus returns here, not to the menu item
    click_pdf_tool(page, '.pdf-accessibility-trigger')
    workspace = page.locator('.pdf-accessibility-workspace')
    workspace.wait_for()
    assert page.locator('.toolbar-row').bounding_box()['height'] == toolbar['height'], 'inspection changed desktop toolbar layout'
    assert page.locator('.app').evaluate('node => node.inert')
    assert workspace.get_by_role('button', name='Choose PDF…').evaluate('node => document.activeElement === node')
    choose(workspace)
    check_report(workspace)
    page.keyboard.press('ControlOrMeta+Shift+e')
    page.keyboard.press('ControlOrMeta+f')
    assert (workspace.is_visible() and
            page.locator('.edit-copy-workspace, .binder-find-panel').count() == 0), \
        'a binder keyboard shortcut escaped the inert modal'
    workspace.get_by_role('button', name='Next 10').click()
    expect(workspace.locator('.pdf-accessibility-range')).to_have_text('Pages 11–20 of 23')
    assert workspace.locator('.pdf-accessibility-page-list li').count() == 10
    workspace.get_by_role('button', name='Next 10').click()
    expect(workspace.locator('.pdf-accessibility-range')).to_have_text('Pages 21–23 of 23')
    assert workspace.locator('.pdf-accessibility-page-list li').count() == 3
    expect(workspace.get_by_role('button', name='Next 10')).to_be_disabled()
    assert workspace.get_by_role('button', name='Previous 10').evaluate('node => document.activeElement === node'), \
        'focus fell to the page when Next became disabled'
    workspace.get_by_role('button', name='Previous 10').click()
    expect(workspace.locator('.pdf-accessibility-range')).to_have_text('Pages 11–20 of 23')
    assert workspace.get_by_role('button', name='Previous 10').evaluate('node => document.activeElement === node')
    workspace.screenshot(path=str(SHOTS / 'desktop.png'))
    assert digest(source) == source_hash and digest(binder) == binder_hash
    assert page.locator('.page-slot').count() == 2
    page.keyboard.press('Escape')
    workspace.wait_for(state='hidden')
    assert not page.locator('.app').evaluate('node => node.inert')
    expect(tools).to_be_focused(timeout=5000)

    # An on-disk source revision must invalidate the displayed report.
    click_pdf_tool(page, '.pdf-accessibility-trigger')
    workspace.wait_for()
    choose(workspace)
    source.write_bytes(source.read_bytes() + b' ')
    changed_hash = digest(source)
    workspace.get_by_role('button', name='Next 10').click()
    alert = workspace.get_by_role('alert')
    expect(alert).to_have_text('The selected PDF changed or was closed. Choose it again.', timeout=30000)
    assert 'Error invoking' not in alert.inner_text() and str(source) not in alert.inner_text()
    assert workspace.locator('.pdf-accessibility-summary').count() == 0
    assert digest(source) == changed_hash and digest(binder) == binder_hash
    choose(workspace)
    check_report(workspace)

    # An outstanding new choice cannot repopulate a closed dialog.
    page.evaluate('''() => {
      document.querySelector('.pdf-accessibility-source button').click();
      document.querySelector('.pdf-accessibility-close').click();
    }''')
    workspace.wait_for(state='hidden')
    page.wait_for_timeout(600)
    assert workspace.count() == 0 and not page.locator('.app').evaluate('node => node.inert')
    assert digest(source) == changed_hash and digest(binder) == binder_hash


def check_touch(page, source: Path) -> None:
    cdp = page.context.new_cdp_session(page)
    source_hash = digest(source)
    try:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
        for width, height, filename in ((1024, 768, 'touch-landscape.png'),
                                        (768, 1024, 'touch-portrait.png')):
            page.set_viewport_size({'width': width, 'height': height})
            tools = page.locator('.touch-review-nav button').filter(has_text='Tools')
            touch_at(cdp, tools.bounding_box())
            menu = page.locator('.touch-pdf-accessibility-menu')
            menu.wait_for(state='visible')
            assert menu.bounding_box()['height'] >= 44
            touch_at(cdp, menu.bounding_box())
            workspace = page.locator('.pdf-accessibility-workspace')
            workspace.wait_for()
            for button in workspace.get_by_role('button').all():
                if button.is_visible():
                    assert button.bounding_box()['height'] >= 44, button.inner_text()
            choose(workspace)
            check_report(workspace)
            workspace.get_by_role('button', name='Next 10').click()
            expect(workspace.locator('.pdf-accessibility-range')).to_have_text('Pages 11–20 of 23')
            assert workspace.evaluate('node => node.scrollWidth <= node.clientWidth + 2')
            workspace.screenshot(path=str(SHOTS / filename))
            workspace.get_by_role('button', name='Close').click()
            workspace.wait_for(state='hidden')
        assert digest(source) == source_hash
    finally:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
        cdp.detach()


def check_empty(page) -> None:
    assert page.locator('.page-slot').count() == 0
    page.locator('.pdf-accessibility-empty-trigger').click()
    workspace = page.locator('.pdf-accessibility-workspace')
    workspace.wait_for()
    choose(workspace)
    check_report(workspace)
    workspace.get_by_role('button', name='Close').click()
    workspace.wait_for(state='hidden')


def main() -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    with hidden_test_directory('wpt-pdf-accessibility-') as root:
        source = root / 'inspection.pdf'
        binder = root / 'binder.pdf'
        make_source(source)
        make_binder_source(binder)
        with hidden_electron(APP, None, root / 'profile-binder', {
            'WPT_DEV_OPEN': str(binder), 'WPT_DEV_ACCESSIBILITY_SOURCE': str(source)
        }) as page:
            check_desktop(page, binder, source)
            check_touch(page, source)
        with hidden_electron(APP, None, root / 'profile-empty', {
            'WPT_DEV_ACCESSIBILITY_SOURCE': str(source)
        }) as page:
            check_empty(page)
    print(f'Accessibility inspection hidden acceptance passed; screenshots: {SHOTS}')


if __name__ == '__main__':
    main()
