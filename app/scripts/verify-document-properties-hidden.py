"""Hidden desktop/touch acceptance for editing PDF title/language in a new copy.

Run under spike/check_background_verification.py. All files are synthetic and
disposable. No native picker or visible window is used.
"""

from hashlib import sha256
from pathlib import Path
from shutil import copyfile

import pikepdf
import pypdfium2 as pdfium
from pikepdf import Dictionary, Name
from playwright.sync_api import expect
from reportlab.pdfgen.canvas import Canvas

from lib.binder_toolbar import click_command
from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
SHOTS = APP.parent / 'spike/out/document-properties'


def digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def make_source(path: Path) -> None:
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    canvas.setTitle('Original  report')
    for index in range(2):
        canvas.setFont('Helvetica', 15)
        canvas.drawString(72, 700, f'Unchanged printed amount {index + 1}: 8,175.00')
        canvas.showPage()
    canvas.save()
    with pikepdf.open(path) as pdf:
        pdf.Root.ViewerPreferences = Dictionary(DisplayDocTitle=True)
        amended = path.with_name('amended.pdf')
        pdf.save(amended)
    amended.replace(path)


def make_binder(path: Path) -> None:
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    canvas.drawString(72, 700, 'Open binder stays unchanged')
    canvas.showPage()
    canvas.save()


def raster_hashes(path: Path) -> list[str]:
    pdf = pdfium.PdfDocument(str(path))
    try:
        return [sha256(pdf[index].render(scale=1).to_pil().tobytes()).hexdigest()
                for index in range(len(pdf))]
    finally:
        pdf.close()


def check_copy(source: Path, output: Path, old_hash: str, title: str, language: str) -> None:
    assert output.is_file() and output != source
    assert digest(source) == old_hash and digest(output) != old_hash
    with pikepdf.open(source) as before, pikepdf.open(output) as after:
        assert len(before.pages) == len(after.pages) == 2
        assert str(before.docinfo.Title) == 'Original  report'
        assert '/Lang' not in before.Root
        assert str(after.docinfo.Title) == title
        assert str(after.Root.Lang) == language
        assert before.Root.ViewerPreferences.DisplayDocTitle is True
        assert after.Root.ViewerPreferences.DisplayDocTitle is True
        for left, right in zip(before.pages, after.pages):
            assert left.Contents.read_bytes() == right.Contents.read_bytes()
    assert raster_hashes(source) == raster_hashes(output), 'editing properties changed page pixels'


def choose(workspace) -> None:
    workspace.get_by_role('button', name='Choose PDF…').click()
    expect(workspace.locator('.document-properties-source strong')).to_contain_text('original.pdf', timeout=30000)
    current = workspace.locator('.document-properties-current')
    assert 'Original  report' in current.inner_text()
    assert '(missing or blank)' in current.inner_text()
    assert 'On · preserved' in current.inner_text()


def prepare(workspace, title='Corrected report', language='en-US') -> None:
    workspace.get_by_label('Change title').check()
    workspace.get_by_label('New PDF title').fill(title)
    workspace.get_by_label('Change language').check()
    workspace.get_by_label('New PDF language').fill(language)
    expect(workspace.get_by_role('button', name='Preview changes')).to_be_enabled()
    workspace.get_by_role('button', name='Preview changes').click()
    preview = workspace.locator('.document-properties-preview')
    preview.wait_for(timeout=30000)
    assert 'Original  report' in preview.inner_text() and title in preview.inner_text()
    assert preview.locator('span[dir="auto"]').first.evaluate('node => getComputedStyle(node).whiteSpace') == 'pre-wrap'
    assert '(missing or blank)' in preview.inner_text() and language in preview.inner_text()
    assert 'On · unchanged' in preview.inner_text()


def open_workspace(page, trigger: str):
    click_command(page, trigger)
    workspace = page.locator('.document-properties-workspace')
    workspace.wait_for()
    assert page.locator('.app').evaluate('node => node.inert')
    assert workspace.get_by_role('button', name='Choose PDF…').evaluate('node => document.activeElement === node')
    return workspace


def check_desktop(page, source: Path, output: Path, binder: Path) -> None:
    page.set_viewport_size({'width': 1280, 'height': 800})
    page.wait_for_function("() => document.querySelectorAll('.page-slot').length === 1", timeout=30000)
    old_hash, binder_hash = digest(source), digest(binder)
    trigger = page.locator('.binder-review-bar .pdf-tools-trigger')  # focus returns here, not to the removed menu item
    review = page.get_by_role('button', name='Review binder')
    assert review.bounding_box()['x'] + review.bounding_box()['width'] <= 1280, 'Review control is clipped'
    toolbar_height = page.locator('.toolbar-row').bounding_box()['height']
    workspace = open_workspace(page, '.document-properties-trigger')
    assert page.locator('.toolbar-row').bounding_box()['height'] == toolbar_height, 'top toolbar layout changed'
    page.keyboard.press('ControlOrMeta+Shift+e')
    page.keyboard.press('ControlOrMeta+f')
    assert workspace.is_visible() and page.locator('.edit-copy-workspace, .binder-find-panel').count() == 0
    choose(workspace)
    preview_button = workspace.get_by_role('button', name='Preview changes')
    expect(preview_button).to_be_disabled()
    workspace.get_by_label('Change title').check()
    expect(preview_button).to_be_disabled()  # identical existing title
    workspace.get_by_label('New PDF title').fill(' Corrected report')
    expect(preview_button).to_be_disabled()  # leading whitespace is refused
    workspace.get_by_label('New PDF title').fill('Corrected report')
    workspace.get_by_label('Change language').check()
    workspace.get_by_label('New PDF language').fill('en_us')
    expect(preview_button).to_be_disabled()
    workspace.get_by_label('New PDF language').fill('en-US')
    expect(preview_button).to_be_enabled()
    preview_button.click()
    preview = workspace.locator('.document-properties-preview')
    preview.wait_for(timeout=30000)
    assert 'Original  report' in preview.inner_text() and 'Corrected report' in preview.inner_text()
    workspace.get_by_label('New PDF title').fill('Corrected report v2')
    assert preview.count() == 0, 'a field edit retained a stale preview'
    workspace.get_by_label('New PDF title').fill('Corrected report')
    assert preview.count() == 0, 'ABA restored a stale preview'
    preview_button.click()
    preview.wait_for(timeout=30000)
    close_box = workspace.get_by_role('button', name='Close document properties').bounding_box()
    assert close_box and 0 <= close_box['y'] and close_box['y'] + close_box['height'] <= 800, \
        'Close control disappeared while reviewing the preview'
    workspace.screenshot(path=str(SHOTS / 'desktop-preview.png'))
    save_button = workspace.get_by_role('button', name='Save edited copy…')
    expect(save_button).to_be_focused(timeout=3000)
    save_button.click()
    expect(workspace.locator('.document-properties-saved')).to_contain_text(output.name, timeout=30000)
    assert workspace.locator('.document-properties-preview').count() == 0
    check_copy(source, output, old_hash, 'Corrected report', 'en-US')
    assert digest(binder) == binder_hash and page.locator('.page-slot').count() == 1
    page.keyboard.press('Escape')
    workspace.wait_for(state='hidden')
    expect(trigger).to_be_focused(timeout=5000)
    assert not page.locator('.app').evaluate('node => node.inert')

    # A changed source must refuse a new preview without altering the prior copy.
    workspace = open_workspace(page, '.document-properties-trigger')
    choose(workspace)
    workspace.get_by_label('Change title').check()
    workspace.get_by_label('New PDF title').fill('Another title')
    saved_hash = digest(output)
    source.write_bytes(source.read_bytes() + b' ')
    workspace.get_by_role('button', name='Preview changes').click()
    expect(workspace.get_by_role('alert')).to_have_text('The source changed or was closed. Choose it again.', timeout=30000)
    assert digest(output) == saved_hash and digest(binder) == binder_hash

    workspace.get_by_role('button', name='Close document properties').click()
    workspace.wait_for(state='hidden')


def check_late_preview(page, source: Path) -> None:
    old_hash = digest(source)
    workspace = open_workspace(page, '.document-properties-trigger')
    choose(workspace)
    workspace.get_by_label('Change title').check()
    workspace.get_by_label('New PDF title').fill('Late title')
    # The same renderer task closes before the native preview can resolve.
    page.evaluate('''() => {
      document.querySelector('.document-properties-actions button').click();
      document.querySelector('.document-properties-head button').click();
    }''')
    workspace.wait_for(state='hidden')
    page.wait_for_timeout(500)
    assert workspace.count() == 0 and not page.locator('.app').evaluate('node => node.inert')
    assert digest(source) == old_hash


def touch_at(cdp, bounds):
    x, y = bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})


def check_cancel_and_save_pending(page, source: Path, output: Path) -> None:
    old_hash = digest(source)
    workspace = open_workspace(page, '.document-properties-trigger')
    choose(workspace)
    prepare(workspace, title='Cancel preserved this title')
    preview = workspace.locator('.document-properties-preview')
    before = preview.inner_text()
    workspace.get_by_role('button', name='Choose another PDF…').click()
    expect(workspace.get_by_role('button', name='Choose another PDF…')).to_be_enabled(timeout=30000)
    assert workspace.locator('.document-properties-source strong').inner_text() == 'original.pdf'
    assert workspace.get_by_label('New PDF title').input_value() == 'Cancel preserved this title'
    assert preview.inner_text() == before, 'canceling a replacement picker discarded its reviewed preview'
    expect(workspace.get_by_role('button', name='Save edited copy…')).to_be_enabled()

    # IME composition owns Escape; it must not close the editor or change the draft.
    workspace.get_by_label('New PDF title').focus()
    page.evaluate('''() => {
      const input = document.querySelector('input[aria-label="New PDF title"]');
      input.dispatchEvent(new KeyboardEvent('keydown', {
        key: 'Escape', isComposing: true, bubbles: true, cancelable: true
      }));
    }''')
    assert workspace.is_visible() and preview.inner_text() == before

    workspace.get_by_role('button', name='Save edited copy…').click()
    close = workspace.get_by_role('button', name='Close document properties')
    expect(close).to_be_disabled(timeout=3000)
    page.keyboard.press('Escape')
    assert workspace.is_visible(), 'Escape closed the modal during publication'
    expect(workspace.locator('.document-properties-saved')).to_contain_text(output.name, timeout=30000)
    check_copy(source, output, old_hash, 'Cancel preserved this title', 'en-US')
    expect(close).to_be_enabled()
    close.click()
    workspace.wait_for(state='hidden')


def check_touch(page, source: Path, output: Path, width: int, height: int, filename: str) -> None:
    page.set_viewport_size({'width': width, 'height': height})
    page.wait_for_function("() => document.querySelectorAll('.page-slot').length === 1", timeout=30000)
    cdp = page.context.new_cdp_session(page)
    old_hash = digest(source)
    try:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
        tools = page.locator('.touch-review-nav button').filter(has_text='Tools')
        touch_at(cdp, tools.bounding_box())
        entry = page.locator('.touch-document-properties-menu')
        entry.wait_for(state='visible')
        assert entry.bounding_box()['height'] >= 44
        touch_at(cdp, entry.bounding_box())
        workspace = page.locator('.document-properties-workspace')
        workspace.wait_for()
        for button in workspace.get_by_role('button').all():
            if button.is_visible():
                assert button.bounding_box()['height'] >= 44, button.inner_text()
        for option in workspace.locator('.document-properties-option').all():
            assert option.bounding_box()['height'] >= 44
        choose(workspace)
        prepare(workspace, title=f'Touch corrected {width}')
        assert workspace.evaluate('node => node.scrollWidth <= node.clientWidth + 2'), 'touch modal overflows'
        close_box = workspace.get_by_role('button', name='Close document properties').bounding_box()
        assert close_box and 0 <= close_box['y'] and close_box['y'] + close_box['height'] <= height, \
            'Close control disappeared while reviewing the preview'
        workspace.screenshot(path=str(SHOTS / filename))
        workspace.get_by_role('button', name='Save edited copy…').click()
        expect(workspace.locator('.document-properties-saved')).to_contain_text(output.name, timeout=30000)
        check_copy(source, output, old_hash, f'Touch corrected {width}', 'en-US')
        workspace.get_by_role('button', name='Close document properties').click()
        workspace.wait_for(state='hidden')
    finally:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
        cdp.detach()


def check_empty(page) -> None:
    assert page.locator('.page-slot').count() == 0
    workspace = open_workspace(page, '.document-properties-empty-trigger')
    choose(workspace)
    workspace.get_by_role('button', name='Close document properties').click()
    workspace.wait_for(state='hidden')


def main() -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    with hidden_test_directory('wpt-document-properties-') as root:
        source, binder = root / 'original.pdf', root / 'binder.pdf'
        make_source(source)
        make_binder(binder)
        stable = root / 'stable' / 'original.pdf'
        stable.parent.mkdir()
        copyfile(source, stable)
        desktop_output = root / 'corrected-desktop.pdf'
        with hidden_electron(APP, None, root / 'profile-desktop', {
            'WPT_DEV_OPEN': str(binder), 'WPT_DEV_PROPERTIES_SOURCE': str(source),
            'WPT_DEV_PROPERTIES_OUTPUT': str(desktop_output),
        }) as page:
            check_desktop(page, source, desktop_output, binder)
        cancel_output = root / 'corrected-after-cancel.pdf'
        with hidden_electron(APP, None, root / 'profile-cancel', {
            'WPT_DEV_OPEN': str(binder), 'WPT_DEV_PROPERTIES_SOURCE': str(stable),
            'WPT_DEV_PROPERTIES_OUTPUT': str(cancel_output),
            'WPT_DEV_PROPERTIES_CANCEL_RECHOOSE': '1', 'WPT_DEV_PROPERTIES_SAVE_DELAY_MS': '1500',
        }) as page:
            check_cancel_and_save_pending(page, stable, cancel_output)
        with hidden_electron(APP, None, root / 'profile-late-preview', {
            'WPT_DEV_OPEN': str(binder), 'WPT_DEV_PROPERTIES_SOURCE': str(stable),
        }) as page:
            check_late_preview(page, stable)
        for width, height, filename in ((1024, 768, 'touch-landscape.png'),
                                        (768, 1024, 'touch-portrait.png')):
            output = root / f'corrected-{width}.pdf'
            with hidden_electron(APP, None, root / f'profile-{width}', {
                'WPT_DEV_OPEN': str(binder), 'WPT_DEV_PROPERTIES_SOURCE': str(stable),
                'WPT_DEV_PROPERTIES_OUTPUT': str(output),
            }) as page:
                check_touch(page, stable, output, width, height, filename)
        with hidden_electron(APP, None, root / 'profile-empty', {
            'WPT_DEV_PROPERTIES_SOURCE': str(stable),
        }) as page:
            check_empty(page)
    print(f'Document properties hidden acceptance passed; screenshots: {SHOTS}')


if __name__ == '__main__':
    main()
