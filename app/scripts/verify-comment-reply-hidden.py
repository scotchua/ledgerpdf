"""Opt-in hidden Electron verification of the plain-text comment reply workflow.

Guarded: runs only with LEDGERPDF_HIDDEN_DESKTOP=1, from the checkout root under
spike/check_background_verification.py (so no window is shown or activated) with
PYTHONPATH pointing at app/scripts for lib.hidden_cdp. Needs the engine venv.

Fixture: a /Rotate 90, offset-CropBox page holding two EQUAL notes (same author, text and
rectangle), a highlight, an outside reader's ordinary /IRT reply to the first note, a review-status
entry and a group entry. Covers: replies grouped under the right parent in the Comments panel,
status and group entries absent, two equal parents told apart, reply entry from the second parent,
preview, cancel, an occupied destination, a source changed after the preview, the real save (the
source is never written and the copy's /IRT names the second note's own object), and the saved
copy reopened with the reply shown as plain text under the second parent.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

APP = Path(__file__).resolve().parents[1]
ENGINE = APP.parent / 'engine'
PYTHON = ENGINE / '.venv/bin/python'

AUTHOR = 'Jordan Q. Reviewer, CPA'
CONTENTS = 'Agreed <b>after</b> tie-out & "ledger".\nSecond line.'
DIALOG = '[role="dialog"][aria-label="Reply to a comment in a copy"]'


def digest(file):
    return sha256(Path(file).read_bytes()).hexdigest()


def run_python(code, *args):
    result = subprocess.run([str(PYTHON), '-c', code, *map(str, args)], text=True, capture_output=True,
                            cwd=ENGINE, timeout=60)
    assert result.returncode == 0, result.stderr or result.stdout
    return result.stdout


def make_fixture(root):
    source = root / 'source.pdf'
    run_python('''
import sys, pikepdf
from pikepdf import Array, Dictionary, Name, String
from reportlab.pdfgen.canvas import Canvas
source = sys.argv[1]
c = Canvas(source, pagesize=(420, 640), invariant=1)
c.setFont('Helvetica', 18)
c.drawString(70, 500, 'Reply fixture page')
c.showPage()
c.drawString(70, 500, 'Unchanged second page')
c.showPage()
c.save()
with pikepdf.open(source, allow_overwriting_input=True) as pdf:
    page = pdf.pages[0]
    page.obj.CropBox = [10, 20, 410, 620]
    page.obj.Rotate = 90
    def note(subtype, rect, text, author, **extra):
        fields = dict(Type=Name.Annot, Subtype=Name('/' + subtype), Rect=Array(rect), Contents=String(text),
                      T=String(author), F=4, P=page.obj)
        if subtype == 'Highlight':
            l, b, r, t = rect
            fields.update(QuadPoints=Array([l, t, r, t, l, b, r, b]), C=Array([1, 1, 0]))
        fields.update(extra)
        return pdf.make_indirect(Dictionary(**fields))
    first = note('Text', [60, 400, 84, 424], 'Same text', 'Pat')
    second = note('Text', [60, 400, 84, 424], 'Same text', 'Pat')
    light = note('Highlight', [100, 300, 220, 320], 'Existing highlight', 'Zoe')
    outside = note('Text', [90, 400, 114, 424], 'Outside reply', 'Sam', IRT=first)
    status = note('Text', [90, 400, 114, 424], 'Accepted by Sam', 'Sam', IRT=first, RT=Name('/R'),
                  State=String('Accepted'), StateModel=String('Review'))
    group = note('Text', [90, 400, 114, 424], 'Grouped note text', 'Sam', IRT=first, RT=Name('/Group'))
    page.obj.Annots = Array([first, second, light, outside, status, group])
    pdf.save(source)
''', source)
    return source


def inspect_output(source, output):
    return json.loads(run_python('''
import sys, json, pikepdf
src, out = sys.argv[1:3]
with pikepdf.open(src) as a, pikepdf.open(out) as b:
    old = list(a.pages[0].obj.Annots)
    annots = list(b.pages[0].obj.Annots)
    added = annots[-1]
    irt = added.get('/IRT')
    print(json.dumps({
        'pages': len(b.pages), 'total': len(annots), 'old_total': len(old),
        'parents': [i for i, x in enumerate(annots[:-1]) if x.objgen == irt.objgen],
        'subtype': str(added.Subtype), 'rt': str(added.get('/RT')), 'contents': str(added.Contents),
        'author': str(added.T), 'keys': sorted(str(k) for k in added.keys()),
        'old_same': [str(x.get('/Contents')) for x in annots[:len(old)]] == [str(x.get('/Contents')) for x in old],
        'status_kept': [str(annots[4].get('/State')), str(annots[4].get('/StateModel')),
                        annots[4].IRT.objgen == annots[0].objgen],
        'content_same': [b.pages[i].Contents.read_bytes() == a.pages[i].Contents.read_bytes() for i in (0, 1)],
        'rotate': int(b.pages[0].Rotate), 'crop': [float(v) for v in b.pages[0].CropBox],
    }))
''', source, output))


def open_panel(page):
    # The document must really be open (page controls present) before the sidebar state is judged.
    page.locator('.pagenum').wait_for(timeout=30000)
    toggle = page.locator('.comments-toggle')
    if not toggle.is_visible():
        page.get_by_role('button', name='Outline', exact=True).click()
    if toggle.get_attribute('aria-expanded') != 'true':
        toggle.click()
    panel = page.locator('.comments-panel')
    page.wait_for_function("() => document.querySelectorAll('.comments-row').length === 3", timeout=30000)
    return panel


def item(panel, ordinal):
    """The Comments entry (row, replies, reply button) of the parent with this annotation number."""
    # The inner locator is relative to each entry, so it must not be rooted at the panel.
    return panel.locator('.comments-item').filter(
        has=panel.page.locator(f'.comments-row[aria-label*="annotation {ordinal},"]'))


def check_panel(page, panel):
    labels = [panel.locator('.comments-row').nth(at).get_attribute('aria-label') or '' for at in range(3)]
    # Two parents with equal author, text and place are told apart by annotation number and reference.
    assert 'annotation 1,' in labels[0] and 'annotation 2,' in labels[1] and 'annotation 3,' in labels[2], labels
    assert labels[0].split('annotation 1,')[1] == labels[1].split('annotation 2,')[1], labels
    refs = [panel.locator('.comments-row-origin').nth(at).inner_text() for at in range(2)]
    assert refs[0] != refs[1] and all('ref ' in ref for ref in refs), refs
    first, second = item(panel, 1), item(panel, 2)
    assert first.locator('.comments-reply').count() == 1, 'the outside reply belongs under the first note'
    assert 'Outside reply' in first.locator('.comments-reply').inner_text()
    assert 'Sam' in first.locator('.comments-reply-author').inner_text()
    assert second.locator('.comments-reply').count() == 0
    assert panel.locator('.comments-row').count() == 3, 'a reply became a row'
    text = panel.inner_text()
    assert 'Accepted by Sam' not in text and 'Grouped note text' not in text, 'status or group became a reply'
    return second


def open_reply(page, panel):
    second = check_panel(page, panel)
    button = second.locator('.comments-reply-button')
    page.wait_for_function("() => document.querySelector('.comments-reply-button:not([disabled])')", timeout=30000)
    status = page.locator('.statusbar .muted').inner_text()
    button.click()
    dialog = page.locator(DIALOG)
    dialog.wait_for(timeout=30000)
    assert page.locator('.app').evaluate('node => node.inert')
    page.wait_for_function("""() => {
      const image = document.querySelector('.reply-copy-page img');
      return image && image.complete && image.naturalWidth > 0;
    }""", timeout=30000)
    assert 'Replying to Note 2' in dialog.locator('.reply-copy-parent').inner_text()
    return dialog, status


def fill_and_preview(dialog):
    dialog.get_by_role('textbox', name='Reply author').fill(AUTHOR)
    dialog.get_by_role('textbox', name='Reply text').fill(CONTENTS)
    dialog.get_by_role('button', name='Preview reply').click()
    preview = dialog.get_by_role('region', name='Reply preview')
    preview.wait_for(timeout=60000)
    assert AUTHOR in preview.inner_text()
    return preview


def check_saved(source, output, source_hash):
    assert digest(source) == source_hash, 'the source file changed'
    found = inspect_output(source, output)
    assert found['pages'] == 2 and found['total'] == found['old_total'] + 1 == 7, found
    assert found['parents'] == [1], f'the reply must name the second note, not the first: {found}'
    assert found['subtype'] == '/Text' and found['rt'] == '/R' and found['author'] == AUTHOR, found
    assert found['contents'] == CONTENTS, found
    assert not [key for key in found['keys'] if key.startswith('/WPT')], found['keys']
    assert found['old_same'] and found['content_same'] == [True, True], found
    assert found['status_kept'] == ['Accepted', 'Review', True], found
    assert found['rotate'] == 90 and found['crop'] == [10, 20, 410, 620], found


def main():
    from lib.hidden_cdp import hidden_electron, hidden_test_directory
    with hidden_test_directory('wpt-comment-reply-') as root:
        source = make_fixture(root)
        source_hash = digest(source)

        # Cancel in the native save dialog: nothing is written or changed.
        with hidden_electron(APP, None, root / 'profile-cancel', {
            'WPT_DEV_OPEN': str(source), 'WPT_DEV_REPLY_SAVE_CANCEL': '1'
        }) as page:
            panel = open_panel(page)
            dialog, status = open_reply(page, panel)
            preview = fill_and_preview(dialog)
            preview.get_by_role('button', name='Save copy…').click()
            dialog.get_by_text('Save canceled').wait_for(timeout=30000)
            assert digest(source) == source_hash
            assert sorted(p.name for p in root.iterdir() if p.suffix == '.pdf') == ['source.pdf']
            assert not [p for p in root.iterdir() if p.name.startswith('.ledgerpdf-edit-copy-')]
            dialog.get_by_role('button', name='Cancel adding a reply').click()
            dialog.wait_for(state='hidden')
            assert not page.locator('.app').evaluate('node => node.inert')
            assert page.locator('.statusbar .muted').inner_text() == status

        # An occupied destination is refused, the occupant is untouched, and no stage remains.
        occupied = root / 'occupied.pdf'
        occupied.write_bytes(b'existing file')
        with hidden_electron(APP, None, root / 'profile-occupied', {
            'WPT_DEV_OPEN': str(source), 'WPT_DEV_REPLY_SAVE': str(occupied)
        }) as page:
            panel = open_panel(page)
            dialog, _ = open_reply(page, panel)
            preview = fill_and_preview(dialog)
            preview.get_by_role('button', name='Save copy…').click()
            dialog.locator('.extract-pages-error').wait_for(timeout=30000)
            assert 'already exists' in dialog.locator('.extract-pages-error').inner_text()
            assert occupied.read_bytes() == b'existing file' and digest(source) == source_hash
            assert not [p for p in root.iterdir() if p.name.startswith('.ledgerpdf-edit-copy-')]
            page.keyboard.press('Escape')
            dialog.wait_for(state='hidden')

        # A source changed after the preview is refused and nothing is published.
        stale = root / 'stale-source.pdf'
        stale.write_bytes(source.read_bytes())
        refused = root / 'stale-refused.pdf'
        with hidden_electron(APP, None, root / 'profile-stale', {
            'WPT_DEV_OPEN': str(stale), 'WPT_DEV_REPLY_SAVE': str(refused)
        }) as page:
            panel = open_panel(page)
            dialog, _ = open_reply(page, panel)
            preview = fill_and_preview(dialog)
            with stale.open('ab') as stream:
                stream.write(b'\n% changed after the preview\n')
            preview.get_by_role('button', name='Save copy…').click()
            dialog.locator('.extract-pages-error').wait_for(timeout=30000)
            assert 'changed' in dialog.locator('.extract-pages-error').inner_text().lower()
            assert not refused.exists()
            page.keyboard.press('Escape')
            dialog.wait_for(state='hidden')

        # The real save: a new file beside, never over, the source.
        output = root / 'source - reply.pdf'
        with hidden_electron(APP, None, root / 'profile-save', {
            'WPT_DEV_OPEN': str(source), 'WPT_DEV_REPLY_SAVE': str(output)
        }) as page:
            panel = open_panel(page)
            dialog, status = open_reply(page, panel)
            preview = fill_and_preview(dialog)
            preview.get_by_role('button', name='Save copy…').click()
            dialog.get_by_text('PDF with reply saved').wait_for(timeout=60000)
            dialog.get_by_role('button', name='Done').click()
            dialog.wait_for(state='hidden')
            assert page.locator('.statusbar .muted').inner_text() == status
        check_saved(source, output, source_hash)
        assert not [p for p in root.iterdir() if p.name.startswith('.ledgerpdf-edit-copy-')]

        # The saved copy reopened: the reply is under the second note, shown as plain text, status still hidden.
        with hidden_electron(APP, None, root / 'profile-reopen', {'WPT_DEV_OPEN': str(output)}) as page:
            panel = open_panel(page)
            first, second = item(panel, 1), item(panel, 2)
            assert first.locator('.comments-reply').count() == 1
            assert second.locator('.comments-reply').count() == 1
            shown = second.locator('.comments-reply-text').inner_text()
            assert ' '.join(shown.split()) == ' '.join(CONTENTS.split()), shown
            assert second.locator('.comments-reply-text b').count() == 0, 'reply text was rendered as markup'
            assert AUTHOR in second.locator('.comments-reply-author').inner_text()
            assert 'Accepted by Sam' not in panel.inner_text()
    print('PASS hidden comment reply: grouped replies, equal parents told apart, status excluded, reply entry, '
          'cancel, occupied destination, stale source, exact saved copy with the real /IRT, plain-text reopen')


if __name__ == '__main__':
    if os.environ.get('LEDGERPDF_HIDDEN_DESKTOP') != '1':
        print('SKIP hidden comment reply: set LEDGERPDF_HIDDEN_DESKTOP=1 and run under '
              'spike/check_background_verification.py')
        sys.exit(0)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    main()
