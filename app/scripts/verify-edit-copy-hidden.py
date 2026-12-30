"""Hidden Electron acceptance for the separate Edit a copy workspace.

Run under spike/check_background_verification.py. The source and open binder are
disposable; the only outputs are new PDFs and screenshots in spike/out/edit-copy.
"""

from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pikepdf
import pypdfium2 as pdfium
import numpy as np
from PIL import Image, ImageChops
from reportlab.pdfgen.canvas import Canvas
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from lib.binder_toolbar import click_command
from lib.edit_copy_fixture import make_edit_binder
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
    click_command(page, trigger)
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


def normalized_box(workspace, target_id):
    return printed_box(workspace, target_id).evaluate('''node => [
      parseFloat(node.style.left) / 100, parseFloat(node.style.top) / 100,
      (parseFloat(node.style.left) + parseFloat(node.style.width)) / 100,
      (parseFloat(node.style.top) + parseFloat(node.style.height)) / 100
    ]''')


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


def describe(field):
    """Text of the hint(s) the replacement field references through aria-describedby."""
    return field.evaluate(r'''node => (node.getAttribute('aria-describedby') || '').split(/\s+/)
      .map(id => id && document.getElementById(id)).filter(Boolean).map(hint => hint.textContent.trim()).join(' ').trim()''')


def check_reset_and_hints(page, workspace, field, original, selection):
    """With a valid preview shown: Reset invalidates it, hints explain why Preview is unavailable."""
    reset = workspace.get_by_role('button', name='Reset text')
    preview_button = workspace.get_by_role('button', name='Preview edit')
    invalid = lambda: field.get_attribute('aria-invalid') == 'true'
    reset.click()
    assert workspace.locator('.edit-copy-preview').count() == 0, 'Reset left a stale preview'
    assert workspace.get_by_role('button', name='Save edited copy…').count() == 0, 'Reset left Save available'
    assert field.input_value() == original and reset.is_disabled() and preview_button.is_disabled()
    assert field.evaluate('n => n === document.activeElement && [n.selectionStart, n.selectionEnd]') == selection, \
        'Reset did not restore focus and the initial selection'
    unchanged = describe(field)
    assert unchanged and original not in unchanged and not invalid(), f'unchanged hint wrong: {unchanged!r}'
    page.keyboard.type('9')
    page.wait_for_timeout(300)  # a delayed select() would swallow the first key here
    page.keyboard.type('7')
    assert field.input_value() == original[:selection[0]] + '97' + original[selection[1]:], 'selection clobbered typing'
    assert reset.is_enabled()
    field.fill('   ')
    blank = describe(field)
    assert invalid() and preview_button.is_disabled() and reset.is_enabled(), 'blank replacement not flagged'
    assert blank and blank != unchanged and original not in blank, f'blank hint wrong: {blank!r}'
    field.fill('8,125.00')
    assert not invalid() and describe(field) == '' and preview_button.is_enabled(), 'stale feedback survived valid text'
    # An in-flight preview finishing after Reset must not reappear.
    preview_button.click()
    reset.click()
    page.wait_for_function('''() => ![...document.querySelectorAll('.edit-copy-workspace button')]
        .some(node => node.textContent.trim() === 'Previewing…')''', timeout=30000)
    page.wait_for_timeout(300)
    assert workspace.locator('.edit-copy-preview').count() == 0, 'in-flight preview survived Reset'
    assert field.input_value() == original and focused(field) and not invalid()


def check_desktop(page, binder, source, edited, ui_only=False):
    binder_hash = digest(binder)
    source_hash = digest(source)
    page.locator('.native-editor-trigger').wait_for(timeout=30000)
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
    original = field.input_value()
    selection = field.evaluate('n => [n.selectionStart, n.selectionEnd]')
    assert original == '8,175.00' and field.get_attribute('aria-invalid') != 'true', 'untouched text marked invalid'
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
    check_reset_and_hints(page, workspace, field, original, selection)
    # Restore the live preview so the original edit-after-preview check still exercises invalidation.
    field.fill('8,125.00')
    workspace.get_by_role('button', name='Preview edit').click()
    wait_preview(workspace)

    # Editing after a preview invalidates it; Save must disappear until a new preview.
    field.fill('8,120.00')
    assert preview.count() == 0, 'stale preview remained after replacement changed'
    workspace.get_by_role('button', name='Preview edit').click()
    wait_preview(workspace)
    preview.get_by_role('button', name='Edit replacement').click()
    assert preview.count() == 0, 'Back did not undo the pending preview'
    workspace.get_by_role('button', name='Preview edit').click()
    wait_preview(workspace)
    repick = workspace.get_by_role('button', name='Choose a different PDF…')
    repick.click()
    workspace.locator('.edit-copy-error').wait_for(timeout=30000)
    assert preview.is_visible() and field.input_value() == '8,120.00', 'refused PDF lost the reviewed edit'
    assert repick.evaluate('el => el === document.activeElement')
    preview.get_by_role('button', name='Save edited copy…').click()
    workspace.get_by_text('Edited copy saved').wait_for(timeout=30000)
    assert edited.is_file() and digest(edited) != source_hash
    assert digest(source) == source_hash and digest(binder) == binder_hash, 'original source or open binder changed'
    workspace.get_by_role('button', name='Done').click()
    workspace.wait_for(state='hidden')
    assert not page.locator('.app').evaluate('node => node.inert')
    assert page.locator('.pagenum').input_value() == before_page, 'editing copy moved the binder page'
    assert page.locator('.pdf-tools-trigger').evaluate('node => document.activeElement === node'), 'focus did not return to PDF tools'


def check_removal_desktop(page, binder, source, removed, root, ui_only=False):
    binder_hash, source_hash = digest(binder), digest(source)
    page.locator('.native-editor-trigger').wait_for(timeout=30000)
    # A stale preview cannot be repurposed across Replace/Remove at the native
    # IPC boundary, even if a caller bypasses the workspace's disabled Save.
    token_checks = page.evaluate('''async () => {
      const source = await window.wpt.editCopyOpen()
      if (!source) throw new Error('The synthetic source was not selected')
      const listed = await window.wpt.editCopyTargets(source.sourceId, 0)
      const amounts = listed.targets.filter(item => item.text === '8,175.00')
        .sort((a, b) => a.rect[1] - b.rect[1])
      if (amounts.length !== 2) throw new Error('Expected two duplicate amounts')
      const base = { pageIndex: 0, targetId: amounts[1].id, expectedSha256: listed.sha256 }
      const replace = { ...base, replacement: '8,125.00' }
      const remove = { ...base, operation: 'remove' }
      const first = await window.wpt.editCopyPreview(source.sourceId, replace)
      let replaceTokenRejected = false
      try { await window.wpt.editCopySave(source.sourceId, remove, first.previewId) }
      catch { replaceTokenRejected = true }
      const second = await window.wpt.editCopyPreview(source.sourceId, remove)
      let removeTokenRejected = false
      try { await window.wpt.editCopySave(source.sourceId, replace, second.previewId) }
      catch { removeTokenRejected = true }
      return { replaceTokenRejected, removeTokenRejected, after: second.after }
    }''')
    assert token_checks == {'replaceTokenRejected': True, 'removeTokenRejected': True, 'after': ''}, token_checks
    assert not removed.exists(), 'a mismatched preview token published a PDF'
    workspace = open_workspace(page, '.edit-copy-trigger')
    choices = duplicate_amounts(workspace)
    first, second = choices[0], choices[1]
    assert 'Prior year comparative' in second['text'], second
    first_rect = normalized_box(workspace, first['id'])
    second_rect = normalized_box(workspace, second['id'])
    assert first_rect[3] < second_rect[1], 'duplicate rows overlap in printed geometry'
    assert_overlay_aligned(workspace, second['id'])
    box = printed_box(workspace, second['id'])
    bounds = box.bounding_box()
    assert bounds
    page.mouse.click(bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2)
    selected = workspace.locator(f'.edit-copy-target-list button[data-target-id="{second["id"]}"]')
    assert selected.get_attribute('aria-pressed') == 'true'
    assert printed_box(workspace, first['id']).get_attribute('class') == 'edit-copy-target-box'

    field = workspace.locator('#edit-copy-replacement')
    field.fill('8,125.00')
    workspace.get_by_role('button', name='Preview edit').click()
    preview = wait_preview(workspace)
    assert '8,125.00' in preview.inner_text()
    workspace.get_by_role('button', name='Remove text run').click()
    assert preview.count() == 0 and field.count() == 0
    assert workspace.get_by_role('button', name='Save edited copy…').count() == 0
    assert 'Use a redaction tool' in workspace.inner_text()
    workspace.get_by_role('button', name='Preview removal').click()
    preview = wait_preview(workspace)
    assert 'Text run removed' in preview.inner_text() and '8,175.00' in preview.inner_text()
    assert preview.locator('img').count() == 2
    workspace.screenshot(path=str(SCREENSHOTS / 'desktop-removal-preview.png'))

    # Both directions must discard the old plan and its Save action.
    workspace.get_by_role('button', name='Replace text').click()
    assert preview.count() == 0
    assert workspace.get_by_role('button', name='Save edited copy…').count() == 0
    field.wait_for()
    workspace.get_by_role('button', name='Remove text run').click()
    assert preview.count() == 0 and field.count() == 0
    workspace.get_by_role('button', name='Preview removal').click()
    preview = wait_preview(workspace)
    if ui_only:
        workspace.get_by_role('button', name='Close Edit a copy').click()
        assert digest(source) == source_hash and digest(binder) == binder_hash
        return
    preview.get_by_role('button', name='Save edited copy…').click()
    workspace.get_by_text('Edited copy saved').wait_for(timeout=30000)
    assert removed.is_file() and digest(removed) != source_hash
    assert digest(source) == source_hash and digest(binder) == binder_hash
    workspace.get_by_role('button', name='Done').click()
    verify_removed_copy(source, removed, first_rect, second_rect, second['id'], root)
    shutil.copy2(source, SCREENSHOTS / 'remove-source.pdf')
    shutil.copy2(removed, SCREENSHOTS / 'remove-derived.pdf')
    print(f'Remove copy: source={source_hash} derived={digest(removed)} '
          f'target={second["id"]} rect={second_rect}', flush=True)


def _pdfium_text(path, index=0):
    document = pdfium.PdfDocument(str(path))
    try:
        page = document[index]
        try:
            textpage = page.get_textpage()
            try:
                return textpage.get_text_range()
            finally:
                textpage.close()
        finally:
            page.close()
    finally:
        document.close()


def _render_pdfium(path):
    document = pdfium.PdfDocument(str(path))
    try:
        page = document[0]
        try:
            return page.render(scale=2).to_pil().convert('RGB').copy()
        finally:
            page.close()
    finally:
        document.close()


def _render_poppler(path, output):
    result = subprocess.run(
        ['pdftoppm', '-f', '1', '-l', '1', '-r', '144', '-png', '-singlefile',
         str(path), str(output.with_suffix(''))], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    with Image.open(output) as image:
        return image.convert('RGB').copy()


def _region(image, rect):
    width, height = image.size
    padding = 0.004
    return image.crop((
        max(0, int((rect[0] - padding) * width)),
        max(0, int((rect[1] - padding) * height)),
        min(width, int((rect[2] + padding) * width) + 1),
        min(height, int((rect[3] + padding) * height) + 1)
    ))


def _dark_pixels(image):
    pixels = np.asarray(image.convert('RGB'))
    return int(np.all(pixels < 170, axis=2).sum())


def verify_removed_copy(source, removed, first_rect, second_rect, target_id, root):
    sys.path.insert(0, str(REPO / 'engine'))
    from workpaper_engine.edit_copy import read_edit_provenance

    with pikepdf.open(removed) as pdf:
        record = read_edit_provenance(pdf)
        assert record and record['parentSha256'] == digest(source)
        assert record['pageIndex'] == 0 and record['targetId'] == target_id
        assert record['before'] == '8,175.00' and record['after'] == ''
        assert record['actor'] == 'user' and 'who' not in record and 'kind' not in record
        assert '/WPT_Data' not in pdf.Root, 'ordinary source unexpectedly gained private binder data'

    for viewer, render, extract in (
        ('PDFium', _render_pdfium, _pdfium_text),
        ('Poppler', lambda path: _render_poppler(path, root / (path.stem + '.png')),
         lambda path: subprocess.run(
             ['pdftotext', '-f', '1', '-l', '1', '-layout', str(path), '-'],
             capture_output=True, text=True, check=True).stdout)
    ):
        before_text, after_text = extract(source), extract(removed)
        assert before_text.count('8,175.00') == 2, (viewer, before_text)
        assert after_text.count('8,175.00') == 1, (viewer, after_text)
        assert 'February receipt' in after_text and 'Prior year comparative' in after_text
        original, changed = render(source), render(removed)
        assert original.size == changed.size, viewer
        untouched_before = _region(original, first_rect)
        untouched_after = _region(changed, first_rect)
        assert ImageChops.difference(untouched_before, untouched_after).getbbox() is None, \
            f'{viewer} altered the untouched duplicate figure'
        removed_before = _dark_pixels(_region(original, second_rect))
        removed_after = _dark_pixels(_region(changed, second_rect))
        assert removed_before > 50 and removed_after < 5, \
            f'{viewer} removal ink was not isolated: {removed_before} -> {removed_after}'
        print(f'{viewer}: retained first duplicate pixel-identical; '
              f'selected ink {removed_before}->{removed_after}; '
              f'amount occurrences 2->1', flush=True)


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
            second_box = printed_box(workspace, choices[1]['id'])
            second_box.scroll_into_view_if_needed()
            second = second_box.bounding_box()
            assert second
            touch_at(cdp, second['x'] + second['width'] / 2, second['y'] + second['height'] / 2)
            page.wait_for_function('''id => document.querySelector(`.edit-copy-target-list button[data-target-id="${id}"]`)?.getAttribute('aria-pressed') === 'true' ''',
                                   arg=choices[1]['id'])
            workspace.get_by_role('button', name='Remove text run').click()
            assert workspace.locator('#edit-copy-replacement').count() == 0
            workspace.get_by_role('button', name='Preview removal').click()
            assert 'Text run removed' in wait_preview(workspace).inner_text()
            page.wait_for_function("() => { const button = document.querySelector('.edit-copy-preview button.edit-copy-primary'); return !!button && !button.disabled }")
            workspace.screenshot(path=str(SCREENSHOTS / ('remove-' + screenshot)))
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


def edit_run(page, workspace, text, replacement, save_name='Save edited copy…'):
    """Select the single run reading `text`, replace it, preview, and save through the workspace."""
    run = workspace.locator('.edit-copy-target-list button').filter(
        has=page.locator('strong', has_text=text)).first
    run.wait_for(timeout=30000)
    run.click()
    field = workspace.locator('#edit-copy-replacement')
    field.wait_for()
    field.fill(replacement)
    workspace.get_by_role('button', name='Preview edit').click()
    preview = wait_preview(workspace)
    preview.get_by_role('button', name=save_name).click()
    workspace.get_by_text('Edited copy saved').wait_for(timeout=30000)


def check_continue(page, binder, source, first, second):
    """Two edits in one window: Continue starts from the exact first output, with no chooser."""
    source_hash = digest(source)
    page.locator('.native-editor-trigger').wait_for(timeout=30000)
    workspace = open_workspace(page, '.edit-copy-trigger')
    edit_run(page, workspace, '8,175.00', '8,125.00')
    assert first.is_file() and not second.exists()
    first_hash = digest(first)
    continue_button = workspace.get_by_role('button', name='Continue editing this copy')
    assert continue_button.is_visible() and workspace.get_by_role('button', name='Done').is_visible()
    assert workspace.get_by_role('button', name='Choose a PDF…').count() == 0, 'chooser shown on the saved screen'
    workspace.screenshot(path=str(SCREENSHOTS / 'desktop-continue-saved.png'))
    continue_button.focus()
    page.keyboard.press('Enter')
    workspace.locator('.edit-copy-target-list button').first.wait_for(timeout=30000)
    assert first.name in workspace.locator('.edit-copy-source').inner_text(), 'did not continue from the first output'
    assert workspace.locator('.edit-copy-preview').count() == 0 and workspace.locator('#edit-copy-replacement').count() == 0
    assert workspace.get_by_text('Edited copy saved').count() == 0
    assert workspace.get_by_role('button', name='Restore original as a new copy…').is_visible(), 'edited copy lost its parent link'
    assert workspace.get_by_role('button', name='Save edited copy…').count() == 0, 'old save carried over'
    edit_run(page, workspace, '8,175.00', '8,100.00')
    assert second.is_file() and digest(second) not in (first_hash, source_hash)
    assert digest(first) == first_hash and digest(source) == source_hash, 'a saved copy or the original changed'
    text = _pdfium_text(second)
    assert '8,125.00' in text and '8,100.00' in text and '8,175.00' not in text, text
    assert '8,125.00' in _pdfium_text(first) and '8,100.00' not in _pdfium_text(first)
    workspace.get_by_role('button', name='Done').click()
    workspace.wait_for(state='hidden')
    assert not page.locator('.app').evaluate('node => node.inert')


def check_continue_later(page, source, saved):
    original = digest(source)
    workspace = open_workspace(page, '.edit-copy-trigger')
    workspace.get_by_role('button', name='Next page').click()
    edit_run(page, workspace, '42.00', '41.00')
    saved_hash = digest(saved)
    workspace.get_by_role('button', name='Continue editing this copy').press('Enter')
    workspace.locator('.edit-copy-source').filter(has_text=saved.name).wait_for(timeout=30000)
    targets = workspace.locator('.edit-copy-target-list button')
    targets.first.wait_for(timeout=30000)
    number = workspace.get_by_label('Edit copy page number').input_value()
    assert number == '2', f'Continuing on page 2 opened page {number}'
    assert workspace.get_by_text('Native text on page 2').is_visible()
    assert not workspace.locator('#edit-copy-replacement').count()
    assert targets.first.evaluate('el => el === document.activeElement')
    targets.filter(has=page.locator('strong', has_text='41.00')).first.press('Enter')
    assert workspace.locator('#edit-copy-replacement').input_value() == '41.00'
    assert _pdfium_text(source) == _pdfium_text(saved)
    assert ImageChops.difference(_render_pdfium(source), _render_pdfium(saved)).getbbox() is None
    assert '41.00' in _pdfium_text(saved, 1) and '42.00' not in _pdfium_text(saved, 1)
    assert digest(source) == original and digest(saved) == saved_hash
    print('PASS Continue on page 2 reads the corrected amount and resets selection', flush=True)


def check_continue_refused(page, source, saved):
    """A changed saved copy is refused on the saved screen; Done still works and nothing is rewritten."""
    workspace = open_workspace(page, '.edit-copy-trigger')
    edit_run(page, workspace, '8,175.00', '8,125.00')
    with saved.open('r+b') as output:
        output.seek(-8, 2)
        data = output.read(1)
        output.seek(-8, 2)
        output.write(bytes([data[0] ^ 1]))
    tampered = digest(saved)
    workspace.get_by_role('button', name='Continue editing this copy').click()
    alert = workspace.locator('.edit-copy-error')
    alert.wait_for(timeout=30000)
    assert 'changed' in alert.inner_text(), alert.inner_text()
    assert workspace.get_by_text('Edited copy saved').is_visible(), 'saved screen was lost after a refusal'
    assert workspace.get_by_role('button', name='Continue editing this copy').is_enabled()
    assert digest(saved) == tampered, 'a refusal rewrote the saved copy'
    workspace.get_by_role('button', name='Done').click()
    workspace.wait_for(state='hidden')
    assert not page.locator('.app').evaluate('node => node.inert')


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
    # Each empty-window action has its own name and opens its own dialog.
    edit_button = page.locator('.edit-copy-empty-trigger')
    properties_button = page.locator('.document-properties-empty-trigger')
    names = [edit_button.inner_text().strip(), properties_button.inner_text().strip()]
    assert names == ['Edit a copy…', 'PDF title/language…'], f'unexpected empty-window names: {names}'
    assert page.get_by_role('button', name='Edit a copy…').count() == 1, 'Edit a copy name is not unique'
    assert page.get_by_role('button', name='PDF title/language…').count() == 1, 'PDF title/language name is not unique'
    page.get_by_role('button', name='PDF title/language…').click()
    properties = page.locator('.document-properties-workspace')
    properties.wait_for()
    assert 'Edit PDF title and language in a copy' in properties.inner_text()
    assert page.locator('.edit-copy-workspace').count() == 0
    page.keyboard.press('Escape')
    properties.wait_for(state='hidden')
    page.get_by_role('button', name='Edit a copy…').click()
    workspace = page.locator('.edit-copy-workspace')
    workspace.wait_for()
    assert page.locator('.document-properties-workspace').count() == 0
    workspace.get_by_role('button', name='Choose a PDF…').click()
    workspace.locator('.edit-copy-target-list button').first.wait_for(timeout=30000)
    page.keyboard.press('Escape')
    workspace.wait_for(state='hidden')
    page.keyboard.press('ControlOrMeta+Shift+e')
    workspace.wait_for()
    workspace.get_by_role('button', name='Close Edit a copy').click()


SEARCH_LABEL = 'Find editable text'
ROWS = '.edit-copy-target-list button'


def search_box(workspace):
    return workspace.get_by_label(SEARCH_LABEL, exact=True)


def listed_runs(workspace):
    """Each shown row: exact id, its run number, page top and editable text (the bounded word when marked)."""
    return workspace.locator(ROWS).evaluate_all(r'''nodes => nodes.map(node => {
      const strong = node.querySelector('strong')
      const run = (node.getAttribute('aria-label') || '').match(/^Run (\d+):/)
      return {id: node.dataset.targetId, run: run ? Number(run[1]) : 0, top: Number(node.dataset.targetTop),
              text: (strong?.querySelector('mark') ?? strong)?.textContent ?? ''}
    })''')


def matching(rows, query):
    needle = query.strip().lower()
    return [row for row in rows if needle in row['text'].lower()]


def shown(rows):
    return [(row['id'], row['run'], row['top']) for row in rows]


def expect_rows(page, workspace, expected):
    page.wait_for_function('''ids => JSON.stringify([...document.querySelectorAll(
        '.edit-copy-workspace .edit-copy-target-list button')].map(node => node.dataset.targetId)) === JSON.stringify(ids)''',
        arg=[row['id'] for row in expected], timeout=10000)
    assert shown(listed_runs(workspace)) == shown(expected), 'search changed run ids, run numbers or order'


def active_match(page, allowed):
    """The single match marked active on both the list and the page, once it is one of `allowed`."""
    return page.wait_for_function(r'''ids => {
      const root = document.querySelector('.edit-copy-workspace')
      const marked = node => !['', 'false', null].includes(node.getAttribute('aria-current')) ||
        [...node.classList].some(name => /active|current/i.test(name))
      const pick = selector => [...(root?.querySelectorAll(selector) ?? [])].filter(marked).map(node => node.dataset.targetId)
      const list = pick('.edit-copy-target-list button'), boxes = pick('.edit-copy-target-box')
      return list.length === 1 && boxes.length === 1 && list[0] === boxes[0] && ids.includes(list[0]) && list[0]
    }''', arg=list(allowed), timeout=5000).json_value()


def wait_revealed(page, target_id):
    page.wait_for_function('''id => {
      const list = document.querySelector('.edit-copy-workspace .edit-copy-target-list')
      const row = [...(list?.querySelectorAll('button') ?? [])].find(node => node.dataset.targetId === id)
      if (!row) return false
      const a = list.getBoundingClientRect(), b = row.getBoundingClientRect()
      return b.top >= a.top - 1 && b.bottom <= a.bottom + 1 && b.bottom > 0 && b.top < innerHeight
    }''', arg=target_id, timeout=5000)


def assert_match_count(workspace, count):
    text = workspace.inner_text()
    assert re.search(rf'\b{count}\b[^\n]{{0,40}}\bmatch|\bmatch[^\n]{{0,40}}\b{count}\b', text, re.I), \
        f'search did not show {count} matches: {text}'


def focused(locator):
    return locator.evaluate('node => node === document.activeElement')


def assert_not_edited(workspace, saved=None):
    assert workspace.locator(f'{ROWS}[aria-pressed="true"]').count() == 0, 'search navigation selected a run'
    assert workspace.locator('#edit-copy-replacement').count() == 0, 'search navigation opened an edit'
    assert workspace.locator('.edit-copy-preview').count() == 0, 'search navigation previewed an edit'
    assert saved is None or not saved.exists(), 'search navigation saved a copy'


def page_point(workspace, rect, x=None):
    """Window point for a normalized page position, measured from the page image, not from a list row or box."""
    workspace.evaluate('node => { node.scrollTop = 0 }')
    bounds = workspace.locator('.edit-copy-page img').bounding_box()
    assert bounds
    nx = (rect[0] + rect[2]) / 2 if x is None else x
    return bounds['x'] + nx * bounds['width'], bounds['y'] + (rect[1] + rect[3]) / 2 * bounds['height']


def wait_pressed(page, target_id):
    page.wait_for_function('''id => document.querySelector(`.edit-copy-target-list button[data-target-id="${id}"]`)
        ?.getAttribute('aria-pressed') === 'true' ''', arg=target_id, timeout=5000)


def assert_match_shown(page, workspace, target_id, saved=None):
    """The exact printed target is on screen, unclipped and unobscured at its center, with labelled focus on it."""
    page.wait_for_function('''id => {
      const box = document.querySelector(`.edit-copy-workspace .edit-copy-target-box[data-target-id="${id}"]`)
      const focus = document.activeElement
      if (!box || !focus?.getAttribute('aria-label')?.trim() || !(focus === box || focus.contains(box))) return false
      const r = box.getBoundingClientRect(), x = (r.left + r.right) / 2, y = (r.top + r.bottom) / 2
      if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) return false
      for (let n = box.parentElement; n; n = n.parentElement) {
        const c = n.getBoundingClientRect()
        if (/auto|scroll|hidden|clip/.test(getComputedStyle(n).overflow) &&
            (x < c.left || x > c.right || y < c.top || y > c.bottom)) return false
      }
      const hit = document.elementFromPoint(x, y)
      return !!hit && (hit === box || box.contains(hit) || hit.contains(box) ||
        hit === document.querySelector('.edit-copy-workspace .edit-copy-page img'))
    }''', arg=target_id, timeout=5000)
    assert_not_edited(workspace, saved)


def check_show_match(page, workspace, search, ids, saved=None, tap=None):
    """Compact Show match at fit and 300%: reveals the active target, Escape or Back to search restores search."""
    show, press = workspace.get_by_role('button', name='Show match'), tap or (lambda locator: locator.click())
    search.fill('no such editable text')
    assert show.is_disabled(), 'Show match enabled without an active match'
    search.fill('8,175')
    search.press('Enter')
    for level in (100, 300):
        for _ in range(ZOOM_LEVELS.index(level)):
            press(workspace.get_by_role('button', name='Zoom in', exact=True))
        assert zoom_shown(workspace) == level
        target = active_match(page, ids)
        press(show)
        assert_match_shown(page, workspace, target, saved)
        if tap:
            assert tap(workspace.get_by_role('button', name='Back to search'))['height'] >= 43.5, 'Back is too small'
        else:
            page.keyboard.press('Escape')
        page.wait_for_function('n => n === document.activeElement', arg=search.element_handle(), timeout=5000)
        assert search.input_value() == '8,175' and active_match(page, [target]) == target, 'return lost the search'
        assert workspace.is_visible() and zoom_shown(workspace) == level, 'Show match closed or changed zoom'
        assert_not_edited(workspace, saved)
        search.press('Enter')
        assert focused(search) and active_match(page, ids) != target, 'ordinary stepping moved focus'
    press(workspace.get_by_role('button', name='Fit page width', exact=True))
    assert zoom_shown(workspace) == 100


def check_text_search(page, source, saved, ui_only=False):
    """Page-local text search filters only what is shown, navigates without editing, and resets."""
    source_hash = digest(source)
    page.locator('.native-editor-trigger').wait_for(timeout=30000)
    workspace = open_workspace(page, '.edit-copy-trigger')
    choices = duplicate_amounts(workspace)
    first, second = choices[0]['id'], choices[1]['id']
    ordinary = listed_runs(workspace)
    runs = {row['id']: row['run'] for row in ordinary}
    search = search_box(workspace)
    assert search.is_visible() and search.evaluate('node => !node.disabled && node.tabIndex >= 0')
    assert_not_edited(workspace, saved)

    # Blank restores the ordinary list; matching is a trimmed, case-insensitive literal substring.
    search.fill('   ')
    expect_rows(page, workspace, ordinary)
    search.fill('8.175')  # a regular expression would match 8,175.00
    expect_rows(page, workspace, [])
    search.press('Enter')
    assert_not_edited(workspace, saved)
    assert matching(ordinary, 'february'), ordinary
    search.fill('  FEBRUARY ')
    expect_rows(page, workspace, matching(ordinary, 'february'))
    workspace.get_by_role('button', name='Clear text search').click()
    assert search.input_value() == '' and focused(search), 'Clear did not empty the search and return focus'
    expect_rows(page, workspace, ordinary)
    search.fill('receipt')
    expect_rows(page, workspace, matching(ordinary, 'receipt'))
    search.press('Escape')
    assert workspace.is_visible() and search.input_value() == '', 'Escape closed the workspace before clearing search'
    expect_rows(page, workspace, ordinary)

    # Both identical amounts stay separate matches; stepping wraps and never edits.
    search.fill('  8,175  ')
    amounts = matching(ordinary, '8,175')
    order = [row['id'] for row in amounts]
    assert sorted(order) == sorted([first, second]), amounts
    expect_rows(page, workspace, amounts)
    assert_match_count(workspace, 2)
    search.press('Enter')
    index = order.index(active_match(page, order))
    for key, step in (('Enter', 1), ('Enter', 1), ('Shift+Enter', -1), ('Shift+Enter', -1)):
        search.press(key)
        index = (index + step) % len(order)
        assert active_match(page, [order[index]]) == order[index]
        assert focused(search), f'{key} moved focus out of the search'
        assert_not_edited(workspace, saved)
    for name, step in (('Next match', 1), ('Previous match', -1), ('Next match', 1)):
        workspace.get_by_role('button', name=name).click()
        index = (index + step) % len(order)
        assert active_match(page, [order[index]]) == order[index]
        assert_not_edited(workspace, saved)
    if order[index] != second:
        workspace.get_by_role('button', name='Next match').click()
        index = (index + 1) % len(order)
    assert active_match(page, [second]) == second
    assert_not_edited(workspace, saved)

    # Edit match picks the second identical amount through the ordinary edit path.
    workspace.get_by_role('button', name='Edit match').click()
    page.wait_for_function("() => document.activeElement?.id === 'edit-copy-replacement'", timeout=5000)
    wait_pressed(page, second)
    assert workspace.locator(f'{ROWS}[data-target-id="{first}"]').get_attribute('aria-pressed') != 'true'
    field = workspace.locator('#edit-copy-replacement')
    assert field.input_value() == '8,175.00'
    field.fill('8,125.00')
    workspace.get_by_role('button', name='Preview edit').click()
    preview = wait_preview(workspace)
    assert f'Run {runs[second]} ·' in preview.inner_text() and 'Prior year comparative' in preview.inner_text()
    if not search.input_value().strip():
        search.fill('8,175')
    for _ in range(len(order) + 1):
        workspace.get_by_role('button', name='Next match').click()
        if active_match(page, order) == first:
            break
    assert active_match(page, [first]) == first
    save = workspace.get_by_role('button', name='Save edited copy…')
    assert save.count() == 0 or not save.is_enabled(), 'a preview stayed saveable after moving to another match'
    assert workspace.locator(f'{ROWS}[data-target-id="{first}"]').get_attribute('aria-pressed') != 'true', \
        'navigating to a match selected it'
    assert not saved.exists()

    # Choosing a row or tapping the page while searching cannot silently discard a preview.
    workspace.locator(f'{ROWS}[data-target-id="{first}"]').click()
    assert field.input_value() == '8,125.00' and preview.is_visible() and save.is_disabled()
    assert 'Back to targets' in workspace.locator('.edit-copy-search').inner_text()
    page.mouse.click(*page_point(workspace, normalized_box(workspace, first)))
    wait_pressed(page, second)
    assert field.input_value() == '8,125.00' and preview.is_visible() and save.is_disabled()
    workspace.locator(f'{ROWS}[data-target-id="{second}"]').click()
    assert field.input_value() == '8,125.00' and preview.is_visible() and save.is_enabled()
    workspace.get_by_role('button', name='Back to targets').click()
    assert_not_edited(workspace, saved)

    # A page tap uses complete geometry even when the filter hides that run, then clears the filter.
    rect = normalized_box(workspace, first)
    search.fill('no such editable text')
    expect_rows(page, workspace, [])
    page.mouse.click(*page_point(workspace, rect))
    wait_pressed(page, first)
    assert search.input_value() == '', 'selecting a page target kept the filter'
    expect_rows(page, workspace, ordinary)

    # Changing page resets; an ambiguous tap clears the filter to expose the nearby runs.
    search.fill('8,175')
    workspace.get_by_role('button', name='Next page').click()
    page.wait_for_function('''() => document.querySelector('input[aria-label="Edit copy page number"]')?.value === '2' ''')
    assert search.input_value() == '', 'search survived a page change'
    assert not workspace.get_by_role('button', name='Show match').count(), 'Show match kept a stale target'
    adjacent = adjacent_amounts(workspace)
    ordinary = listed_runs(workspace)
    left, right = (normalized_box(workspace, item['id']) for item in adjacent)
    search.fill('SECOND page')
    expect_rows(page, workspace, matching(ordinary, 'second page'))
    page.mouse.click(*page_point(workspace, left, (left[2] + right[0]) / 2))
    workspace.locator('.edit-copy-ambiguity').wait_for(timeout=5000)
    assert search.input_value() == '', 'ambiguity kept the filter'
    expect_rows(page, workspace, ordinary)
    for item in adjacent:
        assert 'is-nearby' in workspace.locator(f'{ROWS}[data-target-id="{item["id"]}"]').get_attribute('class')

    # Text only; a mode change resets.
    search.fill('second')
    modes = workspace.locator('.edit-copy-mode')
    modes.get_by_role('button', name='Image', exact=True).click()
    page.wait_for_function('''() => !!document.querySelector(
        '.edit-copy-workspace .edit-copy-image-target-list, .edit-copy-workspace .edit-copy-error')''', timeout=30000)
    assert not search.is_visible(), 'text search shown for image targets'
    modes.get_by_role('button', name='Text', exact=True).click()
    workspace.locator('.edit-copy-target-list strong').filter(has_text='Second page').first.wait_for(timeout=30000)
    assert search.input_value() == '', 'search survived a mode change'

    # Capped page: loaded-only scope, no guessed tap, Load more keeps the query.
    workspace.get_by_role('button', name='Next page').click()
    load_more = workspace.get_by_role('button', name='Load more text runs')
    load_more.wait_for(timeout=30000)
    loaded = listed_runs(workspace)
    rect = normalized_box(workspace, min(loaded, key=lambda row: row['top'])['id'])
    search.fill('01.00')
    before = matching(loaded, '01.00')
    expect_rows(page, workspace, before)
    assert 'loaded' in workspace.inner_text().lower(), 'capped search did not say it covers only loaded runs'
    page.mouse.click(*page_point(workspace, rect))
    assert_not_edited(workspace, saved)
    if search.input_value() != '01.00':
        search.fill('01.00')
    load_more.click()
    workspace.get_by_text('Showing 201 of 201 native runs.').wait_for(timeout=30000)
    assert search.input_value() == '01.00', 'Load more dropped the search'
    grown = listed_runs(workspace)
    assert shown(grown[:len(before)]) == shown(before) and len(grown) > len(before), grown
    workspace.get_by_role('button', name='Clear text search').click()
    full = listed_runs(workspace)
    assert len(full) == 201 and shown(grown) == shown(matching(full, '01.00'))

    # Wrapping reveals the active row; a tap on a filtered-out run still selects it by geometry.
    nines = matching(full, '9.00')
    order = [row['id'] for row in nines]
    outside = min((row for row in full if '9.00' not in row['text']), key=lambda row: row['top'])
    rect = normalized_box(workspace, outside['id'])
    search.fill('9.00')
    expect_rows(page, workspace, nines)
    assert_match_count(workspace, len(order))
    for _ in range(len(order) + 1):
        search.press('Shift+Enter')
        if active_match(page, order) == order[-1]:
            break
    assert active_match(page, [order[-1]]) == order[-1]
    wait_revealed(page, order[-1])
    search.press('Enter')
    assert active_match(page, [order[0]]) == order[0]
    wait_revealed(page, order[0])
    assert_not_edited(workspace, saved)
    page.mouse.click(*page_point(workspace, rect))
    wait_pressed(page, outside['id'])
    assert search.input_value() == ''

    # A new source resets.
    search.fill('9.00')
    workspace.get_by_role('button', name='Choose a different PDF…').click()
    page.wait_for_function('''() => document.querySelector('input[aria-label="Edit copy page number"]')?.value === '1' ''',
                           timeout=30000)
    workspace.locator(ROWS).first.wait_for(timeout=30000)
    assert search.input_value() == '', 'search survived choosing the PDF again'
    duplicate_amounts(workspace)

    # 660x300: keyboard reachable, usable, no horizontal overflow; Escape clears, then closes.
    viewport = page.viewport_size
    page.set_viewport_size({'width': 660, 'height': 300})
    workspace.get_by_role('button', name='Close Edit a copy').focus()
    for _ in range(80):
        if focused(search):
            break
        page.keyboard.press('Tab')
    assert focused(search), 'search is not keyboard reachable at 660x300'
    page.keyboard.type('8,175')
    page.keyboard.press('Enter')
    wait_revealed(page, active_match(page, [first, second]))
    assert workspace.evaluate('node => node.scrollWidth <= node.clientWidth + 2'), 'search overflows at 660x300'
    for name in ('Previous match', 'Next match', 'Edit match', 'Show match', 'Clear text search'):
        assert workspace.get_by_role('button', name=name).evaluate('node => !node.disabled && node.tabIndex >= 0'), name
    assert_not_edited(workspace, saved)
    check_show_match(page, workspace, search, [first, second], saved)
    search.press('Escape')
    assert workspace.is_visible() and search.input_value() == ''
    search.press('Escape')
    workspace.wait_for(state='hidden')
    assert not saved.exists() and digest(source) == source_hash, 'search alone saved or changed a PDF'
    page.set_viewport_size(viewport or {'width': 1280, 'height': 800})
    if ui_only:
        return

    # Continue opens a new target set with no search.
    workspace = open_workspace(page, '.edit-copy-trigger')
    search = search_box(workspace)
    search.fill('8,175')
    edit_run(page, workspace, '8,175.00', '8,125.00')
    assert saved.is_file() and digest(source) == source_hash
    workspace.get_by_role('button', name='Continue editing this copy').click()
    workspace.locator('.edit-copy-source').filter(has_text=saved.name).wait_for(timeout=30000)
    workspace.locator(ROWS).first.wait_for(timeout=30000)
    assert search.input_value() == '', 'search survived Continue'
    rows = listed_runs(workspace)
    assert len(rows) > 1 and any('8,175' not in row['text'] for row in rows), rows
    workspace.get_by_role('button', name='Close Edit a copy').click()
    workspace.wait_for(state='hidden')
    print('PASS Edit a copy text search navigates without editing and resets', flush=True)


def check_search_touch(page):
    cdp = page.context.new_cdp_session(page)

    def tap(locator):
        locator.scroll_into_view_if_needed()
        bounds = locator.bounding_box()
        assert bounds and bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= 660, bounds
        touch_at(cdp, bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2)
        return bounds

    try:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
        page.set_viewport_size({'width': 1024, 'height': 768})
        workspace = open_workspace(page, '.touch-edit-copy-trigger')
        ids = [choice['id'] for choice in duplicate_amounts(workspace)]
        ordinary = listed_runs(workspace)
        page.set_viewport_size({'width': 660, 'height': 300})
        search = search_box(workspace)
        is_focused = 'node => node === document.activeElement'
        tap(search)
        page.wait_for_function(is_focused, arg=search.element_handle(), timeout=5000)
        page.keyboard.type('8,175')
        expect_rows(page, workspace, matching(ordinary, '8,175'))
        next_match = workspace.get_by_role('button', name='Next match')
        assert tap(next_match)['height'] >= 43.5, 'Next match is too small to tap'
        current = active_match(page, ids)
        tap(next_match)
        active_match(page, [item for item in ids if item != current])  # wraps to the other amount
        assert_not_edited(workspace)
        assert tap(workspace.get_by_role('button', name='Show match'))['height'] >= 43.5, 'Show match is too small'
        tap(workspace.get_by_role('button', name='Back to search'))
        check_show_match(page, workspace, search, ids, tap=tap)
        assert tap(workspace.get_by_role('button', name='Clear text search'))['height'] >= 43.5
        page.wait_for_function(is_focused, arg=search.element_handle(), timeout=5000)
        assert search.input_value() == '', 'touch Clear did not empty the search'
        expect_rows(page, workspace, ordinary)
        assert workspace.evaluate('node => node.scrollWidth <= node.clientWidth + 2'), 'touch search overflows at 660x300'
        workspace.get_by_role('button', name='Close Edit a copy').click()
        workspace.wait_for(state='hidden')
    finally:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
        cdp.detach()


ZOOM_LEVELS = (100, 150, 200, 250, 300)


def zoom_shown(workspace):
    found = [int(n) for n in re.findall(r'(?<!\d)(\d{3})%', workspace.inner_text()) if int(n) in ZOOM_LEVELS]
    return found[0] if len(found) == 1 else found


def pan_viewport(workspace):
    """Nearest sideways-scrollable ancestor of the page image inside the workspace, found by geometry."""
    return workspace.locator('.edit-copy-page img').evaluate_handle('''img => { let n = img.parentElement
      while (n && !n.matches('.edit-copy-workspace') && !(n.scrollWidth > n.clientWidth + 1
             && /auto|scroll/.test(getComputedStyle(n).overflowX))) n = n.parentElement
      return n && !n.matches('.edit-copy-workspace') ? n : null }''').as_element()


def check_zoom(page):
    """Desktop magnifier: bounded steps, native pan, exact hits after pan, edit state kept, page change resets."""
    page.set_viewport_size({'width': 1280, 'height': 800})
    workspace = open_workspace(page, '.edit-copy-trigger')
    first, second = (choice['id'] for choice in duplicate_amounts(workspace))
    zoom_in, zoom_out, fit = (workspace.get_by_role('button', name=n, exact=True)
                              for n in ('Zoom in', 'Zoom out', 'Fit page width'))
    image, no_spill = workspace.locator('.edit-copy-page img'), 'node => node.scrollWidth <= node.clientWidth + 2'
    src, fit_width = image.get_attribute('src'), image.bounding_box()['width']
    scale = lambda level: page.wait_for_function('''([w, s]) => Math.abs(document.querySelector(
        '.edit-copy-workspace .edit-copy-page img').getBoundingClientRect().width - w * s) <= 2''',
        arg=[fit_width, level / 100], timeout=5000) and zoom_shown(workspace) == level
    assert zoom_shown(workspace) == 100 and zoom_out.is_disabled() and zoom_in.is_enabled()
    assert pan_viewport(workspace) is None and workspace.evaluate(no_spill), 'fit view scrolls sideways'
    zoom_in.click()
    assert scale(150)
    workspace.get_by_role('button', name='Next page').click()
    workspace.locator('.edit-copy-target-list strong').filter(has_text='Second page').first.wait_for()
    assert scale(100), 'page change kept the zoom'
    workspace.get_by_role('button', name='Previous page').click()
    duplicate_amounts(workspace)
    for level in ZOOM_LEVELS[1:]:
        zoom_in.click()
        assert scale(level) and workspace.evaluate(no_spill), f'{level}% spilled into the workspace'
        assert_overlay_aligned(workspace, first)
    assert zoom_in.is_disabled() and image.count() == 1 and image.get_attribute('src') == src
    for level in (250, 200):
        zoom_out.click()
        assert scale(level)
    viewport = pan_viewport(workspace)
    assert viewport, 'zoomed page has no scrollable viewport'
    view = viewport.bounding_box()
    scroll = lambda: viewport.evaluate('n => [n.scrollLeft, n.scrollTop]')
    start = scroll()
    page.mouse.move(view['x'] + view['width'] / 2, (max(view['y'], 0) + min(view['y'] + view['height'], 800)) / 2)
    page.mouse.wheel(120, 160)
    page.wait_for_function('([n, s]) => n.scrollLeft !== s[0] || n.scrollTop !== s[1]', arg=[viewport, start])
    viewport.focus()
    assert viewport.evaluate('n => n === document.activeElement'), 'zoomed viewport is not focusable'
    start = scroll()
    page.keyboard.press('ArrowRight')
    page.wait_for_function('([n, x]) => n.scrollLeft > x', arg=[viewport, start[0]], timeout=5000)
    box = printed_box(workspace, second)
    box.scroll_into_view_if_needed()
    rect, img, drawn = normalized_box(workspace, second), image.bounding_box(), box.bounding_box()
    assert abs(drawn['width'] - (rect[2] - rect[0]) * img['width']) <= 2, 'outline did not scale with the page'
    page.mouse.click(img['x'] + (rect[0] + rect[2]) / 2 * img['width'], img['y'] + (rect[1] + rect[3]) / 2 * img['height'])
    wait_pressed(page, second)
    assert workspace.locator(f'{ROWS}[data-target-id="{first}"]').get_attribute('aria-pressed') != 'true'
    field = workspace.locator('#edit-copy-replacement')
    page.wait_for_function("() => document.activeElement?.id === 'edit-copy-replacement'", timeout=5000)
    start = scroll()
    page.keyboard.press('ArrowLeft')
    assert scroll() == start and focused(field), 'text input arrow key panned the page'
    field.fill('8,125.00')
    workspace.get_by_role('button', name='Preview edit').click()
    preview = wait_preview(workspace)
    zoom_in.click()
    assert scale(250) and preview.is_visible() and field.input_value() == '8,125.00'
    view, drawn = pan_viewport(workspace).bounding_box(), box.bounding_box()
    assert view['x'] - 1 <= drawn['x'] and drawn['x'] + drawn['width'] <= view['x'] + view['width'] + 1 and \
        view['y'] - 1 <= drawn['y'] and drawn['y'] + drawn['height'] <= view['y'] + view['height'] + 1, \
        'zoom lost the selected target'
    fit.click()
    assert scale(100) and zoom_out.is_disabled() and pan_viewport(workspace) is None and workspace.evaluate(no_spill)
    assert preview.is_visible() and field.input_value() == '8,125.00', 'fit reset the draft or preview'
    wait_pressed(page, second)
    assert workspace.get_by_role('button', name='Save edited copy…').is_enabled()
    assert image.get_attribute('src') == src
    workspace.get_by_role('button', name='Close Edit a copy').click()
    workspace.wait_for(state='hidden')
    print('PASS Edit a copy zoom keeps targets, draft and preview; page change resets', flush=True)


def main():
    ui_only = '--ui-only' in sys.argv[1:]
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    fixture = REPO / 'spike/out/workpaper-review-demo.pdf'
    with hidden_test_directory('wpt-edit-copy-') as root:
        if fixture.is_file():
            print('Using workpaper-review-demo.pdf', flush=True)
            binder = root / 'open-binder.pdf'
            shutil.copy2(fixture, binder)
        else:
            binder = make_edit_binder(APP, root)
        source = root / 'duplicate-receipts.pdf'
        edited = root / 'duplicate-receipts-edited.pdf'
        removed = root / 'duplicate-receipts-removed.pdf'
        restored = root / 'duplicate-receipts-restored.pdf'
        removed_restored = root / 'duplicate-receipts-removed-restored.pdf'
        make_source(source)
        if not ui_only:
            later = root / 'later.pdf'
            with hidden_electron(APP, binder, root / 'profile-later', {
                'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_EDIT_COPY_SAVE': str(later)
            }) as page:
                check_continue_later(page, source, later)
        bad_pdf = root / 'broken.pdf'
        bad_pdf.write_bytes(b'%PDF-1.7 invalid')
        with hidden_electron(APP, binder, root / 'profile-edit', {
            'WPT_DEV_EDIT_COPY_REPICK': str(bad_pdf),
            'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_EDIT_COPY_SAVE': str(edited)
        }) as page:
            check_desktop(page, binder, source, edited, ui_only)
        with hidden_electron(APP, binder, root / 'profile-touch', {
            'WPT_DEV_EDIT_COPY_SOURCE': str(source)
        }) as page:
            check_touch(page)
            check_zoom(page)
        with hidden_electron(APP, binder, root / 'profile-remove', {
            'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_EDIT_COPY_SAVE': str(removed)
        }) as page:
            check_removal_desktop(page, binder, source, removed, root, ui_only)
        with hidden_electron(APP, None, root / 'profile-empty', {
            'WPT_DEV_EDIT_COPY_SOURCE': str(source)
        }) as page:
            check_empty_binder_entry(page)
        if not ui_only:
            continued_first = root / 'continue-first.pdf'
            continued_second = root / 'continue-second.pdf'
            with hidden_electron(APP, binder, root / 'profile-continue', {
                'WPT_DEV_EDIT_COPY_SOURCE': str(source),
                'WPT_DEV_EDIT_COPY_SAVE_SEQUENCE': json.dumps([str(continued_first), str(continued_second)])
            }) as page:
                check_continue(page, binder, source, continued_first, continued_second)
            refused = root / 'continue-refused.pdf'
            with hidden_electron(APP, binder, root / 'profile-continue-refused', {
                'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_EDIT_COPY_SAVE': str(refused)
            }) as page:
                check_continue_refused(page, source, refused)
            with hidden_electron(APP, binder, root / 'profile-restore', {
                'WPT_DEV_EDIT_COPY_SOURCE': str(edited), 'WPT_DEV_EDIT_COPY_ORIGINAL': str(source),
                'WPT_DEV_EDIT_COPY_RESTORE': str(restored)
            }) as page:
                check_restore(page, source, edited, restored)
            with hidden_electron(APP, binder, root / 'profile-remove-restore', {
                'WPT_DEV_EDIT_COPY_SOURCE': str(removed), 'WPT_DEV_EDIT_COPY_ORIGINAL': str(source),
                'WPT_DEV_EDIT_COPY_RESTORE': str(removed_restored)
            }) as page:
                check_restore(page, source, removed, removed_restored)
            shutil.copy2(removed_restored, SCREENSHOTS / 'remove-restored.pdf')
            print(f'Remove restore: restored={digest(removed_restored)} matches source={digest(source)}',
                  flush=True)
            changed = root / 'changed-derived.pdf'
            shutil.copy2(edited, changed)
            with hidden_electron(APP, binder, root / 'profile-error', {
                'WPT_DEV_EDIT_COPY_SOURCE': str(changed)
            }) as page:
                check_failed_page_read(page, changed)
        search_saved = root / 'search-continue.pdf'
        with hidden_electron(APP, binder, root / 'profile-search', {
            'WPT_DEV_EDIT_COPY_SOURCE': str(source), 'WPT_DEV_EDIT_COPY_SAVE': str(search_saved)
        }) as page:
            check_text_search(page, source, search_saved, ui_only)
        with hidden_electron(APP, binder, root / 'profile-search-touch', {
            'WPT_DEV_EDIT_COPY_SOURCE': str(source)
        }) as page:
            check_search_touch(page)
    print(f'Edit a copy hidden {"UI-only" if ui_only else "full"} acceptance passed; screenshots: {SCREENSHOTS}')


if __name__ == '__main__':
    main()
