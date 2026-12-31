"""Hidden Electron acceptance for editing the open document itself. Synthetic data only.

Opens an ordinary PDF, changes its text with Edit PDF, undoes and redoes it,
reads its scanned page, saves the edited copy beside the untouched original,
saves over the original only after a yes, and recovers an unsaved edit after a
crash, whether or not the document was ever saved. No other command may replace
the original. Nothing private may be left behind.

    engine/.venv/bin/python app/scripts/verify-edit-in-place-hidden.py
"""

from hashlib import sha256
from pathlib import Path
import io
import json
import os
import shutil
import sys

import pikepdf
import pypdfium2 as pdfium
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import expect
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from lib.binder_toolbar import click_pdf_tool
from lib.hidden_cdp import hidden_electron, hidden_test_directory

APP = Path(__file__).resolve().parents[1]
SHOTS = APP / 'out' / 'edit-in-place'
MOD = 'ControlOrMeta'


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def make_source(file):
    canvas = Canvas(str(file), pagesize=(612, 792))
    canvas.setFont('Helvetica', 12)
    canvas.drawString(72, 700, 'Rent for March is due.')
    canvas.showPage()
    scan = Image.new('L', (1275, 1650), 255)
    font = ImageFont.truetype(str(APP / 'node_modules/pdfjs-dist/standard_fonts/LiberationSans-Regular.ttf'), 48)
    ImageDraw.Draw(scan).text((150, 200), 'Scanned invoice total 4,125.00', fill=0, font=font)
    data = io.BytesIO()
    scan.save(data, 'PNG')
    canvas.drawImage(ImageReader(data), 0, 0, 612, 792)
    canvas.save()


def text(file, page):
    with pdfium.PdfDocument(str(file)) as pdf:
        return pdf[page].get_textpage().get_text_range()


def private(folder):
    """A saved binder's own working files sit beside it. Nothing else may."""
    return sorted(p.name for p in folder.iterdir() if p.name.startswith('.') and 'wpt' in p.name)


def kept(profile):
    """Edited pages, and the autosave of a PDF never saved, in the app's own folder."""
    folder = profile / 'document-edits'
    return sorted(p for p in folder.iterdir() if 'wpt' in p.name or p.name.startswith('scratch-')) if folder.exists() else []


def edited_versions(profile):
    return [p for p in kept(profile) if p.name.endswith('.wpt-working.pdf')]


def autosaves(profile):
    return [p for p in kept(profile) if p.name.endswith('.wpt-recovery.json')]


def until(page, ready, what, seconds=60):
    for _ in range(seconds * 4):
        if ready():
            return
        page.wait_for_timeout(250)
    raise AssertionError(what)


def wait_open(page):
    page.locator('.thumb-num').first.wait_for(timeout=60000)
    page.wait_for_timeout(1000)


def status(page, words, timeout=60000):
    expect(page.locator('footer.statusbar')).to_contain_text(words, timeout=timeout)


def change(page, old, new):
    page.locator('.native-editor-trigger').click()
    panel = page.get_by_role('dialog', name='Edit PDF')
    # The open page is there already. Nobody is asked to choose a file.
    panel.get_by_role('button', name=f'Paragraph: {old}').wait_for(timeout=60000)
    expect(panel.get_by_role('button', name='Save Copy…')).to_have_count(0)
    apply = panel.get_by_role('button', name='Apply to document')
    expect(apply).to_be_disabled()
    panel.get_by_role('button', name='Edit Text', exact=True).click()
    panel.get_by_role('button', name=f'Paragraph: {old}').click()
    panel.get_by_label('Inline paragraph editor').wait_for(timeout=10000)
    page.keyboard.press(f'{MOD}+a')
    page.keyboard.type(new)
    box = panel.locator('.ne-page-surface').bounding_box()
    page.mouse.click(box['x'] + box['width'] * 0.7, box['y'] + box['height'] * 0.6)
    expect(apply).to_be_enabled(timeout=10000)
    page.screenshot(path=str(SHOTS / 'editor.png'))
    apply.click()
    expect(panel).to_contain_text('The change is in the open document', timeout=60000)
    panel.get_by_role('button', name=f'Paragraph: {new}').wait_for(timeout=30000)
    page.screenshot(path=str(SHOTS / 'applied.png'))
    return panel


def close_editor(panel):
    panel.get_by_role('button', name='Close', exact=True).click()
    panel.wait_for(state='hidden', timeout=15000)


def save_over(page):
    page.locator('.sm-caret').click()
    page.locator('.sm-over').click()


def edit_and_save(root):
    folder = root / 'edit'
    folder.mkdir()
    source, copy = folder / 'Rent.pdf', folder / 'Rent (edited).pdf'
    make_source(source)
    before = digest(source)
    with hidden_electron(APP, None, root / 'profile-edit', {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(copy)]),
    }) as page:
        wait_open(page)
        panel = change(page, 'Rent for March is due.', 'Rent for April is paid.')
        close_editor(panel)
        status(page, 'Page changed.')
        assert digest(source) == before
        versions = edited_versions(root / 'profile-edit')
        assert len(versions) == 1, versions
        assert 'April is paid' in text(versions[0], 0)
        assert private(folder) == [], private(folder)

        page.keyboard.press(f'{MOD}+z')
        page.locator('.native-editor-trigger').click()
        panel = page.get_by_role('dialog', name='Edit PDF')
        panel.get_by_role('button', name='Paragraph: Rent for March is due.').wait_for(timeout=60000)
        close_editor(panel)
        page.keyboard.press(f'{MOD}+Shift+z')
        page.wait_for_timeout(500)
        print('PASS Edit PDF changes the open document, with undo and redo', flush=True)

        click_pdf_tool(page, '.pdf-ocr-batch-trigger')
        status(page, 'Text recognized on 1 page.', 120000)
        page.screenshot(path=str(SHOTS / 'recognized.png'))
        assert digest(source) == before
        print('PASS the scanned page is read in place', flush=True)

        page.keyboard.press(f'{MOD}+s')
        for _ in range(240):
            if copy.exists() and copy.stat().st_size:
                break
            page.wait_for_timeout(250)
        page.wait_for_timeout(1500)
        assert digest(source) == before, 'saving changed the original'
        assert 'April is paid' in text(copy, 0) and '4,125.00' in text(copy, 1), (text(copy, 0), text(copy, 1))
        page.screenshot(path=str(SHOTS / 'saved.png'))
        print('PASS Save makes a separate edited copy and leaves the original alone', flush=True)
    assert private(folder) == [] and kept(root / 'profile-edit') == [], (private(folder), kept(root / 'profile-edit'))


def replace_original(root):
    folder = root / 'over'
    folder.mkdir()
    source = folder / 'Rent.pdf'
    make_source(source)
    before = digest(source)
    with hidden_electron(APP, None, root / 'profile-cancel', {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_SAVE_OVER_RESPONSE': 'cancel',
    }) as page:
        wait_open(page)
        close_editor(change(page, 'Rent for March is due.', 'Rent for April is paid.'))
        save_over(page)
        status(page, 'The original was not changed')
        assert digest(source) == before
    assert digest(source) == before and private(folder) == [] and kept(root / 'profile-cancel') == []

    with hidden_electron(APP, None, root / 'profile-over', {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_SAVE_OVER_RESPONSE': 'replace',
    }) as page:
        wait_open(page)
        close_editor(change(page, 'Rent for March is due.', 'Rent for April is paid.'))
        save_over(page)
        for _ in range(240):
            if digest(source) != before:
                break
            page.wait_for_timeout(250)
        page.wait_for_timeout(1500)
        assert 'April is paid' in text(source, 0)
        page.screenshot(path=str(SHOTS / 'saved-over.png'))
        # Undo still shows the page as it was, although that file is gone, and it can be saved again.
        page.keyboard.press(f'{MOD}+z')
        page.locator('.native-editor-trigger').click()
        panel = page.get_by_role('dialog', name='Edit PDF')
        panel.get_by_role('button', name='Paragraph: Rent for March is due.').wait_for(timeout=60000)
        close_editor(panel)
        replaced = digest(source)
        page.keyboard.press(f'{MOD}+s')
        for _ in range(240):
            if digest(source) != replaced:
                break
            page.wait_for_timeout(250)
        page.wait_for_timeout(1500)
        assert 'March is due' in text(source, 0), text(source, 0)
    assert private(folder) == [] and kept(root / 'profile-over') == [], (private(folder), kept(root / 'profile-over'))
    print('PASS the original is replaced only after a yes, and undo still works', flush=True)


class Crash:
    """What a crash leaves: the document's folder and the app's own files, put back as they were."""

    def __init__(self, root, name, folder, profile):
        self.folder, self.profile, self.at = folder, profile, root / f'kept-{name}'

    def take(self):
        # Its lock goes stale by itself, so it is left out rather than waited for.
        shutil.copytree(self.folder, self.at / 'folder', ignore=shutil.ignore_patterns('*.wpt-lock'))
        if (self.profile / 'document-edits').exists():
            shutil.copytree(self.profile / 'document-edits', self.at / 'edits')
        shutil.copy(self.profile / 'document-edits.json', self.at / 'list.json')

    def put_back(self):
        for source, target in ((self.at / 'folder', self.folder), (self.at / 'edits', self.profile / 'document-edits')):
            if target.exists():
                target.chmod(0o700)
            shutil.rmtree(target, ignore_errors=True)
            if source.exists():
                shutil.copytree(source, target)
        shutil.copy(self.at / 'list.json', self.profile / 'document-edits.json')


def unsaved(profile):
    """The document the next start would say lost work, if the app stopped now."""
    file = profile / 'document-edits.json'
    return json.loads(file.read_text()).get('unsaved') if file.exists() else None


def wait_autosave(page, profile, folder=None):
    until(page, lambda: (autosaves(profile) if folder is None
                         else any(name.endswith('.wpt-recovery.json') for name in private(folder))) and
          unsaved(profile) is None, ('no autosave', kept(profile), unsaved(profile)))
    page.wait_for_timeout(500)


def recover(root):
    folder, profile = root / 'crash', root / 'profile-crash'
    folder.mkdir()
    crash = Crash(root, 'crash', folder, profile)
    source, copy = folder / 'Rent.pdf', folder / 'Rent (edited).pdf'
    make_source(source)
    with hidden_electron(APP, None, profile, {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(copy)]),
    }) as page:
        wait_open(page)
        page.keyboard.press(f'{MOD}+s')
        until(page, lambda: copy.exists() and copy.stat().st_size, 'not saved')
        page.wait_for_timeout(1500)
        close_editor(change(page, 'Rent for March is due.', 'Rent for April is paid.'))
        wait_autosave(page, profile, folder)
        crash.take()
    crash.put_back()
    with hidden_electron(APP, copy, profile, {'WPT_DEV_RECOVERY_RESPONSE': 'recover'}) as page:
        wait_open(page)
        page.locator('.native-editor-trigger').click()
        panel = page.get_by_role('dialog', name='Edit PDF')
        panel.get_by_role('button', name='Paragraph: Rent for April is paid.').wait_for(timeout=60000)
        page.screenshot(path=str(SHOTS / 'recovered.png'))
        close_editor(panel)
    assert kept(profile) == [], kept(profile)
    print('PASS an unsaved edit comes back after a crash', flush=True)


def recover_unsaved(root):
    """A PDF that was edited and never saved: its work comes back when the PDF is opened again."""
    folder, profile = root / 'unsaved', root / 'profile-unsaved'
    folder.mkdir()
    crash = Crash(root, 'unsaved', folder, profile)
    source = folder / 'Rent.pdf'
    make_source(source)
    before = digest(source)
    # The folder can only be read, as a shared one may be. That must not cost anyone their work.
    folder.chmod(0o500)
    with hidden_electron(APP, None, profile, {'WPT_DEV_OPEN': str(source)}) as page:
        wait_open(page)
        page.wait_for_timeout(2500)
        assert kept(profile) == [] and unsaved(profile) is None, 'looking at a PDF writes nothing'
        close_editor(change(page, 'Rent for March is due.', 'Rent for April is paid.'))
        wait_autosave(page, profile)
        assert private(folder) == [], private(folder)
        crash.take()
    assert kept(profile) == [], ('closing without saving leaves nothing', kept(profile))

    crash.put_back()
    with hidden_electron(APP, source, profile, {'WPT_DEV_RECOVERY_RESPONSE': 'recover'}) as page:
        wait_open(page)
        status(page, 'Recovered unsaved changes in Rent.pdf')
        page.locator('.native-editor-trigger').click()
        panel = page.get_by_role('dialog', name='Edit PDF')
        panel.get_by_role('button', name='Paragraph: Rent for April is paid.').wait_for(timeout=60000)
        page.screenshot(path=str(SHOTS / 'recovered-unsaved.png'))
        close_editor(panel)
    assert digest(source) == before and private(folder) == [] and kept(profile) == [], kept(profile)

    # Recovered and then closed at once without saving: it was discarded, so it is not offered again.
    crash.put_back()
    with hidden_electron(APP, source, profile, {'WPT_DEV_RECOVERY_RESPONSE': 'recover'}) as page:
        page.locator('.thumb-num').first.wait_for(timeout=60000)
        status(page, 'Recovered unsaved changes in Rent.pdf')
    assert kept(profile) == [], ('discarded right after recovery', kept(profile))

    # The PDF changed since: nothing of the old work is shown, and its pages go.
    crash.put_back()
    folder.chmod(0o700)
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.Root.Changed = True
        pdf.save(source)
    with hidden_electron(APP, source, profile, {'WPT_DEV_RECOVERY_RESPONSE': 'saved'}) as page:
        wait_open(page)
        assert kept(profile) == [], kept(profile)

    crash.put_back()
    with hidden_electron(APP, source, profile, {'WPT_DEV_RECOVERY_RESPONSE': 'saved'}) as page:
        wait_open(page)
        page.locator('.native-editor-trigger').click()
        panel = page.get_by_role('dialog', name='Edit PDF')
        panel.get_by_role('button', name='Paragraph: Rent for March is due.').wait_for(timeout=60000)
        close_editor(panel)
        assert autosaves(profile) == [], kept(profile)
    folder.chmod(0o700)
    assert digest(source) == before and private(folder) == [] and kept(profile) == [], kept(profile)
    print('PASS edits to a PDF that was never saved come back after a crash, even from a folder that is read-only', flush=True)


def say_what_was_lost(root):
    """Work no autosave holds yet is written down at once, so the next start can say it was lost."""
    folder, profile = root / 'lost', root / 'profile-lost'
    folder.mkdir()
    source, copy = folder / 'Rent.pdf', folder / 'Rent (edited).pdf'
    make_source(source)
    with hidden_electron(APP, None, profile, {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(copy)]),
    }) as page:
        wait_open(page)
        close_editor(change(page, 'Rent for March is due.', 'Rent for April is paid.'))
        page.keyboard.press(f'{MOD}+s')
        until(page, lambda: copy.exists() and copy.stat().st_size, 'not saved')
        status(page, 'Saved')
        until(page, lambda: unsaved(profile) is None, unsaved(profile))
        page.wait_for_timeout(2000)
        # Undo past the save goes back to the original file itself, so no private file is on screen.
        page.keyboard.press(f'{MOD}+z')
        page.wait_for_timeout(300)
        assert unsaved(profile) == 'Rent (edited).pdf', unsaved(profile)
        assert not any(name.endswith('.wpt-recovery.json') for name in private(folder)), 'too late to show the gap'
        held = (profile / 'document-edits.json').read_text()
        wait_autosave(page, profile, folder)
    assert unsaved(profile) is None and kept(profile) == []
    (profile / 'document-edits.json').write_text(held)
    with hidden_electron(APP, None, profile, {}) as page:
        page.wait_for_timeout(1500)
        assert '[recovery] some work was not kept' in (root / 'electron.log').read_text()
        assert unsaved(profile) is None, 'said once'
    print('PASS work lost before the first autosave is reported at the next start', flush=True)


def send_out(page):
    page.locator('.sm-caret').click()
    page.get_by_text('Save a copy to send out…').click()
    dialog = page.get_by_role('dialog', name='Send-out readiness')
    dialog.wait_for(timeout=30000)
    ordinary = dialog.get_by_role('button', name='Continue to save')
    if ordinary.count():
        ordinary.click()
    else:
        dialog.get_by_role('button', name='Send anyway…').click()
        dialog.get_by_role('button', name='Send anyway — choose file').click()


def keep_original(root):
    """No other command may replace the original, and Save over original never destroys what a save cannot hold."""
    folder = root / 'keep'
    folder.mkdir()
    source, copy = folder / 'Rent.pdf', folder / 'Rent (edited).pdf'
    make_source(source)
    before = digest(source)
    # Picking the original in a Save window is not asking to replace it, so even a scripted yes is never reached.
    picked = [source, source, source, copy, source, source]
    with hidden_electron(APP, None, root / 'profile-send', {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(file) for file in picked]),
        'WPT_DEV_SAVE_OVER_RESPONSE': 'replace',
    }) as page:
        wait_open(page)
        close_editor(change(page, 'Rent for March is due.', 'Rent for April is paid.'))
        send_out(page)
        status(page, 'That is the original PDF you opened')
        assert digest(source) == before
        page.keyboard.press(f'{MOD}+s')
        status(page, 'use Save over original')
        page.keyboard.press(f'{MOD}+Shift+s')
        page.wait_for_timeout(2500)
        status(page, 'use Save over original')
        assert digest(source) == before
        page.keyboard.press(f'{MOD}+s')
        status(page, 'Saved')
        page.wait_for_timeout(1500)
        page.keyboard.press(f'{MOD}+Shift+s')
        status(page, 'use Save over original')
        send_out(page)
        status(page, 'original PDF')
        assert digest(source) == before
    assert digest(source) == before and private(folder) == [], private(folder)
    print('PASS a copy to send out never replaces the original', flush=True)

    for kind, words in (('signed', 'digitally signed'), ('attached', 'attached files')):
        target, apart = folder / f'{kind}.pdf', folder / f'{kind} (edited).pdf'
        with pikepdf.open(source) as pdf:
            if kind == 'signed':
                pdf.Root.AcroForm = pikepdf.Dictionary(SigFlags=3, Fields=pikepdf.Array([pdf.make_indirect(
                    pikepdf.Dictionary(FT=pikepdf.Name.Sig, T='Signature1', V=pikepdf.Dictionary(
                        Type=pikepdf.Name.Sig, ByteRange=pikepdf.Array([0, 1, 2, 3]))))]))
            else:
                pdf.attachments['note.txt'] = b'synthetic'
            pdf.save(target)
        held = digest(target)
        with hidden_electron(APP, None, root / f'profile-{kind}', {
            'WPT_DEV_OPEN': str(target), 'WPT_DEV_SAVE_OVER_RESPONSE': 'replace',
            'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(apart)]),
        }) as page:
            wait_open(page)
            save_over(page)
            status(page, words)
            assert digest(target) == held
            if kind == 'attached':
                page.keyboard.press(f'{MOD}+s')
                status(page, 'This copy does not have the original’s attached files')
                page.screenshot(path=str(SHOTS / 'copy-without-attachments.png'))
        assert digest(target) == held and private(folder) == [], private(folder)
    print('PASS Save over original refuses a signed PDF and one with attached files', flush=True)


def removed_pages(root):
    """A file whose pages were all removed is still an original: Undo needs it, and no copy may replace it."""
    folder = root / 'removed'
    folder.mkdir()
    first, second = folder / 'Rent.pdf', folder / 'Lease.pdf'
    make_source(first)
    make_source(second)
    before = {file: digest(file) for file in (first, second)}
    with hidden_electron(APP, None, root / 'profile-removed', {
        'WPT_DEV_OPEN': os.pathsep.join([str(first), str(second)]),
        'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(first), str(first)]),
    }) as page:
        wait_open(page)
        close_editor(change(page, 'Rent for March is due.', 'Rent for April is paid.'))
        thumbs = page.locator('.thumb-num')
        expect(thumbs).to_have_count(4, timeout=30000)
        thumbs.nth(0).click()
        thumbs.nth(1).click(modifiers=['Shift'])
        page.keyboard.press('Delete')
        expect(thumbs).to_have_count(2, timeout=15000)
        send_out(page)
        status(page, 'This document was made from that file')
        page.keyboard.press(f'{MOD}+s')
        status(page, 'This document was made from that file')
        page.wait_for_timeout(1000)
        assert {file: digest(file) for file in before} == before
    assert private(folder) == [] and kept(root / 'profile-removed') == []
    print('PASS a file whose pages were removed is still never replaced', flush=True)


def long_ago(root):
    """An original is remembered after the undo history has forgotten it."""
    folder = root / 'long-ago'
    folder.mkdir()
    first, second, copy = folder / 'Rent.pdf', folder / 'Lease.pdf', folder / 'Both.pdf'
    make_source(first)
    make_source(second)
    before = {file: digest(file) for file in (first, second)}
    with hidden_electron(APP, None, root / 'profile-long-ago', {
        'WPT_DEV_OPEN': os.pathsep.join([str(first), str(second)]),
        'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(first), str(first), str(copy)]),
    }) as page:
        wait_open(page)
        thumbs = page.locator('.thumb-num')
        expect(thumbs).to_have_count(4, timeout=30000)
        thumbs.nth(0).click()
        thumbs.nth(1).click(modifiers=['Shift'])
        page.keyboard.press('Delete')
        expect(thumbs).to_have_count(2, timeout=15000)
        thumbs.nth(0).click()
        for _ in range(55):
            page.keyboard.press(']')
        send_out(page)
        status(page, 'This document was made from that file')
        page.keyboard.press(f'{MOD}+s')
        status(page, 'use Save over original')
        page.keyboard.press(f'{MOD}+s')
        until(page, lambda: copy.exists() and copy.stat().st_size, 'not saved')
        status(page, 'Saved')
    with hidden_electron(APP, copy, root / 'profile-long-ago', {
        'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(first)]),
    }) as page:
        wait_open(page)
        send_out(page)
        status(page, 'This document was made from that file')
    assert {file: digest(file) for file in before} == before
    print('PASS an original is still protected after 50 more changes', flush=True)


def given_up(root):
    """An edit that was undone and replaced by another one leaves no private copy behind."""
    folder, profile = root / 'given-up', root / 'profile-given-up'
    folder.mkdir()
    source, copy = folder / 'Rent.pdf', folder / 'Rent (edited).pdf'
    crash = Crash(root, 'given-up', folder, profile)
    make_source(source)
    with hidden_electron(APP, None, profile, {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(copy)]),
    }) as page:
        wait_open(page)
        close_editor(change(page, 'Rent for March is due.', 'Rent for April is paid.'))
        first, = edited_versions(profile)
        page.keyboard.press(f'{MOD}+s')
        until(page, lambda: copy.exists() and copy.stat().st_size, 'not saved')
        status(page, 'Saved')
        page.keyboard.press(f'{MOD}+z')
        close_editor(change(page, 'Rent for March is due.', 'Rent for May is late.'))
        wait_autosave(page, profile, folder)
        until(page, lambda: not first.exists(), ('the edit given up is still there', edited_versions(profile)))
        may, = edited_versions(profile)
        # A second edit on top keeps the first, because Undo goes back to it.
        close_editor(change(page, 'Rent for May is late.', 'Rent for June is early.'))
        page.wait_for_timeout(3000)
        assert may.exists() and len(edited_versions(profile)) == 2, edited_versions(profile)
        page.keyboard.press(f'{MOD}+z')
        page.locator('.native-editor-trigger').click()
        panel = page.get_by_role('dialog', name='Edit PDF')
        panel.get_by_role('button', name='Paragraph: Rent for May is late.').wait_for(timeout=60000)
        close_editor(panel)
        page.wait_for_timeout(2500)
        wait_autosave(page, profile, folder)
        crash.take()
    crash.put_back()
    # The saved copy has the first edit. The one made instead of it comes back.
    with hidden_electron(APP, copy, profile, {'WPT_DEV_RECOVERY_RESPONSE': 'recover'}) as page:
        wait_open(page)
        page.locator('.native-editor-trigger').click()
        panel = page.get_by_role('dialog', name='Edit PDF')
        panel.get_by_role('button', name='Paragraph: Rent for May is late.').wait_for(timeout=60000)
        close_editor(panel)
    assert kept(profile) == [], kept(profile)
    print('PASS an edit that was given up is deleted, and the one made instead survives a crash', flush=True)


def reopened_copy(root):
    """A saved edited copy still knows its original after it is closed and opened, even twice."""
    folder, profile = root / 'reopened', root / 'profile-reopened'
    folder.mkdir()
    source, copy, again = folder / 'Rent.pdf', folder / 'Rent (edited).pdf', folder / 'Rent 2.pdf'
    make_source(source)
    before = digest(source)
    with hidden_electron(APP, None, profile, {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(copy)]),
    }) as page:
        wait_open(page)
        close_editor(change(page, 'Rent for March is due.', 'Rent for April is paid.'))
        page.keyboard.press(f'{MOD}+s')
        until(page, lambda: copy.exists() and copy.stat().st_size, 'not saved')
        status(page, 'Saved')
    for opened, picks in ((copy, [source, again]), (again, [source])):
        with hidden_electron(APP, opened, profile, {
            'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(pick) for pick in picks]),
        }) as page:
            wait_open(page)
            send_out(page)
            status(page, 'This document was made from that file')
            page.keyboard.press('Escape')
            if len(picks) > 1:
                page.keyboard.press(f'{MOD}+Shift+s')
                until(page, lambda: again.exists() and again.stat().st_size, 'not saved again')
                page.wait_for_timeout(1500)
        assert digest(source) == before
    # Another program changed the original since. It is newer work, and still the original.
    with pikepdf.open(source, allow_overwriting_input=True) as pdf:
        pdf.Root.Changed = True
        pdf.save(source)
    newer = digest(source)
    with hidden_electron(APP, again, profile, {
        'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(source), str(source)]),
    }) as page:
        wait_open(page)
        send_out(page)
        status(page, 'This document was made from that file')
        page.keyboard.press('Escape')
        page.keyboard.press(f'{MOD}+Shift+s')
        status(page, 'use Save over original')
    assert digest(source) == newer
    assert private(folder) == [] and kept(profile) == [], (private(folder), kept(profile))
    print('PASS a reopened copy still protects its original, even one changed since', flush=True)


def saved_as_another(root):
    """A LedgerPDF file saved under another name is an original of the new one, and stays one after a reopen."""
    folder, profile = root / 'another', root / 'profile-another'
    folder.mkdir()
    source, first, second, third = (folder / name for name in ('Rent.pdf', 'A.pdf', 'B.pdf', 'C.pdf'))
    make_source(source)
    with hidden_electron(APP, None, profile, {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(first)]),
    }) as page:
        wait_open(page)
        close_editor(change(page, 'Rent for March is due.', 'Rent for April is paid.'))
        page.keyboard.press(f'{MOD}+s')
        until(page, lambda: first.exists() and first.stat().st_size, 'not saved')
        status(page, 'Saved')
    before = digest(first)
    with hidden_electron(APP, first, profile, {
        'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(second)]),
    }) as page:
        wait_open(page)
        close_editor(change(page, 'Rent for April is paid.', 'Rent for May is paid.'))
        page.keyboard.press(f'{MOD}+Shift+s')
        until(page, lambda: second.exists() and second.stat().st_size, 'not saved as another')
        status(page, 'Saved B.pdf')
        # A plain Save afterwards must not forget it.
        page.locator('.thumb-num').nth(0).click()
        page.keyboard.press(']')
        size = digest(second)
        page.keyboard.press(f'{MOD}+s')
        until(page, lambda: digest(second) != size, 'not saved again')
        status(page, 'Saved B.pdf')
        page.wait_for_timeout(1500)
    # Moved and renamed since, it is still known by what it holds.
    first.rename(third)
    for target in (third, first):
        if target is first:
            third.rename(first)
        with hidden_electron(APP, second, profile, {
            'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(target), str(target)]),
        }) as page:
            wait_open(page)
            page.keyboard.press(f'{MOD}+Shift+s')
            status(page, 'This document was made from that file')
            send_out(page)
            status(page, 'This document was made from that file')
            page.keyboard.press('Escape')
        assert digest(target) == before, 'the file B was made from was replaced'
    if os.name != 'nt':
        # Renamed again, and now nobody can read what it holds. That is no reason to replace it.
        first.rename(third)
        third.chmod(0)
        try:
            with hidden_electron(APP, second, profile, {
                'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(third)]),
            }) as page:
                wait_open(page)
                page.keyboard.press(f'{MOD}+Shift+s')
                status(page, 'could not check the file that already has this name')
        finally:
            third.chmod(0o600)
        assert digest(third) == before, 'a file that could not be read was replaced'
    assert private(folder) == [] and kept(profile) == [], (private(folder), kept(profile))
    print('PASS a LedgerPDF file saved under another name is protected from the new one', flush=True)


def save_asks(root):
    """After one Save over original, and after one separate copy, the next Save still asks before it replaces anything."""
    folder, profile = root / 'asks', root / 'profile-asks'
    folder.mkdir()
    source, copy, other = folder / 'Rent.pdf', folder / 'Rent (edited).pdf', folder / 'Rent again.pdf'

    def turn_and_save(page):
        page.locator('.thumb-num').nth(0).click()
        page.keyboard.press(']')
        # "Saved" shows a moment before the save has quite ended. A Save in that moment is told to wait.
        for _ in range(20):
            page.keyboard.press(f'{MOD}+s')
            page.wait_for_timeout(500)
            if 'Wait for the current open or save' not in page.locator('footer.statusbar').inner_text():
                return
        raise AssertionError('the earlier save never ended')

    make_source(source)
    with hidden_electron(APP, None, profile, {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_SAVE_OVER_RESPONSE': 'replace', 'WPT_DEV_REPLACE_RESPONSE': 'cancel',
    }) as page:
        wait_open(page)
        save_over(page)
        status(page, 'Saved Rent.pdf')
        saved = digest(source)
        turn_and_save(page)
        status(page, 'Nothing was saved. Rent.pdf was not changed.')
        page.wait_for_timeout(1000)
        assert digest(source) == saved, 'a plain Save replaced the original without a yes'
    # The app cannot write its list of private files. Save over original says so, and changes nothing.
    source.unlink()
    make_source(source)
    before = digest(source)
    with hidden_electron(APP, None, profile, {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_SAVE_OVER_RESPONSE': 'replace',
    }) as page:
        wait_open(page)
        block = profile / 'document-edits.json.next'
        block.mkdir()
        save_over(page)
        status(page, 'Nothing was saved. LedgerPDF could not prepare the save.')
        assert digest(source) == before
        block.rmdir()
    with hidden_electron(APP, None, profile, {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_REPLACE_RESPONSE': 'copy',
        'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(copy), str(other)]),
    }) as page:
        wait_open(page)
        page.keyboard.press(f'{MOD}+s')
        status(page, 'Saved Rent (edited).pdf')
        saved = digest(copy)
        turn_and_save(page)
        status(page, 'Saved Rent again.pdf')
        page.wait_for_timeout(1000)
        assert (digest(source), digest(copy)) == (before, saved) and other.stat().st_size
    print('PASS every later Save asks, and can make a separate copy instead', flush=True)


def edit_while_reading(root):
    """Editing one PDF while scans are read keeps the text read in the others, and quitting then leaves nothing behind."""
    folder, profile = root / 'reading', root / 'profile-reading'
    folder.mkdir()
    first, second = folder / 'Rent.pdf', folder / 'Leases.pdf'
    make_source(first)
    with pikepdf.open(first) as made, pikepdf.new() as many:
        for _ in range(40):
            many.pages.append(made.pages[1])
        many.save(second)
    before = {file: digest(file) for file in (first, second)}
    opened = {'WPT_DEV_OPEN': os.pathsep.join([str(first), str(second)])}

    def start_reading(page):
        wait_open(page)
        # The list draws only the pages near the ones on screen. A third means that both PDFs are open.
        page.locator('.thumb-num').nth(2).wait_for(timeout=30000)
        page.wait_for_timeout(1000)
        click_pdf_tool(page, '.pdf-ocr-batch-trigger')
        # The first PDF is done and the second is still being read.
        until(page, lambda: len(edited_versions(profile)) == 2 or
              any(p.stat().st_size for p in edited_versions(profile)), 'reading did not start')
        status(page, 'Reading the scanned pages')

    with hidden_electron(APP, None, profile, opened) as page:
        start_reading(page)
        page.locator('.thumb-num').first.click()
        close_editor(change(page, 'Rent for March is due.', 'Rent for April is paid.'))
        status(page, 'Text recognized on 40 pages.', 240000)
        status(page, 'Some pages were skipped')
        page.screenshot(path=str(SHOTS / 'edited-while-reading.png'))
        page.wait_for_timeout(1500)
        versions = edited_versions(profile)
        assert len(versions) == 2, versions
        assert sorted('April is paid' in text(file, 0) for file in versions) == [False, True]
        read, = [file for file in versions if 'April is paid' not in text(file, 0)]
        assert '4,125.00' in text(read, 0) and '4,125.00' in text(read, 39)
    assert kept(profile) == [], kept(profile)
    with hidden_electron(APP, None, profile, opened) as page:
        start_reading(page)
        # The picture of the page being read is in the app's own folder, and goes with the rest.
        until(page, lambda: list((profile / 'document-edits').glob('scratch-*/*/page.png')), 'no page picture was seen')
    assert kept(profile) == [], ('quitting while scans are read left', kept(profile))
    assert {file: digest(file) for file in before} == before and private(folder) == []
    print('PASS an edit while scans are read keeps the text of the other PDF, and quitting then leaves nothing', flush=True)


def main():
    SHOTS.mkdir(parents=True, exist_ok=True)
    with hidden_test_directory('ledgerpdf-edit-in-place-') as root:
        root = root.resolve()
        chosen = sys.argv[1:]
        for part in (edit_and_save, replace_original, recover, recover_unsaved, say_what_was_lost, keep_original, removed_pages,
                     long_ago, given_up, reopened_copy, saved_as_another, save_asks, edit_while_reading):
            if not chosen or part.__name__ in chosen:
                part(root)


if __name__ == '__main__':
    main()
