"""Opt-in hidden Electron verification of the text highlight copy workflow.

Guarded: runs only with LEDGERPDF_HIDDEN_DESKTOP=1, from the checkout root under
spike/check_background_verification.py (so no window is shown or activated) with
PYTHONPATH pointing at app/scripts for lib.hidden_cdp. Needs the engine venv.

Fixture: a page with an offset CropBox and /Rotate 90 that already holds an
ordinary note and a highlight, turned a further 90 degrees clockwise in the
binder, with a repeated word and a phrase that wraps across a line break. Covers:
entry from the Comments panel, choosing the first and last word on the rendered
page (a range across the line break), choosing one occurrence of a repeated word
from the finder, preview, cancel, an occupied destination, a source changed after
the preview, and a saved copy that keeps every prior annotation and page, holds
one quadrilateral per selected line, and lists through the comment reader.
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
COMMENT = 'Agrees to the ledger.'
PHRASE = 'confirm that the closing balance'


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
c.setFont('Helvetica', 14)
for y, line in ((540, 'Summary of balances'), (500, 'Total cash on hand'), (480, 'Total payables due'),
                (460, 'Subtotal and Total reviewed'), (400, 'The reviewer must confirm that the'),
                (380, 'closing balance agrees to the ledger')):
    c.drawString(70, y, line)
c.showPage()
c.drawString(70, 500, 'Unchanged second page')
c.showPage()
c.save()
with pikepdf.open(source, allow_overwriting_input=True) as pdf:
    page = pdf.pages[0]
    page.obj.CropBox = [10, 20, 410, 620]
    page.obj.Rotate = 90
    note = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Text, Rect=[60, 60, 80, 80],
        Contents=String('Existing note'), T=String('Pat'), F=4, P=page.obj))
    highlight = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Highlight,
        Rect=[100, 100, 220, 120], QuadPoints=[100, 120, 220, 120, 100, 100, 220, 100],
        Contents=String('Existing highlight'), T=String('Zoe'), F=4, C=[1, 1, 0], P=page.obj))
    page.obj.Annots = Array([note, highlight])
    pdf.save(source)
''', source)
    return source


def inspect_output(source, output):
    return json.loads(run_python('''
import sys, json, hashlib, pikepdf
from reportlab.pdfbase.pdfmetrics import stringWidth
from workpaper_engine.source_comments import source_comments
src, out = sys.argv[1:3]
data = open(out, 'rb').read()
listing = source_comments({'path': out, 'expected_sha256': hashlib.sha256(data).hexdigest(), 'pages': [0, 1]})
with pikepdf.open(src) as a, pikepdf.open(out) as b:
    annots = list(b.pages[0].obj.Annots)
    fresh = [x for x in annots if str(x.get('/Contents', '')) not in ('Existing note', 'Existing highlight')]
    mark = fresh[0]
    quads = [float(v) for v in mark.QuadPoints]
    print(json.dumps({
        'pages': len(b.pages), 'annots': len(annots), 'fresh': len(fresh), 'subtype': str(mark.Subtype),
        'keys': sorted(str(k) for k in mark.keys()), 'author': str(mark.T), 'contents': str(mark.get('/Contents', '')),
        'quads': [quads[i:i + 8] for i in range(0, len(quads), 8)],
        'first_left': 70 + stringWidth('The reviewer must ', 'Helvetica', 14),
        'second_right': 70 + stringWidth('closing balance', 'Helvetica', 14),
        'rows': [[r['kind'], r.get('author'), r.get('contents'), len(r.get('quads', []))] for r in listing['pages'][0]['rows']],
        'content_same': [b.pages[i].Contents.read_bytes() == a.pages[i].Contents.read_bytes() for i in (0, 1)],
        'rotate': int(b.pages[0].Rotate), 'crop': [float(v) for v in b.pages[0].CropBox],
        'old_same': [str(x.get('/Contents')) for x in annots[:2]],
    }))
''', source, output))


def open_panel(page):
    toggle = page.locator('.comments-toggle')
    if not toggle.is_visible():
        page.get_by_role('button', name='Outline', exact=True).click()
    if toggle.get_attribute('aria-expanded') != 'true':
        toggle.click()
    return page.locator('.comments-panel')


def open_highlight_workspace(page):
    page.wait_for_function("() => document.querySelector('.pagenum')", timeout=60000)
    # Turn the viewed page 90 degrees clockwise in the binder.
    page.locator('button[title^="Rotate right"]').first.click()
    page.wait_for_timeout(500)
    panel = open_panel(page)
    add = panel.get_by_role('button', name='Highlight printed text on a copy of the current page')
    page.wait_for_function("""() => {
      const button = document.querySelector('.comments-add-highlight');
      return button && !button.disabled;
    }""", timeout=30000)
    status = page.locator('.statusbar .muted').inner_text()
    add.click()
    dialog = page.locator('[role="dialog"][aria-label="Highlight text on a copy"]')
    dialog.wait_for(timeout=30000)
    assert page.locator('.app').evaluate('node => node.inert')
    dialog.locator('.text-highlight-stage img').wait_for(timeout=30000)
    page.wait_for_function("""() => {
      const image = document.querySelector('.text-highlight-stage img');
      return image && image.complete && image.naturalWidth > 0;
    }""", timeout=30000)
    dialog.locator('.text-highlight-word').first.wait_for(timeout=30000)
    return dialog, status


def word(dialog, label_prefix):
    return dialog.locator(f'.text-highlight-word[aria-label^="{label_prefix}"]').first


def choose_wrapped_phrase_by_endpoints(page, dialog):
    """First and last word clicked on the rendered page: a range across the line break."""
    dialog.get_by_role('textbox', name='Highlight author').fill(AUTHOR)
    dialog.get_by_role('textbox', name='Highlight comment').fill(COMMENT)
    assert dialog.get_by_role('button', name='Preview highlight').is_disabled()
    word(dialog, 'confirm,').click()
    dialog.get_by_text('First word chosen').wait_for(timeout=10000)
    word(dialog, 'balance,').click()
    dialog.get_by_text('5 words on 2 lines chosen').wait_for(timeout=10000)
    chosen = dialog.locator('.text-highlight-word.is-chosen').count()
    assert chosen == 5, chosen
    dialog.get_by_role('button', name='Preview highlight').click()
    preview = dialog.get_by_role('region', name='Highlight preview')
    preview.wait_for(timeout=60000)
    text = preview.inner_text()
    assert PHRASE in text and '2 lines highlighted' in text and AUTHOR in text, text
    return preview


def choose_second_occurrence(page, dialog):
    """A repeated word: the finder lists each occurrence with its line and context."""
    dialog.get_by_role('textbox', name='Highlight author').fill(AUTHOR)
    dialog.get_by_role('textbox', name='Find words on this page').fill('total')
    matches = dialog.locator('.text-highlight-match')
    matches.nth(2).wait_for(timeout=10000)
    assert matches.count() == 3
    assert 'Occurrence 2 of 3' in matches.nth(1).inner_text()
    assert 'payables due' in matches.nth(1).inner_text()
    matches.nth(1).click()
    assert dialog.locator('.text-highlight-word.is-chosen').count() == 1
    dialog.get_by_role('button', name='Preview highlight').click()
    preview = dialog.get_by_role('region', name='Highlight preview')
    preview.wait_for(timeout=60000)
    assert 'occurrence 2 of 3' in preview.inner_text(), preview.inner_text()
    return preview


def check_saved(source, output, source_hash):
    assert digest(source) == source_hash, 'the source file changed'
    found = inspect_output(source, output)
    assert found['pages'] == 2 and found['annots'] == 3 and found['fresh'] == 1, found
    assert found['subtype'] == '/Highlight' and found['contents'] == COMMENT and found['author'] == AUTHOR, found
    assert not [key for key in found['keys'] if key.startswith('/WPT')], found['keys']
    assert {'/QuadPoints', '/AP', '/Rect', '/C'} <= set(found['keys']), found['keys']
    assert found['old_same'] == ['Existing note', 'Existing highlight'], found
    assert found['content_same'] == [True, True], found
    assert found['rotate'] == 90 and found['crop'] == [10, 20, 410, 620], found
    assert len(found['quads']) == 2, found['quads']
    first, second = found['quads']
    assert abs(first[0] - found['first_left']) < 2 and abs(second[2] - found['second_right']) < 2, found
    assert first[5] > second[1], 'the two line boxes overlap or are one stretched rectangle'
    # The same reader that backs binder_comments lists the original rows and the new highlight.
    assert sorted(map(tuple, found['rows'])) == sorted([
        ('Text', 'Pat', 'Existing note', 0), ('Highlight', 'Zoe', 'Existing highlight', 1),
        ('Highlight', AUTHOR, COMMENT, 2)]), found['rows']
    return found


def main():
    from lib.hidden_cdp import hidden_electron, hidden_test_directory
    with hidden_test_directory('wpt-text-highlight-') as root:
        source = make_fixture(root)
        source_hash = digest(source)

        # Cancel in the native save dialog: nothing is written or changed.
        with hidden_electron(APP, None, root / 'profile-cancel', {
            'WPT_DEV_OPEN': str(source), 'WPT_DEV_HIGHLIGHT_SAVE_CANCEL': '1'
        }) as page:
            dialog, status = open_highlight_workspace(page)
            preview = choose_wrapped_phrase_by_endpoints(page, dialog)
            preview.get_by_role('button', name='Save copy…').click()
            dialog.get_by_text('Save canceled').wait_for(timeout=30000)
            assert digest(source) == source_hash
            assert sorted(p.name for p in root.iterdir() if p.suffix == '.pdf') == ['source.pdf']
            assert not [p for p in root.iterdir() if p.name.startswith('.ledgerpdf-edit-copy-')]
            dialog.get_by_role('button', name='Cancel highlighting text').click()
            dialog.wait_for(state='hidden')
            assert not page.locator('.app').evaluate('node => node.inert')
            assert page.locator('.statusbar .muted').inner_text() == status

        # An occupied destination is refused, the occupant is untouched, and no stage remains.
        occupied = root / 'occupied.pdf'
        occupied.write_bytes(b'existing file')
        with hidden_electron(APP, None, root / 'profile-occupied', {
            'WPT_DEV_OPEN': str(source), 'WPT_DEV_HIGHLIGHT_SAVE': str(occupied)
        }) as page:
            dialog, status = open_highlight_workspace(page)
            preview = choose_second_occurrence(page, dialog)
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
            'WPT_DEV_OPEN': str(stale), 'WPT_DEV_HIGHLIGHT_SAVE': str(refused)
        }) as page:
            dialog, _ = open_highlight_workspace(page)
            preview = choose_wrapped_phrase_by_endpoints(page, dialog)
            with stale.open('ab') as stream:
                stream.write(b'\n% changed after the preview\n')
            preview.get_by_role('button', name='Save copy…').click()
            dialog.locator('.extract-pages-error').wait_for(timeout=30000)
            assert 'changed' in dialog.locator('.extract-pages-error').inner_text().lower()
            assert not refused.exists()
            page.keyboard.press('Escape')
            dialog.wait_for(state='hidden')

        # The real save: a new file beside, never over, the source.
        output = root / 'source - highlight.pdf'
        with hidden_electron(APP, None, root / 'profile-save', {
            'WPT_DEV_OPEN': str(source), 'WPT_DEV_HIGHLIGHT_SAVE': str(output)
        }) as page:
            dialog, status = open_highlight_workspace(page)
            preview = choose_wrapped_phrase_by_endpoints(page, dialog)
            preview.get_by_role('button', name='Save copy…').click()
            dialog.get_by_text('PDF with highlight saved').wait_for(timeout=60000)
            dialog.get_by_role('button', name='Done').click()
            dialog.wait_for(state='hidden')
            assert page.locator('.statusbar .muted').inner_text() == status
        check_saved(source, output, source_hash)
        assert not [p for p in root.iterdir() if p.name.startswith('.ledgerpdf-edit-copy-')]
    print('PASS hidden text highlight: Comments entry, rotated offset-crop page, endpoint range across a line break, '
          'repeated-word occurrence, preview, cancel, occupied destination, stale source, exact saved copy')


if __name__ == '__main__':
    if os.environ.get('LEDGERPDF_HIDDEN_DESKTOP') != '1':
        print('SKIP hidden text highlight: set LEDGERPDF_HIDDEN_DESKTOP=1 and run under '
              'spike/check_background_verification.py')
        sys.exit(0)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    main()
