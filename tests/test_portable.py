"""Round trips use private fixtures, never the active recording mount."""
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import portable as p
import recovery as r
from accounts import verifier
from media import Media


class Portable(unittest.TestCase):
    password='fixture-backup-🔐-long'
    cid='a'*16

    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=self.root=Path(temp.name)
        m=Media(root,True,60)
        m.enabled=True
        self.state=SimpleNamespace(root=root,media=m,lock=threading.RLock(),destinations=lambda:{},
            configuration=lambda:dict(cams=[dict(id=self.cid,name='test',main='private-url-for-test')],
            removed={},monitors=[],demo=True,custom_order=False,disk='exclude',users='exclude'))
        d=m.rec/self.cid
        d.mkdir()
        self.clip=d/'1750000000-12345678-000001.mp4'
        self.clip.write_bytes(b'video'*(r.BLOCK//5+9))
        self.marker=m.lock_path(self.clip)
        self.marker.touch()
        (d/'1750000000-12345678-000002.mp4').write_bytes(b'unlocked')
        self.photo=d/'1750000000-0123456789abcdef.jpg'
        self.photo.write_bytes(b'picture')
        self.photo.chmod(0o600)
        self.mount=root/'other'
        self.mount.mkdir()

    def backup(self,photos=False):
        pack=p.Package(self.state,photos)
        dest=io.BytesIO()
        pack.write(dest,self.password)
        self.assertEqual(pack.size,dest.tell())
        return dest.getvalue()

    def test_encrypted_roundtrip(self):
        data=self.backup()
        self.assertNotEqual(data,self.backup())
        for fragment in (b'video',b'private-url-for-test',self.cid.encode(),self.clip.name.encode()):
            self.assertNotIn(fragment,data)
        config,summary=r.recover(io.BytesIO(data),self.password)
        self.assertNotIn('disk',config)
        self.assertNotIn('users',config)
        self.assertEqual(config['cams'][0]['main'],'private-url-for-test')
        self.assertEqual(summary,dict(locked=1,snapshots=0,cameras=1,bytes=self.clip.stat().st_size))
        self.assertTrue(self.marker.exists())
        file=self.root/'encrypted'
        file.write_bytes(self.backup(True))
        target=self.root/'recovered'
        self.assertEqual(r.extract(file,self.password,target)['snapshots'],1)
        for kind,entry in [('locked',self.clip),('snapshots',self.photo)]:
            self.assertEqual((target/kind/self.cid/entry.name).read_bytes(),entry.read_bytes())
        labels=(target/'cameras.json').read_text()
        self.assertIn('test',labels)
        self.assertNotIn('private-url',labels)
        self.assertEqual((target/'locked'/self.cid/self.clip.name).stat().st_mtime_ns,self.clip.stat().st_mtime_ns)
        with self.assertRaises(FileExistsError): r.extract(file,self.password,target)

    def test_corrupt_or_wrong(self):
        data=self.backup(True)
        for test,passphrase in [(data,'wrong'),(data[:-1],self.password),(data+b'!',self.password),
                (data[:90]+bytes([data[90]^1])+data[91:],self.password),
                (data[:5000]+data[5001:],self.password)]:
            file=self.root/'bad'
            file.write_bytes(test)
            with self.assertRaises(r.BackupError): r.extract(file,passphrase,self.root/'output')
            self.assertFalse((self.root/'output').exists())

    def test_path_rejected_even_when_authenticated(self):
        data=io.BytesIO()
        stream=r.Stream(self.password,data,True)
        stream.push(b'{"cams":[],"monitors":[]}')
        stream.push(p.encode(dict(camera=self.cid,name='../../evil',size=1)))
        stream.push(b'x')
        stream.push(b'',r.FINAL)
        data.seek(0)
        with self.assertRaises(r.BackupError): r.recover(data,self.password)

    def test_source_changes(self):
        pack=p.Package(self.state,False)
        self.clip.unlink()
        self.clip.symlink_to(self.photo)
        with self.assertRaises(OSError): pack.write(io.BytesIO(),self.password)
        with self.assertRaises(r.BackupError): p.Package(self.state,False)
        self.marker.unlink()
        self.assertEqual(p.Package(self.state,False).counts['locked'],0)

    def test_independent_mount(self):
        with self.assertRaises(r.BackupError): p.destination(self.state,'local')
        with self.assertRaises(p.store.StorageError): p.destination(self.state,str(self.mount))
        device=self.mount.stat().st_dev
        with patch.object(p.store,'location',return_value=(self.mount/'couch-pups-nvr',device)):
            with self.assertRaises(r.BackupError): p.destination(self.state,str(self.mount))
            self.state.media.device=device+1
            self.state.destinations=lambda:{str(self.mount):{}}
            with self.assertRaises(r.BackupError): p.destination(self.state,str(self.mount))

    def test_mount_writer(self):
        pack=p.Package(self.state,True)
        dest=self.mount/p.FOLDER
        device=self.mount.stat().st_dev
        def save():
            return p.mounted_copy(self.state,pack,str(self.mount),str(device),self.password)
        with patch.object(p,'destination',return_value=(dest,device)):
            with patch('os.fstatvfs',return_value=Mock(f_bavail=1,f_frsize=1024)):
                with self.assertRaises(r.BackupError): save()
            with patch.object(p,'recover',side_effect=r.BackupError()):
                with self.assertRaises(r.BackupError): save()
            self.assertEqual(list(dest.iterdir()),[])
            result=save()
            file=dest/result['name']
            self.assertEqual(r.extract(file,self.password),pack.counts)
            with self.assertRaises(FileExistsError): save()
            self.assertEqual(list(dest.iterdir()),[file])
            self.assertEqual(file.stat().st_mode & 0o077,0)

    def test_ticket(self):
        t=p.Transfers()
        actor=('admin','token')
        identity=('admin',verifier('admin','fixture-current'))
        with self.assertRaises(r.BackupError):
            t.authorize(actor,identity,dict(current='wrong',password=self.password))
        token=t.issue(actor,'download',self.password,False)['token']
        with self.assertRaises(r.BackupError): t.take(token,('admin','different'),True)
        with self.assertRaises(r.BackupError): t.take(token,actor,False)
        self.assertEqual(t.take(token,actor,True),('download',self.password,False))
        with self.assertRaises(r.BackupError): t.take(token,actor,True)
        with t.busy(),self.assertRaises(r.BackupError),t.busy(): pass
