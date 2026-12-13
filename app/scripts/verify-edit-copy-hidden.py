"""Hidden Electron acceptance for the separate Edit a copy workspace.

Run under spike/check_background_verification.py. The source and open binder are
disposable; the only outputs are new PDFs and screenshots in spike/out/edit-copy.
"""

from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pikepdf
import pypdfium2 as pdfium
import numpy as np
from PIL import Image, ImageChops
from reportlab.pdfgen.canvas import Canvas
from playwright.sync_api import TimeoutError as PlaywrightTimeout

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
    assert page.locator('.edit-copy-trigger').evaluate('node => document.activeElement === node'), 'focus did not return to File control'


def check_removal_desktop(page, binder, source, removed, root, ui_only=False):
    binder_hash, source_hash = digest(binder), digest(source)
    page.locator('.edit-copy-trigger').wait_for(timeout=30000)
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
    page.locator('.edit-copy-trigger').wait_for(timeout=30000)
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
    print(f'Edit a copy hidden {"UI-only" if ui_only else "full"} acceptance passed; screenshots: {SCREENSHOTS}')


if __name__ == '__main__':
    main()
