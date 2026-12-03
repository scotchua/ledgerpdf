"""Hidden long-binder regression for the Find highlight's position after zoom."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess

from .hidden_cdp import hidden_electron


def check_far_rotations(app: Path, root: Path):
    source = root / 'rotated-schedules.pdf'
    engine = app.parent / 'engine'
    made = subprocess.run([str(engine / '.venv/bin/python'), '-c', '''
import json, sys, pikepdf
from reportlab.pdfgen.canvas import Canvas
from workpaper_engine.text import extract_text
path = sys.argv[1]
c = Canvas(path, pagesize=(340,420))
for index in range(60):
    c.drawString(20, 380, f'Schedule {index+1}')
    if index >= 56:
        for label, y in [('Prior deposit', 280), ('Current deposit', 140)]:
            c.drawString(22, y, label)
            c.drawString(235, y, '8175.00')
    c.showPage()
c.save()
with pikepdf.open(path, allow_overwriting_input=True) as pdf:
    for i in range(4):
        pdf.pages[56+i].Rotate = i*90
    pdf.save(path)
pages = extract_text({'path': path, 'pages': list(range(56, 60))})['pages']
print(json.dumps([next(w['box'] for w in p['words'] if w['t']=='8175.00' and 'Current deposit' in w['row']) for p in pages]))
''', str(source)], cwd=engine, capture_output=True, text=True, check=True)
    boxes = json.loads(made.stdout)
    initial = sha256(source.read_bytes()).hexdigest()
    with hidden_electron(app, None, root / 'zoom-profile', {'WPT_DEV_OPEN': str(source)}) as page:
        page.locator('.pagenum').wait_for()
        page.set_viewport_size({'width': 1440, 'height': 900})
        page.keyboard.press('ControlOrMeta+f')
        query = page.locator('.binder-find-panel input[type=search]')
        query.fill('8175.00')
        rows = page.locator('.binder-find-result').filter(has_text='Current deposit')
        page.wait_for_function("() => document.querySelectorAll('.binder-find-result').length === 8")
        plus = page.locator('.zoom button[title^="Zoom in"]')
        minus = page.locator('.zoom button[title^="Zoom out"]')
        for _ in range(14):
            if '800%' in page.locator('.zoom').inner_text():
                break
            plus.click()
        assert '800%' in page.locator('.zoom').inner_text()
        assert page.locator('.pagenum').input_value() == '1'
        # Compare the actual highlight to the native printed box as well as the
        # scroll viewport. An overlay over the right word can still be offscreen.
        landed = '''({number, expected}) => {
          const node = document.querySelector('.binder-find-highlight')
          if (!node || document.querySelector('.pagenum').value !== String(number)) return false
          const x = parseFloat(node.style.left)/100, y = parseFloat(node.style.top)/100
          const w = parseFloat(node.style.width)/100, h = parseFloat(node.style.height)/100
          if (![x,y,x+w,y+h].every((v,i) => Math.abs(v-expected[i]) < .0001)) return false
          const rect = node.getBoundingClientRect(), view = document.querySelector('.sheet-scroll').getBoundingClientRect()
          const cx=(rect.left+rect.right)/2, cy=(rect.top+rect.bottom)/2
          return cx >= view.left && cx <= view.right && cy >= view.top && cy <= view.bottom
        }'''
        for i, expected in enumerate(boxes):
            rows.nth(i).click()
            page.wait_for_function(landed, arg={'number': 57+i, 'expected': expected})
        match_position = page.locator('.binder-find-nav span').inner_text()
        assert match_position == '8 of 8', match_position
        # Wait past PageView's 1200 ms programmatic-scroll guard. A later
        # two-axis user pan must leave this exact match selected and visible.
        page.wait_for_timeout(1350)
        pan = page.evaluate('''() => {
          const view = document.querySelector('.sheet-scroll')
          if (!view) throw new Error('Missing page scroller')
          const maxX = view.scrollWidth - view.clientWidth
          const maxY = view.scrollHeight - view.clientHeight
          if (maxX < 240 || maxY < 240) throw new Error('Page does not scroll in both axes at 800%')
          const left = view.scrollLeft, top = view.scrollTop
          const x = left + (maxX - left >= 160 ? 120 : -120)
          const y = top + (maxY - top >= 160 ? 120 : -120)
          view.scrollTo({ left: x, top: y, behavior: 'auto' })
          return { left, top, x, y }
        }''')
        page.wait_for_function('''target => {
          const view = document.querySelector('.sheet-scroll')
          return view && Math.abs(view.scrollLeft - target.x) <= 2 &&
            Math.abs(view.scrollTop - target.y) <= 2
        }''', arg=pan)
        assert abs(pan['x'] - pan['left']) >= 100 and abs(pan['y'] - pan['top']) >= 100, pan
        page.wait_for_timeout(250)
        assert page.locator('.pagenum').input_value() == '60', 'manual pan changed the selected page'
        assert page.locator('.binder-find-nav span').inner_text() == match_position, \
            'manual pan changed the selected match position'
        page.wait_for_function(landed, arg={'number': 60, 'expected': boxes[-1]})
        held_pan = page.evaluate('''() => {
          const view = document.querySelector('.sheet-scroll')
          return { x: view.scrollLeft, y: view.scrollTop }
        }''')
        assert abs(held_pan['x'] - pan['x']) <= 2 and abs(held_pan['y'] - pan['y']) <= 2, \
            f'manual pan was replayed: {pan!r} -> {held_pan!r}'
        minus.click()
        page.wait_for_function(landed, arg={'number': 60, 'expected': boxes[-1]})
        assert page.locator('.binder-find-nav span').inner_text() == match_position
        plus.click()
        page.wait_for_function(landed, arg={'number': 60, 'expected': boxes[-1]})
        assert page.locator('.binder-find-nav span').inner_text() == match_position
    assert sha256(source.read_bytes()).hexdigest() == initial
    print('At 800% Find jumped from page 1 to pages 57–60 and matched the correct duplicate '
          'at 0/90/180/270 degrees. The selected figure and match position survived '
          'a two-axis manual pan and two zoom changes.')
