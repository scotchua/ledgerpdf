"""Opt-in hidden Electron check for linked tape evidence at high zoom.

Run from the repository root through spike/check_background_verification.py.
Uses only the synthetic workpaper-review-demo.pdf binder.
"""
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from lib.hidden_cdp import hidden_electron


APP = Path(__file__).resolve().parents[1]
DEMO = APP.parent / "spike/out/workpaper-review-demo.pdf"


def centered_in_view(page, selector):
    return page.evaluate("""selector => {
      const node = document.querySelector(selector);
      const scroller = document.querySelector('.sheet-scroll');
      if (!node || !scroller) return false;
      const box = node.getBoundingClientRect();
      const view = scroller.getBoundingClientRect();
      const x = (box.left + box.right) / 2;
      const y = (box.top + box.bottom) / 2;
      return x >= view.left + 2 && x <= view.right - 2 &&
        y >= view.top + 2 && y <= view.bottom - 2;
    }""", selector)


def wait_until_centered(page, selector):
    page.wait_for_function("""selector => {
      const node = document.querySelector(selector);
      const scroller = document.querySelector('.sheet-scroll');
      if (!node || !scroller) return false;
      const box = node.getBoundingClientRect();
      const view = scroller.getBoundingClientRect();
      return (box.left + box.right) / 2 >= view.left + 2 &&
        (box.left + box.right) / 2 <= view.right - 2 &&
        (box.top + box.bottom) / 2 >= view.top + 2 &&
        (box.top + box.bottom) / 2 <= view.bottom - 2;
    }""", arg=selector, timeout=10000)


def check(page):
    page.wait_for_function("""() => {
      const text = document.querySelector('.statusbar .muted')?.textContent || '';
      return text.includes('evidence-navigation.pdf') && text.includes(' · saved');
    }""", timeout=30000)
    initial_status = page.locator('.statusbar .muted').inner_text()
    page.locator('.pagenum').fill('4')
    page.wait_for_function("() => document.querySelector('.pagenum')?.value === '4'")
    tape = page.locator('.page-slot[data-page-id="pg_2"] .tape')
    tape.wait_for(timeout=10000)
    tape.click(position={"x": 10, "y": 10})
    keypad = page.locator('.keypad')
    keypad.wait_for()
    for _ in range(11):
        page.locator('.zoom button[title^="Zoom in"]').click()
    assert page.locator('.zoom-pct').inner_text() == '800%'

    february = keypad.locator('.kp-source-button').nth(1)
    scroller = page.locator('.sheet-scroll')
    scroller.evaluate('element => element.scrollLeft = 0')
    february.click()
    highlight = page.locator('.page-slot[data-page-id="pg_6"] .source-highlight')
    highlight.wait_for(timeout=10000)
    page.wait_for_function("() => document.querySelector('.pagenum')?.value === '2'")
    assert centered_in_view(page, '.page-slot[data-page-id="pg_6"] .source-highlight'), \
        'rotated February evidence is outside the high-zoom viewport'
    assert highlight.evaluate("""node => {
      const left = parseFloat(node.style.left) / 100;
      const top = parseFloat(node.style.top) / 100;
      return Math.abs(left - 0.67463) < 0.0001 && Math.abs(top - 0.70063) < 0.0001;
    }"""), 'highlight does not identify the exact rotated figure'

    # Repeating the same linked-row click must create a fresh landing request.
    scroller.evaluate('element => { element.scrollLeft = 0; element.scrollTop -= 350; }')
    february.click()
    wait_until_centered(page, '.page-slot[data-page-id="pg_6"] .source-highlight')
    assert centered_in_view(page, '.page-slot[data-page-id="pg_6"] .source-highlight')
    scroller.evaluate('element => element.scrollLeft = 0')
    page.wait_for_timeout(120)
    assert scroller.evaluate('element => element.scrollLeft') == 0
    page.locator('.zoom button[title^="Zoom out"]').click()
    page.wait_for_timeout(120)
    assert scroller.evaluate('element => element.scrollLeft') < 100, 'zoom replayed an old source jump'

    # Enter on the linked keypad control retains its native activation.
    february.focus()
    february.press('Enter')
    wait_until_centered(page, '.page-slot[data-page-id="pg_6"] .source-highlight')
    assert centered_in_view(page, '.page-slot[data-page-id="pg_6"] .source-highlight')
    keypad.get_by_role('button', name='Back to tape').click()
    page.wait_for_function("() => document.querySelector('.pagenum')?.value === '4'")
    assert page.locator('.source-highlight').count() == 0
    wait_until_centered(page, '.page-slot[data-page-id="pg_2"] .tape')
    assert centered_in_view(page, '.page-slot[data-page-id="pg_2"] .tape'), \
        'Back to tape did not restore horizontal and vertical tape context'
    assert page.locator('.statusbar .muted').inner_text() == initial_status


def check_same_page(page):
    page.wait_for_function("""() => {
      const text = document.querySelector('.statusbar .muted')?.textContent || '';
      return text.includes('same-page-evidence.pdf') && text.includes(' · saved');
    }""", timeout=30000)
    saved_status = page.locator('.statusbar .muted').inner_text()
    tape = page.locator('.tape')
    tape.click(position={"x": 10, "y": 10})
    keypad = page.locator('.keypad')
    keypad.wait_for()
    for _ in range(11):
        page.locator('.zoom button[title^="Zoom in"]').click()
    assert page.locator('.zoom-pct').inner_text() == '800%'
    rows = keypad.locator('.kp-source-button')
    assert rows.count() == 2
    scroller = page.locator('.sheet-scroll')
    rows.nth(0).click()
    wait_until_centered(page, '.source-highlight')
    first_top = page.locator('.source-highlight').evaluate('node => parseFloat(node.style.top)')
    scroller.evaluate('element => { element.scrollLeft = element.scrollWidth; element.scrollTop += 300; }')
    rows.nth(1).click()
    wait_until_centered(page, '.source-highlight')
    second_top = page.locator('.source-highlight').evaluate('node => parseFloat(node.style.top)')
    assert abs(first_top - second_top) > 0.05, (first_top, second_top)
    rows.nth(0).click()
    page.wait_for_function('top => Math.abs(parseFloat(document.querySelector(".source-highlight")?.style.top) - top) < .001',
                           arg=first_top)
    wait_until_centered(page, '.source-highlight')

    # Selecting an existing mark on the same page dismisses the highlight.
    # The only horizontal landing should be the mark, not an unsolicited tape
    # recenter hidden between the two effects.
    scroller.evaluate("""element => {
      window.evidenceScrolls = [];
      const original = element.scrollTo.bind(element);
      element.scrollTo = options => {
        window.evidenceScrolls.push(options);
        return original(options);
      };
    }""")
    page.locator('.legendmenu > button').click()
    page.locator('.mark-navigator-toggle').click()
    navigator = page.locator('.mark-navigator')
    navigator.locator('select').select_option('NAV')
    navigator.locator('.mark-navigator-results button').click()
    assert page.locator('.source-highlight').count() == 0
    wait_until_centered(page, '.mark.is-selected')
    lefts = page.evaluate('() => window.evidenceScrolls.filter(item => item.left !== undefined).map(item => item.left)')
    assert lefts and all(left > 2000 for left in lefts), f'other clear recentered tape: {lefts}'

    # A new View command still lands, and only Back requests tape restoration.
    rows.nth(0).click()
    wait_until_centered(page, '.source-highlight')
    scroller.evaluate('element => { element.scrollLeft = 0; element.scrollTop = 0; }')
    page.locator('.zoom button[title^="Zoom out"]').click()
    page.wait_for_timeout(150)
    assert scroller.evaluate('element => element.scrollLeft') < 100
    assert scroller.evaluate('element => element.scrollTop') < 100
    rows.nth(0).click()
    wait_until_centered(page, '.source-highlight')
    keypad.get_by_role('button', name='Back to tape').click()
    wait_until_centered(page, '.tape')
    assert page.locator('.source-highlight').count() == 0
    assert page.locator('.statusbar .muted').inner_text() == saved_status


if __name__ == '__main__':
    with TemporaryDirectory(prefix='ledgerpdf-evidence-nav-') as directory:
        output = Path(directory)
        binder = output / 'evidence-navigation.pdf'
        shutil.copyfile(DEMO, binder)
        before = sha256(binder.read_bytes()).hexdigest()
        with hidden_electron(APP, binder, output / 'profile') as renderer:
            check(renderer)
        assert sha256(binder.read_bytes()).hexdigest() == before
        source = output / 'same-page-source.pdf'
        same_page = output / 'same-page-evidence.pdf'
        subprocess.run([str(APP.parent / 'engine/.venv/bin/python'), '-c', '''
import sys
from reportlab.pdfgen.canvas import Canvas
canvas = Canvas(sys.argv[1], pagesize=(612, 792))
for label, y in [('Current receipt', 590), ('Comparative receipt', 530)]:
    canvas.drawString(64, y, label)
    canvas.drawRightString(475, y, '8,175.00')
canvas.save()
''', str(source)], check=True)
        subprocess.run(['npm', 'run', 'build:mcp'], cwd=APP, check=True, capture_output=True)
        subprocess.run(['node', str(APP / 'scripts/verify-evidence-navigation-fixture.mjs'),
                        str(source), str(same_page)], cwd=APP, check=True, capture_output=True)
        same_before = sha256(same_page.read_bytes()).hexdigest()
        with hidden_electron(APP, same_page, output / 'same-page-profile') as renderer:
            check_same_page(renderer)
        assert sha256(same_page.read_bytes()).hexdigest() == same_before
    print('PASS hidden evidence navigation: rotated and duplicate rows, same-page dismissal, explicit Back, manual pan, unchanged binders')
