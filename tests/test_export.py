"""Exercise real trimming, file boundaries, missing intervals and ownership."""
import hashlib,json,os,shutil,subprocess,sys,tempfile,time,unittest
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from media import Media
from video_export import Exports, ExportError, select_clips


class ExportTest(unittest.TestCase):
    def test_gaps(self):
        rows=[('a',100,10),('b',110,8),('c',119,9)]
        self.assertEqual(select_clips(rows,108,114),rows[:2])
        self.assertEqual(select_clips(rows,110,118),[rows[1]])
        for start,end in [(99,108),(117,121),(118,119),(121,130)]:
            with self.assertRaises(ExportError): select_clips(rows,start,end)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'Requires FFmpeg')
    def test_three_files_with_audio(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            camera='a'*16
            m=Media(root,True,6)
            m.enabled=True
            target=m.rec/camera
            target.mkdir()
            state=SimpleNamespace(root=root,media=m,minfree=1)
            jobs=Exports()
            self.addCleanup(jobs.close)
            base=1700000000
            for i,color in enumerate(['red','green','blue']):
                path=target/f'{base}-01234567-{i:06d}.mp4'
                subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i',f'color={color}:size=160x96:rate=15',
                    '-f','lavfi','-i','sine=frequency=512','-t','4','-c:v','libx264','-threads','1',
                    '-g','60','-c:a','aac',str(path)],check=True)
                stamp=base+4*i+4
                os.utime(path,(stamp,stamp))
            def hashes():return [hashlib.sha256(x.read_bytes()).hexdigest() for x in sorted(target.iterdir())]
            original=hashes()
            with self.assertRaises(ExportError):jobs.start(state,'owner',camera,base,base+4,base+2)
            token=jobs.start(state,'owner',camera,base,base+3,base+10)['id']
            with self.assertRaises(FileNotFoundError):jobs.lookup(token,'another',camera)
            with self.assertRaises(FileNotFoundError):jobs.lookup(token,'owner','b'*16)
            jobs.worker.join(15)
            status=jobs.lookup(token,'owner',camera)
            self.assertTrue(status['ready'],status)
            stream,name=jobs.lookup(token,'owner',camera,download=True)
            with stream: (root/'export.mp4').write_bytes(stream.read())
            jobs.remove(token)
            with self.assertRaises(FileNotFoundError):jobs.lookup(token,'owner',camera)
            report=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_entries',
                'stream=codec_name,duration','-of','json',root/'export.mp4']))
            self.assertEqual([s['codec_name'] for s in report['streams']],['h264','aac'])
            for s in report['streams']:self.assertAlmostEqual(float(s['duration']),7,delta=.12)
            frames=subprocess.check_output(['ffmpeg','-v','error','-i',root/'export.mp4','-vf','fps=1,scale=1:1','-pix_fmt','rgb24','-f','rawvideo','-'])
            self.assertEqual([max(range(3),key=lambda k:frames[i+k]) for i in range(0,len(frames),3)],[0,1,1,1,1,2,2])
            self.assertEqual(original,hashes())
