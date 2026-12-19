"""Monitor gallery and account photo on loopback with synthetic feeds."""
import sys,os,time,re,subprocess,tempfile,socket
from pathlib import Path
from signin import sign_in,profile_action
from playwright.sync_api import sync_playwright,expect
from protocol_integration import BASE,cleanup,unused_port
sys.path.insert(0,str(BASE))
from operations import Events

port=unused_port()
url=f'http://127.0.0.1:{port}'
password='private-owner-fixture'
with tempfile.TemporaryDirectory() as d, sync_playwright() as pw:
    events=Events(Path(d))
    now=int(time.time())
    events.observe({'storage/test':'Workshop · Storage unavailable'},now-100)
    events.observe({},now-60)
    proc=subprocess.Popen([sys.executable,'app.py','--demo','--data',d,'--port',str(port),'--segment','4'],
        cwd=BASE,env={k:v for k,v in os.environ.items() if not k.startswith('NVR_')}|dict(NVR_LAN_HTTP='1',NVR_PASSWORD=password))
    try:
        for _ in range(80):
            try:
                with socket.create_connection(('127.0.0.1',port),timeout=.2):break
            except OSError:time.sleep(.1)
        b=pw.chromium.launch(executable_path=os.environ['NVR_CHROMIUM'])
        p=b.new_page(viewport=dict(width=1120,height=720))
        errors=[]
        p.on('pageerror',lambda e:errors.append(str(e)))
        p.set_default_timeout(12000)
        def click(label):p.get_by_role('button',name=label,exact=True).click()
        p.goto(url)
        sign_in(p,password)
        p.wait_for_selector('.stillStamp')
        # Home differentiates an idle disconnected camera from a recording failure.
        colors=p.evaluate('''()=>{
            const label=document.querySelector('[data-home-status]');
            const results=[];
            for(const [status,connection] of [['Recording','Connected'],['Off','Connected'],
                                               ['Live only','Disconnected'],['Reconnecting','Disconnected']]){
                homeStatus(label,{status,connection});
                results.push([label.textContent,getComputedStyle(label).color]);
            }
            homeStatus(label,cam(label.dataset.homeStatus));
            return results;
        }''')
        assert colors==[['Recording','rgb(114, 175, 255)'],['Connected','rgb(139, 169, 201)'],
                        ['Disconnected','rgb(156, 161, 170)'],['Reconnecting','rgb(255, 191, 119)']]
        # Both pages keep the same toolbar and reserve unused grid columns.
        def geometry():
            return p.evaluate('''()=>['#pageTitle','#pageActions .orderButton','#pageActions .primary'].map(sel=>{
                const {x,y,width,height}=document.querySelector(sel).getBoundingClientRect();
                return [x,y,height,sel==='#pageTitle'?0:width];
            })''')
        def zoom_position(width):
            zoom=p.locator('#pageActions .tileZoom')
            if width<=720:
                expect(zoom).to_be_hidden()
                return
            expect(zoom).to_be_visible()
            rect=zoom.bounding_box()
            order=p.locator('#pageActions .orderButton').bounding_box()
            assert 0<=order['x']-rect['x']-rect['width']<=16
            assert abs(order['y']+order['height']/2-rect['y']-rect['height']/2)<1
            assert rect['width']<=170 and rect['height']==order['height']
            assert zoom.evaluate('''n=>{
                const styles=getComputedStyle(n), order=getComputedStyle(document.querySelector('#pageActions .orderButton'));
                return styles.borderRadius===order.borderRadius&&styles.backgroundColor===order.backgroundColor&&
                    getComputedStyle(n.querySelector('input')).color===getComputedStyle(document.querySelector('#pageActions .primary')).backgroundColor;
            }''')
            assert p.evaluate('document.documentElement.scrollWidth<=innerWidth')
        for width in [320,390,720,721,844,891,960,1024,1512]:
            p.set_viewport_size(dict(width=width,height=800))
            p.wait_for_selector('.cameraGrid')
            zoom_position(width)
            home=geometry()
            click('Monitors')
            p.wait_for_selector('.monitorGallery')
            zoom_position(width)
            assert geometry()==home,width
            click('Home')
        def check_columns(selector,columns):
            grid=p.locator(selector)
            expect(grid.locator(':scope > *')).to_have_count(2)
            actual=grid.evaluate('g=>getComputedStyle(g).gridTemplateColumns.split(" ").filter(s=>parseFloat(s)>0).length')
            assert actual==columns,(selector,actual,columns)
        check_columns('.cameraGrid',4)
        click('Monitors')
        check_columns('.monitorGallery',3)
        slider=p.get_by_role('slider',name='Tile size')
        expect(slider).to_have_attribute('aria-valuetext','Medium')
        click('Smaller tiles')
        check_columns('.monitorGallery',4)
        expect(p.get_by_role('button',name='Smaller tiles')).to_be_disabled()
        slider.press('End')
        check_columns('.monitorGallery',2)
        slider.press('ArrowLeft')
        check_columns('.monitorGallery',3)
        p.set_viewport_size(dict(width=390,height=760))
        expect(slider).to_be_hidden()
        click('Monitor order')
        p.locator('.tileSize select').select_option('grid')
        click('Save order')
        check_columns('.monitorGallery',2)
        p.set_viewport_size(dict(width=1512,height=800))
        check_columns('.monitorGallery',3)
        expect(p.locator('.monitorCard')).to_have_count(2)
        expect(p.locator('.monitorCard img')).to_have_count(2)
        assert not p.locator('video').count()
        click('New monitor')
        p.get_by_label('Monitor name').fill('All rooms')
        for item in p.locator('#members input').all():item.check()
        click('Save monitor')
        expect(p.locator('.monitorCard')).to_have_count(3)
        expect(p.locator('.monitorCard img')).to_have_count(4)
        assert not p.locator('video').count()
        for width in [320,390,736,768,990,1366]:
            p.set_viewport_size(dict(width=width,height=760))
            assert p.evaluate('document.documentElement.scrollWidth<=innerWidth'),width
            assert p.locator('.monitorMosaic').first.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
        click('Larger tiles')
        click('Monitor order')
        expect(p.locator('.orderBody .error')).to_be_hidden()
        expect(p.locator('.tileSize')).to_be_hidden()
        click('Move Workshop up')
        p.route('**/api/profile/preferences',lambda route:route.fulfill(status=400,json={'error':'List changed.'}),times=1)
        click('Save order')
        expect(p.locator('.orderBody .error')).to_have_text('List changed.')
        expect(p.locator('.orderBody .error')).to_be_visible()
        click('Save order')
        expect(p.locator('.monitorCard').nth(1)).to_contain_text('Workshop')
        expect(p.locator('.monitorGallery')).to_have_attribute('data-size','large')
        assert p.locator('.monitorGallery').evaluate('n=>getComputedStyle(n).gridTemplateColumns.split(" ").length')==2
        click('Home')
        expect(p.locator('.cameraGrid')).to_have_attribute('data-size','small')
        expect(p.locator('#rooms button').nth(1)).to_contain_text('Living Room')
        click('Monitors')
        # A clean browser shares the account but no browser storage.
        other=b.new_page(storage_state={'cookies':p.context.cookies(),'origins':[]})
        other.goto(url+'/#monitors')
        expect(other.locator('.monitorCard').nth(1)).to_contain_text('Workshop')
        expect(other.locator('.monitorGallery')).to_have_attribute('data-size','medium')
        other.get_by_role('button',name='Monitor order',exact=True).click()
        other.get_by_label('Order monitors by').select_option('name')
        other.get_by_role('button',name='Save order',exact=True).click()
        expect(other.locator('.monitorCard').nth(1)).to_contain_text('Living Room')
        other.close()
        p.reload()
        expect(p.locator('.monitorCard').nth(1)).to_contain_text('Living Room')
        expect(p.locator('.monitorGallery')).to_have_attribute('data-size','large')
        p.evaluate("()=>writePreferences({overlayCorner:'top-left'})")
        p.reload()
        click('Open All rooms')
        p.wait_for_selector('.card video')
        expect(p.locator('.tileZoom')).to_have_count(0)
        click('Monitor settings')
        click('Large right')
        p.get_by_label('Featured camera').select_option(index=1)
        p.get_by_role('checkbox',name='Camera name').check()
        p.get_by_role('checkbox',name='Local time').check()
        expect(p.get_by_label('Time position')).to_have_value('top-left')
        expect(p.get_by_label('Name position')).to_have_value('top-left')
        expect(p.locator('.card').first.locator('.liveLabels:visible')).to_have_count(1)
        p.get_by_label('Name position').select_option('top-right')
        p.get_by_label('Time position').select_option('bottom-right')
        p.wait_for_function('()=>pendingPreferences===0')
        mid,featured=p.evaluate('()=>[room,selectedMonitor().cameras[1]]')
        other=b.new_page(storage_state={'cookies':p.context.cookies(),'origins':[]})
        other.goto(url+'/#monitor='+mid)
        other.wait_for_selector('.card video')
        other.get_by_role('button',name='Monitor settings').click()
        expect(other.get_by_label('Featured camera')).to_have_value(featured)
        expect(other.get_by_role('checkbox',name='Camera name')).to_be_checked()
        expect(other.get_by_role('checkbox',name='Local time')).to_be_checked()
        expect(other.get_by_label('Name position')).to_have_value('top-right')
        expect(other.get_by_label('Time position')).to_have_value('bottom-right')
        assert other.evaluate('gridMode()')=='right'
        other.close()
        click('Close monitor settings')
        click('Back')
        expect(p.locator('.monitorCard img')).to_have_count(4)
        p.reload()
        expect(p.locator('.monitorCard img')).to_have_count(4)
        click('Home')
        expect(p.locator('.stillStamp')).to_have_count(2)
        profile_action(p,'Settings')
        expect(p.locator('.iconPanel .panelBody')).to_be_hidden()
        p.locator('.iconPanel summary').click()
        upload=p.locator('.iconPanel input[type=file]')
        upload.set_input_files(dict(name='bogus.png',mimeType='image/png',buffer=b'bad file'))
        expect(p.locator('.iconPanel .error')).to_be_visible()
        upload.set_input_files(str(BASE/'web/guide/home.png'))
        canvas=p.locator('.cropGuide canvas')
        assert p.locator('.cropGuide').evaluate("n=>getComputedStyle(n,'::after').borderRadius==='50%'")
        expect(canvas).to_be_visible()
        assert canvas.evaluate('n=>n.offsetWidth===n.offsetHeight')
        for width in [320,390,840,1120]:
            p.set_viewport_size(dict(width=width,height=760))
            assert p.evaluate('document.documentElement.scrollWidth<=innerWidth'),width
        sample=p.locator('.profilePreview canvas')
        initial=sample.evaluate('c=>c.toDataURL()')
        p.get_by_label('Zoom',exact=True).fill('2.2')
        assert initial!=sample.evaluate('c=>c.toDataURL()')
        crop=sample.evaluate('c=>c.toDataURL()')
        canvas.press('ArrowLeft')
        assert crop!=sample.evaluate('c=>c.toDataURL()')
        canvas.scroll_into_view_if_needed()
        box=canvas.bounding_box()
        x,y=box['x']+90,box['y']+80
        p.mouse.move(x,y)
        p.mouse.down()
        p.mouse.move(x+50,y+20,steps=6)
        p.mouse.up()
        click('Save icon')
        p.wait_for_function("()=>document.querySelector('#avatar img')?.naturalWidth===128")
        assert not p.evaluate("state.account.avatar.photo")
        p.reload()
        p.wait_for_function("()=>document.querySelector('#avatar img')?.naturalWidth===128")
        expect(p.locator('.iconPanel .panelBody')).to_be_hidden()
        p.locator('.iconPanel summary').click()
        click('Reset')
        click('Save icon')
        expect(p.locator('#avatar')).to_have_text('A')
        assert p.evaluate("fetch('/api/profile/photo').then(r=>r.status)") == 404
        assert not errors,errors
        print('PASS shared stills, mobile sizes, navigation, crop, zoom, reload, reset')
        b.close()
    finally:cleanup([proc])
