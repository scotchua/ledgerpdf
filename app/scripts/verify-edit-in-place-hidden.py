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
    return sorted(p.name for p in folder.iterdir() if p.name.startswith('.') and 'wpt' in p.name)


def edited_versions(folder):
    # A saved binder has its own working copy, whose name carries no id.
    return [name for name in private(folder) if name.endswith('.wpt-working.pdf') and name.count('-') >= 5]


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
        versions = edited_versions(folder)
        assert len(versions) == 1, versions
        assert 'April is paid' in text(folder / versions[0], 0)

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
    assert private(folder) == [], private(folder)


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
    assert digest(source) == before and private(folder) == [], private(folder)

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
    assert private(folder) == [], private(folder)
    print('PASS the original is replaced only after a yes, and undo still works', flush=True)


def recover(root):
    folder, profile, kept = root / 'crash', root / 'profile-crash', root / 'kept'
    folder.mkdir()
    source, copy = folder / 'Rent.pdf', folder / 'Rent (edited).pdf'
    make_source(source)
    with hidden_electron(APP, None, profile, {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(copy)]),
    }) as page:
        wait_open(page)
        page.keyboard.press(f'{MOD}+s')
        for _ in range(240):
            if copy.exists() and copy.stat().st_size:
                break
            page.wait_for_timeout(250)
        page.wait_for_timeout(1500)
        close_editor(change(page, 'Rent for March is due.', 'Rent for April is paid.'))
        for _ in range(120):
            if any(name.endswith('.wpt-recovery.json') for name in private(folder)):
                break
            page.wait_for_timeout(250)
        page.wait_for_timeout(1500)
        # What a crash leaves: the autosave, the edited version and the app's list of its files.
        # Its lock goes stale by itself, so it is left out rather than waited for.
        shutil.copytree(folder, kept, ignore=shutil.ignore_patterns('*.wpt-lock'))
        shutil.copy(profile / 'document-edits.json', root / 'document-edits.json')
    shutil.rmtree(folder)
    shutil.copytree(kept, folder)
    shutil.copy(root / 'document-edits.json', profile / 'document-edits.json')
    with hidden_electron(APP, copy, profile, {'WPT_DEV_RECOVERY_RESPONSE': 'recover'}) as page:
        wait_open(page)
        page.locator('.native-editor-trigger').click()
        panel = page.get_by_role('dialog', name='Edit PDF')
        panel.get_by_role('button', name='Paragraph: Rent for April is paid.').wait_for(timeout=60000)
        page.screenshot(path=str(SHOTS / 'recovered.png'))
        close_editor(panel)
    assert edited_versions(folder) == [], private(folder)
    print('PASS an unsaved edit comes back after a crash', flush=True)


def wait_autosave(page, folder):
    for _ in range(120):
        if any(name.endswith('.wpt-recovery.json') for name in private(folder)):
            break
        page.wait_for_timeout(250)
    else:
        raise AssertionError(('no autosave', private(folder)))
    page.wait_for_timeout(1500)


def recover_unsaved(root):
    """A PDF that was edited and never saved: its work comes back when the PDF is opened again."""
    folder, profile, kept = root / 'unsaved', root / 'profile-unsaved', root / 'kept-unsaved'
    folder.mkdir()
    source = folder / 'Rent.pdf'
    make_source(source)
    before = digest(source)
    with hidden_electron(APP, None, profile, {'WPT_DEV_OPEN': str(source)}) as page:
        wait_open(page)
        page.wait_for_timeout(2500)
        assert private(folder) == [], ('looking at a PDF writes nothing beside it', private(folder))
        close_editor(change(page, 'Rent for March is due.', 'Rent for April is paid.'))
        wait_autosave(page, folder)
        shutil.copytree(folder, kept)
        shutil.copy(profile / 'document-edits.json', root / 'unsaved-edits.json')
    assert private(folder) == [], ('closing without saving leaves nothing', private(folder))

    def crashed():
        shutil.rmtree(folder)
        shutil.copytree(kept, folder)
        shutil.copy(root / 'unsaved-edits.json', profile / 'document-edits.json')

    # Someone else opening the same PDF from a shared folder neither sees that work nor removes it.
    crashed()
    left = {name: digest(folder / name) for name in private(folder)}
    assert len(left) == 2, left
    with hidden_electron(APP, None, root / 'profile-other', {'WPT_DEV_OPEN': str(source)}) as page:
        wait_open(page)
        close_editor(change(page, 'Rent for March is due.', 'Rent for May is paid.'))
        page.wait_for_timeout(3000)
        assert len(private(folder)) == 4, private(folder)
    assert {name: digest(folder / name) for name in private(folder)} == left

    crashed()
    with hidden_electron(APP, source, profile, {'WPT_DEV_RECOVERY_RESPONSE': 'recover'}) as page:
        wait_open(page)
        status(page, 'Recovered unsaved changes in Rent.pdf')
        page.locator('.native-editor-trigger').click()
        panel = page.get_by_role('dialog', name='Edit PDF')
        panel.get_by_role('button', name='Paragraph: Rent for April is paid.').wait_for(timeout=60000)
        page.screenshot(path=str(SHOTS / 'recovered-unsaved.png'))
        close_editor(panel)
    assert digest(source) == before and private(folder) == [], private(folder)

    crashed()
    with hidden_electron(APP, source, profile, {'WPT_DEV_RECOVERY_RESPONSE': 'saved'}) as page:
        wait_open(page)
        page.locator('.native-editor-trigger').click()
        panel = page.get_by_role('dialog', name='Edit PDF')
        panel.get_by_role('button', name='Paragraph: Rent for March is due.').wait_for(timeout=60000)
        close_editor(panel)
        assert not any(name.endswith('.wpt-recovery.json') for name in private(folder)), private(folder)
    assert digest(source) == before and private(folder) == [], private(folder)
    print('PASS edits to a PDF that was never saved come back after a crash', flush=True)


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
    with hidden_electron(APP, None, root / 'profile-send', {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(source), str(copy), str(source)]),
    }) as page:
        wait_open(page)
        close_editor(change(page, 'Rent for March is due.', 'Rent for April is paid.'))
        send_out(page)
        status(page, 'That is the original PDF you opened')
        assert digest(source) == before
        page.keyboard.press(f'{MOD}+s')
        status(page, 'Saved')
        page.wait_for_timeout(1500)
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


def main():
    SHOTS.mkdir(parents=True, exist_ok=True)
    with hidden_test_directory('ledgerpdf-edit-in-place-') as root:
        root = root.resolve()
        chosen = sys.argv[1:]
        for part in (edit_and_save, replace_original, recover, recover_unsaved, keep_original):
            if not chosen or part.__name__ in chosen:
                part(root)


if __name__ == '__main__':
    main()
