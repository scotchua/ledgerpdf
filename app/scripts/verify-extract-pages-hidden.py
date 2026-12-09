"""Hidden desktop/touch Extract pages acceptance. Run under the background monitor."""

from hashlib import sha256
from pathlib import Path
import subprocess

from lib.binder_toolbar import click_pdf_tool, focus_pdf_tool
from lib.hidden_cdp import hidden_electron, hidden_test_directory

APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE = REPO / 'engine'
PYTHON = ENGINE / '.venv/bin/python'
SHOTS = REPO / 'spike/out/extract-pages'


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def make_fixture(root, *, sections=False):
    code = '''
import sys,os,pikepdf
from reportlab.pdfgen.canvas import Canvas
source,binder,mode = sys.argv[1:4]
c = Canvas(source, pagesize=(612,792), pageCompression=0)
for letter in ('ABCDE' if mode == 'sections' else 'ABC'):
    c.setFont('Helvetica',20)
    c.drawString(72,720,'ORIGINAL PAGE '+letter)
    c.drawString(72,675,'Example link '+letter)
    c.bookmarkPage('page-'+letter)
    if mode != 'sections':
        c.addOutlineEntry('Section '+letter,'page-'+letter,level=0)
    elif letter != 'A':
        c.addOutlineEntry('Receipts' if letter in 'BD' else 'Detail', 'page-'+letter,
                          level=0 if letter in 'BD' else 1)
    c.linkURL('https://example.com/'+letter, rect=(72,665,260,695), relative=0)
    c.showPage()
c.save()
temporary = source + '.labels.pdf'
with pikepdf.open(source) as pdf:
    pdf.Root.PageLabels = pikepdf.Dictionary(Nums=pikepdf.Array([
        0, pikepdf.Dictionary(S=pikepdf.Name('/D'), P=pikepdf.String('Sheet-'), St=1)
    ]))
    pdf.save(temporary)
os.replace(temporary, source)
b=Canvas(binder,pagesize=(612,792))
b.drawString(72,720,'Open binder is a separate PDF')
b.save()
'''
    source = root / 'ordinary-pages.pdf'
    binder = root / 'open-binder.pdf'
    result = subprocess.run([str(PYTHON), '-c', code, str(source), str(binder), 'sections' if sections else 'manual'],
        capture_output=True, text=True, cwd=ENGINE, timeout=30)
    assert result.returncode == 0, result.stderr or result.stdout
    return source, binder


def page_texts(file):
    code = '''
import pypdfium2,sys,json
pdf=pypdfium2.PdfDocument(sys.argv[1])
print(json.dumps([pdf[i].get_textpage().get_text_range() for i in range(len(pdf))]))
'''
    result = subprocess.run([str(PYTHON), '-c', code, str(file)],
        capture_output=True, text=True, cwd=ENGINE, timeout=30)
    assert result.returncode == 0, result.stderr or result.stdout
    import json
    return json.loads(result.stdout)


def open_workspace(page, touch=False):
    if touch:
        page.set_viewport_size({'width': 768, 'height': 1024})
        page.get_by_role('button', name='Tools', exact=True).click()
        page.locator('.touch-extract-pages-menu').click()
    else:
        focus_pdf_tool(page, '.extract-pages-trigger')
        page.keyboard.press('Enter')
    panel = page.locator('.extract-pages-workspace')
    panel.wait_for(timeout=30000)
    assert page.locator('.app').evaluate('node => node.inert')
    panel.get_by_role('button', name='Choose a PDF…').click()
    panel.get_by_role('textbox', name='Physical pages in output order').wait_for(timeout=30000)
    return panel


def check_extraction(page, source, binder, output, touch=False):
    source_hash, binder_hash = digest(source), digest(binder)
    panel = open_workspace(page, touch)
    entry = panel.get_by_role('textbox', name='Physical pages in output order')
    entry.fill('3, 1-2')
    rows = panel.locator('.extract-pages-list li')
    assert rows.count() == 3
    assert 'Physical page 3' in rows.nth(0).inner_text()
    assert 'Original label: Sheet-3' in rows.nth(0).inner_text()
    assert 'Physical page 1' in rows.nth(1).inner_text()
    assert 'Physical page 2' in rows.nth(2).inner_text()
    entry.fill('1, 1')
    assert panel.get_by_role('button', name='Preview extracted pages').is_disabled()
    assert not panel.locator('.extract-pages-preview').count()
    entry.fill('3, 1')
    panel.get_by_role('button', name='Preview extracted pages').click()
    subset = panel.get_by_role('region', name='Extraction preview')
    subset.wait_for(timeout=30000)
    assert '1 bookmark' in subset.inner_text().lower(), subset.inner_text()
    entry.fill('3, 1-2')
    assert not panel.locator('.extract-pages-preview').count(), 'changed plan retained an obsolete preview'
    if touch:
        for button in panel.locator('button').all():
            if button.is_visible():
                box = button.bounding_box()
                assert box and box['height'] >= 44, box
    panel.get_by_role('button', name='Preview extracted pages').click()
    preview = panel.get_by_role('region', name='Extraction preview')
    preview.wait_for(timeout=30000)
    assert 'bookmark' in preview.inner_text().lower() and 'link' in preview.inner_text().lower()
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / ('touch-preview.png' if touch else 'desktop-preview.png')))
    preview.get_by_role('button', name='Save extracted PDF…').click()
    panel.get_by_text('Extracted PDF saved').wait_for(timeout=30000)
    assert output.exists() and digest(source) == source_hash and digest(binder) == binder_hash
    texts = page_texts(output)
    assert len(texts) == 3, texts
    assert 'ORIGINAL PAGE C' in texts[0] and 'ORIGINAL PAGE A' in texts[1] and 'ORIGINAL PAGE B' in texts[2]
    panel.get_by_role('button', name='Done').click()
    assert not page.locator('.app').evaluate('node => node.inert')


def check_stale(page, source, output):
    panel = open_workspace(page)
    panel.get_by_role('textbox', name='Physical pages in output order').fill('3, 1')
    panel.get_by_role('button', name='Preview extracted pages').click()
    panel.get_by_role('region', name='Extraction preview').wait_for(timeout=30000)
    with source.open('ab') as stream:
        stream.write(b'\n% changed after preview\n')
    panel.get_by_role('button', name='Save extracted PDF…').click()
    panel.locator('.extract-pages-error').wait_for(timeout=30000)
    assert 'changed' in panel.locator('.extract-pages-error').inner_text().lower()
    assert not output.exists()
    page.keyboard.press('Escape')
    panel.wait_for(state='hidden')


def check_section(page, source, binder, output, touch):
    before = digest(source), digest(binder)
    cdp = page.context.new_cdp_session(page)
    if touch:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
    def press(button):
        if not touch:
            button.click()
            return
        button.scroll_into_view_if_needed()
        box = button.bounding_box()
        assert box and box['height'] >= 44, box
        point = {'x': box['x'] + box['width']/2, 'y': box['y'] + box['height']/2, 'id': 1}
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [point]})
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    if touch:
        panel = open_workspace(page, touch=True)
    else:
        click_pdf_tool(page, '.searchable-copy-trigger')
        panel = page.locator('.extract-pages-workspace')
        panel.get_by_role('button', name='Choose a PDF…').click()
        panel.get_by_role('button', name='Choose another PDF…').wait_for(timeout=30000)
        panel.get_by_role('button', name='Extract pages', exact=True).click()
    choose = panel.get_by_role('combobox', name='Bookmark section')
    choose.wait_for(timeout=30000)
    assert choose.locator('option').all_text_contents()[1:] == [
        '1. Receipts · pages 2–3', '2. Receipts · pages 4–5']
    choose.select_option(index=1)
    assert 'preceding page' in panel.inner_text()
    go = panel.get_by_role('button', name='Preview extracted pages')
    press(go)
    preview = panel.get_by_role('region', name='Extraction preview')
    preview.wait_for(timeout=30000)
    assert 'physical pages 2–3 of 5' in preview.inner_text()
    choose.select_option(index=2)
    assert not preview.count(), 'a new section retained the previous preview'
    assert 'through the end of the PDF' in panel.inner_text()
    assert 'Physical page 4' in panel.locator('.extract-pages-list li').first.inner_text()
    press(go)
    preview.wait_for(timeout=30000)
    assert 'physical pages 4–5 of 5' in preview.inner_text()
    press(preview.get_by_role('button', name='Save extracted PDF…'))
    panel.get_by_text('Extracted PDF saved').wait_for(timeout=30000)
    texts = page_texts(output)
    assert len(texts) == 2 and 'ORIGINAL PAGE D' in texts[0] and 'ORIGINAL PAGE E' in texts[1]
    assert (digest(source), digest(binder)) == before
    cdp.detach()


def main():
    with hidden_test_directory('wpt-extract-pages-') as root:
        source, binder = make_fixture(root)
        with hidden_electron(APP, None, root / 'profile-desktop', {
            'WPT_DEV_OPEN': str(binder), 'WPT_DEV_EXTRACT_SOURCE': str(source),
            'WPT_DEV_EXTRACT_SAVE': str(root / 'selected-desktop.pdf')
        }) as page:
            check_extraction(page, source, binder, root / 'selected-desktop.pdf')
        with hidden_electron(APP, None, root / 'profile-touch', {
            'WPT_DEV_OPEN': str(binder), 'WPT_DEV_EXTRACT_SOURCE': str(source),
            'WPT_DEV_EXTRACT_SAVE': str(root / 'selected-touch.pdf')
        }) as page:
            check_extraction(page, source, binder, root / 'selected-touch.pdf', touch=True)
        stale = root / 'stale.pdf'
        stale.write_bytes(source.read_bytes())
        with hidden_electron(APP, None, root / 'profile-stale', {
            'WPT_DEV_OPEN': str(binder), 'WPT_DEV_EXTRACT_SOURCE': str(stale),
            'WPT_DEV_EXTRACT_SAVE': str(root / 'stale-refused.pdf')
        }) as page:
            check_stale(page, stale, root / 'stale-refused.pdf')
        section_dir = root / 'sections'
        section_dir.mkdir()
        source, binder = make_fixture(section_dir, sections=True)
        for touch in (False, True):
            output = section_dir / ('touch.pdf' if touch else 'desktop.pdf')
            with hidden_electron(APP, None, section_dir / (output.stem + '-profile'), {
                'WPT_DEV_OPEN': str(binder), 'WPT_DEV_EXTRACT_SOURCE': str(source),
                'WPT_DEV_EXTRACT_SAVE': str(output)
            }) as page:
                check_section(page, source, binder, output, touch)
    print(f'PASS extract pages desktop/touch/ordered preview/stale source; screenshots {SHOTS}')


if __name__ == '__main__':
    main()
