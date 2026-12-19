"""Record a synthetic feed through an event, then verify the retained interval."""
import sys,tempfile,time,subprocess
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import makecam
from media import Media,timeline
from operations import Events
from detection import Listener,ET

with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    c=makecam({'name':'Test'},dict(sample=1,detection=dict(before=5,after=10,triggers=['motion'])))
    cid=c['id']
    m=Media(root,True,60)
    m.setcams([c],10,1,True)
    worker=Listener(c,Events(root))
    m.listeners[cid]=worker
    start=time.time()
    try:
        for n in range(45):
            if n==13:event=time.time()
            xml=ET.fromstring('<NotificationMessage><Topic>VideoSource/MotionAlarm</Topic>'
                '<Message PropertyOperation="Changed"><Data><SimpleItem Name="State" Value="'+
                str(int(n in (13,14)))+'"/></Data></Message></NotificationMessage>')
            worker.accept(xml,time.time())
            m.tick(time.monotonic())
            if n==12:assert not m.files(), 'Pre-roll exposed before detection'
            time.sleep(1)
    finally:
        m.stop((cid,'record'))
    clips=timeline(m.files(),set(),lambda x:True,start-10,time.time()+10)[cid]
    assert clips[0][1]<=event-4 and clips[-1][1]+clips[-1][2]>=event+10,clips
    assert clips[-1][1]+clips[-1][2]<event+21,clips
    assert all(b[1]-(a[1]+a[2])<1 for a,b in zip(clips,clips[1:]))
    for file,_,_ in clips:
        subprocess.run(['ffmpeg','-loglevel','error','-xerror','-i',str(m.rec/cid/file),'-f','null','-'],check=True)
    print('PASS decoded event clips',len(clips),'before',round(event-clips[0][1],1),'after',round(clips[-1][1]+clips[-1][2]-event,1))
