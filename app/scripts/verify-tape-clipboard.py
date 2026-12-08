"""Use real tape buttons with a renderer-scoped fake clipboard, never the OS clipboard."""

from pathlib import Path
import json
import re
import subprocess
import sys

from lib.hidden_cdp import hidden_electron


APP = Path(__file__).resolve().parents[1]
ENGINE = APP.parent / "engine"
BINDER = Path(sys.argv[1]).resolve()
MANUAL_ID, FOOT_ID, ROUND_ID = sys.argv[2:5]


def saved_session():
    result = subprocess.run(
        [str(ENGINE / ".venv" / "bin" / "python"), "-m", "workpaper_engine.cli"],
        input=json.dumps({"cmd": "open_binder", "path": str(BINDER)}), text=True,
        capture_output=True, cwd=ENGINE, timeout=30,
    )
    if result.returncode:
        raise AssertionError(result.stderr or result.stdout)
    return json.loads(result.stdout)["binder"]["session"]


def assert_exception(session):
    exception = session["footingExceptions"][0]
    tape = next(t for t in session["tapes"] if t["id"] == FOOT_ID)
    if tape["footing"]["expectedCents"] != 75000 or not exception["followUps"]:
        raise AssertionError("The $250 exception or follow-up was lost")
    if [row["value"] for row in tape["entries"]] != [600, 400]:
        raise AssertionError("The exception tape changed")


def save(page):
    page.locator(".savemenu .sm-main").click()
    page.locator(".statusbar > span").first.filter(has_text=re.compile(r"^Saved ")).wait_for(timeout=30000)


def copy_status(keypad):
    return keypad.locator(".kp-copy").get_by_role("status")


with hidden_electron(APP, BINDER, BINDER.parent / "userdata") as page:
    # Querying permissions never reads or writes the actual clipboard. The
    # native main-process gate must allow only sanitized writes for this frame.
    permissions = page.evaluate("""async () => ({
      write: (await navigator.permissions.query({name: 'clipboard-write'})).state,
      read: (await navigator.permissions.query({name: 'clipboard-read'})).state,
      api: typeof navigator.clipboard?.writeText
    })""")
    if permissions != {"write": "granted", "read": "denied", "api": "function"}:
        raise AssertionError(f"Native clipboard permission gate is wrong: {permissions!r}")
    page.get_by_role("group", name="Calculator tape, total 11.00").click()
    keypad = page.locator(".keypad")
    keypad.wait_for()
    # Change an unlocked tape through its real amount/operator controls.
    operators = keypad.locator(".kp-row:not(.kp-head):not(.kp-total) .kp-op")
    operators.nth(1).click()
    operators.nth(1).click()  # + -> ×
    for _ in range(3):
        operators.nth(2).click()  # + -> ÷
    amount = keypad.locator(".kp-row:not(.kp-head):not(.kp-total) .kp-amt-input").nth(3)
    amount.click()
    # AmountCell selects on the next frame after focus. Wait for that normal
    # input setup before replacing the draft, as a person does when typing.
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(resolve))")
    amount.fill("-0.5")
    if amount.input_value() != "-0.5":
        raise AssertionError(f"Amount draft was not entered: {amount.input_value()}")
    amount.press("Tab")
    shown_total = keypad.locator(".kp-res-total").inner_text()
    if shown_total != "7.17":
        raise AssertionError(f"Mixed tape total {shown_total}: ops={operators.all_inner_texts()}, amount={amount.input_value()}")
    save(page)
    before_copy = saved_session()
    manual = next(t for t in before_copy["tapes"] if t["id"] == MANUAL_ID)
    if [(row["op"], row["value"]) for row in manual["entries"]] != [
        ('+', 10), ('×', 2), ('÷', 3), ('-', -0.5)
    ]:
        raise AssertionError("Mixed operators or signed amount did not persist")
    assert_exception(before_copy)

    # Override clipboard in this one synthetic renderer. Never ask the OS for
    # clipboard contents or grant it permission in the browser context.
    page.evaluate("""() => {
      const state = { deny: true, writes: [], hold: false, pending: [] };
      Object.defineProperty(navigator, 'clipboard', { configurable: true, value: {
        writeText: (value) => {
          if (state.hold) return new Promise((resolve, reject) => state.pending.push({value, resolve, reject}));
          if (state.deny) throw new DOMException('Denied by test', 'NotAllowedError');
          state.writes.push(value);
          return Promise.resolve();
        }
      }});
      window.__tapeClipboardTest = state;
    }""")
    rows_button = keypad.get_by_role("button", name="Copy rows")
    rows_button.focus()
    rows_button.press("Enter")
    fallback = keypad.get_by_label("Text to copy")
    fallback.wait_for()
    expected_rows = ('Operation\tAmount\tRunning result\n'
                     'Add\t10\t10.00\nMultiply\t2\t20.00\nDivide\t3\t6.67\n'
                     'Subtract\t-0.5\t7.17\nTotal\t\t7.17')
    if fallback.input_value() != expected_rows:
        raise AssertionError(f"Wrong selectable fallback: {fallback.input_value()!r}")
    if page.evaluate("() => window.__tapeClipboardTest.writes.length") != 0:
        raise AssertionError("Denied write reached fake clipboard")
    if not copy_status(keypad).get_by_text("Clipboard access was denied", exact=False).is_visible():
        raise AssertionError("Clipboard failure was not announced")
    # A denied fallback must disappear as soon as a line changes, even when
    # this is still the same tape. A late rejected promise must not restore it.
    amount.click()
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(resolve))")
    amount.fill("-0.6")
    amount.press("Tab")
    if fallback.count() or copy_status(keypad).inner_text():
        raise AssertionError("Old selectable text survived an amount edit")
    page.evaluate("() => { const s = window.__tapeClipboardTest; s.hold = true }")
    rows_button.click()
    page.wait_for_function("window.__tapeClipboardTest.pending.length === 1")
    amount.click()
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(resolve))")
    amount.fill("-0.5")
    amount.press("Tab")
    page.evaluate("""() => {
      const s = window.__tapeClipboardTest;
      s.pending.shift().reject(new DOMException('Late denial', 'NotAllowedError'));
      s.hold = false;
    }""")
    page.wait_for_timeout(50)
    if fallback.count() or copy_status(keypad).inner_text():
        raise AssertionError("A stale asynchronous denial restored old copy text")
    # Even if the user reverts to the identical payload, a completion from
    # before those edits must not reappear as a current copy announcement.
    page.evaluate("() => { window.__tapeClipboardTest.hold = true }")
    rows_button.click()
    page.wait_for_function("window.__tapeClipboardTest.pending.length === 1")
    for changed in ("-0.6", "-0.5"):
        amount.click()
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(resolve))")
        amount.fill(changed)
        amount.press("Tab")
    page.evaluate("""() => {
      const s = window.__tapeClipboardTest;
      s.pending.shift().resolve();
      s.hold = false;
    }""")
    page.wait_for_timeout(50)
    if fallback.count() or copy_status(keypad).inner_text():
        raise AssertionError("A completion replayed after edit and revert")
    save(page)
    before_copy = saved_session()
    page.evaluate("() => { window.__tapeClipboardTest.deny = false }")
    rows_button.click()  # visible retry control
    copy_status(keypad).get_by_text("Rows copied.").wait_for()
    if fallback.count():
        raise AssertionError("Fallback remained after successful retry")
    total_button = keypad.get_by_role("button", name="Copy total")
    total_button.focus()
    total_button.press("Space")
    copy_status(keypad).get_by_text("Total copied.").wait_for()
    writes = page.evaluate("() => window.__tapeClipboardTest.writes")
    if writes != [expected_rows, "7.17"]:
        raise AssertionError(f"Fake clipboard got unexpected writes: {writes!r}")

    # A delayed success from tape A must not announce a copy on tape B.
    page.evaluate("() => { window.__tapeClipboardTest.hold = true }")
    total_button.click()
    page.wait_for_function("window.__tapeClipboardTest.pending.length === 1")

    keypad.locator(".kp-close").click()
    page.get_by_role("group", name="Calculator tape, total 1,000.00").click()
    keypad = page.locator(".keypad")
    page.evaluate("""() => {
      const s = window.__tapeClipboardTest;
      s.pending.shift().resolve();
      s.hold = false;
    }""")
    page.wait_for_timeout(50)
    if copy_status(keypad).inner_text():
        raise AssertionError("A stale asynchronous success announced on another tape")
    context = keypad.locator("#kp-copy-context").inner_text()
    if "Stated 750.00" not in context or "variance +250.00" not in context or "Open review item" not in context:
        raise AssertionError(f"Copy buttons omit footing context: {context!r}")
    if keypad.get_by_role("button", name="Copy total").get_attribute("aria-describedby") != "kp-copy-context":
        raise AssertionError("Footing context is not associated with Copy total")
    keypad.get_by_role("button", name="Copy rows").click()
    copy_status(keypad).get_by_text("Rows copied.").wait_for()
    linked_rows = page.evaluate("() => window.__tapeClipboardTest.writes.at(-1)")
    if linked_rows != 'Operation\tAmount\tRunning result\nAdd\t600\t600.00\nAdd\t400\t1000.00\nTotal\t\t1000.00':
        raise AssertionError(f"Linked tape copied unexpected text: {linked_rows!r}")
    keypad.get_by_role("button", name="Copy total").click()
    copy_status(keypad).get_by_text("Total copied.").wait_for()
    if page.evaluate("() => window.__tapeClipboardTest.writes.at(-1)") != "1000.00":
        raise AssertionError("Footed total copy contained nonnumeric context")
    keypad.locator(".kp-close").click()
    page.get_by_role("group", name="Calculator tape, total 3.68").click()
    keypad = page.locator(".keypad")
    if keypad.locator(".kp-row:not(.kp-head):not(.kp-total) .kp-res").all_inner_texts() != ["1.00", "3.68"]:
        raise AssertionError("Half-cent renderer chain diverged from MCP")
    keypad.get_by_role("button", name="Copy rows").click()
    copy_status(keypad).get_by_text("Rows copied.").wait_for()
    half_cent_rows = "Operation\tAmount\tRunning result\nAdd\t1.005\t1.00\nAdd\t2.675\t3.68\nTotal\t\t3.68"
    if page.evaluate("() => window.__tapeClipboardTest.writes.at(-1)") != half_cent_rows:
        raise AssertionError("Half-cent TSV diverged from renderer")

    # Keyboard handoff from a selected card (not the first/last) to the real
    # Copy rows button. Focus only: nothing is written until Enter on that button.
    cards = page.locator(".tapelayer > .tape")
    if cards.count() != 3:
        raise AssertionError("Expected three tape cards")
    middle = cards.nth(1)
    middle.focus()
    total = middle.get_attribute("aria-label")
    keypad = page.locator(".keypad")
    keypad.wait_for()
    writes_before = page.evaluate("() => window.__tapeClipboardTest.writes.length")
    for _ in range(6):
        if page.evaluate("() => document.activeElement?.textContent") == "Go to Copy rows":
            break
        page.keyboard.press("Tab")
    if page.evaluate("() => document.activeElement?.textContent") != "Go to Copy rows":
        raise AssertionError("Go to Copy rows was not reachable by Tab from the selected card")
    page.keyboard.press("Enter")
    if page.evaluate("() => document.activeElement?.hasAttribute('data-tape-copy-rows')") is not True:
        raise AssertionError("Handoff did not focus the real Copy rows button")
    if page.evaluate("() => window.__tapeClipboardTest.writes.length") != writes_before or copy_status(keypad).inner_text():
        raise AssertionError("Focus handoff copied")
    if page.locator(".tapelayer > .tape.is-active").get_attribute("aria-label") != total:
        raise AssertionError("Handoff changed the selected tape")
    page.keyboard.press("Space")
    copy_status(keypad).get_by_text("Rows copied.").wait_for()
    if page.evaluate("() => window.__tapeClipboardTest.writes.length") != writes_before + 1:
        raise AssertionError("Explicit keyboard activation did not copy exactly once")
    if "Operation\tAmount\tRunning result" not in page.evaluate("() => window.__tapeClipboardTest.writes.at(-1)"):
        raise AssertionError("Keyboard copy produced unexpected text")
    for secret in ("Private", "/internal/client/path", "pg_", "tp_", "fx_"):
        if secret in linked_rows or secret in expected_rows:
            raise AssertionError(f"Private context leaked: {secret}")

    save(page)
    after_copy = saved_session()
    if after_copy != before_copy:
        raise AssertionError("Copying mutated the binder or exception")
    assert_exception(after_copy)

print("PASS real tape copy buttons, keyboard, denied fallback, retry and $250 exception")
