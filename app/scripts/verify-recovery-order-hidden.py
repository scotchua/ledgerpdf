"""Race real autosave IPC against discard, close and recovery preservation."""

from pathlib import Path
import json
import runpy
import shutil

from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
fixture = runpy.run_path(str(APP / 'scripts/verify-tape-memory-hidden.py'))


def check(root, source, session, action):
    binder = root / f'{action}.pdf'
    shutil.copyfile(source, binder)
    original = binder.read_bytes()
    recovery = root / f'.{action}.wpt-recovery.json'
    with hidden_electron(APP, binder, root / f'profile-{action}') as page:
        page.get_by_role('group', name='Calculator tape, total 11.00').wait_for()
        page.evaluate("""async ([file, snapshot, action]) => {
            const api = window.wpt
            const first = api.autosaveBinder(file, {...snapshot, calculatorMemoryCents: 1100})
            const second = api.autosaveBinder(file, {...snapshot, calculatorMemoryCents: 1190})
            await Promise.all([first, second, api[action](file)])
        }""", [str(binder), session, action])
        if action == 'releaseBinderPreservingAutosave':
            restored = json.loads(recovery.read_text())['session']
            assert restored['calculatorMemoryCents'] == 1190
            assert restored['footingExceptions'] == session['footingExceptions']
        else:
            assert not recovery.exists(), f'late autosave survived {action}'
        if action == 'discardBinderAutosave':
            await_save = '([file, snapshot]) => window.wpt.autosaveBinder(file, snapshot)'
            page.evaluate(await_save, [str(binder), session])
            assert json.loads(recovery.read_text())['session']['tapes'] == session['tapes']
        else:
            denied = page.evaluate("""async ([file, snapshot]) => {
                try { await window.wpt.autosaveBinder(file, snapshot); return 'unexpected write' }
                catch (error) { return String(error) }
            }""", [str(binder), session])
            assert 'binder is not open' in denied, denied
        assert binder.read_bytes() == original
        print('PASS', action, flush=True)


if __name__ == '__main__':
    with hidden_test_directory('wpt-autosave-order-') as root:
        source = fixture['fixture'](root)
        session = fixture['saved_session'](source)
        for action in ('discardBinderAutosave', 'releaseBinder', 'releaseBinderPreservingAutosave'):
            check(root, source, session, action)
