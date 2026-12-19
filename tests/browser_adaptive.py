"""Induce frame drops in one synthetic player and verify recovery and pinned quality."""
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
        click('Living Room')
        p.wait_for_function("()=>document.querySelector('.card video')?.currentTime>0")
        expect(p.locator('.card')).to_have_attribute('data-stream','main')
        def degrade():
            p.locator('.card video').first.evaluate("""v=>{
              const start=performance.now();
              v.getVideoPlaybackQuality=()=>{
                const total=Math.round((performance.now()-start)/40);
                return {totalVideoFrames:total,droppedVideoFrames:Math.floor(total/4)};
              };
            }""")
        degrade()
        p.wait_for_selector('.card[data-stream=sub]',timeout=30000)
        p.wait_for_function("()=>document.querySelector('.card video')?.videoWidth===480")
        print('Switched to Low after sustained 25% drops',flush=True)
        p.wait_for_selector('.card[data-stream=main]',timeout=55000)
        p.wait_for_function("()=>document.querySelector('.card video')?.videoWidth===1280")
        print('Returned to High on stable playback',flush=True)
        p.mouse.move(500,140)
        click('Monitor settings')
        click('High')
        click('Close monitor settings')
        degrade()
        p.wait_for_timeout(13000)
        expect(p.locator('.card')).to_have_attribute('data-stream','main')
        expect(p.locator('.card video')).to_have_count(1)
        assert not errors,errors
        b.close()
        print('PASS adaptive quality and manual override')
    finally: cleanup([proc])
