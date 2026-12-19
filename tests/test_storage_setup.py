"""Isolated local storage and simulated removable-drive checks. No real devices."""
import sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import archive_store
from app import State, InputError

class Setup(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)/'data'
        self.state=State(self.root,False,6)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.close)
    def close(self):
        self.state.media.close()
        self.state.lease.close()
    def reopen(self):
        self.close()
        self.state=State(self.root,False,6)
    def setup_target(self,target='local'):
        self.state.storage(dict(action='setup',target=target,limit=2,reserve=1))

    def test_saved_disks_are_independent_and_fail_closed(self):
        self.setup_target()
        first=self.state.disk.copy()
        folder=self.state.media.rec
        other=Path(self.tmp.name)/'fixture'
        other.mkdir()
        target='/mnt/fixture'
        archive=other/'archive'
        def location(root,where):
            if where==target:return archive,other.stat().st_dev
            return folder,self.root.stat().st_dev
        with patch('archive_store.location',side_effect=location):
            add=dict(action='add',target=target,limit=3,reserve=1,loop=True,clip_seconds=300)
            with self.assertRaises(InputError):self.state.storage(add)
            self.state.storage(dict(add,confirm_loop=True))
            self.assertEqual(self.state.disk,first)
            self.assertFalse(self.state.media.loop)
            self.assertNotIn(first['id'],str(self.state.destination_list()))
            self.reopen()
            self.assertEqual(len(self.state.destination_list()),2)
            switch=dict(action='switch',target=target,previous='local',confirm_switch=True)
            with self.assertRaises(InputError):self.state.storage(switch)
            switch['confirm_loop']=True
            with self.assertRaises(InputError):self.state.storage(dict(switch,previous=None))
            marker=archive/archive_store.MARKER
            token=marker.read_bytes()
            marker.write_bytes(b'0'*32)
            with self.assertRaises(archive_store.StorageError):self.state.storage(switch)
            self.assertEqual(self.state.media.rec,folder)
            marker.write_bytes(token)
            with patch('app.os.replace',side_effect=OSError()),self.assertRaises(OSError):
                self.state.storage(switch)
            self.assertEqual(self.state.disk,first)
            self.assertEqual(self.state.media.rec,folder)
            self.state.storage(switch)
            self.assertEqual(self.state.media.rec,archive)
            self.assertTrue(self.state.media.loop)
            self.assertEqual((self.state.limit,self.state.media.segment),(3,300))
            with self.assertRaises(InputError):self.state.storage(dict(action='forget',target=target))
            self.state.storage(dict(switch,target='local',previous=target,confirm_loop=False))
            self.assertEqual((self.state.limit,self.state.media.segment),(2,6))
            self.assertFalse(self.state.media.loop)
            self.state.storage(dict(action='forget',target=target))
            self.reopen()
            self.assertEqual(len(self.state.destination_list()),1)
            self.assertEqual(marker.read_bytes(),token)

    def test_recent_closed_clips_estimate_without_streams(self):
        import time
        m=self.state.media
        cam=dict(id='a'*16,record=True,record_h264=True)
        m.cams=[cam]
        path=self.root/cam['id']/'1700000000-01234567-000000.mp4'
        with patch('media.finalized',return_value=True),patch('media.movie_info',return_value=(60,True)):
            inventory=[(time.time(),6000000,path)]
            m.sample_clip_rates(inventory,{path})
            self.assertIsNone(m.recording_rate(cam))
            m.sample_clip_rates(inventory,set())
            self.assertEqual(m.recording_rate(cam),100000)
            self.assertIsNone(m.recording_rate(dict(cam,record=False)))
            m.sample_clip_rates([],set())
            self.assertIsNone(m.recording_rate(cam))

    def test_local_setup_disconnect_and_reuse(self):
        self.assertFalse(self.state.enabled)
        self.setup_target()
        self.assertFalse(self.state.media.retention)
        self.assertFalse(self.state.media.jobs)
        disk=self.state.disk.copy()
        folder=self.state.media.rec
        self.assertEqual(folder,self.root/'local-archive')
        self.assertEqual(folder.stat().st_mode & 0o777,0o700)
        existing=folder/'preserve'
        existing.write_text('existing content')
        with self.assertRaises(InputError):
            self.state.storage(dict(action='cameras',cameras=['bogus']))
        self.reopen()
        self.assertTrue(self.state.enabled and self.state.configured)
        self.assertEqual(self.state.disk,disk)
        self.assertEqual(self.state.media.rec,folder)
        self.state.storage(dict(action='disconnect'))
        self.assertFalse(self.state.enabled or self.state.media.enabled)
        self.assertEqual(existing.read_text(),'existing content')
        self.setup_target()
        self.assertEqual(self.state.disk,disk)
        self.assertEqual(existing.read_text(),'existing content')

    def test_missing_or_replaced_drive_never_falls_back(self):
        mount=Path(self.tmp.name)/'volume'
        mount.mkdir()
        path=mount/'couch-pups-nvr'
        with patch('archive_store.location',return_value=(path,mount.stat().st_dev)):
            self.setup_target('/mnt/fixture')
            marker=path/archive_store.MARKER
            original=marker.read_bytes()
            marker.write_bytes(b'0'*32)
            with self.assertRaises(OSError):
                self.state.media.tick(1)
            self.assertIsNone(self.state.media.device)
            marker.write_bytes(original)
            self.state.media.tick(2)
            self.assertIsNotNone(self.state.media.device)
        self.reopen()
        self.assertEqual(self.state.media.problem,'Storage unavailable')
        self.assertIsNone(self.state.media.device)
        self.assertFalse((self.root/'local-archive').exists())
        self.assertFalse((self.root/'recordings').exists())
        with self.assertRaises(OSError): self.state.media.files()
        self.state.storage(dict(action='disconnect'))
        self.assertFalse(self.state.enabled)

    def test_reject_unsafe_paths_limits_and_write_failure(self):
        for path in ('/','/tmp','../','/mnt/invalid/../drive',str(self.root)):
            with self.assertRaises(archive_store.StorageError):
                self.setup_target(path)
        with self.assertRaises(archive_store.StorageError):
            self.state.storage(dict(action='setup',target='local',limit=1048576,reserve=1))
        self.assertFalse(self.state.enabled)
        with patch('app.os.replace',side_effect=OSError()):
            with self.assertRaises(OSError):
                self.setup_target()
        self.assertIsNone(self.state.disk)
        self.assertFalse(self.state.media.enabled)

    def test_symlink_refused(self):
        (self.root/'local-archive').symlink_to(self.tmp.name)
        with self.assertRaises(archive_store.StorageError): self.setup_target()
        self.assertFalse((Path(self.tmp.name)/archive_store.MARKER).exists())

    def test_loop_requires_consent_and_resets_on_disconnect(self):
        cfg=dict(action='setup',target='local',loop=True,limit=2,reserve=1)
        with self.assertRaises(InputError): self.state.storage(cfg)
        self.assertFalse(self.state.loop)
        self.assertFalse(self.state.media.loop)
        self.assertFalse((self.root/'local-archive').exists())
        self.state.storage(dict(cfg,confirm_loop=True))
        self.reopen()
        self.assertTrue(self.state.loop and self.state.media.loop)
        self.assertFalse(self.state.retention)
        self.state.storage(dict(limit=2,reserve=1,loop=False))
        self.assertFalse(self.state.media.loop)
        self.state.storage(dict(limit=2,reserve=1,loop=True,confirm_loop=True))
        self.state.storage(dict(action='disconnect'))
        self.assertFalse(self.state.loop or self.state.media.loop)
        self.setup_target()
        self.assertFalse(self.state.media.loop)

    def test_clip_protection_survives_restart_loop_and_age(self):
        from types import SimpleNamespace
        self.setup_target()
        m=self.state.media
        cid='b'*16
        folder=m.rec/cid
        folder.mkdir()
        a,b=[folder/f'1700000000-abcdef12-{n:06d}.mp4' for n in range(2)]
        clip=b''.join((9).to_bytes(4,'big')+tag+b'x' for tag in (b'ftyp',b'mdat',b'moov'))
        a.write_bytes(clip)
        with patch.object(m,'active',return_value={a}),self.assertRaises(FileNotFoundError):
            m.protect(cid,a.name,True)
        m.protect(cid,a.name,True)
        m.protect(cid,a.name,True)
        self.reopen()
        m=self.state.media
        with m.lock,patch('media.shutil.disk_usage',return_value=SimpleNamespace(free=4*archive_store.GIB)):
            b.write_bytes(clip)
            m.cams=[dict(id=cid,days=1,record=True)]
            m.loop=True
            m.limit=40/archive_store.GIB
            self.assertTrue(m.prune(m.files()))
            self.assertFalse(b.exists())
            self.assertEqual(m.health['recycled'],1)
            self.assertEqual(a.read_bytes(),clip)
            m.limit=10/archive_store.GIB
            self.assertFalse(m.prune(m.files()))
            self.assertEqual(m.problem,'Storage limit')
            m.retention=True
            self.assertFalse(m.prune([(1,len(clip),a)]))
            self.assertEqual(m.bytes,len(clip))
            m.protect(cid,a.name,False)
            self.assertEqual(a.read_bytes(),clip)
            marker=m.lock_path(a)
            marker.symlink_to(a)
            with self.assertRaises(OSError):m.protect(cid,a.name,False)
            self.assertFalse(m.prune(m.files()))
            marker.unlink()
            self.assertTrue(m.prune(m.files()))
            self.assertFalse(a.exists())
            m.cams=[]

    def test_oldest_complete_clip_first_and_no_age_based_removal(self):
        from types import SimpleNamespace
        self.setup_target()
        m=self.state.media
        cid='a'*16
        camera=dict(id=cid,days=1,record=True)
        folder=m.rec/cid
        folder.mkdir()
        files=[]
        for i in range(5):
            path=folder/f'170000000{i}-abcdef12-000000.mp4'
            path.write_bytes(b''.join((9).to_bytes(4,'big')+tag+b'x' for tag in (b'ftyp',b'mdat',b'moov')))
            files.append(path)
        active,broken,oldest,newer,latest=files
        broken.write_bytes(b'partial')
        # Use a byte-scale cap with actual MP4 sizes so finalization is checked.
        rows=[(i,p.stat().st_size,p) for i,p in enumerate(files)]
        ample=SimpleNamespace(free=3*archive_store.GIB)
        low=SimpleNamespace(free=archive_store.GIB-1)
        with m.lock,patch.object(m,'active',return_value={active}),patch('media.shutil.disk_usage',return_value=ample) as usage:
            m.cams=[camera]
            m.limit=70/archive_store.GIB
            self.assertFalse(m.prune(rows))
            self.assertTrue(all(p.exists() for p in files))
            m.loop=True
            m.cams=[dict(camera,record=False)]
            self.assertFalse(m.prune(rows))
            self.assertTrue(all(p.exists() for p in files))
            m.cams=[camera]
            m.limit=2
            self.assertTrue(m.prune(rows))
            self.assertTrue(all(p.exists() for p in files))
            usage.side_effect=[low,ample]
            self.assertTrue(m.prune(rows))
            self.assertFalse(oldest.exists())
            self.assertTrue(newer.exists())
            usage.side_effect=None
            m.limit=70/archive_store.GIB
            self.assertTrue(m.prune([r for r in rows if r[2]!=oldest]))
            self.assertFalse(newer.exists())
            self.assertTrue(active.exists() and broken.exists() and latest.exists())
            m.cams=[]

    def test_snapshots_with_recording_off_and_loop_pressure(self):
        from types import SimpleNamespace
        self.setup_target()
        cid='a'*16
        m=self.state.media
        image=b'fixture frame'
        with m.lock:
            name=m.save_photo(cid,image)
            p=m.photo(cid,name)
            self.assertEqual(p.read_bytes(),image)
            self.assertFalse(m.jobs)
            self.assertEqual(p.stat().st_mode & 0o777,0o600)
            with patch('media.shutil.disk_usage',return_value=SimpleNamespace(free=archive_store.GIB+5)):
                with self.assertRaises(archive_store.StorageError): m.save_photo(cid,image)
            m.limit=len(image)/archive_store.GIB
            with self.assertRaises(archive_store.StorageError): m.save_photo(cid,image)
            m.loop=True
            m.cams=[dict(id=cid,days=1,record=True)]
            self.assertFalse(m.prune(m.files()))
            self.assertEqual(m.bytes,len(image))
            self.assertEqual(m.interrupted,0)
            self.assertTrue(p.exists())
            m.cams=[]
        self.reopen()
        self.assertEqual(self.state.media.photo(cid,name).read_bytes(),image)
        self.state.storage({'action':'disconnect'})
        with self.assertRaises(archive_store.StorageError): self.state.media.save_photo(cid,image)
        self.assertTrue(p.exists())
        self.setup_target()
        self.assertEqual(self.state.media.photo(cid,name),p)
        with self.state.media.lock:
            (p.parent.parent/archive_store.MARKER).write_text('0'*32)
            with self.assertRaises(OSError): self.state.media.save_photo(cid,image)
            with self.assertRaises(OSError): self.state.media.photo(cid,name)
        self.assertEqual(list(p.parent.iterdir()),[p])

    def test_snapshot_symlinks_rejected(self):
        self.setup_target()
        m=self.state.media
        cid='b'*16
        other=self.root/'outside'
        other.mkdir()
        with m.lock:
            (m.rec/cid).symlink_to(other)
            with self.assertRaises(OSError): m.save_photo(cid,b'fixture')
            self.assertFalse(list(other.iterdir()))
            (m.rec/cid).unlink()
            (m.rec/cid).mkdir(mode=0o700)
            link=m.rec/cid/('1700000000-'+'c'*16+'.jpg')
            link.symlink_to(self.root/'config.json')
            self.assertFalse(m.files())
            with self.assertRaises(FileNotFoundError): m.photo(cid,link.name)

    def test_clip_length(self):
        self.setup_target()
        self.state.storage(dict(limit=2,reserve=1,clip_seconds=300))
        self.reopen()
        self.assertEqual(self.state.media.segment,300)
        with self.assertRaises(InputError):
            self.state.storage(dict(limit=2,reserve=1,clip_seconds=7))
        self.assertEqual(self.state.clip_seconds,300)
        self.state.storage(dict(limit=2,reserve=1,clip_seconds=60))
        self.assertEqual(self.state.media.segment,60)

    def test_disk_usage_excludes_filesystem_reserve(self):
        from types import SimpleNamespace
        with patch('archive_store.mounts',return_value={}), \
             patch('archive_store.shutil.disk_usage',return_value=SimpleNamespace(total=100,used=45,free=50)):
            row=archive_store.options(self.root)[0]
        self.assertEqual((row['total'],row['used'],row['free']),(100,45,50))
        self.assertFalse((self.root/'local-archive').exists())

    def test_private_folder_with_empty_hidden_directories(self):
        folder=self.root/'local-archive'
        folder.mkdir(mode=0o700)
        metadata=folder/'.metadata'
        metadata.mkdir()
        self.assertTrue(archive_store.options(self.root)[0]['usable'])
        self.setup_target()
        self.assertTrue(metadata.is_dir())
        self.assertFalse(list(metadata.iterdir()))
        self.assertTrue(archive_store.options(self.root)[0]['existing'])

    def test_never_initialize_over_unrelated_entries(self):
        folder=self.root/'local-archive'
        folder.mkdir(mode=0o700)
        hidden=folder/'.example'
        hidden.mkdir()
        entry=hidden/'keep'
        entry.write_text('unrelated')
        def reject():
            opt=archive_store.options(self.root)[0]
            self.assertFalse(opt['usable'])
            self.assertIn('volume ID',opt['reason'])
            with self.assertRaises((archive_store.StorageError,OSError)): self.setup_target()
            self.assertFalse((folder/archive_store.MARKER).exists())
        reject()
        self.assertEqual(entry.read_text(),'unrelated')
        entry.unlink()
        (folder/'.link').symlink_to(hidden)
        reject()
        (folder/'.link').unlink()
        (folder/'unrelated').mkdir()
        reject()

    def test_folder_help_only_for_missing_local_folder(self):
        mount=Path(self.tmp.name)/'disk'
        mount.mkdir()
        path=mount/'couch-pups-nvr'
        with patch('archive_store.mounted',return_value=(path,mount.stat().st_dev)), \
                patch('archive_store.mounts',return_value={'/mnt/test':('ext4',True)}), \
                patch('archive_store.os.access',return_value=False):
            row=archive_store.options(self.root)[1]
            self.assertFalse(row['usable'])
            self.assertIn('cannot create',row['reason'])
            self.assertIn(f'mountpoint -q {mount} && mkdir -m 700 {path} && chown ',row['command'])
            self.assertFalse(path.exists())
            path.mkdir(mode=0o755)
            row=archive_store.options(self.root)[1]
            self.assertNotIn('command',row)
            self.assertIn('0700',row['reason'])
        self.assertIsNone(archive_store.creation_command(Path('/mnt/unsafe;name/couch-pups-nvr')))

    def test_network_mount_types_and_permissions(self):
        table=('1 0 8:1 / /mnt/share rw - cifs //fixture/share rw\n'
               '2 0 8:2 / /srv/nas ro - nfs4 fixture:/nas rw\n'
               '3 0 8:3 / /storage/video rw - nfs fixture:/video ro\n'
               '4 0 8:4 / /home/data rw - ext4 /dev/example rw\n')
        path=self.root/'couch-pups-nvr'
        with patch('archive_store.Path.read_text',return_value=table), \
                patch('archive_store.mounted',return_value=(path,self.root.stat().st_dev)):
            rows=archive_store.options(self.root)[1:]
            self.assertEqual([r['filesystem'] for r in rows],['cifs','nfs4','nfs'])
            self.assertTrue(all(r['network'] for r in rows))
            self.assertEqual([r['usable'] for r in rows],[True,False,False])
            with patch('archive_store.os.access',return_value=False):
                self.assertNotIn('command',archive_store.options(self.root)[1])
            with self.assertRaises(archive_store.StorageError):
                archive_store.location(self.root,'/srv/nas')
