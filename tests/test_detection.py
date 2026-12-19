"""ONVIF event parsing, recording decisions and privacy without a camera."""
from pathlib import Path
from types import SimpleNamespace
import os,sys,tempfile,time,unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from detection import Listener,policy,advertised,kind,reference,ET
from operations import Events,SettingsError
from media import Media

def message(topic,value,operation='Changed',field='State'):
    return ET.fromstring(f"""<NotificationMessage><Topic>vendor:RuleEngine/{topic}</Topic>
    <Message PropertyOperation="{operation}"><Data><SimpleItem Name="{field}" Value="{value}"/>
    </Data></Message></NotificationMessage>""")

class Detection(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path=Path(root.name)
        self.events=Events(self.path)
        self.cfg=policy(dict(triggers=['pet'],notify=['pet']))
        self.camera={'id':'a'*16,'name':'Camera','detection':self.cfg}
        self.listener=Listener(self.camera,self.events)
        self.t=int(time.time())-100

    def test_generic(self):
        root=ET.fromstring('<TopicSet><MotionAlarm/><PersonDetection/><AnimalDetected/><Vehicle/></TopicSet>')
        self.assertEqual(advertised(root),{'motion','person','pet','vehicle'})
        self.assertIsNone(kind('Device/System/JobState'))
        for value in [None,{'notify':'pet'},{'before':99},{'enabled':False,'triggers':['pet']},{'triggers':['unknown']}]:
            with self.assertRaises(SettingsError): policy(value)

    def test_additional_topics(self):
        for topic,expected in [('ParcelDetected','package'),('AudioAlarm','sound'),
                               ('TamperAlarm','tampering'),('CrossedLine','crossing'),
                               ('IntrusionDetector','intrusion'),('CarDetect','vehicle')]:
            self.assertEqual(kind('any:Rules/'+topic),expected)

    def test_baseline_and_clear(self):
        t=self.t
        self.listener.accept(message('DogCatDetect','true','Initialized'),t)
        self.assertFalse(self.events.read('alerts'))
        for dt,v in [(1,'false'),(2,'true'),(3,'true'),(5,'false'),(7,'true'),(8,'false')]:
            self.listener.accept(message('DogCatDetect',v),t+dt)
        self.assertEqual(self.listener.info()['kinds'],['pet'])
        self.assertEqual(len(self.events.detections(None,0,t+60)),2)
        self.assertFalse(self.events.detections(['b'*16],0,t+60))
        self.assertFalse(self.events.detections([],0,t+60))
        self.assertEqual(self.events.summary()['unread'],1)
        self.events.acknowledge(self.events.summary()['latest'])
        self.assertEqual(len(self.events.detections(None,0,t+60,'pet')),2)
        self.assertEqual(self.events.summary()['unread'],0)

    def test_duration_and_same_kind_gap(self):
        t=int(time.time())-140
        def groups():
            return self.events.detections(None,0,t+500,grouped=True)
        self.listener.accept(message('DogCatDetect',1),t)
        self.listener.accept(message('DogCatDetect',0),t+80)
        self.events.detect(self.camera,'motion',t+110,False)
        self.events.detect(dict(self.camera,id='b'*16),'pet',t+115,False)
        self.listener.accept(message('DogCatDetect',1),t+140)
        self.assertEqual(len(groups()),3)
        g=groups()[0]
        self.assertEqual((g['at'],g['until'],g['count'],g['ongoing']),(t,t+140,2,True))
        self.listener.accept(message('DogCatDetect',1),t+143)
        self.listener.close_events()
        self.assertFalse(groups()[0]['ongoing'])
        self.assertEqual(groups()[0]['until'],t+143)
        self.events.detect(self.camera,'pet',t+204,False)
        self.assertEqual(len(groups()),4)
        cut=self.events.detections([self.camera['id']],t+50,t+60,'pet',markers=True,grouped=True)
        self.assertEqual([(r['at'],r['until']) for r in cut],[(t+50,t+59)])
        self.assertFalse(self.events.detections([],0,t+500,grouped=True))
        self.assertEqual(len(self.events.detections(None,0,t+500)),5)

    def test_day_boundary_active_and_finished_events(self):
        t=self.t
        for kind in ('pet','motion','person'):
            key=self.events.detect(self.camera,kind,t-60,False)
            self.events.detection_progress(key,t+5,finished=kind!='person')
        self.events.detect(self.camera,'motion',t,False)
        self.events.detect(self.camera,'motion',t+10,False)
        self.events.detect(dict(self.camera,id='b'*16),'pet',t,False)
        def day(kind=''):
            return self.events.detections([self.camera['id']],t,t+10,kind,markers=True,grouped=True)
        self.assertEqual({r['kind']:r['count'] for r in day()},{'motion':2,'person':1,'pet':1})
        self.assertEqual([(r['at'],r['until']) for r in day('person')],[(t,t+5)])

    def test_marker_changes_scope_duration_expiry_and_eviction(self):
        t=self.t
        e=self.events
        other=dict(self.camera,id='c'*16)
        e.detect(other,'motion',t,False)
        event=e.detect(self.camera,'pet',t+20,False)
        def poll(known='',scope=None,start=t):
            return e.marker_changes(scope,start,t+300,'',known)
        initial=poll()
        self.assertEqual(len(initial['items']),2)
        with patch.object(e,'detections',side_effect=AssertionError):
            self.assertTrue(poll(initial['version'])['unchanged'])
        e.detection_progress(event,t+100)
        changed=poll(initial['version'])
        self.assertEqual(changed['reuse'],[[1,1,1]])
        self.assertTrue(changed['items'][0]['ongoing'])
        with patch('operations.time.time',return_value=t+116):
            stale=poll(changed['version'])
            self.assertFalse(stale['items'][0]['ongoing'])
        e.detection_progress(event,t+120,finished=True)
        done=poll(changed['version'])
        self.assertEqual(done['items'][0]['until'],t+120)
        restricted=poll(done['version'],[self.camera['id']])
        self.assertNotIn('reuse',restricted)
        self.assertEqual([r['kind'] for r in restricted['items']],['pet'])
        self.assertEqual(poll(done['version'],[])['items'],[])
        self.assertNotIn('reuse',poll(done['version'],start=t+10))
        for _ in range(10): poll()
        self.assertEqual(poll(initial['version'])['items'],e.detections(None,t,t+300,markers=True,grouped=True))

    def test_marker_changes_external_writer_and_removal(self):
        e=self.events
        external=Events(self.path)
        def poll(token=''):return e.marker_changes(None,self.t,self.t+300,'',token)
        first=poll()
        event=external.detect(self.camera,'pet',self.t+20,False)
        added=poll(first['version'])
        self.assertEqual(len(added['items']),1)
        external._run(lambda db:db.execute('DELETE FROM detections WHERE id=?',(event,)))
        removed=poll(added['version'])
        self.assertEqual((removed['reuse'],removed['items']),([],[]))

    def test_group_before_pagination(self):
        t=self.t-8000
        for i in range(43): self.events.detect(self.camera,'motion',t+i*100,False)
        for i in range(50): self.events.detect(self.camera,'motion',t+4201+i,False)
        rows=self.events.detections(None,0,self.t,grouped=True)
        self.assertEqual((len(rows),rows[0]['count']),(41,51))
        next_page=self.events.detections(None,0,self.t,page=1,grouped=True)
        self.assertEqual([e['at'] for e in next_page],[t+200,t+100,t])

    def test_old_history_migration(self):
        import sqlite3
        from contextlib import closing
        old=self.path/'old'
        old.mkdir()
        with closing(sqlite3.connect(old/'events.sqlite')) as db,db:
            db.execute('CREATE TABLE diagnostics(id INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT)')
            db.execute("INSERT INTO diagnostics(kind) VALUES('Video error')")
            db.execute('CREATE TABLE detections(id INTEGER PRIMARY KEY AUTOINCREMENT,camera TEXT,kind TEXT,at INTEGER)')
            db.execute("INSERT INTO detections(camera,kind,at) VALUES('a','pet',?)",(self.t,))
        self.events=Events(old)
        self.assertEqual(self.events.diagnostics()[0]['detail'],'')
        self.assertEqual(self.events.detections(None,0,self.t+1,grouped=True)[0]['until'],self.t)
        self.assertFalse(self.events.failed)

    def test_merge(self):
        for a,b in [(1,1),(2,0),(10,1)]:
            self.listener.accept(message('MotionAlarm',b),self.t+a)
            self.listener.accept(message('CellMotionDetector/Motion',b,field='IsMotion'),self.t+a)
        self.assertEqual(len(self.events.detections(None,0,self.t+60)),2)
        self.assertFalse(self.events.read('alerts'))

    def test_subscription_target(self):
        root=ET.fromstring('<Reply><Header><Address>anonymous</Address></Header><SubscriptionReference>'
            '<Address>http://other.invalid:8000/point?id=2</Address><ReferenceParameters><Id>3</Id>'
            '</ReferenceParameters></SubscriptionReference></Reply>')
        address,ref=reference(SimpleNamespace(url='http://local.invalid:8900/device'),root)
        self.assertEqual(address,'http://local.invalid:8900/point?id=2')
        self.assertIn('IsReferenceParameter',ref)

    def test_pre_post_and_interruption(self):
        t=time.time()-40
        self.listener.accept(message('PetDetect',1),t)
        self.listener.accept(message('PetDetect',0),t+1)
        self.listener.accept(message('PetDetect',0),t+40)
        self.assertTrue(self.listener.keep(t-15,t-9))
        self.assertFalse(self.listener.keep(t-20,t-11))
        self.assertTrue(self.listener.keep(t+20,t+25))
        self.assertFalse(self.listener.keep(t+22,t+25))
        self.listener.ready=False
        self.assertTrue(self.listener.keep(t+22,t+25))

    def test_buffer_only_promotes_selected_segments(self):
        m=Media(self.path,True,60)
        c=self.camera
        cid=c['id']
        m.listeners[cid]=self.listener
        directory=m.rec/cid/'.event-buffer'
        directory.mkdir(parents=True)
        j=dict(cam=c,path=directory,prefix='1750000000-12345678-')
        t=time.time()
        self.listener.accept(message('PetDetect',1),t-40)
        self.listener.accept(message('PetDetect',0),t-39)
        self.listener.accept(message('PetDetect',0),t)
        paths=[]
        for i,s in enumerate([65,48,36,20,9,2]):
            p=directory/(j['prefix']+f'{i:06d}.mp4')
            p.write_bytes(b'test')
            os.utime(p,(t-s,t-s))
            paths.append(p)
        with patch('media.movie_seconds',return_value=5),patch('media.finalized',return_value=True):
            m.roll(j)
            self.assertFalse(paths[0].exists())
            self.assertFalse((directory.parent/paths[0].name).exists())
            for p in paths[1:4]: self.assertTrue((directory.parent/p.name).exists())
            self.assertTrue(paths[-2].exists())
            self.assertTrue(paths[-1].exists())
            self.listener.ready=False
            m.roll(j,finished=True)
            self.assertEqual(len(m.files()),5)
