"""Exercise the real FFmpeg segmenter with an accelerated synthetic clock."""
import sys, time, tempfile, subprocess
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from media import Media, finalized

for length in (60,120,300):
    with tempfile.TemporaryDirectory() as d:
        m=Media(Path(d),True,length)
        camera={'id':'0123456789abcdef','sample':1,'audio':False}
        source=['-f','lavfi','-i',f'testsrc2=size=96x64:rate=5:duration={length*2+8}']
        try:
            with patch.object(m,'inputs',return_value=source):
                job=m.spawn(camera,'record','main',time.monotonic())
                assert job['p'].wait(timeout=25)==0
            lengths=[]
            for path in sorted(job['path'].glob('*.mp4')):
                assert finalized(path,path.stat().st_mtime,path.stat().st_size)
                lengths.append(float(subprocess.check_output(['ffprobe','-v','error','-show_entries',
                    'format=duration','-of','default=nw=1:nk=1',str(path)],timeout=5)))
            assert lengths==[length,length,8],lengths
            print('PASS target and measured clip lengths in seconds',length,lengths)
        finally:
            m.close()
