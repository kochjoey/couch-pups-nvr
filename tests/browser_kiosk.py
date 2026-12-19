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
        click('Notifications')
        click('Clear all')
        expect(p.locator('#notifications')).to_contain_text('No new notifications')
        click('Close notifications')
        profile_action(p,'Admin settings')
        p.locator('.adminNav').get_by_role('button',name='Monitors',exact=True).click()
        click('Home monitor order')
        click('Move Workshop up')
        click('Save order')
        click('Home')
        p.reload()
        expect(p.locator('#rooms button').first).to_contain_text('Workshop')
        click('Monitors')
        expect(p.locator('.monitorCard').first).to_contain_text('Living Room')
        click('Home')
        profile_action(p,'Admin settings')
        p.locator('.adminNav').get_by_role('button',name='Monitors',exact=True).click()
        click('Home monitor order')
        p.get_by_label('Order monitors by').select_option('name')
        click('Save order')
        click('Home')
        expect(p.locator('#rooms button').first).to_contain_text('Living Room')
        # Simulate a browser where sourceopen and the HLS player never start.
        p.evaluate("""()=>{
          MediaSource.prototype.addEventListener=()=>{};
          window.Hls=class {static isSupported(){return true} static Events={};on(){}loadSource(){}attachMedia(){}destroy(){}};
        }""")
        click('Living Room')
        p.wait_for_function("""()=>{const v=document.querySelector('.card video');
           return v?.dataset.transport==='jpeg'&&v.currentTime>0.6&&v.videoWidth===480}""",timeout=45000)
        p.mouse.move(105,105)
        click('Back')
        profile_action(p,'Settings')
        click('Live playback')
        click('Compatibility')
        click('Home')
        click('Workshop')
        p.wait_for_function("()=>document.querySelector('.card video')?.currentTime>0.5")
        assert not errors,errors
        b.close()
        print('PASS shared order, clear all and compatibility playback including stalled MSE and HLS')
    finally:cleanup([proc])
