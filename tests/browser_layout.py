"""UI-only layout, navigation and idle assertions. All media deliberately unavailable."""
import os,sys,threading
from http.server import ThreadingHTTPServer,SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright,expect

base=Path(__file__).resolve().parents[1]
class Static(SimpleHTTPRequestHandler):
    def __init__(self,*a,**kw):super().__init__(*a,directory=str(base/'web'),**kw)
    def log_message(self,*args):pass
server=ThreadingHTTPServer(('127.0.0.1',0),Static)
threading.Thread(target=server.serve_forever,daemon=True).start()
url=f'http://127.0.0.1:{server.server_port}'
count=0
external=[]
def route(r):
    path=r.request.url.removeprefix(url)
    if not r.request.url.startswith(url+'/'):
        external.append(r.request.url);r.abort()
    elif path=='/api/status':
        cams=[dict(name='Camera '+str(n+1),id=f'{n:016x}',room='Living Room',sub_set=True,record=False,
                   status='Live only',host=f'192.168.1.{2*n+1}',onvif='http://192.168.77.48/onvif/device_service',audio=True) for n in range(count)]
        r.fulfill(json=dict(cameras=cams,custom_order=False,monitors=[dict(id='fixture',name='Living Room',cameras=[c['id'] for c in cams]),dict(id='small',name='Small',cameras=[c['id'] for c in cams[:2]])],removed=[],archive=False,demo=False,configured=False,retention=False))
    elif path=='/api/discover':
        r.fulfill(json={'cameras':[dict(ip=f'192.168.1.{i}',name=f'Device {i}',endpoint=f'http://192.168.1.{i}/onvif/device_service')
                                   for i in (1,2,3,10)]})
    elif path.endswith('/inspect'):r.fulfill(json={'profiles':[{'ptz':False}]})
    elif path.startswith('/live/'):r.fulfill(status=503,json={'error':'Offline'})
    elif path.startswith('/api/recordings'):r.fulfill(json={'items':[],'more':False})
    else:r.continue_()

with sync_playwright() as p:
    b=p.chromium.launch(executable_path=os.environ['NVR_CHROMIUM'])
    for width,height,touch in [(1366,768,False),(390,844,True)]:
        page=b.new_page(viewport=dict(width=width,height=height),has_touch=touch,is_mobile=touch)
        page.route('**/*',route);errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        count=0
        page.goto(url+'/#admin/cameras')
        expect(page.locator('.settingsEmpty')).to_be_visible()
        page.get_by_role('button',name='Add camera',exact=True).click()
        page.locator('#manualCamera').click()
        assert page.locator('#editor').evaluate('e=>e.scrollWidth<=e.clientWidth')
        expect(page.locator('input[name=record]')).to_be_hidden()
        page.locator('#editClose').click()
        page.get_by_role('button',name='Storage',exact=True).click()
        expect(page.get_by_text('Live only · No recording disk configured')).to_be_visible()
        page.get_by_role('button',name='Recordings').click()
        expect(page.get_by_text('Live only · No recordings')).to_be_visible()
        constrained=page.evaluate('navigator.hardwareConcurrency<=4')
        for count in range(1,17):
            page.goto(url+'/?test='+str(count)+'#room=Living%20Room')
            expect(page.locator('.card')).to_have_count(count)
            expect(page.locator('.card[data-stream="'+('main' if width*height/count>=130000 and not (count>=3 and constrained) else 'sub')+'"]')).to_have_count(count)
            if touch and count==2:
                expect(page.locator('.cameraGrid.stacked')).to_be_visible()
                page.set_viewport_size(dict(width=844,height=390))
                expect(page.locator('.cameraGrid.stacked')).to_be_visible()
                page.get_by_role('button',name='Show grid',exact=True).tap()
                page.set_viewport_size(dict(width=width,height=height))
            expect(page.locator('.cameraGrid.stacked')).to_have_count(0)
            boxes=page.locator('.card').evaluate_all('cards=>cards.map(el=>el.getBoundingClientRect().toJSON())')
            assert all(c['width']>0 and c['height']>0 and c['right']<=width+1 and c['bottom']<=height+1 for c in boxes),(count,boxes)
            assert all(abs(c['width']-boxes[0]['width'])<1 and abs(c['height']-boxes[0]['height'])<1 for c in boxes)
            if not touch and count>=2:
                for mode in ('left','right'):
                    # Check every supported camera count, including incomplete rows.
                    assert page.evaluate("""mode=>{
                        const g=document.querySelector('.cameraGrid'), items=[...g.children];
                        placeGrid(g,items,mode);
                        const rects=items.map(n=>n.getBoundingClientRect());
                        const valid=rects.every((r,i)=>r.width>0&&r.height>0&&r.right<=innerWidth+1&&r.bottom<=innerHeight+1&&
                          rects.slice(i+1).every(b=>b.left>=r.right||r.left>=b.right||r.top>=b.bottom||b.top>=r.bottom));
                        placeGrid(g,items,'equal');
                        return valid&&(mode==='left'?rects[0].left===0:rects[0].right>=innerWidth-1)
                    }""",mode),(mode,count)
            if count==4:
                assert len({c['x'] for c in boxes})==len({c['y'] for c in boxes})==2
        page.wait_for_selector('body.view-idle',state='attached')
        expect(page.locator('.feedText').first).to_be_visible()
        assert page.locator('.card').first.evaluate('e=>getComputedStyle(e).cursor')=='none'
        tile=page.locator('.cardOpen').first
        if touch:
            tile.tap();assert not page.locator('#focus').is_visible()
            tile.tap()
        else:
            tile.focus();page.keyboard.press('Enter')
        expect(page.locator('#focus')).to_be_visible()
        expect(page.locator('#focus').get_by_role('button',name='PTZ unavailable')).to_be_disabled()
        for direction,label in [('right','Camera 2'),('left','Camera 1'),('left','Camera 16'),('right','Camera 1')]:
            arrow=page.locator('.cameraStep.'+direction)
            bounds=arrow.bounding_box()
            assert abs(bounds['y']+bounds['height']/2-height/2)<2
            assert bounds['width']>=44 and 0<=bounds['x']<=width-bounds['width']
            if touch:arrow.tap()
            else:arrow.click()
            expect(page.locator('.dockIdentity strong')).to_have_text(label)
            expect(page.locator('#focus video')).to_have_count(1)
        page.get_by_role('button',name='Switch to low bandwidth').click()
        page.get_by_role('button',name='Back to monitor').click()
        page.locator('.card').first.click()
        expect(page.get_by_role('button',name='Switch to full quality')).to_be_visible()
        page.wait_for_selector('body.view-idle',state='attached')
        page.keyboard.press('Tab')
        expect(page.locator('body.view-idle')).to_have_count(0)
        page.get_by_role('button',name='Back to monitor').click()
        page.get_by_role('button',name='Back').click()
        expect(page.locator('#pageTitle')).to_have_text('All cameras')
        # Paused Home should open the full-window viewer, including touch.
        commands=[]
        def receive_move(r):
            commands.append(r.request.post_data_json)
            r.fulfill(json={'presets':[dict(name='Position '+str(i),token=str(i)) for i in range(1,6)],'limit':25})
        page.route('**/inspect',lambda r:r.fulfill(json=dict(Manufacturer='Amcrest',Model='IP4M-1041W',
            profiles=[dict(token='fixture',ptz=True,relative=True)])))
        page.route('**/ptz',receive_move)
        page.evaluate('capabilityCache.clear()')
        preview=page.locator('.openStill').first
        if touch: preview.tap()
        else: preview.click()
        expect(page.locator('#focus video')).to_have_count(1)
        expect(page.locator('main video')).to_have_count(0)
        expect(page.locator('#focus .snapshotButton')).to_be_disabled()
        assert page.evaluate("()=>homeCameras().map(c=>c.name)") == ['Camera '+str(i) for i in range(1,17)]
        page.get_by_role('button',name='PTZ controls',exact=True).click()
        for name,x,y in [('Left',1,0),('Right',-1,0),('Up',0,-1),('Down',0,1)]:
            with page.expect_response(lambda r:r.url.endswith('/ptz')):
                page.get_by_role('button',name=name,exact=True).click()
            assert commands[-1]==dict(op='step',profile='fixture',step='fine',x=x,y=y),commands
        for name,x,y in [('Left',1,0),('Right',-1,0),('Up',0,-1),('Down',0,1)]:
            with page.expect_response(lambda r:r.url.endswith('/ptz')):
                page.keyboard.press('Arrow'+name)
            assert commands[-1]==dict(op='step',profile='fixture',step='fine',x=x,y=y),commands
        # A hold must repeat bounded moves, stop once on release and
        # never send another move via the generated click.
        right=page.get_by_role('button',name='Right',exact=True)
        right.hover()
        before=len(commands)
        page.mouse.down()
        page.wait_for_timeout(950)
        page.mouse.up()
        page.wait_for_timeout(250)
        assert commands[-1]['op']=='stop',commands[before:]
        assert 2<=len(commands[before:-1])<=6
        assert all(x['op']=='step' for x in commands[before:-1])
        panel=page.locator('#dockPtz')
        panel.get_by_role('button',name='Presets',exact=True).click()
        expect(panel.locator('.presetRow')).to_have_count(5)
        assert panel.evaluate('p=>p.scrollWidth<=p.clientWidth && p.getBoundingClientRect().top>=0')
        if os.getenv('NVR_SHOTS'):panel.screenshot(path=os.environ['NVR_SHOTS']+'panel-'+str(width)+'.png')
        panel.get_by_role('button',name='Edit preset Position 3').click()
        expect(panel.get_by_label('Display name')).to_have_value('Position 3')
        if os.getenv('NVR_SHOTS'):panel.screenshot(path=os.environ['NVR_SHOTS']+'edit-'+str(width)+'.png')
        before=len(commands)
        panel.get_by_label('Display name').focus()
        page.keyboard.press('ArrowLeft')
        page.wait_for_timeout(100)
        assert len(commands)==before
        panel.get_by_role('button',name='Delete preset…').click()
        expect(panel.locator('.presetForm')).to_contain_text('Camera 1')
        if os.getenv('NVR_SHOTS'):panel.screenshot(path=os.environ['NVR_SHOTS']+'delete-'+str(width)+'.png')
        panel.get_by_role('button',name='Cancel').click()
        panel.get_by_label('Display name').fill('Door')
        expect(panel.get_by_role('button',name='Update position…')).to_be_disabled()
        if os.getenv('NVR_SHOTS'):panel.screenshot(path=os.environ['NVR_SHOTS']+'rename-'+str(width)+'.png')
        panel.get_by_role('button',name='Cancel',exact=True).click()
        panel.get_by_role('button',name='Save current position').click()
        panel.get_by_label('Preset name').fill('Window')
        page.wait_for_timeout(3200)
        expect(panel.get_by_label('Preset name')).to_have_value('Window')
        expect(panel).to_be_visible()
        page.keyboard.press('Escape')
        expect(panel.locator('.presetList')).to_be_hidden()
        assert commands[-1]['op']=='presets'
        page.get_by_role('button',name='Back to cameras').click()
        expect(page.locator('main video')).to_have_count(0)
        def click(label):
            page.get_by_role('button',name=label,exact=True).click()
        expect(page.get_by_role('button',name='Rotate monitors')).to_have_count(0)
        page.evaluate("navTo('live','fixture')")
        expect(page.locator('#monitorBack button')).to_have_count(4)
        if touch:
            click('Stack videos')
            assert page.locator('.cameraGrid').evaluate('g=>g.scrollHeight>g.clientHeight')
            assert page.locator('.cameraGrid .card').first.bounding_box()['width']>=width-2
            click('Show grid')
        else:
            expect(page.locator('#monitorBack .layoutSwitch')).to_be_hidden()
        click('Full screen')
        expect(page.get_by_role('button',name='Exit full screen')).to_be_visible()
        click('Exit full screen')
        click('Monitor settings')
        expect(page.locator('#monitorForm')).to_be_hidden()
        click('Manage monitor')
        page.get_by_label('Monitor name').fill('Draft')
        click('Display')
        click('Playback details')
        click('Cancel')
        click('Manage monitor')
        expect(page.get_by_label('Monitor name')).to_have_value('Draft')
        page.get_by_label('Monitor name').fill('Living Room')
        click('Display')
        page.get_by_label('Switch every (seconds)').fill('10')
        click('Start rotation')
        expect(page.locator('.card[data-stream=sub]')).to_have_count(16)
        click('Monitor settings')
        click('High')
        expect(page.locator('.card[data-stream=main]')).to_have_count(16)
        assert page.locator('#displayOptions').evaluate('d=>d.scrollWidth<=d.clientWidth')
        click('Low')
        click('Close monitor settings')
        page.evaluate('rotation.due=0')
        expect(page.locator('.card[data-stream=main]')).to_have_count(2)
        click('Next monitor')
        expect(page.locator('.card[data-stream=sub]')).to_have_count(16)
        click('Monitor settings')
        expect(page.get_by_role('button',name='Low',exact=True)).to_have_attribute('aria-pressed','true')
        click('Auto')
        click('Close monitor settings')
        page.evaluate('window.currentPlayer=document.querySelector("main video")')
        click('Stop rotation')
        assert page.evaluate('window.currentPlayer===document.querySelector("main video")')
        assert page.evaluate('rotation===null')
        page.evaluate("state.account={role:'viewer',permissions:[]};monitorNavigation()")
        click('Monitor settings')
        expect(page.locator('#monitorSections')).to_be_hidden()
        expect(page.locator('#monitorForm')).to_be_hidden()
        expect(page.locator('#displayOptions')).to_be_visible()
        expect(page.get_by_label('Switch every (seconds)')).to_have_value('10')
        click('Close monitor settings')
        page.evaluate("delete state.account")
        click('Back')
        expect(page.locator('.pausedCard')).to_have_count(16)
        page.evaluate("state.archive=true;state.cameras[0].record=true;state.cameras[0].status='Reconnecting';updateAlerts()")
        expect(page.locator('#recordAlert')).to_contain_text('Reconnecting')
        page.evaluate("state.problem='Storage unavailable';updateAlerts()")
        expect(page.locator('#recordAlert')).to_contain_text('Storage unavailable')
        page.evaluate("state.problem='';state.cameras[0].status='Recording';updateAlerts()")
        expect(page.locator('#recordAlert')).to_be_hidden()
        assert not errors,errors
        assert not external,external
        print('PASS empty screens, 1–16 tiles, offline notice, idle, navigation, PTZ disabled, preferred quality',width,height)
        expect(page.locator('#health')).to_be_hidden()
        def columns():
            return page.locator('.cameraGrid').evaluate('n=>getComputedStyle(n).gridTemplateColumns.split(" ").length')
        if not touch:
            click('Camera order')
            expect(page.locator('.tileSize')).to_be_hidden()
            page.keyboard.press('Escape')
            slider=page.get_by_role('slider',name='Tile size')
            box=slider.bounding_box()
            order=page.locator('#pageActions .orderButton').bounding_box()
            assert box['x']+box['width']<order['x']
            assert abs(box['y']+box['height']/2-order['y']-order['height']/2)<1
            page.mouse.move(box['x']+8,box['y']+box['height']/2)
            page.mouse.down()
            for fraction,n in [(.05,4),(.5,3),(.95,2)]:
                page.mouse.move(box['x']+fraction*box['width'],box['y']+box['height']/2)
                assert columns()==n,columns()
            page.mouse.up()
            expect(page.get_by_role('button',name='Larger tiles')).to_be_disabled()
            page.evaluate('scrollTo(0,document.body.scrollHeight)')
            assert slider.bounding_box()['y']<0
            page.evaluate('scrollTo(0,0)')
            assert slider.bounding_box()==box
            page.reload()
            expect(page.locator('.pausedCard')).to_have_count(16)
            assert columns()==2
        else:
            assert columns()==1
            expect(page.locator('.tileZoom')).to_be_hidden()
            click('Camera order')
            page.locator('.tileSize select').select_option('grid')
            click('Save order')
            assert columns()==2
            click('Stack videos')
            click('Show grid')
            assert columns()==2
            page.set_viewport_size(dict(width=844,height=390))
            assert columns()==2
            click('Stack videos')
            assert columns()==1
            page.set_viewport_size(dict(width=width,height=height))
        count=2
        page.goto(url+'/?discovery#admin/cameras')
        click('Add camera')
        click('Find cameras')
        results=page.locator('#discovered')
        expect(results.locator('strong')).to_have_text(['Device 2','Device 10','Device 1','Device 3'])
        expect(results.locator('button:disabled')).to_have_count(2)
        expect(results.locator('small').last).to_contain_text('Already added')
        expect(page.locator('#discoveryStatus')).to_have_text('4 found · 2 new')
        results.locator('button').first.click()
        expect(page.locator('#editorForm [name=onvif]')).to_have_value('http://192.168.1.2/onvif/device_service')
        page.locator('#editClose').click()
        print('PASS new cameras first, IP order, saved cameras disabled and new camera selection',width)
        count=4
        page.goto(url+'/?zoom#monitor=fixture')
        expect(page.locator('.card')).to_have_count(4)
        expect(page.locator('.liveLabels').first).to_be_hidden()
        click('Monitor settings')
        if not touch:
            click('Large right')
            page.get_by_label('Featured camera').select_option(label='Camera 2')
        page.get_by_role('checkbox',name='Camera name').check()
        page.get_by_role('checkbox',name='Local time').check()
        position=page.get_by_label('Name position')
        expect(position).to_have_value('bottom-left')
        page.get_by_label('Time position').select_option('bottom-right')
        for corner in ['bottom-left','bottom-right','top-left','top-right']:
            position.select_option(corner)
            assert page.locator('.card').first.evaluate('''(host,corner)=>{
                const r=host.getBoundingClientRect(),b=host.querySelector('.liveLabels').getBoundingClientRect();
                return (corner.endsWith('left')?b.left-r.left:r.right-b.right)<=11&&
                    (corner.startsWith('top')?b.top-r.top:r.bottom-b.bottom)<=11;
            }''',corner),corner
        click('Close monitor settings')
        page.reload()
        expect(page.locator('.card')).to_have_count(4)
        card=page.locator('.card').first
        expect(card.locator('.liveLabels').first).to_contain_text('Camera 1')
        expect(card.locator('.liveClock')).to_be_visible()
        expect(card.locator('.liveLabels').first).to_have_attribute('data-corner','top-right')
        if not touch:
            assert page.locator('.card').nth(1).bounding_box()['width']>card.bounding_box()['width']
            card.hover()
            expect(card.locator('button.muted')).to_have_attribute('aria-pressed','true')
            click('Unmute Camera 1')
            expect(card.locator('button.muted')).to_have_count(0)
            click('PTZ for Camera 1')
            with page.expect_response(lambda r:r.url.endswith('/ptz')):
                page.keyboard.press('ArrowRight')
            assert commands[-1]['x']==-1
            click('Close PTZ')
        def zoom_test(host):
            bounds=host.bounding_box()
            x,y=[bounds[k]+bounds[s]/2 for k,s in [('x','width'),('y','height')]]
            if touch:
                session=page.context.new_cdp_session(page)
                for kind,d in [('touchStart',20),('touchMove',40),('touchEnd',0)]:
                    session.send('Input.dispatchTouchEvent',dict(type=kind,touchPoints=[dict(x=x+offset,y=y) for offset in (-d,d)] if d else []))
                session.detach()
            else:
                page.mouse.move(x,y)
                page.mouse.wheel(0,-220)
            reset=host.locator('.zoomReset')
            expect(reset).to_be_visible()
            assert host.locator('video').first.evaluate("v=>new DOMMatrix(getComputedStyle(v).transform).a>1")
            if not touch:
                page.mouse.down();page.mouse.move(x+24,y+17,steps=3);page.mouse.up()
                expect(reset).to_be_visible()
            reset.click()
            expect(reset).to_be_hidden()
            host.dispatch_event('wheel',dict(deltaY=-85,ctrlKey=True,clientX=x,clientY=y))
            expect(reset).to_be_visible()
            for _ in range(8):host.dispatch_event('wheel',dict(deltaY=500,clientX=x,clientY=y))
            expect(reset).to_be_hidden()
        def check_control_positions(selectors):
            # Turning off labels must not shift the toolbars or the footer gradient.
            assert page.evaluate('''selectors=>{
                const controls=selectors.map(s=>document.querySelector(s));
                const positions=()=>controls.map(n=>n.getBoundingClientRect().top);
                const before=positions();
                const labels=document.querySelectorAll('.liveLabels:not([hidden])');
                labels.forEach(n=>n.hidden=true);
                const after=positions();
                labels.forEach(n=>n.hidden=false);
                return labels.length>0&&before.every((top,i)=>top===after[i]);
            }''',selectors)
        check_control_positions(['.monitorBack','.cardFoot','.tileTools'])
        zoom_test(card)
        expect(page.locator('#focus')).to_be_hidden()
        card.locator('.cardOpen').click()
        expect(page.locator('#focus')).to_be_visible()
        expect(page.locator('#focusBody .liveLabels').first).to_have_attribute('data-corner','top-right')
        check_control_positions(['.watchTop','.watchDock'])
        for host in [card,page.locator('#focusBody')]:
            assert host.evaluate('''host=>{
                const corner=()=> {
                    const r=host.getBoundingClientRect(),[n,t]=Array.from(host.querySelectorAll('.liveLabels'),el=>el.getBoundingClientRect());
                    return [r.right-n.right,n.top-r.top,r.right-t.right,r.bottom-t.bottom];
                };
                const before=corner();
                const idle=document.body.classList.toggle('view-idle'),after=corner();
                document.body.classList.toggle('view-idle',!idle);
                return before.every((v,i)=>v>=0&&v<=10&&v===after[i]);
            }''')
        zoom_test(page.locator('.focusStage'))
        assert not errors,errors
        print('PASS responsive sizing, featured layouts, keyboard PTZ, overlays, zoom and reset', width)
        page.close()
    b.close()
server.shutdown()
server.server_close()
