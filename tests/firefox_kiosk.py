"""Isolated Firefox ESR layout and decoder check. Only synthetic video.
A disposable profile signs in on the local form. No real camera is opened.
"""
import json,os,socket,subprocess,sys,tempfile,time
from pathlib import Path
from protocol_integration import BASE,unused_port,cleanup

with tempfile.TemporaryDirectory() as tmp:
    home=Path(tmp); port=unused_port(); control=unused_port()
    prefs={'marionette.port':control,'browser.shell.checkDefaultBrowser':False,
        'browser.startup.homepage':'about:blank','browser.startup.page':0,
        'network.proxy.type':1,'network.proxy.http':'127.0.0.1','network.proxy.http_port':1,
        'network.proxy.ssl':'127.0.0.1','network.proxy.ssl_port':1,'network.proxy.no_proxies_on':'127.0.0.1,localhost',
        'network.dns.disablePrefetch':True,'network.prefetch-next':False,
        'network.captive-portal-service.enabled':False,'network.connectivity-service.enabled':False,
        'toolkit.telemetry.enabled':False,'datareporting.policy.dataSubmissionEnabled':False,
        'browser.newtabpage.enabled':False,'browser.newtabpage.activity-stream.feeds.telemetry':False,
        'media.gmp-manager.updateEnabled':False,'app.normandy.enabled':False,
        'browser.startup.firstrunSkipsHomepage':True,'browser.aboutwelcome.enabled':False}
    (home/'user.js').write_text(''.join(f'user_pref({json.dumps(k)}, {json.dumps(v)});\n' for k,v in prefs.items()))
    demo="""import app
orig=app.State.__init__
def seed(self,*args,**kwargs):
    orig(self,*args,**kwargs)
    assert self.media.demo
    self.cams=[app.makecam(dict(name=f'Room {i}',room='Workshop',record=True),dict(sample=1+i%2)) for i in range(4)]
    self.monitors=app.migrate_rooms(self.cams,True)
    self.persist()
app.State.__init__=seed
app.main()
"""
    ps=[]
    try:
        env={k:v for k,v in os.environ.items() if not k.startswith('NVR_')}
        ps.append(subprocess.Popen([sys.executable,'-c',demo,'--demo','--segment','6','--bind','127.0.0.1','--port',str(port),'--data',str(home/'demo')],cwd=BASE,env=env|{'NVR_PASSWORD':'temporary-synthetic-test','NVR_LAN_HTTP':'1'}))
        ps.append(subprocess.Popen([os.environ['NVR_FIREFOX'],'--headless','--no-remote','--profile',tmp,'--marionette','about:blank'],cwd=tmp,env=env,stdout=subprocess.DEVNULL))
        for _ in range(120):
            try: sock=socket.create_connection(('127.0.0.1',control),timeout=1); break
            except OSError:
                if ps[-1].poll() is not None: raise RuntimeError('Firefox exited')
                time.sleep(.2)
        else: raise RuntimeError('Marionette was not ready')
        sock.settimeout(30)
        incoming=sock.makefile('rb')
        def read():
            size=b''
            while True:
                ch=incoming.read(1)
                if ch==b':': break
                if not ch: raise RuntimeError('Marionette closed')
                size+=ch
            return json.loads(incoming.read(int(size)))
        assert read()['marionetteProtocol']==3
        def call(method,**args):
            msg=json.dumps([0,1,'WebDriver:'+method,args]).encode()
            sock.sendall(str(len(msg)).encode()+b':'+msg)
            response=read()
            if response[2]:raise RuntimeError(response[2]['message'])
            return response[3]
        def js(script):
            return call('ExecuteScript',script=script,args=[],newSandbox=True,sandbox=None)['value']
        def wait(script):
            for _ in range(85):
                if js('return '+script):return
                time.sleep(.5)
            raise RuntimeError(js('return document.body.innerText'))
        call('NewSession',capabilities={})
        call('SetWindowRect',width=1366,height=768)
        call('Navigate',url=f'http://127.0.0.1:{port}/#room=Workshop')
        wait("location.pathname==='/login'&&!location.hash")
        js("""document.querySelector('#username').value='admin';
          document.querySelector('#password').value='temporary-synthetic-test';
          document.querySelector('#login').requestSubmit();""")
        wait("location.hash==='#all' && document.querySelectorAll('.pausedCard').length===4")
        js("document.querySelector('#rooms button').click()")
        wait("document.querySelectorAll('main video').length===4 && Array.from(document.querySelectorAll('main video')).every(v=>v.videoWidth===1280&&v.currentTime>0)")
        print('PASS Firefox four simultaneous Auto high tiles',flush=True)
        js("document.querySelector('[aria-label=\"Monitor settings\"]').click();document.querySelector('#displayOptions .modes button:nth-child(2)').click();document.querySelector('#monitorEditor').close()")
        wait("document.querySelectorAll('main video').length===4 && Array.from(document.querySelectorAll('main video')).every(v=>v.videoWidth===480&&v.currentTime>0)")
        wait("document.body.classList.contains('view-idle')")
        assert js("return [...document.querySelectorAll('main video')].every(v=>v.dataset.transport==='direct')")
        print('PASS Firefox four simultaneous 480x360 tiles, idle controls',flush=True)
        js("document.querySelector('.cardOpen').click()")
        wait("document.querySelector('dialog video')?.videoWidth===1280 && document.querySelector('dialog video').currentTime>0")
        js("document.querySelector('.cameraStep.left').click()")
        wait("document.querySelector('.dockIdentity strong')?.textContent==='Room 3' && document.querySelector('#focus video')?.videoWidth===1280")
        js("document.querySelector('.cameraStep.right').click()")
        wait("document.querySelector('.dockIdentity strong')?.textContent==='Room 0' && document.querySelector('#focus video')?.videoWidth===1280")
        print('PASS Firefox monitor camera arrows wrap in both directions',flush=True)
        js("document.querySelector('.dockQuality').click()")
        wait("document.querySelector('dialog video')?.videoWidth===480 && document.querySelector('dialog video').currentTime>0")
        js("document.querySelector('.focusBack').click()")
        wait("!document.querySelector('#focus').open && document.querySelectorAll('main video').length===4")
        print('PASS Firefox full, low, back to room',flush=True)
        js("document.querySelector('#monitorBack button').click()")
        wait("location.hash==='#all' && document.querySelectorAll('.pausedCard').length===4")
        js("document.querySelector('#manage button').click()")
        wait("document.querySelector('.review')!==null")
        wait("document.querySelectorAll('.reviewTile video').length===4 && [...document.querySelectorAll('.reviewTile video')].every(v=>v.readyState>=2)")
        js("document.querySelector('.reviewPlay').click()")
        wait("[...document.querySelectorAll('.reviewTile video')].every(v=>!v.paused&&v.currentTime>0)")
        js("document.querySelector('.reviewPlay').click(); document.querySelector('.reviewPick').click()")
        wait("document.querySelectorAll('.reviewTile video').length===4 && document.querySelector('.reviewTile.selected')")
        js("document.querySelector('.reviewTile.selected .reviewPick').click()")
        wait("document.querySelectorAll('.reviewTile video').length===1 && document.querySelector('.reviewTile video').paused")
        print('PASS Firefox four-camera archive playback, pause and single camera',flush=True)
        sock.close()
    finally:cleanup(ps)
