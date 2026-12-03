"""Real 500-page desktop/coarse-touch thumbnail rail check under the OS background monitor."""
from pathlib import Path
from hashlib import sha256
import os
import subprocess

from lib.hidden_cdp import hidden_electron, hidden_test_directory

APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
PYTHON = REPO / 'engine/.venv/bin/python'
SHOTS = REPO / 'spike/out/windowed-thumbnails'


def fixture(path):
    code = r'''
from reportlab.pdfgen.canvas import Canvas
import pikepdf, sys, os
path=sys.argv[1]
c=Canvas(path, pagesize=(612,792), pageCompression=0)
for i in range(500):
    w,h=((612,792),(792,612),(400,1000),(1000,400))[i%4]
    c.setPageSize((w,h))
    c.setFont('Helvetica',12)
    c.drawString(30,h-40,'PAGE '+str(i+1))
    c.showPage()
c.save()
tmp=path+'.labels.pdf'
with pikepdf.open(path) as pdf:
    pdf.Root.PageLabels=pikepdf.Dictionary(Nums=pikepdf.Array([
      0,pikepdf.Dictionary(S=pikepdf.Name('/D'),P=pikepdf.String('Sheet-'),St=1)
    ]))
    pdf.save(tmp)
os.replace(tmp,path)
'''
    result = subprocess.run([str(PYTHON), '-c', code, str(path)], cwd=REPO/'engine',
                            capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stderr or result.stdout


def snapshot(page):
    return page.locator('.rail').evaluate('''rail => {
      const cards=[...rail.querySelectorAll('.thumb')];
      return {count:cards.length, images:rail.querySelectorAll('.thumb-img[src]').length,
        first:cards[0]?.querySelector('.thumb-num')?.textContent,
        last:cards.at(-1)?.querySelector('.thumb-num')?.textContent,
        scrollHeight:rail.scrollHeight, clientHeight:rail.clientHeight,
        selected:cards.filter(x=>x.getAttribute('aria-selected')==='true').length};
    }''')


def check_mark_position(page):
    page.locator('button[title^="Tick — agreed"]').click()
    point = page.locator('.page-slot.is-current .marklayer').evaluate('''node => {
      const r=node.getBoundingClientRect(), v=document.querySelector('.sheet-scroll').getBoundingClientRect();
      const x=Math.min(r.right-20, Math.max(r.left+20,(Math.max(r.left,v.left)+Math.min(r.right,v.right))/2));
      const y=Math.min(r.bottom-20, Math.max(r.top+20,(Math.max(r.top,v.top)+Math.min(r.bottom,v.bottom))/2));
      return {x,y,nx:(x-r.left)/r.width,ny:(y-r.top)/r.height};
    }''')
    page.mouse.click(point['x'], point['y'])
    dialog = page.get_by_role('dialog', name='Set your initials')
    if dialog.count():
        dialog.locator('input').fill('SE')
        dialog.get_by_role('button', name='Place mark').click()
    page.wait_for_function("() => !!document.querySelector('.rail .thumb.is-current .thumb-mark')", timeout=15000)
    dot = page.locator('.rail .thumb.is-current .thumb-mark').evaluate('''node => ({
      x:parseFloat(node.style.left)/100,y:parseFloat(node.style.top)/100,
      frame:node.parentElement.getBoundingClientRect().toJSON()
    })''')
    assert abs(dot['x'] - point['nx']) < .02 and abs(dot['y'] - point['ny']) < .02, (dot, point)
    assert dot['frame']['width'] <= 134 and dot['frame']['height'] <= 302, dot
    page.locator('button[title^="Rotate right"]').click()
    page.wait_for_function("""() => document.querySelector('.rail .thumb.is-current .thumb-badge')?.textContent === '90°'
      && document.querySelector('.rail .thumb.is-current img')?.complete""")
    rotated = page.locator('.thumb.is-current').evaluate('''node => {
      const d=node.querySelector('.thumb-mark').getBoundingClientRect(), p=node.querySelector('img').getBoundingClientRect();
      return {x:d.left+d.width/2-p.left,y:d.top+d.height/2-p.top,w:p.width,h:p.height};
    }''')
    assert abs(rotated['x'] - (1-point['ny'])*rotated['w']) < 2, rotated
    assert abs(rotated['y'] - point['nx']*rotated['h']) < 2, rotated
    page.locator('button[title^="Rotate left"]').click()


def check_drag_across_window(page):
    page.get_by_label('Physical binder page').fill('1')
    source = page.locator('.rail [aria-posinset="1"]')
    source.wait_for()
    page_id = source.get_attribute('data-page-id')
    source.evaluate("node => { window.__dragSource = node }")
    box = source.bounding_box()
    rail = page.locator('.rail').bounding_box()
    x = rail['x'] + rail['width']/2
    y = rail['y'] + rail['height'] - 4
    page.mouse.move(x, box['y'] + 22)
    page.mouse.down()
    try:
        page.mouse.move(x, box['y'] + 40, steps=4)
        page.mouse.move(x, y, steps=10)
        page.mouse.move(x+1, y+8)
        page.wait_for_function("""() => document.querySelector('.rail').scrollTop > 4500
          && window.__dragSource.isConnected""", timeout=12000)
        assert source.evaluate("node => node === window.__dragSource")
        assert page.locator('.rail .thumb').count() < 30
        assert page.locator('.rail .drop-before, .rail .drop-after').count() == 1
        page.mouse.move(x, y)
    finally:
        page.mouse.up()
    try:
        page.wait_for_function("""id => {
          const card=[...document.querySelectorAll('.rail .thumb')].find(e=>e.dataset.pageId===id);
          return card && Number(card.getAttribute('aria-posinset'))>10;
        }""", arg=page_id, timeout=15000)
    except Exception:
        print('Long drag final rail:', snapshot(page), flush=True)
        raise
    assert page.locator('.drop-before, .drop-after').count() == 0


def check(page, touch):
    page.set_default_timeout(15000)
    if touch:
        page.set_viewport_size({'width': 768, 'height': 1024})
        cdp = page.context.new_cdp_session(page)
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})
        page.get_by_role('button', name='Pages', exact=True).click()
    else:
        page.set_viewport_size({'width': 1440, 'height': 900})
    rail = page.locator('.rail')
    rail.wait_for(timeout=60000)
    page.get_by_label('Physical binder page').wait_for(timeout=60000)
    page.wait_for_function("() => document.querySelector('.pagetotal')?.textContent?.includes('500')", timeout=60000)
    start = snapshot(page)
    assert start['count'] < 30 and start['first'] == '1', start
    assert start['scrollHeight'] > start['clientHeight'] * 10, start
    if touch:
        box = rail.bounding_box()
        assert box
        x, y = box['x'] + box['width']/2, box['y'] + box['height']/2
        before_selection = snapshot(page)['selected']
        cdp.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[{'x':x,'y':y+65,'id':1}]})
        for dy in (45,20,0,-25,-50):
            cdp.send('Input.dispatchTouchEvent', {'type':'touchMove','touchPoints':[{'x':x,'y':y+dy,'id':1}]})
        cdp.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})
        page.wait_for_timeout(300)
        assert rail.evaluate('e=>e.scrollTop') > 0
        assert snapshot(page)['selected'] == before_selection, 'touch scroll selected a page'
        page.get_by_role('button', name='Pages', exact=True).click()
    page.evaluate('''() => {
      window.__thumbRasters=0;
      const original=HTMLCanvasElement.prototype.toDataURL;
      HTMLCanvasElement.prototype.toDataURL=function(...args) {
        if(this.width <= 400 && this.height <= 1600) window.__thumbRasters++;
        return original.apply(this,args);
      };
    }''')
    page.get_by_label('Physical binder page').fill('500')
    if touch:
        page.get_by_role('button', name='Pages', exact=True).click()
    page.wait_for_function("() => document.querySelector('.rail .thumb.is-current .thumb-num')?.textContent === '500'", timeout=60000)
    page.wait_for_timeout(400)
    end = snapshot(page)
    assert end['count'] < 30 and end['last'] == '500', end
    assert end['images'] <= end['count'], end
    assert page.locator('.rail [role=option][aria-posinset="500"][aria-setsize="500"]').count() == 1
    assert 'Sheet-500' in page.locator('.rail .thumb.is-current').inner_text()
    assert page.locator('.rail .thumb.is-current').evaluate('''card => {
      const box=card.getBoundingClientRect(), rail=card.closest('.rail').getBoundingClientRect();
      return box.top>=rail.top-1 && box.bottom<=rail.bottom+1;
    }''')
    rasters = page.evaluate('window.__thumbRasters')
    assert rasters < 30, rasters
    frame = page.locator('.rail .thumb.is-current .thumb-frame').bounding_box()
    image = page.locator('.rail .thumb.is-current .thumb-img').bounding_box()
    assert frame and image and abs(frame['width']-image['width']) < 3 and abs(frame['height']-image['height']) < 3
    if touch:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS/'touch-500.png'))
        page.locator('.rail .thumb.is-current').click()
        page.get_by_role('button', name='Pages', exact=True).click()
        assert page.locator('.rail .thumb.is-current').get_attribute('aria-selected') == 'true'
        page.locator('.rail .thumb.is-current').click()
        tools = page.get_by_role('button', name='Tools', exact=True)
        tools.click()
        page.get_by_role('button', name='Move to…', exact=True).click()
        dialog = page.get_by_role('dialog', name='Move selected pages')
        dialog.get_by_label('New starting position').fill('1')
        dialog.get_by_role('button', name='Move pages', exact=True).click()
        if tools.get_attribute('aria-expanded') == 'true':
            tools.click()
        page.get_by_role('button', name='Pages', exact=True).click()
        page.wait_for_function("""() => document.querySelector('.rail [aria-posinset="1"] .thumb-logical-label')?.textContent === 'Sheet-500'""")
    else:
        check_mark_position(page)
        rail.locator('.thumb').first.focus()
        page.keyboard.press('Home')
        page.wait_for_function("() => document.querySelector('.rail .thumb.is-current .thumb-num')?.textContent === '1'", timeout=30000)
        page.locator('.rail .thumb.is-current').focus()
        page.keyboard.press('Shift+End')
        page.wait_for_function("() => document.querySelector('.rail .thumb.is-current .thumb-num')?.textContent === '500'", timeout=30000)
        assert page.locator('.rail .thumb.is-current').evaluate('e=>document.activeElement===e')
        assert page.locator('.rail .thumb[aria-selected=false]').count() == 0
        page.locator('.rail .thumb').nth(-3).click()
        page.locator('.rail .thumb').last.click(modifiers=['Shift'])
        assert snapshot(page)['selected'] >= 3, snapshot(page)
        page.locator('.rail .thumb').nth(-2).click(modifiers=['Control'])
        assert snapshot(page)['selected'] >= 2, snapshot(page)
        page.get_by_role('button', name='Status', exact=True).click()
        page.locator('.st-label', has_text='Reviewed').click()
        assert page.locator('.rail .thumb .thumb-status').count() >= 1
        page.locator('.rail .thumb').nth(-3).click()
        tail = page.locator('.rail .thumb').last
        last_box = tail.bounding_box()
        assert last_box
        first_box = page.locator('.rail .thumb').nth(-3).bounding_box()
        x = last_box['x'] + last_box['width']/2
        page.mouse.move(x, first_box['y']+18)
        page.mouse.down()
        try:
            page.mouse.move(x+2, first_box['y']+32, steps=4)
            page.mouse.move(x, last_box['y']+last_box['height']-3, steps=8)
            page.mouse.move(x+1, last_box['y']+last_box['height']-3)
        finally:
            page.mouse.up()
        page.wait_for_function("() => [...document.querySelectorAll('.rail .thumb')].at(-1)?.querySelector('.thumb-logical-label')?.textContent === 'Sheet-498'", timeout=15000)
        assert page.locator('.rail .drop-before, .rail .drop-after').count() == 0
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS/'desktop-500.png'))
        check_drag_across_window(page)
    print(('touch' if touch else 'desktop'), {'start':start,'end':end,'rasters':rasters})


def main():
    with hidden_test_directory('wpt-windowed-thumbs-') as root:
        source = root/'500-mixed.pdf'
        fixture(source)
        original = sha256(source.read_bytes()).hexdigest()
        for touch in (False, True):
            with hidden_electron(APP, None, root/('touch-profile' if touch else 'desktop-profile'),
                                 {'WPT_DEV_OPEN':str(source)}) as page:
                check(page, touch)
        assert sha256(source.read_bytes()).hexdigest() == original


if __name__ == '__main__':
    main()
