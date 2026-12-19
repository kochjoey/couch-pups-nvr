"""Regression tests. Use only temporary files and loopback HTTP."""
import base64
import gzip
import http.client
import os
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import App, State, Server, InputError, discovery, login, makecam, public, validate_cam
from media import Media, finalized

NETS=discovery.nets('192.168.77.48/32,192.168.77.49/32')
CAM=dict(name='Fixture',room='Workshop',main='rtsp://192.168.77.48/main',
         onvif='http://192.168.77.48/onvif/device_service',onvif_user='fixture-account',
         onvif_password='fixture-secret')
CID='abcdef0123456789'

class API(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)
        self.server=Server(('127.0.0.1',0),App)
        self.server.camera_nets=NETS
        self.server.allow=()
        self.server.probe_guard=threading.Lock()
        self.server.auth=b'Basic '+base64.b64encode(b'admin:only-for-fixtures')
        self.server.state=State(self.path,False,6,NETS)
        self.thread=threading.Thread(target=self.server.serve_forever,args=(.02,))
        self.thread.start()
    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.close_state()
    def close_state(self):
        self.server.state.media.close()
        self.server.state.lease.close()
    def call(self,path='/api/status',data=None,code=200):
        conn=http.client.HTTPConnection(*self.server.server_address,timeout=3)
        try:
            headers={'Authorization':self.server.auth.decode(),'X-NVR-Request':'1','Content-Type':'application/json'}
            conn.request('GET' if data is None else 'POST',path,None if data is None else json.dumps(data),headers)
            r=conn.getresponse()
            self.assertEqual(r.status,code)
            raw=r.read()
            for bad in (b'fixture-secret',b'fixture-account',b'rtsp://',b'hidden-token'):
                self.assertNotIn(bad,raw)
            return json.loads(raw)
        finally: conn.close()
    def test_static_revalidation_keeps_private_data_uncached(self):
        def request(path,code=200,headers=None,auth=True,method='GET'):
            conn=http.client.HTTPConnection(*self.server.server_address,timeout=3)
            try:
                opts={'Authorization':self.server.auth.decode()} if auth else {}
                conn.request(method,path,headers=opts|(headers or {}))
                response=conn.getresponse()
                self.assertEqual(response.status,code)
                return response.headers,response.read()
            finally: conn.close()
        encoded={'Accept-Encoding':'gzip'}
        headers,body=request('/app.js',headers=encoded)
        tag=headers['ETag']
        self.assertIn('private',headers['Cache-Control'])
        self.assertIn('no-cache',headers['Cache-Control'])
        self.assertEqual(headers['Vary'],'Accept-Encoding')
        same=encoded|{'If-None-Match':'"stale", W/'+tag}
        check,empty=request('/app.js',304,same)
        self.assertEqual((check['ETag'],empty),(tag,b''))
        request('/app.js',401,same,auth=False)
        raw,plain=request('/app.js',headers={'If-None-Match':tag})
        self.assertNotEqual(raw['ETag'],tag)
        self.assertEqual(plain,gzip.decompress(body))
        self.assertEqual(request('/app.js',headers=encoded,method='HEAD')[1],b'')
        self.assertEqual(request('/app.js',206,encoded|{'Range':'bytes=1-8'})[1],plain[1:9])
        for path in ('/','/api/status'):
            h,_=request(path,headers={'If-None-Match':'*'})
            self.assertEqual(h['Cache-Control'],'no-store')
            self.assertNotIn('ETag',h)
        with patch('app.WEB',self.path):
            css=self.path/'app.css'
            css.write_bytes(b'old')
            old,_=request('/app.css')
            new=self.path/'new.css'
            new.write_bytes(b'new')
            new.replace(css)
            current,body=request('/app.css',headers={'If-None-Match':old['ETag']})
            self.assertEqual(body,b'new')
            self.assertNotEqual(old['ETag'],current['ETag'])

    def test_snapshot_page_order_range_and_total(self):
        self.server.state.storage(dict(action='setup',target='local',limit=2,reserve=1))
        folder=self.server.state.media.rec/CID
        folder.mkdir()
        start=1700000000
        for i in range(24):
            p=folder/f'{start+i}-0123456789abcdef.jpg'
            p.write_bytes(b'fixture')
            p.chmod(0o600)
            os.utime(p,(start+i,)*2)
        path=f'/api/snapshots?camera={CID}&from={start+1}&to={start+22}'
        first=self.call(path)
        self.assertEqual((first['total'],first['more'],len(first['items'])),(21,True,20))
        self.assertEqual(first['items'][0]['ended_at'],start+21)
        for order,offset in [('old',21),('new',1)]:
            last=self.call(path+'&page=1&order='+order)
            self.assertEqual((last['total'],last['more']),(21,False))
            self.assertEqual([i['ended_at'] for i in last['items']],[start+offset])

    def test_camera_event_settings(self):
        self.call('/api/cameras',CAM)
        cid=self.call()['cameras'][0]['id']
        data=dict(action='detection',id=cid,confirm=True,detection=dict(notify=['motion']))
        with patch.object(self.server.state.media,'event_info',return_value=dict(kinds=['motion'],status='Listening',active=[])):
            self.call('/api/storage',data)
            self.assertEqual(self.call()['cameras'][0]['detection']['notify'],['motion'])
            self.call('/api/storage',dict(data,detection=dict(notify=['pet'])),code=400)
            self.call('/api/storage',dict(data,detection=dict(triggers=['motion'])),code=400)
            self.assertEqual(self.call('/api/detections')['items'],[])
            self.assertEqual(self.call('/api/detections?markers=1&from=1&to=3600')['items'],[])

    def test_live_reuse_reauthenticates_and_respects_close(self):
        path='/live/fragments?track='+CID+'.main.0'
        conn=http.client.HTTPConnection(*self.server.server_address,timeout=3)
        self.addCleanup(conn.close)
        auth={'Authorization':self.server.auth.decode()}
        def get(headers,status):
            conn.request('GET',path,headers=headers)
            r=conn.getresponse()
            self.assertEqual(r.status,status)
            r.read()
        get(auth,200)
        first=conn.sock
        self.assertIsNotNone(first)
        get(auth,200)
        self.assertIs(first,conn.sock)
        get({},401)
        self.assertIsNone(conn.sock)
        for option in ({'Connection':'close'},{'Content-Length':'0'}):
            get(auth|option,200)
            self.assertIsNone(conn.sock)

    def test_live_batch_validation(self):
        track=CID+'.main.0'
        path='/live/fragments?track='
        conn=http.client.HTTPConnection(*self.server.server_address,timeout=3)
        try:
            conn.request('GET',path+track)
            self.assertEqual(conn.getresponse().status,401)
        finally:conn.close()
        self.call(path+track+'&track='+track,code=400)
        self.call(path+CID+'.record.1',code=400)
        self.call(path+CID+'.main.-1',code=400)
        self.assertEqual(self.call(path+track),[])
        self.assertFalse(self.server.state.media.jobs)

    def test_disabled_archive_and_restart(self):
        self.assertFalse(self.call()['archive'])
        self.assertFalse(self.call('/api/recordings')['items'])
        self.call('/api/storage',dict(limit=10,reserve=1),400)
        self.call('/api/cameras',dict(CAM,record=True),400)
        self.call('/api/cameras',CAM)
        cid=self.call()['cameras'][0]['id']
        self.assertEqual((self.path/'config.json').stat().st_mode&0o777,0o600)
        self.close_state()
        self.server.state=State(self.path,False,6,NETS)
        cam=self.call()['cameras'][0]
        self.assertEqual(cam['id'],cid)
        self.assertFalse(cam['record'])
        self.assertFalse((self.path/'recordings').exists())
        self.assertFalse(self.server.state.media.jobs)
        self.call('/api/cameras',dict(id=cid,action='remove'))
        self.assertFalse(self.call()['cameras'])
        self.assertNotIn('fixture-secret',(self.path/'config.json').read_text())
    def test_monitor_assignment_order_removal_and_restart(self):
        camera={k:v for k,v in CAM.items() if k!='room'}
        self.call('/api/cameras',camera)
        self.call('/api/cameras',dict(camera,name='Second'))
        status=self.call()
        self.assertFalse(status['monitors'])
        self.assertFalse(status['cameras'][0]['room'])
        a,b=[c['id'] for c in status['cameras']]
        m=self.call('/api/monitors',dict(name='Front',cameras=[b,a]))['id']
        extra=self.call('/api/monitors',dict(name='Empty',cameras=[]))['id']
        self.call('/api/monitors',dict(name='front',cameras=[]),400)
        self.call('/api/monitors',dict(name='All cameras',cameras=[]),400)
        self.call('/api/monitors',dict(name='Invalid',cameras=['missing']),400)
        self.call('/api/monitors',dict(id=m,name='Front',cameras=[a,a]),400)
        self.call('/api/cameras',dict(id=a,grid_quality='invalid'),400)
        self.call('/api/cameras',dict(id=a,grid_quality='main',monitor_ids=[m,extra]))
        self.call('/api/monitors',dict(id=m,name='Doors',cameras=[b,a]))
        self.close_state()
        self.server.state=State(self.path,False,6,NETS)
        status=self.call()
        self.assertEqual(status['monitors'],[dict(id=m,name='Doors',cameras=[b,a]),dict(id=extra,name='Empty',cameras=[a])])
        self.assertEqual(status['cameras'][0]['grid_quality'],'main')
        self.assertEqual(self.server.state.get(a)['main'],CAM['main'])
        self.assertEqual(self.server.state.get(a)['onvif_password'],CAM['onvif_password'])
        self.call('/api/monitors',dict(action='remove',id=extra))
        self.assertEqual(len(self.call()['cameras']),2)
        self.call('/api/cameras',dict(action='remove',id=a))
        self.assertEqual(self.call()['monitors'][0]['cameras'],[b])

    def test_custom_order_persistence_and_monitor_independence(self):
        self.call('/api/cameras',CAM)
        self.call('/api/cameras',dict(CAM,name='Second'))
        a,b=[c['id'] for c in self.call()['cameras']]
        self.call('/api/monitors',dict(name='Front',cameras=[a,b]))
        self.assertFalse(self.call()['custom_order'])
        for bad in ([a],[b,b],['missing',a]):
            self.call('/api/order',dict(custom=True,cameras=bad),400)
        self.call('/api/order',dict(custom=True,cameras=[b,a]))
        self.close_state()
        self.server.state=State(self.path,False,6,NETS)
        data=self.call()
        self.assertTrue(data['custom_order'])
        self.assertEqual([c['id'] for c in data['cameras']],[b,a])
        self.assertEqual(data['monitors'][0]['cameras'],[a,b])
        self.call('/api/order',dict(custom=False,cameras=[b,a]))
        self.assertFalse(self.call()['custom_order'])

    def test_live_frame_limits_do_not_change_recordings(self):
        self.call('/api/cameras',dict(CAM,sub='rtsp://192.168.77.48/sub'))
        cam=self.server.state.cams[0]
        cid=cam['id']
        self.assertEqual((cam['main_fps'],cam['sub_fps']),(0,0))
        for fps in (1,24,99,False,10.5):
            self.call('/api/cameras',dict(id=cid,main_fps=fps),400)
        self.call('/api/cameras',dict(id=cid,sub_fps=10))
        updated=self.server.state.cams[0]
        for profile in ('main','fast-main','record'):
            self.assertEqual(Media.signature(cam,profile),Media.signature(updated,profile))
        for profile in ('sub','fast-sub'):
            self.assertNotEqual(Media.signature(cam,profile),Media.signature(updated,profile))
        self.call('/api/cameras',dict(id=cid,main_fps=20))
        self.assertEqual(Media.signature(cam,'record'),Media.signature(self.server.state.cams[0],'record'))
        self.close_state()
        self.server.state=State(self.path,False,6,NETS)
        c=self.call()['cameras'][0]
        self.assertEqual((c['main_fps'],c['sub_fps']),(20,10))

    def test_migrate_old_rooms_once(self):
        self.close_state()
        cams=[makecam(dict(CAM,room=label),{}) for label in ['Living Room','Workshop','Front']]
        path=self.path/'config.json'
        path.write_text(json.dumps(dict(cams=cams,limit=10,minfree=1)))
        path.chmod(0o600)
        self.server.state=State(self.path,False,6,NETS)
        status=self.call()
        self.assertEqual([m['name'] for m in status['monitors']],['Front'])
        self.assertEqual([c['room'] for c in status['cameras']],['','','Front'])
        self.assertEqual(self.server.state.cams[0]['main'],CAM['main'])
        m=self.call('/api/monitors',dict(name='Living Room',cameras=[cams[0]['id']]))['id']
        with patch('app.os.replace',side_effect=OSError()):
            self.call('/api/monitors',dict(id=m,action='remove'),500)
        self.close_state()
        self.server.state=State(self.path,False,6,NETS)
        self.assertEqual([m['name'] for m in self.call()['monitors']],['Front','Living Room'])

    def test_manual_and_guided_boundaries(self):
        for k,url in [('main','rtsp://192.168.77.50/a'),('sub','rtsp://192.168.77.50/b'),
                      ('onvif','http://192.168.77.50/onvif'),('onvif',CAM['onvif']+'?pass=fixture-secret')]:
            self.call('/api/cameras',dict(CAM,**{k:url}),400)
        self.call('/api/test-stream',{'url':'rtsp://192.168.77.51/sub'},400)
        auth=login(CAM,{},NETS)
        found=dict(main=CAM['main']+'?token=hidden-token',sub='',profile='',main_codec='h264',sub_codec='')
        reply=self.server.state.draft(auth,found)
        self.assertNotIn('hidden-token',str(reply))
        user={k:v for k,v in CAM.items() if k!='main'}
        self.call('/api/cameras',dict(user,draft=reply['draft'],onvif_password='changed'),400)
        self.call('/api/cameras',dict(user,draft=reply['draft']))
        self.call('/api/cameras',dict(user,draft=reply['draft']),400)
        cam=self.call()['cameras'][0]
        self.call('/api/cameras',dict(id=cam['id'],onvif='http://192.168.77.49/onvif'),400)
        self.call('/api/cameras',dict(id=cam['id'],room='Living Room'))
        self.assertEqual(self.call()['cameras'][0]['room'],'Living Room')
    def test_unsupported_or_no_decoded_frame(self):
        for codec,frames in [('mjpeg',[dict(width=640,height=480)]),('h264',[]),('hevc',[dict(width=0,height=0)])]:
            report=dict(streams=[dict(codec_name=codec)],frames=frames)
            with patch('app.subprocess.run',return_value=Mock(stdout=json.dumps(report))) as run:
                self.call('/api/test-stream',{'url':CAM['main']},502)
                self.assertNotIn(CAM['main'],run.call_args.args[0])
                # The threaded handler releases its single probe slot just after
                # sending the response. Wait for teardown before the next fixture.
                self.assertTrue(self.server.probe_guard.acquire(timeout=1))
                self.server.probe_guard.release()
    def test_disk_failure_does_not_commit_camera(self):
        with patch('app.os.replace',side_effect=OSError()):
            self.call('/api/cameras',CAM,500)
        self.assertFalse(self.call()['cameras'])
        self.assertFalse((self.path/'config.json').exists())
    def test_client_outside_lan_forbidden(self):
        request=Mock(client_address=('192.168.90.4',123))
        request.server.allow=discovery.nets('192.168.77.0/24')
        request.headers={'X-Forwarded-For':'192.168.77.48'}
        self.assertFalse(App.auth(request))
        self.assertEqual(request.json.call_args.args[0],403)

    def test_clip_protection_requires_explicit_unlock(self):
        self.server.state.storage(dict(action='setup',target='local',limit=2,reserve=1))
        m=self.server.state.media
        camera=m.rec/CID
        camera.mkdir()
        clip=camera/'1797307400-abcdef12-000000.mp4'
        clip.write_bytes(b''.join((9).to_bytes(4,'big')+tag+b'x' for tag in (b'ftyp',b'mdat',b'moov')))
        url='/api/clip-locks/'+CID+'/'+clip.name
        self.call(url,dict(locked='yes'),400)
        self.call(url,dict(locked=True))
        self.call(url,dict(locked=False),400)
        self.assertTrue(m.protected(clip))
        self.call(url,dict(locked=False,confirm=True))
        self.assertFalse(m.protected(clip))
        self.assertTrue(clip.is_file())

    def test_recent_recording_status_and_stall(self):
        import os,time
        m=self.server.state.media
        with m.lock:
            folder=self.path/'fixture'
            folder.mkdir()
            p=folder/'test000001.mp4'
            p.write_bytes(bytes(500))
            m.enabled=True
            cam=dict(id=CID,record=True)
            job=dict(p=Mock(),born=time.monotonic()-80,path=folder,prefix='test')
            job['p'].poll.return_value=None
            m.jobs[(CID,'record')]=job
            self.assertEqual(m.status(cam),'Recording')
            os.utime(p,(1,1))
            self.assertEqual(m.status(cam),'No recent video')
            p.write_bytes(bytes(512))
            self.assertEqual(m.status(cam),'Recording')
            m.jobs.clear()
            m.enabled=False

class Storage(unittest.TestCase):
    def test_low_disk_fails_closed_and_recovers(self):
        with tempfile.TemporaryDirectory() as d:
            m=Media(Path(d),True,6)
            m.setcams([],10,1,enabled=True)
            with patch('media.shutil.disk_usage',return_value=Mock(free=100)):
                m.tick(5)
                self.assertFalse(m.ok)
                self.assertEqual(m.problem,'Low disk space')
            with patch('media.shutil.disk_usage',return_value=Mock(free=2**32)):
                m.tick(20)
                self.assertTrue(m.ok)
            with patch('media.shutil.disk_usage',side_effect=OSError()),patch.object(m.stopflag,'wait',side_effect=lambda _:m.stopflag.set()):
                m.run()
                self.assertEqual(m.problem,'Storage unavailable')
                self.assertFalse(m.ok)
    def test_archive_scope_and_truncation(self):
        with tempfile.TemporaryDirectory() as d:
            m=Media(Path(d),True,6)
            m.setcams([dict(id=CID,days=1)],10,1,enabled=True)
            camera=m.rec/CID; camera.mkdir()
            old=camera/'1797307400-abcdef12-000000.mp4'
            bad=camera/'1797307400-abcdef12-000001.mp4'
            other=camera/'unrelated.mp4'
            link=camera/'1797307400-abcdef12-000002.mp4'
            old.write_bytes(b''.join((9).to_bytes(4,'big')+tag+b'x' for tag in (b'ftyp',b'mdat',b'moov')))
            bad.write_bytes(old.read_bytes()[:-1])
            other.write_bytes(b'untouched')
            link.symlink_to(other)
            self.assertEqual({f[2] for f in m.files()},{old,bad})
            files=[(time.time()-90000,n,p) for _,n,p in m.files()]
            m.prune(files)
            self.assertTrue(old.exists())
            self.assertEqual(m.interrupted,1)
            m.retention=True
            m.prune(files)
            self.assertFalse(old.exists())
            self.assertTrue(bad.exists() and other.exists() and link.is_symlink())

if __name__=='__main__': unittest.main(verbosity=2)
