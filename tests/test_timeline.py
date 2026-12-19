"""Recording index and camera controls, isolated from the pilot archive."""
import sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import InputError, State, makecam
from media import timeline,movie_seconds

class Timeline(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.cid='a'*16
    def clip(self,number,mtime,cid=None,version=0):
        path=self.root/(cid or self.cid)/f'1700000000-abcdef01-{number:06d}.mp4'
        path.parent.mkdir(exist_ok=True)
        def box(tag,data):return (8+len(data)).to_bytes(4,'big')+tag+data
        width=4 if version==0 else 8
        header=bytes([version])+bytes(3+width*2)+(1000).to_bytes(4,'big')+(60050).to_bytes(width,'big')
        path.write_bytes(box(b'ftyp',b'isom')+box(b'moov',box(b'mvhd',header))+box(b'mdat',b'fixture'))
        return mtime,path.stat().st_size,path

    def test_versions_gap_and_midnight(self):
        a,b,c=[self.clip(n,t,version=n%2) for n,t in enumerate((1010,1070.2,1195))]
        rows=timeline([a,b,c],set(),lambda _:True,1000,1200)[self.cid]
        self.assertEqual([r[1] for r in rows],[949.95,1010,1134.95])
        self.assertEqual([r[2] for r in rows],[60.05]*3)
        self.assertEqual(timeline([a,b,c],set(),lambda _:True,1071,1134),{})
    def test_compensating_write_delay_but_keep_real_gap_and_session_boundary(self):
        files=[self.clip(i,t) for i,t in enumerate([1010,1071.65,1130.1,1192.15,1252.2,1313.45,1372.3])]
        mt,size,p=files[-1]
        other=p.with_name(p.name.replace("abcdef01","abcdef02"))
        p.rename(other)
        files[-1]=(mt,size,other)
        rows=timeline(files,set(),lambda _:True,900,1500,include_audio=True)[self.cid]
        self.assertEqual([r[1] for r in rows],[949.95,1010,1070.05,1132.1,1192.15,1253.4,1312.25])
        self.assertEqual([r[2] for r in rows],[60.05]*7)

    def test_late_flush_with_one_normal_interval(self):
        files=[self.clip(i,t) for i,t in enumerate([1010,1071.55,1131.5,1190.15])]
        rows=timeline(files,set(),lambda _:True,900,1500)[self.cid]
        self.assertEqual([r[1] for r in rows],[949.95,1010,1070.05,1130.1])

    def test_long_session_drift_does_not_create_false_gaps(self):
        files=[self.clip(i,1010+60.1*i) for i in range(60)]
        rows=timeline(files,set(),lambda _:True,900,5000)[self.cid]
        for a,b in zip(rows,rows[1:]):
            self.assertAlmostEqual(a[1]+a[2],b[1])
        self.assertAlmostEqual(rows[-1][1]+rows[-1][2],files[-1][0],delta=.25)

    def test_active_restricted_and_broken_are_excluded(self):
        a=self.clip(0,1200)
        b=self.clip(1,1260,'b'*16)
        c=self.clip(2,1320)
        c[2].write_bytes(b'bad data')
        self.assertFalse(movie_seconds(c[2],1320,8))
        self.assertEqual(timeline([a,b,c],{a[2]},lambda x:x==self.cid,1000,1400),{})
    def test_shutdown_signals_each_recorder_once(self):
        from unittest.mock import Mock
        from media import Media
        media=Media(self.root,True,60)
        jobs=[Mock(),Mock()]
        for i,proc in enumerate(jobs):
            proc.poll.return_value=None
            media.jobs[(str(i)*16,'record')]={'p':proc}
        media.close()
        for proc in jobs:
            proc.send_signal.assert_called_once()
            proc.wait.assert_called_once()
            proc.kill.assert_not_called()

    def test_individual_camera_and_failed_write(self):
        s=State(self.root,False,60)
        self.addCleanup(s.lease.close)
        self.addCleanup(s.media.close)
        s.media.close()
        s.cams=[makecam(dict(name='Test',main='rtsp://192.168.77.48/main'),dict(id=i*16)) for i in 'ab']
        def record(cid,on):s.storage(dict(action='record',id=cid,enabled=on))
        with self.assertRaises(InputError):record(self.cid,True)
        s.storage(dict(action='setup',limit=2,reserve=1,target='local'))
        record(self.cid,True)
        record('b'*16,True)
        record(self.cid,False)
        with self.assertRaises(InputError):record(self.cid,'true')
        with self.assertRaises(InputError):record('c'*16,True)
        with patch('app.os.replace',side_effect=OSError()):
            with self.assertRaises(OSError):record(self.cid,True)
        self.assertEqual([c['record'] for c in s.cams],[False,True])
        self.assertEqual([c['record'] for c in s.media.cams],[False,True])
