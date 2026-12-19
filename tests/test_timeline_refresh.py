"""Only temporary directories. No active archive, network or media workers."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import accepts_gzip
from media import Media

class TimelineRefresh(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.m=Media(Path(folder.name),True,60)
        self.a,self.b=[self.m.rec/(c*16) for c in 'ab']
        self.a.mkdir()
        self.b.mkdir()
        self.job=dict(path=self.a,prefix='1700000000-12345678-',p=Mock(),born=1)
        self.job['p'].poll.return_value=None
        self.m.jobs[self.a.name,'record']=self.job

    def clip(self,n):
        path=self.a/(self.job['prefix']+f'{n:06d}.mp4')
        path.write_bytes(bytes(1024))
        return path

    def test_negotiation(self):
        for value in ['gzip','br, GZip; q=0.5','gzip;q=1.0, deflate']:
            self.assertTrue(accepts_gzip(value))
        for value in ['','gzip;q=0','gzip;q=0.000, br','gzip;q=1.1','br','x-gzip']:
            self.assertFalse(accepts_gzip(value))

    def test_versions_scoped_to_camera_time_drive_and_writer(self):
        def versions(start=1,allow=lambda c:True):
            return self.m.timeline_versions(allow,start,999)
        with patch('media.time.monotonic',return_value=111):
            a,b=self.a.name,self.b.name
            first=versions()
            self.assertEqual(versions(allow=lambda c:c==a),{a:first[a]})
            self.assertNotEqual(versions(2)[a],first[a])
            self.job['p'].poll.return_value=0
            second=versions()
            self.assertNotEqual(first[a],second[a])
            self.assertEqual(first[b],second[b])
            self.clip(1)
            os.utime(self.a,(5,5))
            self.assertNotEqual(versions()[a],second[a])
            self.b.rmdir()
            self.b.symlink_to(self.a,target_is_directory=True)
            third=versions()
            self.assertNotIn(b,third)
            with patch.object(self.m,'check_disk'):
                self.m.disk={'id':'changed'}
                self.assertNotEqual(versions()[a],third[a])
            self.m.disk=None
        with patch('media.time.monotonic',return_value=205):
            self.assertNotEqual(versions()[a],third[a])

    def test_recent_write_shortcut_and_missed_rotation(self):
        a=self.clip(1)
        os.utime(a,(1,1))
        self.job['recent']=a
        b=self.clip(2)
        with patch('media.os.scandir',wraps=os.scandir) as scan:
            self.assertEqual(self.m.last_write(self.job),b.stat().st_mtime)
            self.assertNotIn(a,self.m.active(a))
            scan.assert_not_called()
            self.assertIn(b,self.m.active(b))
            scan.assert_called_once()
        os.utime(b,(1,1))
        c=self.clip(4)
        self.assertEqual(self.m.last_write(self.job),c.stat().st_mtime)
        self.assertEqual(self.job['recent'],c)
        self.assertEqual(self.m.active(),{c})
        self.assertEqual(self.m.active(include=lambda cid:False),set())
        self.assertEqual([p for _,_,p in self.m.files(after=2)],[c])

    def test_stalled_writer_is_counted_only_on_its_camera(self):
        m=self.m
        m.enabled=m.ok=True
        m.next_scan=999
        m.cams=[dict(id=self.a.name,record=True,name='A')]
        with patch.object(m,'last_write',return_value=0),patch.object(m,'spawn'):
            m.tick(200)
            self.assertEqual(m.retries[self.a.name]['reason'],'Writes stalled')
            self.assertEqual(m.retries[self.a.name]['count'],1)
            self.assertNotIn(self.b.name,m.retries)
            self.assertEqual(m.health['reconnects'],1)
            self.assertIn('Writes stalled',m.check_alerts()['camera/'+self.a.name])
            m.setcams([],10,1,True)
            self.assertFalse(m.retries)
