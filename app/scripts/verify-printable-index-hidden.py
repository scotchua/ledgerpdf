"""Hidden desktop/touch acceptance for the optional printable workpaper index."""

from hashlib import sha256
from pathlib import Path
import json
import re
import subprocess

from playwright.sync_api import expect
from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE = REPO / 'engine'
PYTHON = ENGINE / '.venv/bin/python'
SHOTS = REPO / 'spike/out/printable-index'


def native(code, *args):
    run = subprocess.run([str(PYTHON), '-c', code, *(str(arg) for arg in args)],
        text=True, capture_output=True, cwd=ENGINE, timeout=90)
    assert run.returncode == 0, run.stderr or run.stdout
    return run.stdout.strip()


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def make_fixture(root):
    source = root / 'workpaper-source.pdf'
    native('''
import sys,pikepdf
from reportlab.pdfgen.canvas import Canvas
target=sys.argv[1]
c=Canvas(target,pagesize=(612,792),invariant=1)
for i in range(4):
    c.setFont('Helvetica',16)
    c.drawString(72,700,f'Original workpaper {i+1}')
    c.setFont('Helvetica',10)
    c.drawString(72,665,f'Control ink on physical page {i+1}')
    c.showPage()
c.save()
with pikepdf.open(target) as pdf:
    with pdf.open_outline() as outline:
        group=pikepdf.OutlineItem('Financial schedules',0)
        group.children.append(pikepdf.OutlineItem('Revenue reconciliation and source detail with a deliberately long printable title for wrapping across lines',1))
        for n in range(1,68):
            group.children.append(pikepdf.OutlineItem(f'Schedule {n:02d} supporting workpaper',n%4))
        outline.root.append(group)
        outline.root.append(pikepdf.OutlineItem('Subsequent events',3))
    pdf.Root.PageLabels=pikepdf.Dictionary(Nums=pikepdf.Array([
        0,pikepdf.Dictionary(P=pikepdf.String('WP-'),S=pikepdf.Name('/D'),St=1)]))
    pdf.save(target+'.prepared',deterministic_id=True)
import os; os.replace(target+'.prepared',target)
''', source)
    assert source.exists()
    return source


def open_preflight(page):
    destinations = page.get_by_role('button', name='Other save destinations')
    if not destinations.is_visible():
        page.get_by_role('navigation', name='Touch review navigation').get_by_role('button', name='Tools').click()
    destinations.click()
    page.get_by_text('Save a copy to send out…').click()
    dialog = page.get_by_role('dialog', name='Send-out readiness')
    dialog.wait_for(timeout=30000)
    return dialog


def continue_to_save(dialog):
    ordinary = dialog.get_by_role('button', name='Continue to save')
    if ordinary.count():
        ordinary.click()
    else:
        dialog.get_by_role('button', name='Send anyway…').click()
        dialog.get_by_role('button', name='Send anyway — choose file').click()
    dialog.wait_for(state='hidden', timeout=30000)


def preview_index(dialog):
    dialog.get_by_role('button', name='Preview index rows').click()
    summary = dialog.locator('.preflight-index-preview > p')
    summary.wait_for(timeout=30000)
    values = re.search(r'(\d+) bookmark rows? on (\d+) index pages?, after (\d+) binder pages', summary.inner_text())
    assert values, summary.inner_text()
    rows, appendix, originals = map(int, values.groups())
    assert rows >= 65 and appendix >= 2 and originals == 4, (rows, appendix, originals)
    assert dialog.locator('.preflight-index-pages li').count() == rows
    assert dialog.locator('.preflight-index-pages section').count() == appendix
    text = dialog.locator('.preflight-index-pages').inner_text()
    assert 'Financial schedules' in text and 'Subsequent events' in text
    assert 'Revenue reconciliation and source detail' in text
    assert 'Physical page 2' in text and 'WP-2' in text
    return rows, appendix


def inspect_output(source, output, appendix_pages, should_have_index):
    data = json.loads(native('''
import sys,json,pikepdf,pypdfium2 as pdfium
path=sys.argv[1]
with pikepdf.open(path) as pdf:
    titles=[item.title for item in pdf.open_outline().root]
    links=[]
    for page in pdf.pages[4:]:
        for annot in page.get('/Annots',[]):
            if annot.get('/Subtype')!=pikepdf.Name('/Link'): continue
            dest=annot.get('/Dest')
            if dest is None and annot.get('/A') is not None: dest=annot.A.get('/D')
            target=dest[0].objgen if dest is not None and len(dest)>0 else None
            if target is not None:
                for index,source_page in enumerate(pdf.pages[:4]):
                    if source_page.obj.objgen==target: links.append(index+1)
    result={'pages':len(pdf.pages),'titles':titles,'links':links,
            'has_session':b'WPTSession' in open(path,'rb').read(),
            'original_labels':str(pdf.Root.get('/PageLabels'))}
doc=pdfium.PdfDocument(path)
result['text']=[doc[i].get_textpage().get_text_range() for i in range(len(doc))]
print(json.dumps(result))
''', output))
    assert data['pages'] == 4 + (appendix_pages if should_have_index else 0), data
    assert not data['has_session'], data
    if should_have_index:
        assert 'Workpaper index' in data['titles'], data['titles']
        assert len(data['links']) >= 65 and {1, 2, 3, 4}.issubset(data['links']), data['links'][:20]
        assert 'Financial schedules' in '\n'.join(data['text'][4:])
        assert 'Revenue reconciliation' in '\n'.join(data['text'][4:])
    else:
        assert 'Workpaper index' not in data['titles']
        assert not data['links']
    assert 'WP-' in data['original_labels']
    assert all(f'Original workpaper {i+1}' in data['text'][i] for i in range(4))
    native('''
import sys,pypdfium2 as pdfium
from PIL import ImageChops
a=pdfium.PdfDocument(sys.argv[1]); b=pdfium.PdfDocument(sys.argv[2])
for i in range(4):
    old=a[i].render(scale=1).to_pil().convert('RGB')
    new=b[i].render(scale=1).to_pil().convert('RGB')
    assert old.size==new.size and ImageChops.difference(old,new).getbbox() is None
''', source, output)


def run_default(page, source, output):
    before = digest(source)
    dialog = open_preflight(page)
    assert dialog.get_by_role('button', name='Preview index rows').is_enabled()
    assert dialog.locator('.preflight-index-preview').count() == 0
    continue_to_save(dialog)
    page.get_by_text('Copy for sending saved to', exact=False).wait_for(timeout=60000)
    assert output.exists() and digest(source) == before
    inspect_output(source, output, 0, False)


def run_indexed(page, source, output, touch):
    before = digest(source)
    if touch:
        page.set_viewport_size({'width': 768, 'height': 1024})
        cdp = page.context.new_cdp_session(page)
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
        assert page.evaluate("matchMedia('(pointer: coarse)').matches")
    dialog = open_preflight(page)
    _, appendix = preview_index(dialog)
    checkbox = dialog.locator('.preflight-index-optin input')
    assert not checkbox.is_checked()
    checkbox.check()

    if not touch:
        # A live change to the bookmark title option while the modal is open
        # invalidates the checked preview. Programmatic click models an agent
        # or another window changing the binder behind this modal.
        page.evaluate("document.querySelector('.panel-head .toggle input').click()")
        expect(dialog.locator('.preflight-index-preview')).to_have_count(0, timeout=30000)
        assert not output.exists()
        _, appendix = preview_index(dialog)
        assert not dialog.locator('.preflight-index-optin input').is_checked()
        dialog.locator('.preflight-index-optin input').check()

    if touch:
        for control in dialog.locator('button:visible, .preflight-index-optin').all():
            box = control.bounding_box()
            assert box and box['height'] >= 44, (control.get_attribute('aria-label'), box)
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / ('touch-index-review.png' if touch else 'desktop-index-review.png')))
    continue_to_save(dialog)
    page.get_by_text('Copy for sending saved to', exact=False).wait_for(timeout=60000)
    assert output.exists() and digest(source) == before
    inspect_output(source, output, appendix, True)

    # Every new send starts with the index off, even after a successful one.
    again = open_preflight(page)
    assert again.locator('.preflight-index-preview').count() == 0
    assert again.get_by_role('button', name='Preview index rows').is_enabled()
    again.get_by_role('button', name='Cancel').click()
    if touch: cdp.detach()


def run_refusal(page, output):
    # Select a genuine bookmark row and give it an unsupported emoji. The
    # native preview refuses the title but must leave a prior output untouched.
    row = page.locator('.bm-row').filter(has_text='Financial schedules').first
    row.dblclick()
    field = page.locator('.bm-input')
    field.fill('Financial schedules 💩')
    field.press('Enter')
    old = digest(output)
    dialog = open_preflight(page)
    dialog.get_by_role('button', name='Preview index rows').click()
    error = dialog.get_by_role('alert')
    error.wait_for(timeout=30000)
    assert 'index row' in error.inner_text().lower() and 'title' in error.inner_text().lower()
    assert dialog.locator('.preflight-index-preview').count() == 0
    assert digest(output) == old
    dialog.get_by_role('button', name='Cancel').click()


def run_delayed_save_change(page, output, change='counts'):
    dialog = open_preflight(page)
    preview_index(dialog)
    dialog.locator('.preflight-index-optin input').check()
    # Dispatch both real controls in one renderer turn. The dev-only native
    # chooser waits before resolving, so the checkbox changes the live export
    # option while the approved destination is still pending.
    if change == 'counts':
        page.evaluate('''() => {
          const send = document.querySelector('.preflight-actions .primary');
          const counts = document.querySelector('.panel-head .toggle input');
          if (!send || !counts) throw Error('Missing send or bookmark-count control');
          send.click(); counts.click();
        }''')
    else:
        dialog.get_by_role('button', name='Continue to save').click()
        row = page.locator('.bm-row').filter(has_text='Financial schedules').first
        row.dblclick()
        field = page.locator('.bm-input')
        field.fill('Financial schedules revised while destination pending')
        field.press('Enter')
    page.get_by_text('The binder changed while choosing a destination.', exact=False).wait_for(timeout=15000)
    assert not output.exists(), 'A stale preview must not publish a PDF'


def main():
    with hidden_test_directory('wpt-printable-index-') as root:
        source = make_fixture(root)
        for name, touch, mode in [('default', False, 'default'),
                                  ('desktop', False, 'indexed'),
                                  ('touch', True, 'indexed')]:
            output = root / f'{name}-recipient.pdf'
            with hidden_electron(APP, None, root / f'profile-{name}', {
                'WPT_DEV_OPEN': str(source), 'WPT_DEV_BOOKMARK_INDEX_SAVE': str(output)
            }) as page:
                page.locator('.bm-row').filter(has_text='Financial schedules').first.wait_for(timeout=30000)
                if mode == 'default': run_default(page, source, output)
                else: run_indexed(page, source, output, touch)
        # Refusal uses a durable copy from the desktop pass, never a new output.
        prior = root / 'desktop-recipient.pdf'
        with hidden_electron(APP, None, root / 'profile-refusal', {
            'WPT_DEV_OPEN': str(source), 'WPT_DEV_BOOKMARK_INDEX_SAVE': str(prior)
        }) as page:
            page.locator('.bm-row').filter(has_text='Financial schedules').first.wait_for(timeout=30000)
            run_refusal(page, prior)
        delayed = root / 'delayed-recipient.pdf'
        with hidden_electron(APP, None, root / 'profile-delayed', {
            'WPT_DEV_OPEN': str(source), 'WPT_DEV_BOOKMARK_INDEX_SAVE': str(delayed),
            'WPT_DEV_BOOKMARK_INDEX_SAVE_DELAY_MS': '800'
        }) as page:
            page.locator('.bm-row').filter(has_text='Financial schedules').first.wait_for(timeout=30000)
            run_delayed_save_change(page, delayed)
        delayed_bookmark = root / 'delayed-bookmark-recipient.pdf'
        with hidden_electron(APP, None, root / 'profile-delayed-bookmark', {
            'WPT_DEV_OPEN': str(source), 'WPT_DEV_BOOKMARK_INDEX_SAVE': str(delayed_bookmark),
            'WPT_DEV_BOOKMARK_INDEX_SAVE_DELAY_MS': '1800'
        }) as page:
            page.locator('.bm-row').filter(has_text='Financial schedules').first.wait_for(timeout=30000)
            run_delayed_save_change(page, delayed_bookmark, change='bookmark')
    print(f'PASS printable index default-off/desktop/touch/stale/refusal/delayed-save; screenshots {SHOTS}')


if __name__ == '__main__':
    main()
