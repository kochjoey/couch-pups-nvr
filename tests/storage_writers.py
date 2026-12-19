"""Manually switch two isolated test destinations with FFmpeg actively writing.

Run with python3 tests/storage_writers.py. No cameras, real mounts or LAN needed.
"""
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import archive_store
from app import State,makecam
from media import finalized


def run(root):
    targets={'/mnt/one':root/'one','/mnt/two':root/'two'}
    def location(data,target):
        assert data==root/'data'
        return targets[target],root.stat().st_dev

    def source(self,c,quality):
        return ['-re','-f','lavfi','-i','testsrc2=size=320x180:rate=15']

    def inventory(folder):
        return {p:p.stat().st_size for p in folder.glob('*/*.mp4')}

    def check_completed(folder):
        files=inventory(folder)
        assert len(files)>=2
        for p in files:
            st=p.stat()
            assert finalized(p,st.st_mtime,st.st_size)
            subprocess.run(['ffmpeg','-nostdin','-v','error','-xerror','-i',str(p),
                            '-map','0:v','-f','null','-'],check=True,timeout=10)
        return files

    def wait_writing(folder):
        until=time.monotonic()+14
        while time.monotonic()<until:
            with s.media.lock:
                jobs=[j for (_,kind),j in s.media.jobs.items() if kind=='record']
                if len(jobs)==2 and all(j['p'].poll() is None and j['path'].parent==folder and
                                         time.monotonic()-j['born']>=2 for j in jobs):
                    assert len(inventory(folder))>=2
                    return [j['p'] for j in jobs]
            time.sleep(.1)
        raise AssertionError('Recorders did not start')

    with patch('archive_store.location',location),patch('media.Media.inputs',source):
        s=State(root/'data',False,60)
        try:
            a,b=targets
            s.storage(dict(action='setup',target=a,limit=1,reserve=1))
            s.cams=[makecam(dict(name='Test '+str(i),record_h264=True),{'sample':i}) for i in (1,2)]
            s.storage(dict(action='cameras',cameras=[c['id'] for c in s.cams]))
            old=wait_writing(targets[a])
            s.storage(dict(action='add',target=b,limit=2,reserve=1,clip_seconds=120,
                           loop=True,confirm_loop=True))
            switch=dict(action='switch',previous=a,target=b,confirm_switch=True,confirm_loop=True)
            marker=targets[b]/archive_store.MARKER
            marker.rename(marker.with_suffix('.offline'))
            try:
                s.storage(switch)
            except (archive_store.StorageError,OSError):
                pass
            else:
                raise AssertionError('Missing destination accepted')
            assert all(p.poll() is None for p in old)
            marker.with_suffix('.offline').rename(marker)
            s.storage(switch)
            assert all(p.poll() is not None for p in old) and s.media.loop and s.media.segment==120
            previous=check_completed(targets[a])
            second=wait_writing(targets[b])
            assert inventory(targets[a])==previous
            s.storage(dict(action='switch',previous=b,target=a,confirm_switch=True))
            assert all(p.poll() is not None for p in second) and not s.media.loop and s.media.segment==60
            other=check_completed(targets[b])
            live=wait_writing(targets[a])
            cid=s.cams[0]['id']
            later=time.time()+7200
            window=dict(days=list(range(7)),start=time.strftime('%H:%M',time.gmtime(later)),
                        end=time.strftime('%H:%M',time.gmtime(later+3600)))
            edit=dict(action='schedule',id=cid,confirm=True)
            s.storage(dict(edit,schedule=dict(zone='UTC',windows=[window])))
            assert live[0].wait(timeout=12) is not None
            assert s.media.status(s.cams[0])=='Scheduled' and live[1].poll() is None
            s.storage(dict(edit,schedule=None))
            wait_writing(targets[a])
            assert live[1].poll() is None
            print('PASS weekly schedule stopped and resumed just one active writer')
            s.storage(dict(action='cameras',cameras=[]))
            assert inventory(targets[b])==other
            assert previous.items()<check_completed(targets[a]).items()
            print('PASS two active writers, missing destination, switch both ways, independent policies and decoded clips')
        finally:
            s.media.close()
            s.lease.close()


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp))
