"""Rebuild manual screenshots only from an isolated local demo and check display controls."""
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
    for _ in range(5): events.log('Unknown','127.0.0.1','Sign-in failed')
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
        out=BASE/'web'/'guide'
        out.mkdir(exist_ok=True)
        def shot(name,sel):
            p.mouse.move(1,1)
            n=p.locator(sel).first
            n.screenshot(path=out/(name+'.png'),animations='disabled')
            assert p.evaluate('document.documentElement.scrollWidth<=innerWidth'),name
        def edit():
            click('Edit Living Room Wide')
            expect(p.locator('#editor')).to_be_visible()
        p.goto(url)
        sign_in(p,password)
        p.wait_for_function("()=>document.querySelectorAll('.stillStamp').length===2")
        p.wait_for_function("()=>[...document.querySelectorAll('[data-home-status]')].every(n=>n.textContent==='Recording')")
        shot('home','body')
        click('Notifications')
        expect(p.locator('.newNotice')).to_have_count(2)
        shot('bell','#notifications')
        p.keyboard.press('Escape')
        expect(p.locator('#notifications')).to_be_hidden()
        profile_action(p,'Settings')
        expect(p.get_by_text('Camera wall',exact=True)).to_have_count(0)
        expect(p.locator('.iconDialog')).to_have_count(0)
        expect(p.locator('.passwordPanel')).to_be_visible()
        for width in (320,390,820,860,1120):
            p.set_viewport_size(dict(width=width,height=760))
            assert p.evaluate('document.documentElement.scrollWidth<=innerWidth'),width
        p.locator('.iconPanel summary').click()
        click('Paw icon')
        click('Teal')
        shot('profile','.iconPanel')
        click('Save icon')
        expect(p.locator('#avatar')).to_have_attribute('data-color','teal')
        p.reload()
        expect(p.locator('#avatar svg')).to_be_visible()
        click('Viewing preferences')
        shot('preferences','.personalSettings')
        click('Monitor quality')
        p.get_by_role('group',name='Living Room',exact=True).get_by_role('button',name='Low').click()
        click('Home')
        edit()
        p.locator('#aspectOptions summary').click()
        p.get_by_label('Low stream aspect ratio').select_option('16:9')
        expect(p.get_by_label('Full stream aspect ratio')).to_have_value('auto')
        shot('shape','#aspectOptions')
        click('Save camera')
        expect(p.locator('#editor')).to_be_hidden()
        p.reload()
        p.wait_for_selector('.correctAspect img')
        click('Living Room')
        p.wait_for_function('()=>document.querySelector(".card video")?.currentTime>0')
        v=p.locator('.card video')
        assert v.evaluate('v=>v.videoWidth===480&&v.videoHeight===360')
        for w,h in [(1120,720),(390,844),(844,390)]:
            p.set_viewport_size(dict(width=w,height=h))
            p.wait_for_function('''()=>{const r=document.querySelector(".card video")?.getBoundingClientRect();return r?.width>100 && Math.abs(r.width/r.height-16/9)<.02}''')
            box=v.bounding_box()
            assert box['width']>100 and abs(box['width']/box['height']-16/9)<.02,box
        p.set_viewport_size(dict(width=1120,height=720))
        p.mouse.move(500,104)
        click('Back')
        click('New monitor')
        p.get_by_label('Monitor name').fill('Overview')
        for item in p.locator('#members input').all():item.check()
        click('Save monitor')
        p.wait_for_selector('body.monitor-mode')
        click('Monitor settings')
        p.set_viewport_size(dict(width=1120,height=1250))
        click('Large left')
        shot('monitor','#displayOptions')
        p.set_viewport_size(dict(width=1120,height=720))
        click('Close monitor settings')
        click('Back')
        cameras=p.evaluate("state.cameras")
        stamp=int(time.time())-3
        events.detect(cameras[0],'motion',stamp-1,False)
        for offset in (55,22,0):
            events.detect(cameras[1],'pet',stamp-offset,False)
        click('Recordings')
        p.wait_for_function('()=>document.querySelectorAll(".reviewTile video").length===2&&[...document.querySelectorAll(".reviewTile video")].every(v=>v.readyState>=2)')
        p.wait_for_selector('.eventMarker.pet')
        shot('review','.review')
        for tab in ['Snapshots','Locked']:
            click(tab)
            expect(p.locator('.lockFilters')).to_be_visible()
            expect(p.get_by_role('button',name='Recording cameras')).to_have_count(0)
        click('Home')
        edit()
        p.locator('#cameraRecording summary').click()
        p.get_by_label('Enable recording').uncheck()
        click('Save camera')
        expect(p.locator('#editor')).to_be_hidden()
        edit()
        p.locator('#cameraRecording summary').click()
        click('Weekly')
        click('Sun')
        click('Sat')
        expect(p.get_by_label('Enable recording')).to_be_checked()
        shot('plan','#cameraRecording')
        p.set_viewport_size(dict(width=360,height=740))
        assert p.locator('#editor').evaluate("d=>d.scrollWidth<=d.clientWidth+1")
        click('Save camera')
        click('Enable recording')
        expect(p.locator('#editor')).to_be_hidden()
        p.wait_for_function("()=>state.cameras.some(c=>c.record&&c.schedule?.windows[0].days.length===5)")
        p.set_viewport_size(dict(width=1120,height=720))
        profile_action(p,'Admin settings')
        click('Backups')
        expect(p.get_by_role('button',name='Download backup')).to_be_enabled()
        shot('backup','.portable')
        p.set_viewport_size(dict(width=1000,height=1060))
        p.evaluate('''()=>detectionEditor({...state.cameras[0],record:true,
          event_info:{status:'Listening',kinds:['motion','person','pet','vehicle']},
          detection:{enabled:true,notify:['pet'],triggers:['pet','person'],before:10,after:20}})''')
        shot('events','.detectionEditor')
        click('Cancel')
        guide=b.new_page(viewport=dict(width=390,height=844))
        guide.goto((BASE/'web'/'manual.html').as_uri())
        assert guide.evaluate("document.documentElement.scrollWidth<=innerWidth&&Array.from(document.images).every(i=>i.naturalWidth>0)")
        guide.set_viewport_size(dict(width=680,height=1016))
        # Opt in to a site-specific link when printing a copy for a deployed NVR.
        origin=os.getenv('NVR_MANUAL_ORIGIN')
        if origin:
            assert re.fullmatch(r'https?://[a-zA-Z0-9.-]+(?::[0-9]+)?',origin)
            guide.locator('#recoveryTool').evaluate("(a,origin)=>a.href=origin+'/api/portable/recovery'",origin)
        else:
            guide.locator('#recoveryTool').evaluate("a=>a.replaceWith('Open the web manual to download recovery.py')")
        doc=guide.pdf(prefer_css_page_size=True,print_background=True,outline=True,tagged=True)
        assert len(re.findall(rb'/Type\s*/Page\b',doc))==guide.locator('main>section').count(),'Review manual pagination'
        (BASE/'User-Manual.pdf').write_bytes(doc)
        assert not errors,errors
        print('PASS manual images, live correction, notification dismissal, avatar persistence and schedule start')
        b.close()
    finally: cleanup([proc])
