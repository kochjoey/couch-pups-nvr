"""Isolated end-to-end protocol test. Requires the MediaMTX binary and FFmpeg.

Only opens loopback sockets. The local ONVIF fixture sends real UDP/SOAP messages,
and MediaMTX serves two real, authenticated RTSP paths generated live by FFmpeg.
The test adapter maps multicast to unicast on loopback and permits loopback camera
addresses only in the test process. It does not test multicast delivery or hardware.
"""
import base64
import hashlib
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from xml.etree import ElementTree as ET

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
import discovery

ADMIN='laboratory-admin-test'
CAM_USER='lab-cam'
CAM_PASS='laboratory-cam-test'
AUTH='Basic '+base64.b64encode(('admin:'+ADMIN).encode()).decode()
OPENER=urllib.request.build_opener(urllib.request.ProxyHandler({}))

def unused_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0))
        return s.getsockname()[1]

def local_name(element):
    return element.tag.rsplit('}',1)[-1]

def get(root,key,default=''):
    return next((n.text or default for n in root.iter() if local_name(n)==key),default)

def retry(fn,seconds=22):
    until=time.monotonic()+seconds
    last=None
    while time.monotonic()<until:
        try:
            value=fn()
            if value: return value
        except (OSError,urllib.error.URLError,subprocess.SubprocessError,ValueError) as e:
            last=e
        time.sleep(.3)
    raise AssertionError(f'Expected lab result not observed: {last}')

def request(base,path,data=None,code=200):
    headers={'Authorization':AUTH}
    if data is not None: headers.update({'X-NVR-Request':'1','Content-Type':'application/json'})
    req=urllib.request.Request(base+path,headers=headers,data=json.dumps(data).encode() if data is not None else None)
    try: response=OPENER.open(req,timeout=15)
    except urllib.error.HTTPError as e: response=e
    with response as r:
        raw=r.read()
        if r.status!=code: raise ValueError(f'{path} returned HTTP {r.status}: {raw[:200]}')
        return json.loads(raw) if r.headers.get('Content-Type','').startswith('application/json') else raw

class Camera(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def finish_xml(self,body,code=200):
        data=f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body>{body}</s:Body></s:Envelope>'.encode()
        self.send_response(code)
        self.send_header('Content-Type','application/soap+xml')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers(); self.wfile.write(data)
    def do_POST(self):
        root=ET.fromstring(self.rfile.read(int(self.headers['Content-Length'])))
        nonce=base64.b64decode(get(root,'Nonce'))
        expected=base64.b64encode(hashlib.sha1(nonce+get(root,'Created').encode()+CAM_PASS.encode()).digest()).decode()
        if get(root,'Username')!=CAM_USER or get(root,'Password')!=expected:
            self.server.calls['BadPassword']+=1
            return self.finish_xml('<Fault/>',401)
        body=next(e for e in root if local_name(e)=='Body')
        op=local_name(body[0]); self.server.calls[op]+=1
        if op=='GetCapabilities':
            addr=f'http://127.0.0.1:{self.server.server_port}'
            self.finish_xml(f'<Capabilities><Media XAddr="{addr}/media"/><PTZ XAddr="{addr}/ptz"/></Capabilities>')
        elif op=='GetDeviceInformation':
            self.finish_xml('<Information><Manufacturer>Local test fixture</Manufacturer><Model>Lab camera</Model></Information>')
        elif op=='GetProfiles':
            self.finish_xml(''.join(f'<Profiles token="{k}"><Name>{k}</Name><VideoEncoderConfiguration><Encoding>H264</Encoding><Width>{w}</Width><Height>{h}</Height></VideoEncoderConfiguration>{pt}</Profiles>'
                        for k,w,h,pt in [('main',1280,960,'<PTZConfiguration><NodeToken>head</NodeToken></PTZConfiguration>'),('sub',480,360,'')]))
        elif op=='GetStreamUri':
            p=get(root,'ProfileToken')
            if p not in ('main','sub'): return self.finish_xml('<Fault/>',400)
            self.finish_xml(f'<MediaUri><Uri>rtsp://127.0.0.1:{self.server.rtsp_port}/{p}</Uri></MediaUri>')
        elif op=='GetNodes':
            self.finish_xml('<PTZNode token="head"><MaximumNumberOfPresets>25</MaximumNumberOfPresets></PTZNode>')
        elif op in ('GetPresets','SetPreset','GotoPreset','RemovePreset'):
            from html import escape
            if get(root,'ProfileToken')!='main': return self.finish_xml('<Fault/>',400)
            if not hasattr(self.server,'presets'): self.server.presets={'1':'Door'}
            slots=self.server.presets
            token=get(root,'PresetToken')
            if token and token not in slots:return self.finish_xml('<Fault/>',400)
            if op=='GetPresets':
                rows=''.join(f'<Preset token="{k}"><Name>{escape(v)}</Name></Preset>' for k,v in slots.items())
                self.finish_xml(f'<GetPresetsResponse>{rows}</GetPresetsResponse>')
            elif op=='SetPreset':
                token=token or str(len(slots)+1)
                slots[token]=get(root,'PresetName')
                self.finish_xml(f'<SetPresetResponse><PresetToken>{token}</PresetToken></SetPresetResponse>')
            elif op=='RemovePreset' and token:
                del slots[token]
                self.finish_xml('<RemovePresetResponse/>')
            elif not token: self.finish_xml('<Fault/>',400)
            else: self.finish_xml('<GotoPresetResponse/>')
        elif op in ('ContinuousMove','Stop'):
            if get(root,'ProfileToken')!='main': return self.finish_xml('<Fault/>',400)
            if op=='ContinuousMove' and get(root,'Timeout')!='PT1S': return self.finish_xml('<Fault/>',400)
            self.finish_xml(f'<{op}Response/>')
        else: self.finish_xml('<Fault/>',400)

def discovery_responder(sock,cam_port):
    try:
        while True:
            packet,peer=sock.recvfrom(32768)
            root=ET.fromstring(packet)
            msg=get(root,'MessageID')
            assert get(root,'Types')=='dn:NetworkVideoTransmitter'
            data=f'''<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
              xmlns:a="{discovery.A}" xmlns:d="{discovery.WSD}">
              <s:Header><a:RelatesTo>{msg}</a:RelatesTo></s:Header><s:Body><d:ProbeMatches>
              <d:ProbeMatch><d:Scopes>onvif://www.onvif.org/name/Protocol%20lab</d:Scopes>
              <d:XAddrs>http://127.0.0.1:{cam_port}/onvif/device_service</d:XAddrs>
              </d:ProbeMatch></d:ProbeMatches></s:Body></s:Envelope>'''.encode()
            sock.sendto(data,peer)
    except OSError: pass

def dimensional_file(path):
    o=subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=width,height','-of','csv=p=0',str(path)],text=True,timeout=5)
    rows={tuple(int(x) for x in line.strip().split(',')) for line in o.splitlines() if line.strip()}
    assert len(rows)==1,rows
    return rows.pop()

def cleanup(processes):
    for p in reversed(processes):
        if p.poll() is None:
            p.terminate()
            try:p.wait(timeout=5)
            except subprocess.TimeoutExpired:p.kill();p.wait()

def run():
    mediamtx=os.getenv('NVR_MEDIAMTX') or shutil.which('mediamtx')
    if not mediamtx: raise SystemExit('Set NVR_MEDIAMTX to a locally installed MediaMTX executable')
    with tempfile.TemporaryDirectory() as t:
        tmp=Path(t); ps=[]
        rtsp,app_port,reply=unused_port(),unused_port(),unused_port()
        cam=ThreadingHTTPServer(('127.0.0.1',0),Camera)
        cam.calls=Counter();cam.rtsp_port=rtsp
        thread=threading.Thread(target=cam.serve_forever,daemon=True);thread.start()
        udp=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);udp.bind(('127.0.0.1',0))
        threading.Thread(target=discovery_responder,args=(udp,cam.server_port),daemon=True).start()
        def launch(args,log,env=None,cwd=BASE):
            with (tmp/log).open('wb') as fh:
                p=subprocess.Popen(args,cwd=cwd,stdout=fh,stderr=subprocess.STDOUT,env=env)
            ps.append(p);return p
        try:
            cfg=tmp/'mediamtx.yml'
            cfg.write_text(f'''logLevel: warn
rtsp: true
rtspAddress: 127.0.0.1:{rtsp}
rtspTransports: [tcp]
rtmp: false
hls: false
webrtc: false
srt: false
moq: false
playback: false
api: false
metrics: false
pprof: false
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
  all_others:
''')
            launch([mediamtx,str(cfg)],'rtsp.log',cwd=tmp)
            def port_live():
                with socket.create_connection(('127.0.0.1',rtsp),timeout=.3): return True
            retry(port_live,6)
            def publisher(stream,w,h,testsrc):
                return launch(['ffmpeg','-hide_banner','-loglevel','error','-nostdin','-re','-f','lavfi','-i',
                    f'{testsrc}=size={w}x{h}:rate=15','-an','-c:v','libx264','-threads','1','-g','30',
                    '-preset','ultrafast','-tune','zerolatency','-f','rtsp','-rtsp_transport','tcp',
                    f'rtsp://{CAM_USER}:{CAM_PASS}@127.0.0.1:{rtsp}/{stream}'],stream+'.log')
            main_publisher=publisher('main',1280,960,'testsrc2')
            publisher('sub',480,360,'smptebars')
            bridge=f"""import app,ipaddress,discovery
app.LAN=discovery.LAN=(ipaddress.IPv4Network('127.0.0.0/8'),)
discovery.GROUP=('127.0.0.1',{udp.getsockname()[1]})
discovery.REPLY_PORT={reply}
app.main()
"""
            archive=tmp/'recordings'/'recordings'
            archive.mkdir(mode=0o700,parents=True)
            archive.parent.chmod(0o700)
            launch([sys.executable,'-c',bridge,'--port',str(app_port),'--segment','6','--data',str(tmp/'recordings')],'app.log',
                {**os.environ,'NVR_PASSWORD':ADMIN,'NVR_ARCHIVE':str(archive),'NVR_CAMERA_SUBNETS':'127.0.0.0/8','NVR_DISCOVERY_INTERFACE':'127.0.0.1'})
            base=f'http://127.0.0.1:{app_port}'
            retry(lambda:request(base,'/api/status'),8)
            request(base,'/api/storage',{'limit':10,'reserve':1})
            disc=request(base,'/api/discover',{})['cameras']
            assert len(disc)==1 and disc[0]['name']=='Protocol lab',disc
            creds={'onvif':disc[0]['endpoint'],'onvif_user':CAM_USER,'onvif_password':CAM_PASS}
            request(base,'/api/camera-streams',{**creds,'onvif_password':'wrong'},502)
            profiles=request(base,'/api/camera-streams',creds)
            assert profiles['profile']=='main' and profiles['sub_set'] and 'main' not in profiles and cam.calls['BadPassword']==1
            for kind,expected in [('main',(1280,960)),('sub',(480,360))]:
                probed=retry(lambda:request(base,'/api/test-stream',{'draft':profiles['draft'],'quality':kind}),18)
                assert (probed['width'],probed['height'])==expected
            request(base,'/api/test-stream',{'url':'rtsp://203.0.113.21/test','quality':'main'},400)
            request(base,'/api/cameras',{**creds,'profile':profiles['profile'],'draft':profiles['draft'],'name':'Lab','room':'Living Room','record':True})
            status=request(base,'/api/status')
            cid=status['cameras'][0]['id']
            assert CAM_PASS not in str(status)
            for q,expect in [('main',(1280,960)),('sub',(480,360))]:
                manifest=f'/live/{cid}/{q}/index.m3u8'
                listing=retry(lambda:request(base,manifest),25).decode()
                segment=next(x for x in listing.splitlines() if x.startswith('seg-'))
                path=tmp/(q+'.ts')
                path.write_bytes(request(base,f'/live/{cid}/{q}/{segment}'))
                assert dimensional_file(path)==expect, (q,dimensional_file(path))
            request(base,f'/api/cameras/{cid}/ptz',{'op':'move','profile':'main','x':.3})
            retry(lambda:cam.calls['Stop'],5)
            assert cam.calls['ContinuousMove']==1
            # Recording keeps using the main RTP stream after switching the live view to sub.
            clips=retry(lambda:request(base,'/api/recordings?camera='+cid)['items'],25)
            clip=tmp/'download.mp4'
            clip.write_bytes(request(base,f"/media/{cid}/{clips[0]['id']}"))
            assert dimensional_file(clip)==(1280,960)
            end_time=int(time.time())
            same_day=request(base,f'/api/recordings?camera={cid}&from={end_time-3600}&to={end_time+60}')
            assert clips[0]['id'] in [c['id'] for c in same_day['items']]
            assert not request(base,f'/api/recordings?camera={cid}&from=10000&to=13000')['items']
            before=set(p.name.split('-')[1] for p in (tmp/'recordings'/'recordings'/cid).glob('*.mp4'))
            request(base,'/api/cameras',{'id':cid,'name':'Camera renamed','room':'Workshop'})
            assert request(base,'/api/status')['cameras'][0]['room']=='Workshop'
            time.sleep(5)
            after=set(p.name.split('-')[1] for p in (tmp/'recordings'/'recordings'/cid).glob('*.mp4'))
            assert before==after and before,'Renaming or changing room unexpectedly restarted recorder'
            if os.getenv('NVR_RECONNECT_TEST')=='1':
                main_publisher.terminate();main_publisher.wait(timeout=5)
                def offline():
                    return request(base,'/api/status')['cameras'][0]['status'] in ('Connecting','Reconnecting')
                retry(offline,15)
                def incident():
                    return next((r for r in request(base,'/api/alerts')['items'] if r['key']=='camera/'+cid),None)
                outage=retry(incident,35)
                assert outage['closed'] is None
                retry_info=request(base,'/api/status')['cameras'][0]['last_retry']
                assert retry_info['count']>=1 and retry_info['reason']=='Recorder worker exited'
                assert retry_info['at']>=outage['opened']-10
                publisher('main',1280,960,'testsrc2')
                def resumed():
                    return {p.name.split('-')[1] for p in (tmp/'recordings'/'recordings'/cid).glob('*.mp4') if p.stat().st_size>0}-after
                retry(resumed,25)
                retry(lambda:incident()['closed'],20)
                assert incident()['id']==outage['id']
                print('PASS outage persisted during retries and cleared after new recording writes',flush=True)
                assert request(base,'/api/recordings?camera='+cid)['items']
                print('PASS recorder recovered from a stopped and restarted RTSP publisher without losing prior clips',flush=True)
            request(base,'/api/cameras',{'id':cid,'action':'remove'})
            assert not request(base,'/api/status')['cameras']
            assert request(base,f'/api/recordings?camera={cid}')['items'],'Removing camera must not immediately remove past recordings'

            subprocess.run(['ffmpeg','-v','error','-i',str(clip),'-frames:v','8','-f','null','-'],check=True,timeout=10)
            if os.getenv('NVR_FORMAT_MATRIX')=='1':
                matrix=[
                    ('sd43',640,480,'h264'),
                    ('portrait',720,1280,'h264'),
                    ('fullhd',1920,1080,'h264'),
                    ('fourmp',2688,1520,'h264'),
                    ('fivemp',2560,1920,'h264'),
                    ('uhd',3840,2160,'h264'),
                    ('hevc',1920,1080,'hevc'),
                ]
                for stream,w,h,codec in matrix:
                    live=f'rtsp://{CAM_USER}:{CAM_PASS}@127.0.0.1:{rtsp}/{stream}'
                    video=['-c:v','libx264','-threads','2','-preset','ultrafast','-tune','zerolatency','-g','24']
                    if codec=='hevc':
                        video=['-c:v','libx265','-preset','ultrafast','-x265-params','pools=none:frame-threads=1:log-level=error:keyint=24:min-keyint=24']
                    pub=launch(['ffmpeg','-v','error','-nostdin','-re','-f','lavfi','-i',
                       f'testsrc2=size={w}x{h}:rate=12','-an',*video,'-f','rtsp','-rtsp_transport','tcp',live],
                       'matrix-'+stream+'.log')
                    probed=retry(lambda:request(base,'/api/test-stream',{'url':live,'quality':'main'}),25)
                    assert (probed['width'],probed['height'],probed['codec'])==(w,h,codec)
                    request(base,'/api/cameras',{'main':live,'name':stream,'room':'Formats','record':False,'transcode':codec=='hevc'})
                    mid=request(base,'/api/status')['cameras'][0]['id']
                    manifest=retry(lambda:request(base,f'/live/{mid}/main/index.m3u8'),30).decode()
                    name=next(x for x in manifest.splitlines() if x.startswith('seg-'))
                    out=tmp/(stream+'.ts');out.write_bytes(request(base,f'/live/{mid}/main/'+name))
                    assert dimensional_file(out)==(w,h)
                    actual=subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0',
                      '-show_entries','stream=codec_name','-of','default=nk=1:nw=1',str(out)],text=True,timeout=8)
                    assert {x.strip() for x in actual.splitlines() if x.strip()}=={'h264'}
                    request(base,'/api/cameras',{'id':mid,'action':'remove'})
                    pub.terminate();pub.wait(timeout=5)
                    print(f'PASS format {w}×{h} {codec} RTSP → {w}×{h} H.264 browser stream',flush=True)
            if os.getenv('NVR_LEGACY_MATRIX')=='1' or os.getenv('NVR_AUDIO_MATRIX')=='1':
                jpeg=os.getenv('NVR_LEGACY_MATRIX')=='1'
                image='color=color=blue:size=640x480:rate=12' if jpeg else 'testsrc2=size=640x480:rate=12'
                encoder=['-c:v','mjpeg','-threads','1','-pix_fmt','yuvj420p','-huffman','default','-q:v','16'] if jpeg else ['-c:v','libx264','-threads','1','-preset','ultrafast','-tune','zerolatency','-g','24']
                live=f'rtsp://{CAM_USER}:{CAM_PASS}@127.0.0.1:{rtsp}/legacy'
                pub=launch(['ffmpeg','-v','error','-nostdin','-re','-f','lavfi','-i',image,
                    '-re','-f','lavfi','-i','sine=frequency=440:sample_rate=8000',*encoder,'-c:a','pcm_mulaw','-ar','8000','-ac','1',
                    '-f','rtsp','-rtsp_transport','tcp',live],'matrix-legacy.log')
                probed=retry(lambda:request(base,'/api/test-stream',{'url':live,'quality':'main'}),22)
                assert (probed['width'],probed['height'],probed['codec'])==(640,480,'mjpeg' if jpeg else 'h264'),probed
                request(base,'/api/cameras',{'main':live,'name':'Legacy','room':'Formats','record':True,
                     'transcode':True,'record_h264':True,'audio':True})
                legacy_id=request(base,'/api/status')['cameras'][0]['id']
                manifest=retry(lambda:request(base,f'/live/{legacy_id}/main/index.m3u8'),35).decode()
                seg=next(x for x in manifest.splitlines() if x.startswith('seg-'))
                ts=tmp/'legacy.ts';ts.write_bytes(request(base,f'/live/{legacy_id}/main/'+seg))
                clips=retry(lambda:request(base,'/api/recordings?camera='+legacy_id)['items'],30)
                mp4=tmp/'legacy.mp4';mp4.write_bytes(request(base,f"/media/{legacy_id}/{clips[0]['id']}"))
                for file in (ts,mp4):
                    codecs=subprocess.check_output(['ffprobe','-v','error','-show_entries','stream=codec_name',
                         '-of','default=nk=1:nw=1',str(file)],text=True,timeout=7)
                    assert set(codecs.split())=={'h264','aac'},codecs
                    assert dimensional_file(file)==(640,480)
                request(base,'/api/cameras',{'id':legacy_id,'action':'remove'})
                pub.terminate();pub.wait(timeout=5)
                print('PASS G.711 RTSP → AAC for live and archive'+(' with MJPEG → H.264' if jpeg else ' with H.264 video'),flush=True)
            print('PASS: on-demand UDP discovery, WS-Security login, bad-login rejection, ONVIF profile lookup, authenticated RTSP, separate 1280×960/480×360 live streams, pre-save stream probes, timed PTZ, filtered archive, rename without recording interruption, removal with clips retained, and decoded main-quality playback.')
        except Exception:
            for n in ['rtsp.log','main.log','sub.log','app.log']+[p.name for p in tmp.glob('matrix-*.log')]:
                p=tmp/n
                if p.exists(): print(n,p.read_text(errors='replace')[-1000:],file=sys.stderr)
            raise
        finally:
            cleanup(ps);udp.close();cam.shutdown();cam.server_close()
if __name__=='__main__':run()
