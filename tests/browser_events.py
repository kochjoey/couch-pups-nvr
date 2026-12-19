"""Synthetic event history, timeline jumps, type filters and recording controls."""
import os,time,sys,subprocess,tempfile,socket
from pathlib import Path
from playwright.sync_api import sync_playwright,expect
from protocol_integration import BASE,cleanup,unused_port
from signin import sign_in,profile_action
sys.path.insert(0,str(BASE))
from operations import Events

password='temporary-local-fixture'
port=unused_port()
url=f'http://127.0.0.1:{port}'
with tempfile.TemporaryDirectory() as d,sync_playwright() as pw:
    proc=subprocess.Popen([sys.executable,'app.py','--demo','--data',d,'--port',str(port),'--segment','5'],cwd=BASE,
        env={k:v for k,v in os.environ.items() if not k.startswith('NVR_')}|dict(NVR_PASSWORD=password))
    try:
        browser=pw.chromium.launch(executable_path=os.environ['NVR_CHROMIUM'])
        p=browser.new_page(viewport=dict(width=1120,height=720))
        errors=[]
        p.on('pageerror',lambda e:errors.append(str(e)))
        p.set_default_timeout(9000)
        def click(name):p.get_by_role('button',name=name,exact=True).click()
        for _ in range(100):
            try:
                with socket.create_connection(('127.0.0.1',port),timeout=.2):break
            except OSError:time.sleep(.05)
        p.goto(url)
        sign_in(p,password)
        cams=p.evaluate("state.cameras")
        store=Events(Path(d))
        t=int(time.time())
        store.detect(cams[0],'motion',t,False)
        store.detect(cams[1],'motion',t-180,False)
        for dt in (1,32,73):
            store.detect(cams[1],'pet',t+dt,True)
        def stub(route):
            r=route.fetch()
            data=r.json()
            for c in data['cameras']:
                c['onvif']=True
                c['event_info']=dict(status='Listening',kinds=['motion','pet'])
            route.fulfill(response=r,json=data)
        p.route('**/api/status',stub)
        p.evaluate('refresh()')
        profile_action(p,'Admin settings')
        click('Recording')
        for width in [1120,390,320]:
            p.set_viewport_size(dict(width=width,height=720))
            p.locator('.scheduleRow').first.get_by_role('button',name='Camera events').click()
            expect(p.locator('.detectionEditor')).to_be_visible()
            assert not p.locator('.detectionEditor').get_by_text('Vehicle',exact=True).count()
            p.get_by_label('Event-only recording').check()
            click('Save events')
            expect(p.locator('.detectionEditor .error')).to_contain_text('Select')
            assert p.locator('.detectionEditor').evaluate('el=>el.scrollWidth<=el.clientWidth')
            click('Cancel')
            assert p.evaluate('document.documentElement.scrollWidth<=innerWidth'),width
        click('Recordings')
        click('Events')
        expect(p.locator('.detectionRow')).to_have_count(3)
        p.locator('.filters select').nth(1).select_option('pet')
        expect(p.locator('.detectionRow')).to_have_count(1)
        expect(p.locator('.detectionRow')).to_contain_text('Workshop')
        assert p.evaluate('document.documentElement.scrollWidth<=innerWidth')
        expect(p.locator('.detectionRow')).to_contain_text('3 detections')
        click('View on timeline')
        p.wait_for_selector('.reviewLane .eventMarker.pet',timeout=22500)
        assert abs(p.evaluate('playbackPosition.at')-(t+1))<.1
        expect(p.locator('.reviewLane .eventMarker.pet svg')).to_be_visible()
        expect(p.locator('.reviewLane .eventSpan.pet')).to_have_count(1)
        expect(p.locator('.reviewLane .eventMarker.pet')).to_contain_text('')
        assert '3 detections' in p.locator('.eventMarker.pet').get_attribute('title')
        def poll_markers():
            with p.expect_response(lambda r:'/api/detections?' in r.url and 'known=' in r.url) as reply:
                p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            return reply.value.json()
        assert poll_markers()['unchanged']
        event=store.detect(cams[1],'pet',t+82,False)
        change=poll_markers()
        assert len(change['items'])==1 and change['reuse']
        p.wait_for_function("()=>document.querySelector('.eventMarker.pet')?.title.includes('4 detections')")
        store._run(lambda db:db.execute('DELETE FROM detections WHERE id=?',(event,)))
        poll_markers()
        p.wait_for_function("()=>document.querySelector('.eventMarker.pet')?.title.includes('3 detections')")
        motion=p.locator('.reviewLane .eventMarker.motion')
        expect(motion).to_be_visible()
        motion.click(position={'x':3,'y':4})
        assert abs(p.evaluate('playbackPosition.at')-(t-180))<.1
        p.locator('.eventMarker.pet').click()
        assert abs(p.evaluate('playbackPosition.at')-(t+1))<.1
        click('Filter timeline events')
        click('Clear selection')
        p.get_by_role('checkbox',name='Pet',exact=True).check()
        click('Apply')
        expect(p.locator('.markerFilter.filtered')).to_have_attribute('title','Filter timeline events · Pet')
        expect(p.locator('.markerFilter svg')).to_be_visible()
        expect(p.locator('.markerFilter')).to_have_text('')
        assert p.evaluate("JSON.parse(localStorage.getItem(displayKey())).markerTypes.join()")=='pet'
        expect(p.locator('.eventMarker:not(.pet)')).to_have_count(0)
        p.wait_for_function('()=>pendingPreferences===0')
        assert p.evaluate("async()=>(await api('/api/status')).preferences.markerTypes.join()")=='pet'
        click('Filter timeline events')
        click('Clear selection')
        click('Apply')
        expect(p.locator('.markerFilter.filtered')).to_have_attribute('title','Filter timeline events · Hidden')
        expect(p.locator('.eventMarker')).to_have_count(0)
        expect(p.locator('.eventSpan')).to_have_count(0)
        click('Filter timeline events')
        click('Select all')
        click('Apply')
        expect(p.locator('.markerFilter.filtered')).to_have_count(0)
        expect(p.locator('.reviewLane .eventMarker.pet')).to_be_visible()
        assert not errors,errors
        browser.close()
        print('PASS event settings, filters, history, timeline markers and jump')
    finally:cleanup([proc])
