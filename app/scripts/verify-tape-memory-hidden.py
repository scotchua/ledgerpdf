"""Hidden desktop/touch acceptance for the saved calculator memory register.

Builds a disposable synthetic binder using the existing clipboard fixture maker.
Run under spike/check_background_verification.py; no OS clipboard or visible UI.
"""

from hashlib import sha256
from pathlib import Path
import json
import os
import re
import runpy
import shutil
import subprocess
import time

from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE = REPO / 'engine'
SHOTS = REPO / 'spike/out/tape-memory'


def fixture(root):
    build = subprocess.run(['npm', 'run', 'build:mcp'], cwd=APP, text=True, capture_output=True, timeout=60)
    assert build.returncode == 0, build.stderr or build.stdout
    made = subprocess.run(['node', 'scripts/verify-tape-clipboard.mjs'], cwd=APP,
                          text=True, capture_output=True, timeout=120)
    assert made.returncode == 0, made.stderr or made.stdout
    match = re.search(r'PASS tape clipboard MCP: (.+)', made.stdout)
    assert match, made.stdout
    binder = root / 'memory-test.pdf'
    generated = Path(match.group(1).strip())
    shutil.copyfile(generated / 'editable.pdf', binder)
    shutil.copyfile(generated / 'summary.pdf', root / 'synthetic-input.pdf')
    return binder


def saved_session(binder):
    command = subprocess.run([str(ENGINE / '.venv/bin/python'), '-m', 'workpaper_engine.cli'],
        input=json.dumps({'cmd': 'open_binder', 'path': str(binder)}), text=True,
        capture_output=True, cwd=ENGINE, timeout=30)
    assert command.returncode == 0, command.stderr or command.stdout
    reply = json.loads(command.stdout)
    assert reply['ok'], reply
    return reply['binder']['session']


def button(keypad, label):
    return keypad.get_by_role('button', name=re.compile(r'^' + re.escape(label) + r'(?:\s|$)'))


def readout(keypad):
    return keypad.locator('.kp-memory-value').inner_text()


def buffer(keypad):
    return keypad.locator('.kp-display > span').last.inner_text()


def entry_count(keypad):
    return keypad.locator('.kp-row:not(.kp-head):not(.kp-total)').count()


def save(page):
    save_button = page.locator('.savemenu .sm-main')
    if save_button.is_visible():
        save_button.click()
    else:
        page.keyboard.press('ControlOrMeta+s')
    try:
        page.locator('.statusbar > span').first.filter(has_text=re.compile(r'^Saved ')).wait_for(timeout=30000)
    except Exception as error:
        status = page.locator('.statusbar > span').first.inner_text()
        raise AssertionError(f'Binder save did not complete; status: {status}') from error


def tap(cdp, target):
    target.scroll_into_view_if_needed()
    box = target.bounding_box()
    assert box and box['height'] >= 44 and box['width'] >= 44, box
    x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y, 'id': 1}]})
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})


def check_first_run(page):
    page.get_by_role('group', name='Calculator tape, total 11.00').click()
    keypad = page.locator('.keypad')
    keypad.wait_for()
    assert readout(keypad) == 'Memory empty'
    SHOTS.mkdir(parents=True, exist_ok=True)
    keypad.locator('.kp-memory').screenshot(path=str(SHOTS / 'memory-empty.png'))
    assert entry_count(keypad) == 4
    for label in ('M+', 'M−', 'MR', 'MC'):
        control = button(keypad, label)
        assert control.count() == 1 and control.get_attribute('title'), label
        assert control.bounding_box()['height'] >= 44, label
    assert button(keypad, 'MR').is_disabled()

    # Multiplication is pending; memory actions must leave it and the draft alone.
    keypad.locator('.kp-key.kp-op-key[title="×"]').click()
    page.keyboard.type('12.345')
    assert buffer(keypad) == '12.345'
    button(keypad, 'M+').click()
    assert readout(keypad) == 'Memory empty'
    assert 'no more than two decimal places' in keypad.locator('.kp-memory-feedback').inner_text()
    page.keyboard.press('Backspace')
    assert buffer(keypad) == '12.34'
    button(keypad, 'M+').click()
    assert readout(keypad) == 'Memory 12.34'
    assert buffer(keypad) == '12.34' and keypad.locator('.kp-pending').inner_text() == '×'
    assert entry_count(keypad) == 4
    button(keypad, 'M−').click()
    assert readout(keypad) == 'Memory 0.00', 'zero must differ from empty'
    keypad.locator('.kp-memory').screenshot(path=str(SHOTS / 'memory-zero.png'))
    button(keypad, 'MC').click()
    assert readout(keypad) == 'Memory empty'
    button(keypad, 'M−').click()
    assert readout(keypad) == 'Memory -12.34'
    recalled = button(keypad, 'MR')
    recalled.focus()
    recalled.press('Enter')
    assert buffer(keypad) == '-12.34' and keypad.locator('.kp-pending').inner_text() == '×'
    assert entry_count(keypad) == 4, 'MR appended a line'

    keypad.get_by_role('button', name='CE', exact=True).click()
    assert buffer(keypad) == '0'
    button(keypad, 'MC').click()
    button(keypad, 'M+').click()
    assert readout(keypad) == 'Memory 11.00', 'empty buffer did not use displayed tape total'
    assert entry_count(keypad) == 4
    keypad.locator('.kp-close').click()

    page.get_by_role('group', name='Calculator tape, total 1,000.00').click()
    keypad = page.locator('.keypad')
    assert '250.00' in keypad.locator('#kp-copy-context').inner_text()
    assert button(keypad, 'MR').is_disabled(), 'footed tape allowed recall into locked input'
    button(keypad, 'M+').click()
    assert readout(keypad) == 'Memory 1,011.00'
    page.keyboard.press('Enter')
    assert readout(keypad) == 'Memory 1,011.00', 'Enter after a pointer click added twice'
    button(keypad, 'M+').focus()
    page.keyboard.press('Enter')
    assert readout(keypad) == 'Memory 2,011.00', 'intentional keyboard activation was lost'
    button(keypad, 'M−').click()
    assert readout(keypad) == 'Memory 1,011.00'
    assert keypad.locator('.kp-review-source').count() == 2
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / 'desktop.png'))

    cdp = page.context.new_cdp_session(page)
    try:
        for width, height, name, action, expected in (
            (1024, 768, 'touch-landscape.png', 'M−', 'Memory 11.00'),
            (768, 1024, 'touch-portrait.png', 'M+', 'Memory 1,011.00'),
        ):
            page.set_viewport_size({'width': width, 'height': height})
            cdp.send('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height,
                'deviceScaleFactor': 1, 'mobile': False})
            cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
            cdp.send('Emulation.setEmulatedMedia', {'features': [
                {'name': 'pointer', 'value': 'coarse'}, {'name': 'hover', 'value': 'none'}]})
            assert page.evaluate("matchMedia('(pointer: coarse)').matches")
            for label in ('M+', 'M−', 'MR', 'MC'):
                bounds = button(keypad, label).bounding_box()
                assert bounds and bounds['height'] >= 44 and bounds['width'] >= 44, (name, label, bounds)
            tap(cdp, button(keypad, action))
            page.wait_for_function('expected => document.querySelector(".kp-memory-value")?.textContent === expected',
                                   arg=expected)
            assert keypad.locator('.kp-review-source').count() == 2
            list_box = keypad.locator('.kp-review-list').bounding_box()
            for source_row in keypad.locator('.kp-review-source').all():
                row_box = source_row.bounding_box()
                assert row_box and list_box and row_box['y'] >= list_box['y'] - 2 and \
                    row_box['y'] + row_box['height'] <= list_box['y'] + list_box['height'] + 2, \
                    (name, row_box, list_box)
            # The list box above can be taller than what a finger can see, so
            # also require both rows to sit wholly inside the keypad's visible
            # band (below the pinned title, above any pinned memory bar).
            band = page.evaluate('''() => {
              const pad = document.querySelector('.keypad').getBoundingClientRect();
              const title = document.querySelector('.kp-title').getBoundingClientRect();
              const memory = document.querySelector('.kp-memory');
              const pinned = getComputedStyle(memory).position === 'sticky';
              return {top: Math.max(pad.top, title.bottom),
                      bottom: Math.min(pad.bottom, pinned ? memory.getBoundingClientRect().top : pad.bottom),
                      left: pad.left, right: pad.right}; }''')
            for number, source_row in enumerate(keypad.locator('.kp-review-source').all()[:2], start=1):
                row_box = source_row.bounding_box()
                assert row_box['y'] >= band['top'] - 1 and row_box['y'] + row_box['height'] <= band['bottom'] + 1, \
                    (name, number, row_box, band)
                owner = source_row.evaluate('''el => { const r = el.getBoundingClientRect();
                  const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
                  return !!hit && el.contains(hit); }''')
                assert owner, (name, number, 'another control owns the center of the evidence row')
            page.screenshot(path=str(SHOTS / name))
    finally:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
        cdp.send('Emulation.setEmulatedMedia', {'features': []})
        cdp.detach()
    save(page)


def check_reopen(page):
    page.get_by_role('group', name='Calculator tape, total 11.00').click()
    keypad = page.locator('.keypad')
    assert readout(keypad) == 'Memory 1,011.00', 'saved memory did not reopen'
    assert entry_count(keypad) == 4
    button(keypad, 'MR').click()
    assert buffer(keypad) == '1011.00' and entry_count(keypad) == 4
    button(keypad, 'MC').click()
    assert readout(keypad) == 'Memory empty'
    page.keyboard.press('ControlOrMeta+z')
    assert readout(keypad) == 'Memory 1,011.00', 'undo did not restore register'
    page.keyboard.press('ControlOrMeta+Shift+z')
    assert readout(keypad) == 'Memory empty', 'redo did not clear register'
    save(page)


def check_live_memory(root, binder):
    other = root / 'incoming.pdf'
    shutil.copyfile(binder, other)
    untouched = other.read_bytes()
    incoming_memory = saved_session(other).get('calculatorMemoryCents')
    assert incoming_memory != 1190
    destination = root / 'pending-recipient.pdf'
    client = ['node', 'scripts/lib/memory-live-client.mjs']
    profile = subprocess.check_output([*client, 'profile', str(root)], cwd=APP, text=True)
    live_env = {**json.loads(profile), 'WPT_LIVE_ENDPOINT': str(root / 'memory-endpoint.json'),
                'WPT_DEV_BINDER_PICK': str(other),
                'WPT_DEV_BOOKMARK_INDEX_SAVE': str(destination), 'WPT_DEV_BOOKMARK_INDEX_SAVE_DELAY_MS': '2000',
                'WPT_DEV_LIVE': '1', 'WPT_NO_LIVE': '0', 'WPT_DEV_OPEN': str(root / 'synthetic-input.pdf')}

    def memory(args, error=False):
        command = [*client, 'memory', str(root), json.dumps(args)]
        result = subprocess.run(command, cwd=APP, env={**os.environ, **live_env},
                                text=True, capture_output=True, timeout=30)
        assert result.returncode == 0, result.stderr
        reply = json.loads(result.stdout)
        assert reply['error'] == error, reply
        return reply['text'] if error else json.loads(reply['text'])

    before = saved_session(binder)
    with hidden_electron(APP, binder, root / 'profile-live', live_env) as page:
        try:
            page.get_by_role('group', name='Calculator tape, total 11.00').click(timeout=20000)
        except Exception as error:
            raise AssertionError(page.locator('body').inner_text()[-1200:]) from error
        keypad = page.locator('.keypad')
        assert memory({}) == {'cents': None, 'decimal': None}
        button(keypad, 'M+').click()
        assert memory({}) == {'cents': 1100, 'decimal': '11.00'}
        assert 'again' in memory({'action': 'add', 'amount': '9.00', 'expected': None}, error=True)
        assert memory({'action': 'subtract', 'amount': '0.10', 'expected': '11.00'})['decimal'] == '10.90'
        page.wait_for_function('document.querySelector(".kp-memory-value")?.textContent === "Memory 10.90"')
        largest = memory({'action': 'add', 'amount': '90071992547399.01', 'expected': '10.90'})
        assert largest['cents'] == 9007199254740991
        page.wait_for_function('document.querySelector(".kp-memory-value")?.textContent === "Memory 90,071,992,547,409.91"')
        for width, height in ((1440, 900), (768, 1024)):
            page.set_viewport_size({'width': width, 'height': height})
            readable = keypad.locator('.kp-memory-value').evaluate('node => ({'
                'text: node.textContent, title: node.title, width: node.clientWidth, scroll: node.scrollWidth,'
                'height: node.clientHeight, scrollHeight: node.scrollHeight, whiteSpace: getComputedStyle(node).whiteSpace})')
            assert readable['title'] == readable['text'] and readable['whiteSpace'] == 'normal' and \
                readable['scroll'] <= readable['width'] + 1 and readable['scrollHeight'] <= readable['height'] + 1, readable
        assert memory({'action': 'subtract', 'amount': '90071992547399.01',
                       'expected': '90071992547409.91'})['decimal'] == '10.90'
        page.wait_for_function('document.querySelector(".kp-memory-value")?.textContent === "Memory 10.90"')
        page.set_viewport_size({'width': 1440, 'height': 900})
        assert entry_count(keypad) == 4
        keypad.locator('.kp-close').click()
        send = runpy.run_path(str(APP / 'scripts/verify-printable-index-hidden.py'))
        prior = binder.read_bytes()
        page.keyboard.press('ControlOrMeta+Shift+s')
        assert memory({'action': 'add', 'amount': '1.00', 'expected': '10.90'})['decimal'] == '11.90'
        page.locator('.statusbar > span').first.filter(has_text='Review it and save again').wait_for(timeout=8000)
        assert not destination.exists() and binder.read_bytes() == prior
        assert memory({'action': 'subtract', 'amount': '1.00', 'expected': '11.90'})['decimal'] == '10.90'
        print('PASS stale editable Save As refused without output', flush=True)
        dialog = send['open_preflight'](page)
        arm = dialog.get_by_role('button', name='Send anyway…')
        choose = dialog.get_by_role('button', name='Send anyway — choose file')
        arm.click()
        choose.wait_for()
        # The same exception is still open, but this is a different revision.
        assert memory({'action': 'add', 'amount': '1.00', 'expected': '10.90'})['decimal'] == '11.90'
        arm.wait_for(timeout=5000)
        assert not choose.count() and not destination.exists()
        arm.click()
        choose.click()
        dialog.wait_for(state='hidden')
        status = page.locator('.statusbar > span').first
        page.keyboard.press('ControlOrMeta+s')
        status.filter(has_text='Wait for the current').wait_for(timeout=1500)
        assert memory({'action': 'subtract', 'amount': '1.00', 'expected': '11.90'})['decimal'] == '10.90'
        status.filter(has_text='binder changed while choosing').wait_for(timeout=8000)
        assert binder.read_bytes() == prior and not destination.exists()
        send['continue_to_save'](send['open_preflight'](page))
        status.filter(has_text='Copy for sending saved').wait_for(timeout=20000)
        assert destination.read_bytes().startswith(b'%PDF') and b'WPTSession' not in destination.read_bytes()
        assert binder.read_bytes() == prior
        print('PASS fresh confirmation after live edit, stale picker refused, new recipient saved', flush=True)
        save(page)
        # Only the agent has added this source. A cancelled switch must
        # preserve its Find grant, and a completed switch must revoke it.
        from reportlab.pdfgen.canvas import Canvas
        extra = (root / 'agent-only.pdf').resolve()
        pdf = Canvas(str(extra))
        pdf.drawString(30, 300, 'Center')
        pdf.save()
        answer = json.loads(subprocess.check_output([*client, 'add', str(root),
            json.dumps({'paths': [str(extra)]})], cwd=APP, env={**os.environ, **live_env}, text=True))
        assert not answer['error'], answer
        extra_id = re.findall(r'\bpg_\d+\b', answer['text'])[-1]
        request = {'path': str(extra), 'sha256': sha256(extra.read_bytes()).hexdigest(),
                   'pages': [{'pageId': extra_id, 'index': 0, 'rotate': 0}],
                   'query': 'Center', 'ocr': False, 'limit': 10}

        def find_extra():
            return page.evaluate('request => window.wpt.findBinderBatch(request)', request)

        hits = find_extra()['hits']
        assert len(hits) == 1 and hits[0]['pageId'] == extra_id
        save(page)
        page.keyboard.press('ControlOrMeta+o')
        incoming_lock = root / '.incoming.wpt-lock'
        deadline = time.monotonic() + 5
        while not incoming_lock.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert incoming_lock.exists()
        assert memory({'action': 'add', 'amount': '1.00', 'expected': '10.90'})['decimal'] == '11.90'
        status = page.locator('.statusbar > span').first
        status.filter(has_text=re.compile('Open cancelled|Opened incoming')).wait_for(timeout=15000)
        amount = memory({})
        assert amount['cents'] == 1190, (status.inner_text(), amount)
        assert 'Open cancelled' in status.inner_text()
        assert not incoming_lock.exists() and not (root / '.incoming.wpt-working.pdf').exists()
        after_cancel = find_extra()
        assert after_cancel.get('hits') == hits, after_cancel
        assert other.read_bytes() == untouched
        save(page)
        page.keyboard.press('ControlOrMeta+o')
        status.filter(has_text='Opened incoming.pdf').wait_for(timeout=15000)
        assert memory({})['cents'] == incoming_memory
        denial = page.evaluate("""async request => {
            try { await window.wpt.findBinderBatch(request); return 'unexpected access' }
            catch (error) { return String(error) }
        }""", request)
        assert 'source was not admitted to this binder' in denial, denial
        print('PASS agent Find access survives cancellation and ends on switch', flush=True)
        assert other.read_bytes() == untouched
        print('PASS live change during Open, saved original and clean binder switch on retry', flush=True)
    saved = saved_session(binder)
    assert saved['calculatorMemoryCents'] == 1190
    assert saved['tapes'] == before['tapes'] and saved['footingExceptions'] == before['footingExceptions']


def check_editable_copy(root, binder):
    original = root / 'source-binder.pdf'
    shutil.copyfile(binder, original)
    prior = original.read_bytes()
    editable = root / 'editable.pdf'
    working = root / '.source-binder.wpt-working.pdf'
    alias = root / 'alias-to-source.pdf'
    os.link(original, alias)
    recipient = root / 'recipient.pdf'
    choices = [editable, alias, original, working, recipient]
    env = {'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(item) for item in choices])}
    with hidden_electron(APP, original, root / 'profile-as', env) as page:
        tape = page.get_by_role('group', name='Calculator tape, total 11.00')
        tape.wait_for()
        assert working.exists()
        page.keyboard.press('ControlOrMeta+Shift+s')
        page.locator('.statusbar').filter(has_text='editable.pdf · saved').wait_for(timeout=15000)
        assert original.read_bytes() == prior
        assert working.exists(), 'Save As removed the PDF still backing the active pages'
        destination = page.get_by_role('button', name='Other save destinations')
        destination.press('ArrowDown')
        page.locator('.sm-editable:focus').wait_for()
        page.keyboard.press('Enter')
        status = page.locator('.statusbar > span').first
        status.filter(has_text='belongs to an open binder').wait_for(timeout=15000)
        destination.click()
        page.get_by_text('Save As…', exact=True).click()
        status.filter(has_text='still the source').wait_for(timeout=15000)
        send = runpy.run_path(str(APP / 'scripts/verify-printable-index-hidden.py'))
        for expected in ('belongs to an open binder', 'Copy for sending saved to recipient.pdf'):
            send['continue_to_save'](send['open_preflight'](page))
            status.filter(has_text=expected).wait_for(timeout=15000)
        assert original.read_bytes() == alias.read_bytes() == prior
        assert b'WPTSession' not in recipient.read_bytes()
        tape.click()
        keypad = page.locator('.keypad')
        button(keypad, 'M+').click()
        keypad.locator('.kp-close').click()
        save(page)
        assert saved_session(editable)['calculatorMemoryCents'] == 1100
        assert original.read_bytes() == prior
        print('PASS editable Save As keeps the working PDF and subsequent Save updates only the copy', flush=True)
    assert not working.exists() and not (root / '.source-binder.wpt-lock').exists()


def check_source_destinations(root):
    source = root / 'synthetic-input.pdf'
    alias = root / 'source-alias.pdf'
    os.link(source, alias)
    prior = source.read_bytes()
    send = runpy.run_path(str(APP / 'scripts/verify-printable-index-hidden.py'))
    env = {'WPT_DEV_OPEN': str(source),
           'WPT_DEV_BINDER_SAVE_SEQUENCE': json.dumps([str(alias), str(source)])}
    with hidden_electron(APP, None, root / 'profile-source-destinations', env) as page:
        page.locator('.sm-caret:enabled').wait_for()
        send['continue_to_save'](send['open_preflight'](page))
        status = page.locator('.statusbar > span').first
        status.filter(has_text=re.compile('Copy failed|Copy for sending saved')).wait_for(timeout=15000)
        assert alias.samefile(source) and alias.read_bytes() == prior, status.inner_text()
        assert 'belongs to an open binder' in status.inner_text()
        page.keyboard.press('ControlOrMeta+Shift+s')
        status.filter(has_text='Save failed').wait_for(timeout=15000)
        assert 'belongs to an open binder' in status.inner_text()
        assert source.read_bytes() == prior
        print('PASS imported PDF and its hard link refused as save destinations', flush=True)


def main():
    with hidden_test_directory('wpt-tape-memory-') as root:
        binder = fixture(root)
        check_source_destinations(root)
        check_editable_copy(root, binder)
        other_binder = root / 'other-binder.pdf'
        shutil.copyfile(binder, other_binder)
        before = saved_session(binder)
        before_hash = sha256(binder.read_bytes()).hexdigest()
        with hidden_electron(APP, binder, root / 'profile-first') as page:
            check_first_run(page)
        first = saved_session(binder)
        assert first.get('calculatorMemoryCents') == 101100
        assert first['tapes'] == before['tapes'] and first['footingExceptions'] == before['footingExceptions']
        assert sha256(binder.read_bytes()).hexdigest() != before_hash, 'saved register did not write binder'
        with hidden_electron(APP, other_binder, root / 'profile-other') as page:
            page.get_by_role('group', name='Calculator tape, total 11.00').click()
            assert readout(page.locator('.keypad')) == 'Memory empty', 'memory leaked into a different binder'
        with hidden_electron(APP, binder, root / 'profile-reopen') as page:
            check_reopen(page)
        final = saved_session(binder)
        assert 'calculatorMemoryCents' not in final
        assert final['tapes'] == before['tapes'] and final['footingExceptions'] == before['footingExceptions']
        check_live_memory(root, other_binder)
    print(f'PASS tape memory desktop/touch/reopen/undo with $250 exception; screenshots {SHOTS}')


if __name__ == '__main__':
    main()
