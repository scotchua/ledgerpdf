"""Hidden desktop/touch connector navigation on a disposable synthetic binder.

Run through spike/check_background_verification.py. This script never displays
an Electron window; it needs the shared Vite port 5173 to be free.
"""
from hashlib import sha256
from pathlib import Path
import argparse
import json
import re
import subprocess

from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE = REPO / 'engine'
PYTHON = ENGINE / '.venv/bin/python'
SHOTS = Path('/private/tmp/ledgerpdf-connector-hidden-evidence')


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def make_fixture(root):
    source = root / 'connector-source.pdf'
    binder = root / 'connector-hidden.pdf'
    source_code = '''
import sys,os,pikepdf
from reportlab.pdfgen.canvas import Canvas
from workpaper_engine.page_labels import write_page_labels
path=sys.argv[1]
c=Canvas(path,pagesize=(612,792),invariant=1)
for index in range(6):
    c.setFont('Helvetica',18)
    c.drawString(70,680,f'Synthetic connector page {index+1}')
    c.setFont('Helvetica',12)
    c.drawString(70,630,'Source and open finding remain unchanged: 250.00')
    c.setFillColorRGB(.1,.25,.8)
    for x in (55,455):
        for y in (105,645): c.rect(x,y,32,32,fill=1,stroke=0)
    c.setFillColorRGB(0,0,0)
    c.showPage()
c.save()
with pikepdf.open(path) as pdf:
    pdf.pages[4].CropBox=pikepdf.Array([50,100,500,700])
    pdf.pages[4].Rotate=90
    write_page_labels(pdf,['A','A','C','D','ROT','F'])
    pdf.save(path+'.prepared')
os.replace(path+'.prepared',path)
'''
    made = subprocess.run([str(PYTHON), '-c', source_code, str(source)],
                          cwd=ENGINE, text=True, capture_output=True, timeout=30)
    assert made.returncode == 0, made.stderr or made.stdout
    build = subprocess.run(['npm', 'run', 'build:mcp'], cwd=APP,
                           text=True, capture_output=True, timeout=90)
    assert build.returncode == 0, build.stderr or build.stdout
    builder = r'''
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './scripts/lib/isolated-agent-access.mjs'
import path from 'node:path'
import { writeFileSync } from 'node:fs'
const [source,binder,manifest]=process.argv.slice(1)
const access=isolatedAgentAccess(path.join(path.dirname(binder),'agent-access'),[path.dirname(binder)])
const client=new Client({name:'connector-hidden-fixture',version:'1'})
await client.connect(new StdioClientTransport({command:process.execPath,args:[path.resolve('out/mcp-server.cjs')],env:{...process.env,...access.env,WPT_NO_LIVE:'1'}}))
async function call(name,args={}) {
  const reply=await client.callTool({name,arguments:args})
  const body=(reply.content??[]).map(part=>part.text??'').join('\n')
  if(reply.isError) throw new Error(`${name}: ${body}`)
  return body
}
try {
  await call('binder_new')
  await call('binder_add_pdfs',{paths:[source]})
  const pages=[...(await call('binder_status')).matchAll(/\bpg_\d+\b/g)].map(match=>match[0])
  if(pages.length!==6) throw new Error('expected six physical pages')
  const finding=await call('binder_foot',{pageId:pages[1],label:'Unrelated open $250',
    amounts:['600.00','400.00'],expectedTotal:'750.00',nx:.5,ny:.5})
  if(!finding.includes('DOES NOT FOOT')) throw new Error('missing $250 finding')
  await call('binder_place_connector',{pageId:pages[0],nx:.05,ny:.08,label:'1'})
  await call('binder_place_connector',{pageId:pages[4],nx:.95,ny:.92,label:'1'})
  await call('binder_place_connector',{pageId:pages[2],nx:.08,ny:.1,label:'2'})
  await call('binder_place_connector',{pageId:pages[2],nx:.92,ny:.9,label:'2'})
  await call('binder_place_connector',{pageId:pages[1],nx:.3,ny:.3,label:'3'})
  await call('binder_place_connector',{pageId:pages[3],nx:.7,ny:.7,label:'3'})
  const inventory=JSON.parse(await call('binder_mark_inventory',{token:'connector',limit:100}))
  const at=(pageId,nx)=>inventory.marks.find(mark=>mark.pageId===pageId&&Math.abs(mark.nx-nx)<1e-6)
  const first=at(pages[0],.05),target=at(pages[4],.95)
  const sameA=at(pages[2],.08),sameB=at(pages[2],.92)
  const orphan=at(pages[1],.3),removed=at(pages[3],.7)
  if([first,target,sameA,sameB,orphan,removed].some(mark=>!mark)) throw new Error('fixture mark missing')
  await call('binder_remove_marks',{markIds:[removed.id]})
  const orphanQuery=JSON.parse(await call('binder_connector_peer',{markId:orphan.id}))
  if(orphanQuery.status!=='unavailable') throw new Error('orphan unexpectedly resolved')
  const review=await call('binder_review_queue')
  const findingId=review.match(/\bfx_\d+\b/)?.[0]
  if(!findingId||!review.includes('250.00')) throw new Error('saved open finding missing')
  await call('binder_save',{path:binder})
  writeFileSync(manifest,JSON.stringify({pages,first,target,sameA,sameB,orphan,findingId}))
} finally { await client.close() }
'''
    manifest_path = root / 'manifest.json'
    created = subprocess.run(['node', '--input-type=module', '-e', builder,
                              str(source), str(binder), str(manifest_path)],
                             cwd=APP, text=True, capture_output=True, timeout=120)
    assert created.returncode == 0, created.stderr or created.stdout
    assert binder.is_file() and manifest_path.is_file()
    return source, binder, json.loads(manifest_path.read_text())


def saved_finding(binder, finding_id):
    opened = subprocess.run([str(PYTHON), '-m', 'workpaper_engine.cli'],
                            cwd=ENGINE, input=json.dumps({'cmd': 'open_binder',
                                                            'path': str(binder)}),
                            text=True, capture_output=True, timeout=30)
    assert opened.returncode == 0, opened.stderr or opened.stdout
    result = json.loads(opened.stdout)
    assert result['ok'] and result['binder']['found'] and result['binder']['payload_intact']
    session = result['binder']['session']
    findings = session.get('footingExceptions', [])
    match = [item for item in findings if item['id'] == finding_id]
    assert len(match) == 1 and '250.00' in match[0]['detail'], findings
    return match[0]


def ready(page, binder):
    page.wait_for_function('''name => {
      const status=document.querySelector('.statusbar .muted')?.textContent||'';
      return status.includes(name) && status.includes('saved') &&
        document.querySelectorAll('.page-slot').length===6;
    }''', arg=binder.name, timeout=30000)


def selected(page, mark):
    selector = f'.page-slot[data-page-id="{mark["pageId"]}"] .mark.is-conn.is-selected'
    hit = page.locator(selector)
    hit.wait_for(timeout=10000)
    assert hit.count() == 1
    assert page.locator(f'[data-inspector-id="{mark["id"]}"]').count() > 0
    actual = hit.evaluate('''node => ({left:parseFloat(node.style.left),top:parseFloat(node.style.top)})''')
    assert abs(actual['left'] - mark['nx'] * 100) < .01, (actual, mark)
    assert abs(actual['top'] - mark['ny'] * 100) < .01, (actual, mark)
    page.wait_for_function('''selector => {
      const hit=document.querySelector(selector),scroll=document.querySelector('.sheet-scroll');
      if(!hit||!scroll)return false;
      const a=hit.getBoundingClientRect(),b=scroll.getBoundingClientRect();
      const x=(a.left+a.right)/2,y=(a.top+a.bottom)/2;
      return x>=b.left+2&&x<=b.right-2&&y>=b.top+2&&y<=b.bottom-2;
    }''', arg=selector, timeout=10000)
    return hit


def nav_button(page, verb):
    nav = page.get_by_role('navigation', name='Selected connector')
    nav.wait_for(timeout=10000)
    button = nav.get_by_role('button', name=re.compile(r'^' + verb + r' connector'))
    button.wait_for(timeout=10000)
    assert button.is_visible()
    box = button.bounding_box()
    assert box and box['height'] >= 44 and box['width'] >= 44, box
    return button


def select_mark(page, mark, *, touch=False):
    page.locator('.pagenum').fill(str(mark['pageNumber']))
    page.wait_for_function('number => document.querySelector(".pagenum")?.value===number',
                           arg=str(mark['pageNumber']))
    glyphs = page.locator(f'.page-slot[data-page-id="{mark["pageId"]}"] .mark.is-conn')
    glyphs.first.wait_for(timeout=10000)
    matches = [glyphs.nth(index) for index in range(glyphs.count())
               if abs(glyphs.nth(index).evaluate('node => parseFloat(node.style.left)')
                      - mark['nx'] * 100) < .01]
    assert len(matches) == 1, (mark, glyphs.count())
    glyph = matches[0]
    glyph.scroll_into_view_if_needed()
    if touch:
        tap(page, glyph, require_target=False)
    else:
        glyph.click()
    selected(page, mark)


def tap(page, locator, *, require_target=True):
    locator.scroll_into_view_if_needed()
    box = locator.bounding_box()
    assert box and (not require_target or
                    (box['height'] >= 44 and box['width'] >= 44)), box
    cdp = page.context.new_cdp_session(page)
    try:
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart',
            'touchPoints': [{'x': box['x'] + box['width']/2,
                             'y': box['y'] + box['height']/2, 'id': 1}]})
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    finally:
        cdp.detach()


def touch_mode(page):
    cdp = page.context.new_cdp_session(page)
    page.set_viewport_size({'width': 768, 'height': 1024})
    cdp.send('Emulation.setDeviceMetricsOverride', {'width': 768, 'height': 1024,
        'deviceScaleFactor': 1, 'mobile': False})
    cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
    cdp.send('Emulation.setEmulatedMedia', {'features': [
        {'name': 'pointer', 'value': 'coarse'}, {'name': 'hover', 'value': 'none'}]})
    assert page.evaluate("matchMedia('(pointer: coarse)').matches")
    cdp.detach()


def check(page, binder, manifest, *, touch):
    ready(page, binder)
    if touch:
        touch_mode(page)
        assert page.locator('.touch-review-nav').is_visible()
    status = page.locator('.statusbar .muted').inner_text()
    first, target = manifest['first'], manifest['target']
    select_mark(page, first, touch=touch)
    for _ in range(11):
        page.locator('.zoom button[title^="Zoom in"]').click()
    assert page.locator('.zoom-pct').inner_text() == '800%'
    scroller = page.locator('.sheet-scroll')
    scroller.evaluate('node => {node.scrollLeft=0;node.scrollTop=0}')
    follow = nav_button(page, 'Follow')
    tap(page, follow) if touch else follow.click()
    selected(page, target)
    assert page.locator('.pagenum').input_value() == '5'
    assert page.locator(f'.page-slot[data-page-id="{target["pageId"]}"] .mark.is-selected').count() == 1
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / ('touch-target.png' if touch else 'desktop-target.png')))
    back = nav_button(page, 'Back to')
    tap(page, back) if touch else back.click()
    selected(page, first)
    assert page.locator('.pagenum').input_value() == '1'
    page.screenshot(path=str(SHOTS / ('touch-back.png' if touch else 'desktop-back.png')))
    # A same-page pair still identifies its exact other mark rather than
    # claiming that any same-label mark is a figure destination.
    same_a, same_b = manifest['sameA'], manifest['sameB']
    select_mark(page, same_a, touch=touch)
    follow = nav_button(page, 'Follow')
    tap(page, follow) if touch else follow.click()
    selected(page, same_b)
    assert page.locator('.pagenum').input_value() == '3'
    back = nav_button(page, 'Back to')
    tap(page, back) if touch else back.click()
    selected(page, same_a)
    select_mark(page, manifest['orphan'], touch=touch)
    nav = page.get_by_role('navigation', name='Selected connector')
    assert nav.get_by_role('button', name=re.compile('Follow connector')).count() == 0, \
        'orphaned connector showed a misleading figure jump'
    assert page.locator('.statusbar .muted').inner_text() == status, \
        'read-only navigation dirtied the binder or journal'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare-only', action='store_true')
    args = parser.parse_args()
    with hidden_test_directory('wpt-connector-hidden-') as root:
        source, binder, manifest = make_fixture(root)
        original_source, original_binder = digest(source), digest(binder)
        original_finding = saved_finding(binder, manifest['findingId'])
        if args.prepare_only:
            print('PREPARED connector fixture:', json.dumps({
                'pages': len(manifest['pages']), 'marks': [manifest[key]['id']
                    for key in ('first','target','sameA','sameB','orphan')],
                'finding': manifest['findingId']}))
            return
        for touch, name in ((False, 'desktop'), (True, 'touch')):
            with hidden_electron(APP, binder, root / f'profile-{name}') as page:
                check(page, binder, manifest, touch=touch)
            assert digest(source) == original_source and digest(binder) == original_binder
            assert saved_finding(binder, manifest['findingId']) == original_finding
    print(f'PASS hidden connector: desktop/touch distant rotated and same-page peer, Back, orphan refusal, 44px controls, unchanged source/binder/open finding; screenshots {SHOTS}')


if __name__ == '__main__':
    main()
