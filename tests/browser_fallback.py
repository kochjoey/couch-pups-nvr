"""Exercise the actual live fallback and log with synthetic feeds on loopback."""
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
        # Simulate rejection of the first codec probe only. Let buffered HLS play.
        p.evaluate("""()=>{
          const original=MediaSource.isTypeSupported;
          MediaSource.isTypeSupported=function(){
            MediaSource.isTypeSupported=original;
            return false;
          };
        }""")
        click('Living Room')
        p.wait_for_function("""()=>{const v=document.querySelector('.card video');
           return v?.dataset.transport==='hls'&&v.currentTime>0}""",timeout=30000)
        for _ in range(60):
            reports=p.evaluate("async()=> (await api('/api/diagnostics')).items")
            if any(row['kind']=='Low delay failed' and row['screen']=='Monitor' and row['code']==103 for row in reports):break
            p.wait_for_timeout(250)
        else:raise AssertionError(reports)
        p.evaluate('()=>refresh()')
        p.mouse.move(100,100)
        click('Back')
        p.locator('#alertsLink').click()
        notice=p.locator('.notificationRow').filter(has_text='Live view tried buffered playback')
        expect(notice).to_contain_text('Recording is independent')
        notice.click()
        incident=p.locator('.highlightAlert')
        expect(incident).to_contain_text('Settings → Live playback')
        incident.get_by_role('button',name='View report').click()
        detail=p.locator('#browserDiagnostics .highlightAlert')
        expect(detail).to_contain_text('video or audio format')
        expect(detail).to_contain_text('Buffered video started')
        expect(detail).not_to_contain_text('HTTP 103')
        p.evaluate("""()=>{
          browserLog.capture('Low delay failed');
          browserLog.fallback(document.createElement('video'),1)();
        }""")
        expect(p.locator('#browserDiagnostics')).to_contain_text('The viewer did not report the cause',timeout=12000)
        expect(p.locator('#browserDiagnostics')).to_contain_text('No new video data arrived')
        expect(p.locator('#browserDiagnostics')).to_contain_text('Playback was not confirmed')
        assert not errors,errors
        b.close()
        print('PASS direct fallback, buffered playback, diagnostic reasons, old reports, bell and help')
    finally: cleanup([proc])
