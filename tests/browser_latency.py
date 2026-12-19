"""Measure a disposable local RTSP feed from frame generation to Chromium.
The only images processed here are synthetic binary time codes.
"""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

from playwright.sync_api import sync_playwright
from protocol_integration import BASE, unused_port, retry, cleanup, ADMIN, CAM_USER, CAM_PASS
from signin import sign_in


def publish(stream, stop):
    # Each of 24 vertical stripes represents one bit of the source clock.
    # Generate live timestamps rather than deriving the result from buffer size.
    due = time.monotonic()
    try:
        while not stop.is_set():
            now = time.time_ns() // 1_000_000
            row = b''.join(bytes([255 if now & (1 << bit) else 0])*16 for bit in range(24))
            stream.write(row*96)
            stream.flush()
            due += .04
            stop.wait(max(0, due-time.monotonic()))
    except BrokenPipeError:
        pass


def run():
    port,rtsp=unused_port(),unused_port()
    processes=[]
    stop=threading.Event()
    def launch(cmd,**options):
        proc=subprocess.Popen(cmd,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,**options)
        processes.append(proc)
        return proc

    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        try:
            cfg=root/'mediamtx.yml'
            cfg.write_text(f"""logLevel: warn
rtspAddress: 127.0.0.1:{rtsp}
rtspTransports: [tcp]
rtmp: false
hls: false
webrtc: false
srt: false
moq: false
playback: false
authInternalUsers:
  - user: {CAM_USER}
    pass: {CAM_PASS}
    permissions:
      - action: publish
      - action: read
paths:
  main:
""")
            launch([os.environ['NVR_MEDIAMTX'],str(cfg)],cwd=root)
            def ready(n):
                with socket.create_connection(('127.0.0.1',n),timeout=.4): return True
            retry(lambda:ready(rtsp),6)
            address=f'rtsp://{CAM_USER}:{CAM_PASS}@127.0.0.1:{rtsp}/main'
            writer=launch(['ffmpeg','-nostdin','-v','error','-f','rawvideo','-pix_fmt','gray',
                '-video_size','384x96','-framerate','25','-i','pipe:0',
                '-re','-f','lavfi','-i','sine=sample_rate=16000',
                '-pix_fmt','yuv420p','-c:v','libx264','-threads','1','-g','25',
                '-preset','ultrafast','-tune','zerolatency','-c:a','aac','-f','rtsp',
                '-rtsp_transport','tcp',address],stdin=subprocess.PIPE)
            threading.Thread(target=publish,args=(writer.stdin,stop),daemon=True).start()
            seed=f"""import app,ipaddress,discovery
app.LAN=discovery.LAN=(ipaddress.IPv4Network('127.0.0.0/8'),)
original=app.State.__init__
def fixture(self,*args,**kw):
    original(self,*args,**kw)
    self.cams=[app.makecam(dict(name='Clock',main={address!r},audio=True),{{}})]
    self.apply()
app.State.__init__=fixture
app.main()
"""
            env={k:v for k,v in os.environ.items() if not k.startswith('NVR_')}
            launch([sys.executable,'-c',seed,'--bind','127.0.0.1','--port',str(port),'--data',str(root/'data')],
                   cwd=BASE,env=env|dict(NVR_PASSWORD=ADMIN,NVR_LAN_HTTP='1',NVR_CAMERA_SUBNETS='127.0.0.0/8'))
            retry(lambda:ready(port),6)
            with sync_playwright() as pw:
                browser=pw.chromium.launch(executable_path=os.environ['NVR_CHROMIUM'])
                page=browser.new_page()
                page.goto(f'http://127.0.0.1:{port}/')
                sign_in(page,ADMIN)
                page.locator('.cardOpen').first.click()
                page.wait_for_function("()=>document.querySelector('#focus video')?.currentTime>0",timeout=15000)
                page.get_by_role('button',name='Unmute',exact=True).click()
                out=page.evaluate("""async ()=>{
                  const v=document.querySelector('#focus video');
                  const canvas=document.createElement('canvas');canvas.width=384;canvas.height=1;
                  const ctx=canvas.getContext('2d',{willReadFrequently:true});
                  const samples=[],begin=performance.now();
                  let waits=0;
                  v.addEventListener('waiting',()=>waits++);
                  await new Promise((resolve,reject)=>{
                    const timer=setTimeout(()=>reject(Error('Clock video stalled')),18000);
                    function measure(t,frame){
                      ctx.drawImage(v,0,40,384,1,0,0,384,1);
                      const data=ctx.getImageData(0,0,384,1).data;
                      let code=0;
                      for(let i=0;i<24;i++)if(data[(i*16+8)*4]>128)code+=1<<i;
                      const elapsed=performance.now()-begin;
                      if(elapsed>2000)samples.push((Math.round(performance.timeOrigin+frame.expectedDisplayTime)-code)&0xffffff);
                      if(elapsed<12000)v.requestVideoFrameCallback(measure);
                      else{clearTimeout(timer);resolve();}
                    }
                    v.requestVideoFrameCallback(measure);
                  });
                  samples.sort((a,b)=>a-b);
                  return {transport:v.dataset.transport,samples:samples.length,waits,muted:v.muted,
                    audio:v.webkitAudioDecodedByteCount,median:samples[Math.floor(samples.length*.5)],
                    p95:samples[Math.floor(samples.length*.95)]};
                }""")
                print(out,flush=True)
                assert out['transport']=='direct' and not out['muted'] and out['audio']>0
                assert out['samples']>160 and 0<out['median']<3000 and out['p95']<4000
                # Simulate a brief network pause in this browser only. The
                # original live player and audio should recover without a reload.
                page.evaluate("""()=>{
                  const v=document.querySelector('#focus video');
                  window.beforePause=v.currentTime;window.waited=false;
                  v.addEventListener('waiting',()=>window.waited=true,{once:true});
                  const fetch=window.fetch;
                  window.fetch=async(...args)=>{
                    if(String(args[0]).startsWith('/live/fragments?')){
                      window.fetch=fetch;
                      await new Promise(r=>setTimeout(r,1200));
                    }
                    return fetch(...args);
                  };
                }""")
                page.wait_for_function("""()=>{
                  const v=document.querySelector('#focus video');
                  return window.waited&&v.dataset.transport==='direct'&&!v.muted&&!v.paused&&
                    v.readyState>=3&&v.currentTime>window.beforePause+3&&Number(v.dataset.lag)<1100;
                }""",timeout=12000)
                print('PASS delayed live fetch recovered with audio',flush=True)
                browser.close()
        finally:
            stop.set()
            cleanup(processes)


if __name__=='__main__':
    run()
