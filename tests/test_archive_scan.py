"""Exercise optimized archive reads and loop pressure on disposable files."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from media import Media

MP4 = b''.join((9).to_bytes(4,'big')+tag+b'x' for tag in (b'ftyp',b'mdat',b'moov'))
PREFIX = '1700000000-abcdef01-'


class ArchiveScan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.m = Media(Path(tmp.name),True,60)
        self.m.enabled = True
        self.a,self.b = [self.m.rec / (letter*16) for letter in 'ab']
        for directory in (self.a,self.b):
            directory.mkdir()
            self.clip(directory,0)
            self.m.jobs[directory.name,'record'] = dict(
                path=directory,prefix=PREFIX,p=SimpleNamespace(poll=lambda:None))

    def clip(self,directory,index):
        p = directory/f'{PREFIX}{index:06d}.mp4'
        p.write_bytes(MP4)
        os.utime(p,(1700000000+index,)*2)
        return p

    def test_scoped_kinds_and_links(self):
        a,b = self.clip(self.a,0),self.clip(self.b,0)
        photo = self.a/'1700000000-0123456789abcdef.jpg'
        photo.write_bytes(b'fixture')
        photo.chmod(0o600)
        (self.a/(PREFIX+'000008.mp4')).symlink_to(b)
        (self.m.rec / ('c'*16)).symlink_to(self.a,target_is_directory=True)
        (self.a/'unknown').write_bytes(b'ignored')
        self.assertEqual({p for _,_,p in self.m.files()}, {a,b,photo})
        self.assertEqual([p for _,_,p in self.m.files(photos=True)], [photo])
        self.assertEqual([p for _,_,p in self.m.files(photos=False,include=lambda cid:cid==self.b.name)], [b])
        photo.chmod(0o644)
        self.assertFalse(self.m.files(photos=True))

    def test_list_window_includes_start_excludes_end(self):
        first=self.clip(self.a,1)
        self.clip(self.a,2)
        result=self.m.files(photos=False,window=(1700000001,1700000002))
        self.assertEqual([p for _,_,p in result],[first])
        self.assertEqual(len(self.m.files()),4)

    def test_active_lookup_and_rotation(self):
        a,b = self.clip(self.a,0),self.clip(self.b,0)
        older = self.a/'1699999999-12345678-000000.mp4'
        with patch('media.os.scandir', wraps=os.scandir) as scan:
            self.assertFalse(self.m.active(older))
            scan.assert_not_called()
            self.assertIn(a,self.m.active(a))
            scan.assert_called_once_with(self.a)
        latest = self.clip(self.a,1)
        self.assertNotIn(a,self.m.active(a))
        self.assertIn(latest,self.m.active(latest))
        self.assertEqual(self.m.active(),{latest,b})
        self.m.jobs[self.a.name,'record']['p'].poll=lambda:0
        self.assertFalse(self.m.active(latest))

    def test_scan_under_pressure_and_writer_race(self):
        m=self.m
        locked,old,partial,active=[self.clip(self.a,i) for i in range(4)]
        partial.write_bytes(b'short')
        m.protect(self.a.name,locked.name,True)
        m.cams=[dict(id=self.a.name,days=1,record=True)]
        m.loop=True
        m.disk={'target':'fixture'}
        m.limit=1/2**30
        m.minfree=0
        with patch.object(m,'check_disk'):
            self.assertFalse(m.prune())
            self.assertEqual((m.interrupted,m.health['recycled']), (1,1))
            self.assertFalse(old.exists())
            self.assertTrue(all(p.exists() for p in (locked,active,partial)))
            before=m.files()
            partial.write_bytes(MP4)
            with patch.object(m,'files',return_value=before):
                self.assertFalse(m.prune())
                self.assertEqual(m.interrupted,0)
                self.assertTrue(partial.exists())

    def test_eight_writers_over_repeated_rollovers(self):
        m=self.m
        folders=[self.a,self.b]
        for letter in 'cdef01':
            folder=m.rec/(letter*16)
            folder.mkdir()
            folders.append(folder)
            m.jobs[folder.name,'record']=dict(
                path=folder,prefix=PREFIX,p=SimpleNamespace(poll=lambda:None))
        m.cams=[dict(id=d.name,days=1,record=True) for d in folders]
        m.loop=True
        m.minfree=0
        m.limit=40.5*len(MP4)/2**30
        m.disk={'target':'fixture'}
        with patch.object(m,'check_disk'):
            protected=[self.clip(d,0) for d in folders]
            for n in range(1,33):
                active=[self.clip(d,n) for d in folders]
                if n==1:
                    for p in protected:
                        m.protect(p.parent.name,p.name,True)
                self.assertTrue(m.prune())
                self.assertEqual(m.interrupted,0)
                self.assertEqual(m.active(),set(active))
                self.assertTrue(all(p.read_bytes()==MP4 for p in protected+active))
                self.assertEqual(m.health['recycled'],max(0,(n+1)*8-40))
            self.assertEqual({int(p.stem[-6:]) for _,_,p in m.files()}, {0,29,30,31,32})
