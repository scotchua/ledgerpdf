"""Hidden desktop/touch acceptance for adding exact Find hits to an editable tape.

Run under spike/check_background_verification.py after port 5173 is released.
The fixture uses only synthetic receipts and is regenerated in a private folder.
"""

from hashlib import sha256
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import sys

from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
PYTHON = REPO / 'engine/.venv/bin/python'


def digest(file):
    return sha256(Path(file).read_bytes()).hexdigest()


def saved_session(file):
    command = {'cmd': 'open_binder', 'path': str(file)}
    result = subprocess.run([str(PYTHON), '-m', 'workpaper_engine.cli'],
                            input=json.dumps(command), text=True, capture_output=True,
                            cwd=REPO / 'engine', timeout=30, check=True)
    payload = json.loads(result.stdout)
    assert payload['ok'] and payload['binder']['found'] and payload['binder']['payload_intact'], payload
    return payload['binder']['session']


def reviewed_fixture():
    build = subprocess.run(['npm', 'run', 'build:mcp'], cwd=APP, text=True,
                           capture_output=True, timeout=60)
    assert build.returncode == 0, build.stdout + build.stderr
    generated = subprocess.run(['node', 'scripts/verify-evidence-tapes.mjs'], cwd=APP,
        env={**os.environ, 'WPT_KEEP_EVIDENCE_FIXTURE': '1'}, text=True,
        capture_output=True, timeout=180)
    assert generated.returncode == 0, generated.stdout + generated.stderr
    match = re.search(r'^Synthetic binder directory: (.+)$', generated.stdout, re.MULTILINE)
    assert match, generated.stdout
    directory = Path(match.group(1)).resolve()
    binder = directory / 'editable.pdf'
    assert binder.is_file()
    return binder, directory


def make_extra_sources(root):
    negative = root / 'negative-adjustment.pdf'
    scan = root / 'scanned-receipt.png'
    code = '''
from reportlab.pdfgen.canvas import Canvas
import pypdfium2 as pdfium
from pathlib import Path
import sys
negative, scan = map(Path, sys.argv[1:])
c = Canvas(str(negative), pagesize=(612,792))
c.setFont('Helvetica',16)
c.drawString(64,590,'Adjustment')
c.drawRightString(475,590,'(125.00)')
c.save()
seed = scan.with_suffix('.seed.pdf')
c = Canvas(str(seed), pagesize=(612,792))
c.setFont('Helvetica-Bold',30)
c.drawString(80,620,'SCANNED RECEIPT')
c.setFont('Helvetica',32)
c.drawString(310,520,'4827.63')
c.save()
with pdfium.PdfDocument(seed) as document:
    document[0].render(scale=2.5).to_pil().convert('RGB').save(scan)
seed.unlink()
'''
    made = subprocess.run([str(PYTHON), '-c', code, str(negative), str(scan)],
                          cwd=REPO / 'engine', text=True, capture_output=True, timeout=30)
    assert made.returncode == 0, made.stdout + made.stderr
    return negative, scan


def prepare_binder(original, output, january_page_id, negative, scan):
    # Use the public MCP path to add an ordinary, unlocked tape to the already
    # reviewed binder. The original Receipts footing and $250 remain intact.
    script = '''
import assert from 'node:assert/strict'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './scripts/lib/isolated-agent-access.mjs'
const [original, output, pageId, negative, scan] = process.argv.slice(1)
const access = isolatedAgentAccess(output + '.agent', [path.dirname(original), path.dirname(output)])
const client = new Client({ name: 'find-to-tape-fixture', version: '1.0.0' })
try {
  await client.connect(new StdioClientTransport({ command: process.execPath,
    args: [path.resolve('out/mcp-server.cjs')],
    env: { ...process.env, ...access.env, WPT_NO_LIVE: '1' } }))
  const call = async (name, args = {}) => {
    const response = await client.callTool({ name, arguments: args })
    const body = (response.content ?? []).map((part) => part.text ?? '').join('\\n')
    assert(!response.isError, `${name}: ${body}`)
  }
  await call('binder_open', { path: original })
  await call('binder_add_tape', { pageId, nx: .19, ny: .27,
    entries: [10000], title: 'Search selections' })
  await call('binder_add_pdfs', { paths: [negative, scan] })
  await call('binder_save', { path: output })
} finally { await client.close() }
'''
    made = subprocess.run(['node', '--input-type=module', '-e', script, str(original),
                           str(output), january_page_id, str(negative), str(scan)],
                          cwd=APP, text=True, capture_output=True, timeout=180)
    assert made.returncode == 0, made.stdout + made.stderr


def tape(session, title):
    matches = [item for item in session.get('tapes', []) if item.get('title') == title]
    assert len(matches) == 1, (title, session.get('tapes'))
    return matches[0]


def select_hit(page, query_text, row_text):
    panel = page.locator('.binder-find-panel')
    query = panel.locator('input[aria-label="Find in binder"]')
    query.fill(query_text)
    hit = panel.locator('.binder-find-result').filter(has_text=row_text)
    hit.wait_for(timeout=30000)
    assert hit.count() == 1, hit.all_inner_texts()
    hit.click()
    page.wait_for_function('''label => {
      const active = document.querySelector('.binder-find-result[aria-current="true"]')
      return active?.textContent?.includes(label) && !!document.querySelector('.binder-find-highlight')
    }''', arg=row_text)
    assert 'Native text' in hit.inner_text(), hit.inner_text()
    return panel, hit


def add_selected(page, panel, tape_id, expected_message):
    destination = panel.get_by_role('combobox', name='Destination tape')
    options = destination.locator('option').all_inner_texts()
    assert any('Search selections' in option for option in options), options
    assert not any('Receipts' in option for option in options), 'locked footing tape was offered as a destination'
    destination.select_option(tape_id)
    add = panel.get_by_role('button', name='Add to tape')
    assert add.is_enabled(), 'native selected figure did not enable Add to tape'
    add.click()
    confirmation = panel.get_by_role('status').filter(has_text=expected_message)
    confirmation.wait_for(timeout=10000)
    assert panel.is_visible(), 'Find closed after adding one tape line'
    return confirmation.inner_text()


def tap_locator(page, target):
    target.scroll_into_view_if_needed()
    box = target.bounding_box()
    assert box, 'touch target has no bounding box'
    x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
    cdp = page.context.new_cdp_session(page)
    try:
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart',
            'touchPoints': [{'x': x, 'y': y, 'id': 1}]})
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    finally:
        cdp.detach()


def check_native(page, tape_id):
    page.wait_for_function("() => { const s=document.querySelector('.statusbar')?.textContent || ''; return s.includes('find-to-tape.pdf') && !s.includes('unsaved changes') && document.querySelectorAll('.page-slot').length === 6; }", timeout=30000)
    page.locator('.binder-find-trigger').click()
    panel, february = select_hit(page, '8,175.00', 'February receipt')
    assert 'Prior-year comparative' not in february.inner_text()
    message = add_selected(page, panel, tape_id, '8,175.00')
    assert 'Search selections' in message, message
    # A repeat click on the same exact source occurrence must not append again.
    add = panel.get_by_role('button', name='Add to tape')
    if add.is_enabled():
        add.click()
        panel.get_by_role('status').filter(has_text='already on the selected tape').wait_for(timeout=10000)

    panel, negative = select_hit(page, '125.00', 'Adjustment')
    assert '(125.00)' in negative.inner_text(), negative.inner_text()
    message = add_selected(page, panel, tape_id, '125.00')
    assert 'Search selections' in message, message

    # Phrase hits have no single native amount and may never add a tape line.
    panel.locator('input[aria-label="Find in binder"]').fill('February receipt')
    phrase = panel.locator('.binder-find-result').filter(has_text='February receipt')
    phrase.wait_for(timeout=30000)
    phrase.click()
    action = panel.get_by_role('button', name='Add to tape')
    assert action.count() == 0 or not action.is_enabled(), 'phrase hit offered Add to tape'

    # The saved scan is still OCR only; selecting it must remain read-only even
    # while an editable destination tape exists in the same binder.
    panel.locator('input[aria-label="Include OCR"]').check()
    panel.locator('input[aria-label="Find in binder"]').fill('4827.63')
    ocr = panel.locator('.binder-find-result').filter(has_text='4827.63')
    ocr.wait_for(timeout=30000)
    assert 'OCR' in ocr.inner_text(), ocr.inner_text()
    ocr.click()
    assert action.count() == 0 or not action.is_enabled(), 'OCR hit offered Add to tape'
    panel.locator('.binder-find-close').click()
    panel.wait_for(state='hidden')
    page.keyboard.press('ControlOrMeta+s')
    page.wait_for_function("() => { const s=document.querySelector('.statusbar')?.textContent || ''; return s.includes('saved') && !s.includes('unsaved changes'); }", timeout=30000)


def check_reopen(page, total):
    page.wait_for_function("() => document.querySelector('.statusbar')?.textContent?.includes('saved')", timeout=30000)
    page.locator('.pagenum').fill('1')
    page.locator('.tape').filter(has_text='Search selections').wait_for(timeout=30000)
    card = page.locator('.tape').filter(has_text='Search selections')
    assert card.count() == 1
    assert total in card.inner_text(), card.inner_text()
    page.locator('.review-count').click()
    drawer = page.locator('.review-drawer')
    drawer.wait_for()
    assert '250.00' in drawer.locator('.footing-exception').inner_text()
    drawer.locator('.review-close').click()


def check_touch_add(page, tape_id):
    cdp = page.context.new_cdp_session(page)
    try:
        page.set_viewport_size({'width': 768, 'height': 1024})
        cdp.send('Emulation.setDeviceMetricsOverride', {
            'width': 768, 'height': 1024, 'deviceScaleFactor': 1, 'mobile': False})
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
        cdp.send('Emulation.setEmulatedMedia', {'features': [
            {'name': 'pointer', 'value': 'coarse'}, {'name': 'hover', 'value': 'none'}]})
        assert page.evaluate("matchMedia('(pointer: coarse)').matches")
        trigger = page.locator('.touch-find-trigger')
        trigger.wait_for()
        assert trigger.is_visible() and trigger.bounding_box()['height'] >= 44
        tap_locator(page, trigger)
        panel = page.locator('.binder-find-panel')
        panel.wait_for()
        bounds = panel.bounding_box()
        assert bounds and bounds['x'] >= 0 and bounds['y'] >= 0 and \
            bounds['x'] + bounds['width'] <= 770 and bounds['y'] + bounds['height'] <= 1026, bounds
        panel.locator('input[aria-label="Find in binder"]').fill('4,375.00')
        result = panel.locator('.binder-find-result').filter(has_text='March receipt')
        result.wait_for(timeout=30000)
        assert result.bounding_box()['height'] >= 44
        tap_locator(page, result)
        page.wait_for_function("() => document.querySelector('.binder-find-result[aria-current=\"true\"]')?.textContent?.includes('March receipt')")
        destination = panel.get_by_role('combobox', name='Destination tape')
        destination.select_option(tape_id)
        action = panel.get_by_role('button', name='Add to tape')
        assert action.is_enabled() and action.bounding_box()['height'] >= 44
        tap_locator(page, action)
        panel.get_by_role('status').filter(has_text='Added 4,375.00 to Search selections').wait_for(timeout=10000)
        assert panel.is_visible(), 'touch Add to tape closed Find'
        tap_locator(page, panel.locator('.binder-find-close'))
        panel.wait_for(state='hidden')
        page.keyboard.press('ControlOrMeta+s')
        page.wait_for_function("() => { const s=document.querySelector('.statusbar')?.textContent || ''; return s.includes('saved') && !s.includes('unsaved changes'); }", timeout=30000)
    finally:
        cdp.detach()


def main():
    original, generated_dir = reviewed_fixture()
    original_hash = digest(original)
    original_session = saved_session(original)
    january_page = original_session['pages'][0]['id']
    locked_before = next(item for item in original_session['tapes'] if item.get('title') == 'Receipts')
    exceptions_before = original_session['footingExceptions']
    try:
        with hidden_test_directory('ledgerpdf-find-to-tape-') as directory:
            root = Path(directory)
            negative, scan = make_extra_sources(root)
            source_hashes = {file: digest(file) for file in (negative, scan)}
            binder = root / 'find-to-tape.pdf'
            prepare_binder(original, binder, january_page, negative, scan)
            before = saved_session(binder)
            selected = tape(before, 'Search selections')
            assert len(selected['entries']) == 1 and selected['entries'][0]['value'] == 10000
            assert before['footingExceptions'] == exceptions_before
            with hidden_electron(APP, binder, root / 'first-profile') as page:
                check_native(page, selected['id'])
            after = saved_session(binder)
            entries = tape(after, 'Search selections')['entries']
            assert len(entries) == 3, entries
            assert [(row['op'], row['value']) for row in entries] == [('+', 10000), ('+', 8175), ('-', 125)], entries
            assert entries[0].get('addedBy') == 'agent', 'the line the agent created lost its label'
            assert all('addedBy' not in row for row in entries[1:]), 'human Find actions acquired agent attribution'
            assert 'February receipt' in entries[1]['source']['context'], entries[1]
            assert 'Prior-year comparative' not in entries[1]['source']['context']
            assert entries[1]['source']['text'] == '8,175.00'
            assert 'Adjustment' in entries[2]['source']['context'], entries[2]
            assert entries[2]['source']['text'] == '(125.00)'
            assert after['footingExceptions'] == exceptions_before
            assert next(item for item in after['tapes'] if item.get('title') == 'Receipts') == locked_before
            assert {file: digest(file) for file in source_hashes} == source_hashes
            with hidden_electron(APP, binder, root / 'reopen-profile') as page:
                check_reopen(page, '18,050.00')
                check_touch_add(page, selected['id'])
            after_touch = saved_session(binder)
            entries_touch = tape(after_touch, 'Search selections')['entries']
            assert len(entries_touch) == 4, entries_touch
            assert (entries_touch[3]['op'], entries_touch[3]['value']) == ('+', 4375)
            assert entries_touch[0].get('addedBy') == 'agent', 'the line the agent created lost its label'
            assert all('addedBy' not in row for row in entries_touch[1:]), 'human touch action acquired agent attribution'
            assert 'March receipt' in entries_touch[3]['source']['context']
            assert after_touch['footingExceptions'] == exceptions_before
            with hidden_electron(APP, binder, root / 'touch-reopen-profile') as page:
                check_reopen(page, '22,425.00')
    finally:
        assert digest(original) == original_hash, 'synthetic reviewed fixture changed'
        shutil.rmtree(generated_dir, ignore_errors=True)
    print('PASS hidden Find to tape: exact duplicate, positive/negative rows, no repeat, OCR/phrase read-only, touch add, saved reopens, $250 preserved')


if __name__ == '__main__':
    main()
