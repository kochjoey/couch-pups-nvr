"""Expose the real app (never deployed) in a loopback test console.

The temporary bridge injects only the lab credential and uses the same real
API and streaming server as the recorder. Never copy this into deployment.
"""
import argparse, base64, os, shutil, signal, subprocess, sys, tempfile, threading, time
import socket, urllib.request, urllib.error, http.client
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from collections import Counter
from protocol_integration import Camera, CAM_USER, CAM_PASS, ADMIN, BASE, cleanup, discovery_responder, unused_port

# sites-preview supplies a local port for its dev command.
parser=argparse.ArgumentParser()
parser.add_argument('--port',type=int,default=int(os.environ.get('PORT','4173')))
parser.add_argument('--host',choices=['127.0.0.1'],default='127.0.0.1')
parser.add_argument('--strictPort',action='store_true')
port=parser.parse_args().port
backend=unused_port(); rtsp=unused_port()
processes=[]
class TestProxy(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def forward(self):
        drop={'connection','transfer-encoding','keep-alive','content-length'}
        payload=self.rfile.read(int(self.headers.get('Content-Length',0))) if self.command=='POST' else None
        hdrs={k:v for k,v in self.headers.items() if k.lower() not in drop|{'host','authorization'}}
        if os.getenv('NVR_LAN_HTTP')=='1':
            if 'Authorization' in self.headers:hdrs['Authorization']=self.headers['Authorization']
        else:
            hdrs['Authorization']='Basic '+base64.b64encode(('admin:'+ADMIN).encode()).decode()
        # Let the app check all real CSRF and media requests normally.
        client=http.client.HTTPConnection('127.0.0.1',backend,timeout=15)
        try:
            client.request(self.command,self.path,body=payload,headers=hdrs)
            r=client.getresponse();data=r.read()
            self.send_response(r.status)
            for k,v in r.getheaders():
                if k.lower() not in drop:self.send_header(k,v)
            self.send_header('Content-Length',str(len(data)));self.end_headers()
            if self.command!='HEAD':self.wfile.write(data)
        except (BrokenPipeError,ConnectionResetError): pass
        finally:client.close()
    do_GET=do_HEAD=do_POST=forward

def run():
    with tempfile.TemporaryDirectory() as t:
        tmp=Path(t)
        mediamtx=os.getenv('NVR_MEDIAMTX') or shutil.which('mediamtx')
        if not mediamtx or not Path(mediamtx).is_file():raise SystemExit('Set NVR_MEDIAMTX to a local MediaMTX executable.')
        cam=ThreadingHTTPServer(('127.0.0.1',0),Camera);cam.calls=Counter();cam.rtsp_port=rtsp
        threading.Thread(target=cam.serve_forever,daemon=True).start()
        udp=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);udp.bind(('127.0.0.1',0))
        threading.Thread(target=discovery_responder,args=(udp,cam.server_port),daemon=True).start()
        proxy=ThreadingHTTPServer(('127.0.0.1',port),TestProxy)
        def launch(args,env=None,cwd=BASE):
            processes.append(subprocess.Popen(args,cwd=cwd,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=env))
        def shutdown(*_):threading.Thread(target=proxy.shutdown,daemon=True).start()
        for sig in (signal.SIGINT,signal.SIGTERM):signal.signal(sig,shutdown)
        try:
            cfg=tmp/'mediamtx.yml'
            cfg.write_text(f"""logLevel: warn
rtsp: true
rtspAddress: 127.0.0.1:{rtsp}
rtspTransports: [tcp]
rtmp: false
hls: false
webrtc: false
srt: false
moq: false
authMethod: internal
authInternalUsers:
  - user: {CAM_USER}
    pass: {CAM_PASS}
    permissions:
      - action: publish
      - action: read
paths:
  main:
  sub:
""")
            launch([mediamtx,str(cfg)],cwd=tmp)
            time.sleep(.4)
            for stream,w,h,testsrc in [('main',1280,960,'testsrc2'),('sub',480,360,'smptebars')]:
                launch(['ffmpeg','-v','error','-nostdin','-re','-f','lavfi','-i',
                        f'{testsrc}=size={w}x{h}:rate=15','-an','-c:v','libx264','-threads','1','-g','30',
                        '-preset','ultrafast','-tune','zerolatency','-f','rtsp','-rtsp_transport','tcp',
                        f'rtsp://{CAM_USER}:{CAM_PASS}@127.0.0.1:{rtsp}/{stream}'])
            boot=f"""import app,ipaddress,discovery
app.LAN=discovery.LAN=(ipaddress.IPv4Network('127.0.0.0/8'),)
discovery.GROUP=('127.0.0.1',{udp.getsockname()[1]})
discovery.REPLY_PORT={unused_port()}
app.main()
"""
            archive=tmp/'archive'; archive.mkdir(mode=0o700)
            launch([sys.executable,'-c',boot,'--port',str(backend),'--segment','6','--data',str(tmp/'data')],
                {**os.environ,'NVR_PASSWORD':ADMIN,'NVR_ARCHIVE':'' if os.getenv('NVR_TEST_STORAGE') else str(archive),'NVR_CAMERA_SUBNETS':'127.0.0.0/8','NVR_DISCOVERY_INTERFACE':'127.0.0.1'})
            proxy.serve_forever()
        finally:
            proxy.server_close();cam.shutdown();cam.server_close();udp.close();cleanup(processes)
if __name__=='__main__':run()
