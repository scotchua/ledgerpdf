"""Hidden Electron acceptance for "Choose original for this page" in Edit a copy.

Run under spike/check_background_verification.py. Everything is synthetic and
disposable. A binder is exported from two same-named PDFs, then reopened so its
pages keep only a fingerprint and a physical page. Each launch starts Edit a copy
with a completed preview and then:
  cancel: the picker is cancelled; the preview stays and saves without previewing again
  reject: a different PDF is chosen; it is refused, the preview stays and saves
  (both: the button is activated by keyboard, and DOM focus returns to it and stays)
  switch: the matching original is chosen; the old preview and its Save are dropped
"""

from hashlib import sha256
from pathlib import Path
import time

from reportlab.pdfgen.canvas import Canvas

from lib.binder_toolbar import click_pdf_tool
from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def make_pdf(path, who):
    canvas = Canvas(str(path), pagesize=(612, 792))
    for number in (1, 2, 3):
        canvas.setFont('Helvetica', 14)
        canvas.drawString(80, 700, f'{who} statement page {number}')
        canvas.drawString(80, 660, 'February receipt')
        canvas.drawString(330, 660, '8,175.00')
        canvas.showPage()
    canvas.save()


def wait_stable(path, timeout=90):
    deadline = time.monotonic() + timeout
    last = -1
    while time.monotonic() < deadline:
        size = path.stat().st_size if path.is_file() else 0
        if size and size == last:
            return
        last = size
        time.sleep(1)
    raise AssertionError(f'{path.name} was not written')


def completed_preview(page):
    page.locator('.native-editor-trigger').wait_for(timeout=60000)
    click_pdf_tool(page, '.edit-copy-trigger')
    workspace = page.locator('.edit-copy-workspace')
    workspace.wait_for()
    workspace.get_by_role('button', name='Choose a PDF…').click()
    workspace.locator('.edit-copy-target-list button').first.wait_for(timeout=30000)
    workspace.locator('.edit-copy-target-list button').filter(has_text='8,175.00').first.click()
    workspace.locator('#edit-copy-replacement').fill('8,125.00')
    workspace.get_by_role('button', name='Preview edit').click()
    preview = workspace.locator('.edit-copy-preview')
    preview.wait_for(timeout=30000)
    assert '8,125.00' in preview.inner_text()
    return workspace, preview


ORIGINAL_BUTTON = "[...document.querySelectorAll('button')].find(b => b.textContent.includes('Choose original for this page'))"


def choose_original(workspace):
    button = workspace.get_by_role('button', name='Choose original for this page…')
    button.wait_for(timeout=10000)
    # The completed preview takes focus when it appears. Wait for that to settle, then
    # activate the button the way a keyboard user does: focus it, press Enter.
    workspace.page.wait_for_function(
        "() => document.activeElement && document.activeElement.getAttribute('aria-label') === 'Edit preview'",
        timeout=10000)
    button.focus()
    assert workspace.page.evaluate(f"() => document.activeElement === {ORIGINAL_BUTTON}"), 'the button did not take focus'
    workspace.page.keyboard.press('Enter')
    return button


def settle(workspace, button):
    # The button is disabled while the picker works; wait for it to come back.
    workspace.page.wait_for_function(
        f"() => {{ const b = {ORIGINAL_BUTTON}; return !!b && !b.disabled }}",
        timeout=30000)


def assert_focus_returned(workspace, label):
    # Durable: DOM focus is on the initiating button now and stays there across several
    # frames and a timer, so a one-frame or later-overridden focus call cannot pass.
    page = workspace.page
    page.wait_for_function(f"() => document.activeElement === {ORIGINAL_BUTTON}", timeout=10000)
    for _ in range(3):
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        time.sleep(0.25)
        assert page.evaluate(f"() => document.activeElement === {ORIGINAL_BUTTON}"), \
            f'{label} did not keep DOM focus on the original-choice button'


def run_scenario(root, binder, label, source, original, saved, expect):
    env = {'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_EDIT_COPY_SAVE': str(saved)}
    if original is None:
        env['WPT_DEV_EDIT_COPY_PAGE_ORIGINAL_CANCEL'] = '1'
    else:
        env['WPT_DEV_EDIT_COPY_PAGE_ORIGINAL'] = str(original)
    binder_hash = digest(binder)
    with hidden_electron(APP, binder, root / f'profile-{label}', env) as page:
        workspace, preview = completed_preview(page)
        button = choose_original(workspace)
        settle(workspace, button)
        save = workspace.get_by_role('button', name='Save edited copy…')
        if expect == 'switch':
            workspace.locator('.edit-copy-original-note').filter(has_text='Original PDF:').wait_for(timeout=30000)
            assert preview.count() == 0, 'a successful switch kept the old preview'
            assert save.count() == 0, 'a successful switch kept Save for the old preview'
            assert workspace.locator('#edit-copy-replacement').count() == 0
        else:
            assert preview.count() == 1, f'{label} dropped the completed preview'
            assert '8,125.00' in preview.inner_text()
            if expect == 'reject':
                workspace.locator('.edit-copy-error').wait_for(timeout=10000)
            else:
                assert workspace.locator('.edit-copy-error').count() == 0, 'cancel showed an error'
            assert_focus_returned(workspace, label)
            # Save the retained preview directly; no second preview is requested.
            assert save.is_enabled(), f'{label} disabled Save'
            save.click()
            workspace.get_by_text('Edited copy saved').wait_for(timeout=30000)
            assert saved.is_file() and digest(saved) != digest(source)
    assert digest(binder) == binder_hash, 'the reopened binder changed'


def main():
    with hidden_test_directory('wpt-edit-original-') as root:
        folder_a, folder_b, folder_c = root / 'clientA', root / 'clientB', root / 'other'
        for folder in (folder_a, folder_b, folder_c):
            folder.mkdir()
        original_a, original_b, edit_source = folder_a / 'Statement.pdf', folder_b / 'Statement.pdf', folder_c / 'Working.pdf'
        make_pdf(original_a, 'Client A')
        make_pdf(original_b, 'Client B')
        make_pdf(edit_source, 'Working')
        assert len({digest(original_a), digest(original_b), digest(edit_source)}) == 3

        binder = root / 'binder.pdf'
        with hidden_electron(APP, None, root / 'profile-export', {
            'WPT_DEV_OPEN': f'{original_a}:{original_b}', 'WPT_DEV_EXPORT': str(binder)
        }) as page:
            page.locator('.pagenum').wait_for(timeout=60000)
            wait_stable(binder)

        run_scenario(root, binder, 'cancel', edit_source, None, root / 'cancel-saved.pdf', 'keep')
        run_scenario(root, binder, 'reject', edit_source, original_b, root / 'reject-saved.pdf', 'reject')
        run_scenario(root, binder, 'switch', edit_source, original_a, root / 'switch-saved.pdf', 'switch')
    print('Edit a copy original-choice hidden acceptance passed: cancel and refusal keep the preview, a switch drops it')


if __name__ == '__main__':
    main()
