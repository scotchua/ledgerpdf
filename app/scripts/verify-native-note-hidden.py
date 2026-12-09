"""Opt-in hidden Electron verification of the native sticky note copy workflow.

Guarded: runs only with LEDGERPDF_HIDDEN_DESKTOP=1, from the checkout root under
spike/check_background_verification.py (so no window is shown or activated) with
PYTHONPATH pointing at app/scripts for lib.hidden_cdp. Needs the engine venv.

Fixture: a page with an offset CropBox and /Rotate 90 that already holds an
ordinary note and a highlight, turned a further 90 degrees clockwise in the
binder. Covers: entry from the Comments panel, clicking the rendered page for the
note center, placement preview, cancel, an occupied destination, and a saved copy
that keeps every prior annotation and page and lists through the comment reader.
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
CONTENTS = 'Tie this balance to the lead sheet.\nSecond line.'
# Binder-displayed point. The page is turned 90 degrees clockwise in the binder, so the
# source page's own displayed point is (ny, 1 - nx) = (0.4, 0.75).
CLICK = (0.25, 0.4)
# Source page: CropBox [10, 20, 410, 620], /Rotate 90. Displayed 600 x 400 points with
# dx = uy - 20 and dy = ux - 10, so source point (0.4, 0.75) is user space (310, 260).
EXPECTED_CENTER = (310.0, 260.0)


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
c.drawString(70, 500, 'Sticky note fixture page')
c.setFillColorRGB(.2, .42, .7)
c.rect(70, 150, 100, 75, fill=1, stroke=0)
c.showPage()
c.drawString(70, 500, 'Unchanged second page')
c.showPage()
c.save()
with pikepdf.open(source, allow_overwriting_input=True) as pdf:
    page = pdf.pages[0]
    page.obj.CropBox = [10, 20, 410, 620]
    page.obj.Rotate = 90
    note = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Text, Rect=[60, 400, 80, 420],
        Contents=String('Existing note'), T=String('Pat'), F=4, P=page.obj))
    highlight = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name.Highlight,
        Rect=[100, 300, 220, 320], QuadPoints=[100, 320, 220, 320, 100, 300, 220, 300],
        Contents=String('Existing highlight'), T=String('Zoe'), F=4, C=[1, 1, 0], P=page.obj))
    page.obj.Annots = Array([note, highlight])
    pdf.save(source)
''', source)
    return source


def inspect_output(source, output):
    return json.loads(run_python('''
import sys, json, hashlib, pikepdf
from workpaper_engine.source_comments import source_comments
src, out = sys.argv[1:3]
data = open(out, 'rb').read()
listing = source_comments({'path': out, 'expected_sha256': hashlib.sha256(data).hexdigest(), 'pages': [0, 1]})
with pikepdf.open(src) as a, pikepdf.open(out) as b:
    annots = list(b.pages[0].obj.Annots)
    fresh = [x for x in annots if str(x.get('/Contents')) not in ('Existing note', 'Existing highlight')]
    note = fresh[0]
    rect = [float(v) for v in note.Rect]
    print(json.dumps({
        'pages': len(b.pages), 'annots': len(annots), 'fresh': len(fresh), 'subtype': str(note.Subtype),
        'keys': sorted(str(k) for k in note.keys()), 'contents': str(note.Contents), 'author': str(note.T),
        'center': [(rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2], 'size': [rect[2] - rect[0], rect[3] - rect[1]],
        'rows': [[r['kind'], r.get('author'), r.get('contents')] for r in listing['pages'][0]['rows']],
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


def open_note_workspace(page):
    page.wait_for_function("() => document.querySelector('.pagenum')", timeout=60000)
    # Turn the viewed page 90 degrees clockwise in the binder.
    page.locator('button[title^="Rotate right"]').first.click()
    page.wait_for_timeout(500)
    panel = open_panel(page)
    add = panel.get_by_role('button', name='Add a sticky note to a copy of the current page')
    page.wait_for_function("""() => {
      const button = document.querySelector('.comments-add-note');
      return button && !button.disabled;
    }""", timeout=30000)
    status = page.locator('.statusbar .muted').inner_text()
    add.click()
    dialog = page.locator('[role="dialog"][aria-label="Add a sticky note to a copy"]')
    dialog.wait_for(timeout=30000)
    assert page.locator('.app').evaluate('node => node.inert')
    dialog.locator('.note-copy-stage img').wait_for(timeout=30000)
    page.wait_for_function("""() => {
      const image = document.querySelector('.note-copy-stage img');
      return image && image.complete && image.naturalWidth > 0;
    }""", timeout=30000)
    return dialog, status


def fill_and_preview(page, dialog):
    dialog.get_by_role('textbox', name='Note author').fill(AUTHOR)
    dialog.get_by_role('textbox', name='Note text').fill(CONTENTS)
    stage = dialog.locator('.note-copy-stage')
    box = stage.bounding_box()
    # The binder turned the page: the rendered image is 400 wide by 600 tall.
    assert box and box['height'] > box['width'], box
    assert dialog.get_by_role('button', name='Preview note').is_disabled()
    stage.click(position={'x': box['width'] * CLICK[0], 'y': box['height'] * CLICK[1]})
    assert dialog.locator('.note-copy-marker').count() == 1
    dialog.get_by_role('button', name='Preview note').click()
    preview = dialog.get_by_role('region', name='Sticky note preview')
    preview.wait_for(timeout=60000)
    assert f'{AUTHOR}' in preview.inner_text()
    return preview


def check_saved(source, output, source_hash):
    assert digest(source) == source_hash, 'the source file changed'
    found = inspect_output(source, output)
    assert found['pages'] == 2 and found['annots'] == 3 and found['fresh'] == 1, found
    assert found['subtype'] == '/Text' and found['contents'] == CONTENTS and found['author'] == AUTHOR, found
    assert not [key for key in found['keys'] if key.startswith('/WPT')], found['keys']
    assert found['old_same'] == ['Existing note', 'Existing highlight'], found
    assert found['content_same'] == [True, True], found
    assert found['rotate'] == 90 and found['crop'] == [10, 20, 410, 620], found
    assert all(abs(a - b) < 2.5 for a, b in zip(found['center'], EXPECTED_CENTER)), found['center']
    assert all(abs(size - 24) < 0.01 for size in found['size']), found['size']
    # The same reader that backs binder_comments lists the original rows and the new note.
    assert sorted(map(tuple, found['rows'])) == sorted([
        ('Text', 'Pat', 'Existing note'), ('Highlight', 'Zoe', 'Existing highlight'),
        ('Text', AUTHOR, CONTENTS)]), found['rows']
    return found


def main():
    from lib.hidden_cdp import hidden_electron, hidden_test_directory
    with hidden_test_directory('wpt-native-note-') as root:
        source = make_fixture(root)
        source_hash = digest(source)

        # Cancel in the native save dialog: nothing is written or changed.
        with hidden_electron(APP, None, root / 'profile-cancel', {
            'WPT_DEV_OPEN': str(source), 'WPT_DEV_NOTE_SAVE_CANCEL': '1'
        }) as page:
            dialog, status = open_note_workspace(page)
            preview = fill_and_preview(page, dialog)
            preview.get_by_role('button', name='Save copy…').click()
            dialog.get_by_text('Save canceled').wait_for(timeout=30000)
            assert digest(source) == source_hash
            assert sorted(p.name for p in root.iterdir() if p.suffix == '.pdf') == ['source.pdf']
            assert not [p for p in root.iterdir() if p.name.startswith('.ledgerpdf-edit-copy-')]
            dialog.get_by_role('button', name='Cancel adding a sticky note').click()
            dialog.wait_for(state='hidden')
            assert not page.locator('.app').evaluate('node => node.inert')
            assert page.locator('.statusbar .muted').inner_text() == status

        # An occupied destination is refused, the occupant is untouched, and no stage remains.
        occupied = root / 'occupied.pdf'
        occupied.write_bytes(b'existing file')
        with hidden_electron(APP, None, root / 'profile-occupied', {
            'WPT_DEV_OPEN': str(source), 'WPT_DEV_NOTE_SAVE': str(occupied)
        }) as page:
            dialog, status = open_note_workspace(page)
            preview = fill_and_preview(page, dialog)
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
            'WPT_DEV_OPEN': str(stale), 'WPT_DEV_NOTE_SAVE': str(refused)
        }) as page:
            dialog, _ = open_note_workspace(page)
            preview = fill_and_preview(page, dialog)
            with stale.open('ab') as stream:
                stream.write(b'\n% changed after the preview\n')
            preview.get_by_role('button', name='Save copy…').click()
            dialog.locator('.extract-pages-error').wait_for(timeout=30000)
            assert 'changed' in dialog.locator('.extract-pages-error').inner_text().lower()
            assert not refused.exists()
            page.keyboard.press('Escape')
            dialog.wait_for(state='hidden')

        # The real save: a new file beside, never over, the source.
        output = root / 'source - note.pdf'
        with hidden_electron(APP, None, root / 'profile-save', {
            'WPT_DEV_OPEN': str(source), 'WPT_DEV_NOTE_SAVE': str(output)
        }) as page:
            dialog, status = open_note_workspace(page)
            preview = fill_and_preview(page, dialog)
            preview.get_by_role('button', name='Save copy…').click()
            dialog.get_by_text('PDF with sticky note saved').wait_for(timeout=60000)
            dialog.get_by_role('button', name='Done').click()
            dialog.wait_for(state='hidden')
            assert page.locator('.statusbar .muted').inner_text() == status
        check_saved(source, output, source_hash)
        assert not [p for p in root.iterdir() if p.name.startswith('.ledgerpdf-edit-copy-')]
    print('PASS hidden native sticky note: Comments entry, rotated offset-crop page, click placement, '
          'cancel, occupied destination, stale source, exact saved copy')


if __name__ == '__main__':
    if os.environ.get('LEDGERPDF_HIDDEN_DESKTOP') != '1':
        print('SKIP hidden native sticky note: set LEDGERPDF_HIDDEN_DESKTOP=1 and run under '
              'spike/check_background_verification.py')
        sys.exit(0)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    main()
