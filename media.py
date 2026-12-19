import os, shutil, signal, subprocess, threading, time, secrets
from pathlib import Path

import socket, sqlite3, struct, urllib.parse
from contextlib import closing, nullcontext
import functools, hashlib, re, stat, tempfile
from fragments import Fragments
import archive_store
from operations import due
from detection import Listener
from clip_timing import correction, needs_check

CAMERA=re.compile(r'[a-f0-9]{16}')
PHOTO=re.compile(r'[0-9]{10}-[a-f0-9]{16}\.jpg')
CLIP=re.compile(r'[0-9]{10}-[a-f0-9]{8}-[0-9]{6}\.mp4')

@functools.lru_cache(maxsize=16384)
def finalized(path,mtime,size):
    """Skip truncated segments without launching ffprobe for each archive row."""
    try:
        with path.open('rb') as f:
            return complete_mp4(f,size)
    except OSError: return False

def complete_mp4(f,size):
    pos=0; boxes=set()
    while pos+8<=size and len(boxes)<64:
        f.seek(pos)
        n=int.from_bytes(f.read(4),'big'); tag=f.read(4)
        header=8
        if n==1:
            n=int.from_bytes(f.read(8),'big'); header=16
        if n<header or pos+n>size: return False
        if n>header: boxes.add(tag)
        pos+=n
    return pos==size and {b'ftyp',b'moov',b'mdat'}<=boxes

def raw_movie_info(path,mtime,size,stream=None):
    """Read the MP4 movie header without scanning frames or launching a process."""
    def boxes(f,start,end):
        pos=start
        for _ in range(128):
            if pos+8>end: return
            f.seek(pos)
            n=int.from_bytes(f.read(4),'big')
            name=f.read(4)
            if n==1: n=int.from_bytes(f.read(8),'big')
            payload=f.tell()
            if n<payload-pos or pos+n>end: return
            yield name,payload,pos+n
            pos+=n
    def audio_track(f,start,end):
        for kind,lo,hi in boxes(f,start,end):
            if kind!=b'mdia': continue
            for name,begin,limit in boxes(f,lo,hi):
                if name==b'hdlr' and begin+12<=limit:
                    f.seek(begin+8)
                    return f.read(4)==b'soun'
        return False
    try:
        with (path.open('rb') if stream is None else nullcontext(stream)) as f:
            for tag,start,end in boxes(f,0,size):
                if tag!=b'moov': continue
                seconds=0
                audio=False
                for name,offset,limit in boxes(f,start,end):
                    if name==b'trak' and not audio:
                        audio=audio_track(f,offset,limit)
                    if name!=b'mvhd': continue
                    version=f.read(1)
                    if version not in (b'\0',b'\1'): return 0,False
                    width=4 if version==b'\0' else 8
                    if offset+8+3*width>limit: return 0,False
                    f.seek(offset+4+2*width)
                    scale=int.from_bytes(f.read(4),'big')
                    duration=int.from_bytes(f.read(width),'big')
                    seconds=duration/scale if scale and 0<duration<2**(width*8)-1 else 0
                return seconds,audio
    except OSError: pass
    return 0,False


@functools.lru_cache(maxsize=32768)
def playback_info(path,mtime,size):
    seconds,audio=raw_movie_info(path,mtime,size)
    patches=()
    if seconds and CLIP.fullmatch(path.name) and finalized(path,mtime,size):
        seconds,patches=correction(path,mtime,size,seconds,audio,finalized)
    return seconds,audio,patches


def movie_info(path,mtime,size):
    return playback_info(path,mtime,size)[:2]


def movie_seconds(path,mtime,size):
    return movie_info(path,mtime,size)[0]


class TimelineIndex:
    """Optional raw MP4 header cache. Only the timeline uses this data.
    Inventory, authorization and writer checks always come from the live scan.
    """
    limit=65536

    def __init__(self,media):
        self.path=media.root/'timeline-v1.sqlite'
        self.volume=os.fsencode(media.rec)+b'\0'+str(media.disk and media.disk['id']).encode()
        self.entries=[]
        self.folders={}
        self.headers={}
        self.pending=[]

    def scan(self,media,include,start):
        # Capture cheap stat fields while the media lock is held. Delay the
        # sort, header reads and index work until the recorder can continue.
        for folder,name,info in media.scan_entries(include,False,start,None):
            cid=folder.name
            self.folders[cid]=folder
            self.entries.append((info.st_mtime,info.st_size,cid,name,self.stamp(info)))

    @staticmethod
    def stamp(info):
        return struct.pack('>QQqqQ',info.st_dev,info.st_ino,info.st_mtime_ns,info.st_ctime_ns,info.st_size)

    def tracks(self,active,start,end):
        candidates={}
        if not self.entries: return candidates
        self.load(start)
        writers={(p.parent.name,p.name) for p in active}
        previous={}
        self.entries.sort()
        # Avoid continually evicting and reinserting old entries on very large drives.
        first_cached=max(0,len(self.entries)-self.limit)
        for pos,(mt,size,cid,name,stamp) in enumerate(self.entries):
            if (cid,name) in writers: continue
            key=hashlib.blake2s(self.volume+cid.encode()+name.encode()+stamp,digest_size=20).digest()
            hit=self.headers.get(key)
            if hit:
                seconds,audio=hit
            else:
                path=self.folders[cid]/name
                try:
                    with path.open('rb') as f:
                        if not complete_mp4(f,size): continue
                        seconds,audio=raw_movie_info(path,mt,size,f)
                        if not seconds or stamp!=self.stamp(os.fstat(f.fileno())): continue
                except OSError: continue
                if pos>=first_cached: self.pending.append((key,cid,mt,seconds,audio))
            # Raw header values alone survive a restart. Reconsider timing
            # repairs using the current inventory in case the neighbor changed.
            prev=previous.get(cid)
            if not prev or not consecutive(prev[0],name) or needs_check(mt-prev[1],seconds):
                seconds,_=correction(self.folders[cid]/name,mt,size,seconds,audio,finalized)
            previous[cid]=(name,mt)
            if mt-seconds<end:
                candidates.setdefault(cid,[]).append((name,mt,seconds,audio))
        self.save()
        return stitch_tracks(candidates,True)

    def connect(self):
        try: os.close(os.open(self.path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600))
        except FileExistsError: pass
        info=self.path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_nlink!=1 or info.st_mode & 0o077:
            raise OSError('Unsafe timeline cache')
        return sqlite3.connect(self.path,timeout=.1)

    def load(self,start):
        try:
            with closing(self.connect()) as db,db:
                db.execute('CREATE TABLE IF NOT EXISTS clips(key BLOB PRIMARY KEY, camera TEXT, finish REAL, seconds REAL, audio INTEGER)')
                db.execute('CREATE INDEX IF NOT EXISTS by_finish ON clips(camera,finish)')
                for cid in self.folders:
                    sql='SELECT key,seconds,audio FROM clips WHERE camera=? AND finish>?'
                    for key,seconds,audio in db.execute(sql,(cid,start)):
                        if type(seconds) in (int,float) and 0<seconds<float('inf') and audio in (0,1):
                            self.headers[key]=(seconds,bool(audio))
        except (OSError,sqlite3.Error):
            self.headers.clear()

    def save(self):
        if not self.pending: return
        try:
            with closing(self.connect()) as db,db:
                db.executemany('INSERT OR IGNORE INTO clips VALUES(?,?,?,?,?)',self.pending[-self.limit:])
                excess=db.execute('SELECT count(*) FROM clips').fetchone()[0]-self.limit
                if excess>0:
                    db.execute('DELETE FROM clips WHERE rowid IN (SELECT rowid FROM clips ORDER BY rowid LIMIT ?)',(excess,))
        except (OSError,sqlite3.Error): pass  # Index maintenance must never block playback.


def timeline(files,active,visible,start,end,include_audio=False):
    """Per-camera [filename, approximate start, duration] in Unix seconds."""
    candidates={}
    for mt,size,path in files:
        cid=path.parent.name
        if (mt<=start or path in active or not visible(cid) or not CLIP.fullmatch(path.name)
                or not finalized(path,mt,size)): continue
        length,audio=movie_info(path,mt,size)
        if not length or mt-length>=end: continue
        candidates.setdefault(cid,[]).append((path.name,mt,length,audio))

    return stitch_tracks(candidates,include_audio)


def consecutive(prev,name):
    return prev[:20]==name[:20] and int(prev[20:26])+1==int(name[20:26])


def stitch_tracks(candidates,include_audio):
    tracks={}
    for cid,clips in candidates.items():
        rows=tracks[cid]=[]
        gaps=[None]
        for (prev,mt,_,_),(name,finish,length,_) in zip(clips,clips[1:]):
            gaps.append(finish-length-mt if consecutive(prev,name) else None)
        # A late file close can appear as a gap then a matching overlap.
        # Allow one intervening clip with normal jitter. Never bridge a
        # missing file, new segmenter session or sustained clock offset.
        paired=set()
        for i,a in enumerate(gaps):
            if i in paired or a is None or not .75<=abs(a)<=3: continue
            for j in range(i+1,min(i+3,len(gaps))):
                b=gaps[j]
                if b is None: break
                if abs(b)<.3: continue
                if .65<=abs(b)<=3 and a*b<0 and abs(sum(gaps[i:j+1]))<.65:
                    paired.update(range(i,j+1))
                break
        for i,(name,mt,length,audio) in enumerate(clips):
            begin=mt-length
            if gaps[i] is not None and (abs(gaps[i])<.75 or i in paired):
                begin=rows[-1][1]+rows[-1][2]
                drift=mt-begin-length
                if i not in paired and abs(drift)>.2 and length>1:
                    length+=max(-.1,min(.1,drift))
            row=[name,round(begin,3),round(length,3)]
            if include_audio: row.append(audio)
            rows.append(row)
    return tracks


class JpegFeed:
    """One recent frame per camera, shared by all compatibility viewers."""
    def __init__(self):
        self.frame=None
        self.updated=time.monotonic()

    def read(self,pipe):
        pending=bytearray()
        with pipe:
            while chunk:=pipe.read1(65536):
                pending.extend(chunk)
                while (end:=pending.find(b'\xff\xd9'))>=0:
                    if pending.startswith(b'\xff\xd8'):
                        self.frame=bytes(pending[:end+2])
                        self.updated=time.monotonic()
                    del pending[:end+2]
                if len(pending)>2**20: return

class Media:
    def __init__(self,root,demo,segment,archive=None,retention=False):
        self.disk=None
        self.loop=False
        self.rates={}
        self.clip_rates={}
        self.root=root; self.demo=demo; self.segment=segment
        self.live=root/'live'; self.rec=archive or root/'recordings'
        if self.live.is_symlink() or self.rec.is_symlink(): raise SystemExit('Unsafe media path.')
        self.live.mkdir(mode=0o700,exist_ok=True)
        for directory in self.live.iterdir():
            if not CAMERA.fullmatch(directory.name) or directory.is_symlink(): continue
            for quality in ('main','sub'):
                path=directory/quality
                if path.is_dir() and not path.is_symlink(): self.clear_live(path)
        if demo: self.rec.mkdir(mode=0o700,exist_ok=True)
        if archive is not None:
            if not self.rec.is_dir() or self.rec.stat().st_mode & 0o077 or self.rec.stat().st_uid!=os.getuid():
                raise SystemExit('Archive must already exist and be private to the recorder.')
            if self.rec==root or self.live in self.rec.parents or self.rec in self.live.parents or self.rec==self.live:
                raise SystemExit('Use an independent archive directory.')
        self.device=self.rec.stat().st_dev if self.rec.is_dir() else None
        self.enabled=False; self.retention=retention; self.removed={}; self.problem=''
        self.next_scan=0; self.ok=False; self.interrupted=0
        self.lock=threading.RLock(); self.jobs={}; self.states={}; self.cams=[]; self.limit=10; self.minfree=1
        # Published direct streams have their own short lock. Normal reads
        # never need disk access. Writers always take self.lock first.
        self.stream_lock=threading.Lock()
        self.published={}
        self.snapshot_slots=threading.BoundedSemaphore(2)
        self.preview_slots=threading.BoundedSemaphore(2)
        self.previews={}
        self.health=dict(started=int(time.time()),recycled=0,reconnects=0,last_retry=None,
                         last_storage=None,last_problem='',rss=None,peak=None)
        self.retries={}
        self.links={}
        self.link_thread=threading.Thread(target=self.watch_links,daemon=True)
        self.listeners={}
        self.events=None; self.next_sample=0; self.current_problem=""
        self.bytes=0; self.stopflag=threading.Event()
        self.thread=threading.Thread(target=self.run,daemon=True)
    def finish_recordings(self):
        # Close each camera's current file concurrently during a storage
        # switch. Do not send a second interrupt while FFmpeg writes indexes.
        keys=[k for k in self.jobs if k[1]=='record']
        for k in keys:
            p=self.jobs[k]['p']
            if p.poll() is None:
                try: p.send_signal(signal.SIGINT)
                except ProcessLookupError: pass
        for k in keys:
            self.stop(k,signaled=True)
            self.states.pop(k,None)

    def set_segment(self,length):
        with self.lock:
            if length==self.segment: return
            # FFmpeg takes segment_time on startup. Close active clips cleanly
            # and let the supervisor resume recording. Live workers stay up.
            self.finish_recordings()
            self.segment=length

    def select_disk(self,disk):
        with self.lock:
            if self.disk==disk: return
            self.finish_recordings()
            self.disk=disk; self.device=None; self.clip_rates.clear()
            self.rec=self.root/'recordings'
            self.ok=False; self.next_scan=0; self.interrupted=0; self.bytes=0; self.problem=''
            self.states={k:v for k,v in self.states.items() if k[1]!='record'}
            if disk:
                try: self.check_disk()
                except OSError: self.problem='Storage unavailable'

    def check_disk(self):
        if not self.disk: return
        try:
            path,device=archive_store.verify(self.root,self.disk)
        except (archive_store.StorageError,OSError):
            self.device=None
            raise OSError('Recording disk unavailable') from None
        self.rec=path; self.device=device

    def inputs(self,c,quality):
        if self.demo and c.get('sample'):
            w,h=(1280,960) if quality=='main' else (480,360)
            f='testsrc2' if c['sample']==1 else 'smptebars'
            return ['-re','-f','lavfi','-i',f'{f}=size={w}x{h}:rate=15']
        # A single RTSP entry on stdin keeps credentials out of process listings.
        return ['-protocol_whitelist','pipe,tcp,rtp','-f','concat','-safe','0','-i','pipe:0']
    @staticmethod
    def signature(c,kind):
        kind='sub' if kind=='jpeg' else kind.removeprefix('fast-')
        main=c.get('main')
        stream=c.get('sub') or main if kind=='sub' else main
        encode=c.get('record_h264') if kind=='record' else c.get('transcode')
        fps=0 if kind=='record' else c.get(kind+'_fps',0)
        mode=bool(kind=='record' and c.get('detection',{}).get('triggers'))
        return (stream,mode,c.get('sample'),c.get('audio'),encode,fps,c.get('smooth') if kind=='main' else None)
    def setcams(self,cams,limit,minfree,enabled=False,removed=None):
        with self.lock:
            with self.stream_lock: self.published.clear()
            self.enabled=enabled; self.removed=(removed or {}).copy(); self.next_scan=0
            self.cams=[c.copy() for c in cams]; self.limit=limit; self.minfree=minfree
            current={c['id']:c for c in cams}
            for cid in list(self.links):
                if cid not in current or self.links[cid]['endpoint']!=self.endpoint(current[cid]):
                    del self.links[cid]
            for cid in list(self.retries):
                if cid not in current: del self.retries[cid]
            for cid in list(self.rates):
                if cid not in current or self.rates[cid][0]!=self.signature(current[cid],'main'):
                    del self.rates[cid]
            for cid in list(self.previews):
                if cid not in current or self.previews[cid]['key']!=self.preview_key(current[cid]):
                    self.previews.pop(cid)
                    try: self.preview_path(cid).unlink(missing_ok=True)
                    except OSError: pass
            for cid,c in current.items():
                if cid not in self.previews:
                    key=self.preview_key(c)
                    frame=self.load_preview(cid,key)
                    remaining=max(0,frame[0]+3600-time.time()) if frame else 0
                    self.previews[cid]=dict(key=key,lock=threading.Lock(),frame=frame,
                        tag=secrets.token_hex(8),retry=time.monotonic()+remaining)
            for k,j in list(self.jobs.items()):
                c=current.get(k[0]); kind=k[1]
                if not c or (kind=='record' and (not self.enabled or not c.get('record'))) or self.signature(j['cam'],kind)!=self.signature(c,kind):
                    self.stop(k); self.states.pop(k,None)
                else: j['cam']=c.copy()
    def recording_rate(self,c):
        with self.lock:
            sample=self.clip_rates.get(c['id'])
            if sample and c.get('record') and sample[0]==self.signature(c,'record'):
                return sample[1]
        # Fall back to a stream copied unchanged into recordings.
        if c.get('main_fps') or c.get('transcode') or c.get('record_h264') or c.get('sample'):
            return None
        with self.lock:
            cid=c['id']
            job=self.jobs.get((cid,'fast-main'))
            if job:
                sample=job['stream'].rate()
                if sample: self.rates[cid]=(self.signature(c,'main'),*sample)
            saved=self.rates.get(cid)
            if saved and time.monotonic()-saved[1]<3600:
                return saved[2]
            return None

    def event_info(self,c):
        with self.lock:
            worker=self.listeners.get(c['id'])
            if worker: return worker.info()
            status='Checking' if c.get('onvif') else 'ONVIF unavailable'
            if not c.get('detection',{}).get('enabled',False): status='Off'
            return dict(status=status,kinds=[],active=[])

    def sync_listeners(self):
        targets={c['id']:c for c in self.cams if self.events and not self.demo and
                 c.get('onvif') and c.get('detection',{}).get('enabled')}
        for cid,worker in list(self.listeners.items()):
            c=targets.pop(cid,None)
            if not c or any(worker.cam.get(k)!=c.get(k) for k in ('onvif','onvif_user','onvif_password')):
                worker.stop.set()
            elif not worker.stop.is_set():
                with worker.lock: worker.cam=c
            if not worker.thread.is_alive(): del self.listeners[cid]
        for cid,c in targets.items():
            worker=Listener(c,self.events)
            try: worker.thread.start()
            except RuntimeError: continue  # Retry next tick without stopping the recorder.
            self.listeners[cid]=worker

    def roll(self,j,finished=False):
        """Only promote finalized temporary segments. Never discard published clips."""
        directory=j['path']
        self.check_disk()
        cid=j['cam']['id']
        if (directory!=self.rec/cid/'.event-buffer' or directory.parent.is_symlink()
                or directory.is_symlink() or directory.stat().st_dev!=self.device):
            raise OSError('Recording buffer unavailable')
        worker=self.listeners.get(cid)
        cfg=j['cam']['detection']
        pending=sorted(p for p in directory.iterdir() if CLIP.fullmatch(p.name))
        writer=max((p for p in pending if p.name.startswith(j['prefix'])),default=None)
        now=time.time()
        size=0
        for p in pending:
            info=p.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_dev!=self.device: continue
            size+=info.st_size
            if p==writer and not finished: continue
            end=info.st_mtime
            if not finalized(p,end,info.st_size): continue
            seconds=movie_seconds(p,end,info.st_size)
            # Recover conservatively after a crash or loss of event coverage.
            keep=(not seconds or not p.name.startswith(j['prefix']) or not worker
                  or worker.stop.is_set() or worker.keep(end-seconds,end))
            if keep:
                target=directory.parent/p.name
                if target.exists() or target.is_symlink(): raise OSError('Clip name conflict')
                p.rename(target)
            elif finished or now-end>cfg['before']+8:
                # These files have never been exposed to playback or locking.
                p.unlink()
            else: continue
            size-=info.st_size
        j['buffer_size']=size

    def stop(self,k,signaled=False):
        job=self.jobs.get(k)
        self.stop_process(k,signaled)
        if job and job.get('buffered'):
            try: self.roll(job,True)
            except OSError:
                self.next_scan=0
                self.problem='Recording buffer unavailable'

    def stop_process(self,k,signaled=False):
        with self.stream_lock: self.published.pop(k,None)
        if k[1]=='fast-main' and k in self.jobs:
            c=self.jobs[k]['cam']
            if c in self.cams: self.recording_rate(c)
        j=self.jobs.pop(k,None)
        if not j: return
        if j['p'].poll() is not None:
            if k[1] in ('main','sub'): self.clear_live(j['path'])
            return
        try:
            if not signaled and 'stopping' not in j: j['p'].send_signal(signal.SIGINT)
            j['p'].wait(timeout=7 if k[1]=='record' else 3)
        except ProcessLookupError:
            j['p'].wait()
        except subprocess.TimeoutExpired:
            j['p'].kill(); j['p'].wait()
        if k[1] in ('main','sub'): self.clear_live(j['path'])
    @staticmethod
    def clear_live(directory):
        for path in directory.iterdir():
            if re.fullmatch(r'(index\.m3u8|seg-\d+\.ts)(\.tmp)?',path.name):
                path.unlink(missing_ok=True)
    @staticmethod
    def source(c,quality,kind,inp):
        source=None
        if 'pipe:0' in inp:
            url=(c.get('sub') if quality=='sub' else '') or c['main']
            escaped=url.replace("'", "'\\''")
            analysis='' if kind=='record' else 'option analyzeduration 500000\noption probesize 1000000\n'
            source=("ffconcat version 1.0\nfile '"+escaped+"'\noption rtsp_transport tcp\noption timeout 6000000\n"+analysis).encode()
        return source

    @staticmethod
    def preview_key(c):
        return hashlib.sha256(repr((c.get('main'),c.get('sub'),c.get('sample'))).encode()).digest()

    def preview_path(self,cid):
        if not CAMERA.fullmatch(cid): raise ValueError('Invalid camera')
        return self.root/('home-preview-'+cid)

    def load_preview(self,cid,key):
        # Private recorder state, one bounded thumbnail per camera. Neither
        # the camera source fingerprint nor its URL goes to the browser.
        path=self.preview_path(cid)
        try:
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,'rb') as f:
                info=os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                        or info.st_nlink!=1 or info.st_mode & 0o077 or info.st_size>2**20+40):
                    return None
                source=f.read(32)
                captured=int.from_bytes(f.read(8),'big')
                jpeg=f.read(2**20)
            if (source==key and 0<captured<=time.time() and jpeg.startswith(b'\xff\xd8')
                    and jpeg.endswith(b'\xff\xd9')):
                return captured,jpeg
            path.unlink(missing_ok=True)
        except OSError: pass
        return None

    def store_preview(self,cid,item):
        captured,jpeg=item['frame']
        try:
            fd,tmp=tempfile.mkstemp(dir=self.root)
            try:
                with os.fdopen(fd,'wb') as f:
                    f.write(item['key']+captured.to_bytes(8,'big')+jpeg)
                os.replace(tmp,self.preview_path(cid))
            finally: Path(tmp).unlink(missing_ok=True)
        except OSError: pass  # A full system disk must not interrupt live video.

    def preview(self,c,cached=False):
        # Cache reads never wait behind a slow camera capture. Only requests
        # for a new image use the two shared camera slots.
        with self.lock:
            if self.stopflag.is_set() or c not in self.cams: return None
            item=self.previews[c['id']]
            if cached: return item['frame']
        with item['lock']:
            if item['retry']>time.monotonic(): return item['frame']
            if not self.preview_slots.acquire(timeout=2): return item['frame']
            delay=60
            try:
                if self.stopflag.is_set(): return None
                inp=self.inputs(c,'sub')
                cmd=['ffmpeg','-nostdin','-loglevel','error','-filter_threads','1','-threads','1',
                     '-analyzeduration','500000','-probesize','1000000',*inp,'-map','0:v:0','-an',
                     '-frames:v','1','-vf','scale=480:-2','-c:v','mjpeg','-threads','1',
                     '-f','image2pipe','pipe:1']
                run=subprocess.run(cmd,input=self.source(c,'sub','preview',inp),timeout=9,
                    stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                    env={k:os.environ[k] for k in ('HOME','PATH','LANG','LD_LIBRARY_PATH') if k in os.environ})
                jpeg=run.stdout
                if run.returncode==0 and jpeg.startswith(b'\xff\xd8') and jpeg.endswith(b'\xff\xd9') and len(jpeg)<1024**2:
                    with self.lock:
                        if self.previews.get(c['id']) is not item:return None
                        item['frame']=(int(time.time()),jpeg)
                        self.store_preview(c['id'],item)
                        delay=3600
            except (OSError,subprocess.TimeoutExpired): pass
            finally:
                item['retry']=time.monotonic()+delay
                self.preview_slots.release()
            with self.lock:
                return item['frame'] if self.previews.get(c['id']) is item else None

    def spawn(self,c,kind,quality,now):
        k=(c['id'],kind)
        fps=0 if kind=='record' else c.get(quality+'_fps',0)
        inp=self.inputs(c,quality)
        if kind!='record' and 'pipe:0' in inp:
            inp=['-analyzeduration','500000','-probesize','1000000']+inp
        if fps: inp=['-threads','1']+inp
        cmd=['ffmpeg','-hide_banner','-loglevel','error','-nostdin','-y','-filter_threads','1']+inp+['-map','0:v:0']
        if kind=='jpeg': cmd+=['-an']
        elif c.get('audio'): cmd+=['-map','0:a:0?','-c:a','aac','-b:a','96k']
        else: cmd+=['-an']
        encode=bool(c.get('sample') or (kind!='record' and c.get('transcode')) or (kind=='record' and c.get('record_h264')))
        if kind=='jpeg':
            cmd+=['-vf',"fps=4,scale='min(640,iw)':-2",'-threads','1','-c:v','mjpeg','-q:v','5']
        elif fps:
            # Optional live-only conversion. Never duplicate a known slower source.
            rate=f"fps='if(gt(source_fps,0),min(source_fps,{fps}),{fps})'"
            cmd+=['-c:v','libx264','-preset','ultrafast','-threads','1','-tune','zerolatency',
                  '-vf',rate,'-pix_fmt','yuv420p','-g',str(fps),'-crf','25']
        elif encode:
            cmd+=['-c:v','libx264','-threads','2','-preset','veryfast','-tune','zerolatency','-pix_fmt','yuv420p',
                  '-force_key_frames','expr:gte(t,n_forced*2)']
        else: cmd+=['-c:v','copy']
        if kind=='fast-main' and not (fps or encode) and c.get('smooth'):
            # RTSP timestamps on some cameras bunch frames together. Track
            # the frame period slowly and correct phase gently. Start at
            # 40 ms, then follow the camera clock even if its frame rate changes.
            # Only adjust the live packet clock, never the encoded picture.
            clock=("if(eq(N,0),DTS+0*st(0,0.04/TB),PREV_OUTDTS+"
                   "st(0,clip(ld(0)+0.001*(DTS-PREV_OUTDTS-ld(0)),0.01/TB,0.25/TB))"
                   "+0.055*(DTS-PREV_OUTDTS-ld(0)))")
            cmd+=['-bsf:v',f"setts=ts='{clock}'"]
        prefix=''
        if kind=='record':
            self.check_disk()
            d=self.rec/c['id']
            if d.is_symlink(): raise OSError('Unsafe archive path')
            d.mkdir(mode=0o700,exist_ok=True)
            if d.stat().st_dev!=self.device: raise OSError('Archive changed')
            if c.get('detection',{}).get('triggers'):
                d=d/'.event-buffer'
                d.mkdir(mode=0o700,exist_ok=True)
                if d.is_symlink() or d.stat().st_dev!=self.device: raise OSError('Unsafe recording buffer')
            prefix=f'{int(time.time())}-{secrets.token_hex(4)}-'
            cmd+=['-f','segment','-segment_time',str(5 if d.name=='.event-buffer' else self.segment),'-reset_timestamps','1',
                  '-segment_format','mp4','-segment_format_options','movflags=+faststart',prefix+'%06d.mp4']
        elif kind=='jpeg':
            d=None
            cmd+=['-f','image2pipe','-flush_packets','1','pipe:1']
        elif kind.startswith('fast-'):
            d=None
            cmd+=['-f','mp4','-movflags','+frag_keyframe+delay_moov+default_base_moof',
                  '-frag_duration','80000','-flush_packets','1','pipe:1']
        else:
            d=self.live/c['id']/quality
            if d.parent.is_symlink() or d.is_symlink(): raise OSError('Unsafe live path')
            d.mkdir(parents=True,exist_ok=True)
            self.clear_live(d)
            cmd+=['-f','hls','-hls_time','1','-hls_list_size','7','-hls_flags','delete_segments+temp_file+omit_endlist',
                   '-hls_start_number_source','epoch','-hls_segment_filename',str(d/'seg-%d.ts'),str(d/'index.m3u8')]
        # Logs from ffmpeg can include embedded credentials. Never persist them.
        source=self.source(c,quality,kind,inp)
        p=subprocess.Popen(cmd,cwd=d if kind=='record' else None,stdin=subprocess.PIPE if source else subprocess.DEVNULL,stdout=subprocess.PIPE if d is None else subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                           env={k:os.environ[k] for k in ('HOME','PATH','LANG','LD_LIBRARY_PATH') if k in os.environ} | {'TZ':'UTC'},start_new_session=True)
        if source:
            try:
                with p.stdin: p.stdin.write(source)
            except BrokenPipeError:
                p.wait()
                raise
        self.jobs[k]={'p':p,'cam':c.copy(),'last':now,'born':now,'path':d,'prefix':prefix}
        if kind=='record' and d.name=='.event-buffer': self.jobs[k]['buffered']=True
        if d is None:
            stream=self.jobs[k]['stream']=JpegFeed() if kind=='jpeg' else Fragments()
            threading.Thread(target=stream.read,args=(p.stdout,),daemon=True).start()
        self.states[k]={'retry':now+4,'error':''}
        return self.jobs[k]
    def fragments(self,c,q,cursor):
        k=(c['id'],'fast-'+q)
        with self.stream_lock:
            j=self.published.get(k)
            if j and j['cam']==c and not self.stopflag.is_set():
                now=time.monotonic()
                if now-j['stream'].updated<=12 and j['p'].poll() is None:
                    j['last']=now
                    return j['stream'].since(cursor)
        # Cold or unhealthy feeds require serialized lifecycle changes.
        with self.lock:
            if self.stopflag.is_set() or c not in self.cams: return None
            now=time.monotonic()
            j=self.jobs.get(k)
            if j and j['p'].poll() is not None:
                self.stop(k)
                j=None
            if j and ('stopping' in j or now-j['stream'].updated>12):
                self.retire_live(k,now)
                return None
            if not j:
                if now<self.states.get(k,{}).get('retry',0): return None
                j=self.spawn(c,k[1],q,now)
            j['last']=now
            with self.stream_lock: self.published[k]=j
            return j['stream'].since(cursor)

    def jpeg(self,c):
        k=c['id'],'jpeg'
        with self.lock:
            if self.stopflag.is_set() or c not in self.cams: return None
            now=time.monotonic()
            j=self.jobs.get(k)
            if j and j['p'].poll() is not None:
                self.stop(k)
                j=None
            if j and ('stopping' in j or now-j['stream'].updated>12):
                self.retire_live(k,now)
                return None
            if not j:
                if now<self.states.get(k,{}).get('retry',0): return None
                j=self.spawn(c,'jpeg','sub',now)
            j['last']=now
            if now-j['stream'].updated<3: return j['stream'].frame

    def keep_live(self,c,q):
        with self.lock:
            if self.stopflag.is_set() or c not in self.cams: return False
            k=(c['id'],q); now=time.monotonic()
            j=self.jobs.get(k)
            if j and j['p'].poll() is not None:
                self.stop(k)
                j=None
            if j and 'stopping' in j:
                self.retire_live(k,now)
                return False
            if j and now-j['born']>18:
                file=j['path']/'index.m3u8'
                if not file.exists() or time.time()-file.stat().st_mtime>18:
                    self.retire_live(k,now)
                    return False
            if j: j['last']=now; return True
            if now>=self.states.get(k,{}).get('retry',0):
                self.spawn(c,q,q,now)
                return True
            return False
    def status(self,c):
        with self.lock:
            k=(c['id'],'record'); j=self.jobs.get(k)
            if not self.enabled:
                for quality in ('main','sub'):
                    job=self.jobs.get((c['id'],quality))
                    if job and job['p'].poll() is not None: return 'Reconnecting'
                return 'Live only'
            if not c['record']: return 'Off'
            if not due(c): return 'Scheduled'
            if not self.thread.is_alive(): return 'Recorder stopped'
            if self.problem: return self.problem
            if self.states.get(k,{}).get('error'): return self.states[k]['error']
            if j and j['p'].poll() is None:
                try: latest=self.last_write(j)
                except OSError: return 'Storage unavailable'
                if latest and time.time()-latest<45: return 'Recording'
                return 'No recent video' if time.monotonic()-j['born']>45 else 'Connecting'
            return 'Reconnecting'
    @staticmethod
    def last_write(j):
        # Recent writes on a known segment avoid a full directory scan per poll.
        def written(path):
            try: info=path.lstat()
            except FileNotFoundError: return 0
            return info.st_mtime if stat.S_ISREG(info.st_mode) and info.st_size>48 else 0
        if j.get('recent'):
            recent=j['recent']
            stamp=written(recent)
            if stamp and time.time()-stamp<12: return stamp
            # Normal rotation advances one sequence number. A missed
            # rotation or stale candidate falls back to the full lookup.
            if CLIP.fullmatch(recent.name):
                successor=recent.with_name(j['prefix']+f'{int(recent.stem[-6:])+1:06d}.mp4')
                stamp=written(successor)
                if stamp and time.time()-stamp<12:
                    j['recent']=successor
                    return stamp
        paths=sorted(j['path'].glob(j['prefix']+'*.mp4'),reverse=True)
        for path in paths[:2]:
            stamp=written(path)
            if stamp:
                j['recent']=path
                return stamp
        return 0
    def sample_health(self,now):
        if self.problem and self.current_problem!=self.problem:
            self.health.update(last_storage=int(time.time()),last_problem=self.problem)
        self.current_problem=self.problem
        if now<self.next_sample: return
        self.next_sample=now+60
        # Optional Linux RSS sample. A worker may exit during the read.
        try:
            pages=0
            for pid in [os.getpid()]+[j['p'].pid for j in self.jobs.values()]:
                pages+=int(Path(f'/proc/{pid}/statm').read_text().split()[1])
            rss=round(pages*os.sysconf('SC_PAGE_SIZE')/2**20)
            self.health.update(rss=rss,peak=max(self.health['peak'] or 0,rss))
        except (OSError,IndexError,ValueError): pass

    def safe_clip(self,p):
        return (p.parent.parent==self.rec and CAMERA.fullmatch(p.parent.name)
                and CLIP.fullmatch(p.name) and not p.parent.is_symlink()
                and stat.S_ISREG(p.lstat().st_mode))
    def safe_photo(self,p):
        if (p.parent.parent!=self.rec or not CAMERA.fullmatch(p.parent.name)
                or not PHOTO.fullmatch(p.name) or p.parent.is_symlink()):
            return False
        return self.private_photo(p.lstat())

    def private_photo(self,info):
        return (stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_dev==self.device
                and info.st_uid==os.getuid() and not info.st_mode & 0o077)

    def photo(self,cid,name):
        self.check_disk()
        p=self.rec/cid/name
        if not self.enabled or self.rec.is_symlink() or not self.safe_photo(p):
            raise FileNotFoundError()
        return p

    def save_photo(self,cid,image):
        # Called with the media lock. Never recycle clips to satisfy a snapshot.
        if not self.enabled or not CAMERA.fullmatch(cid):
            raise archive_store.StorageError('Set up recording storage first.')
        used=sum(size for _,size,_ in self.files())
        if self.device is None: raise OSError('Storage unavailable')
        if used+len(image)>=self.limit*archive_store.GIB:
            raise archive_store.StorageError('Snapshot would reach the storage limit.')
        if shutil.disk_usage(self.rec).free-len(image)<=self.minfree*archive_store.GIB:
            raise archive_store.StorageError('Snapshot would use reserved space.')
        # Hold the selected volume and private camera directory until publication.
        flags=os.O_DIRECTORY|os.O_NOFOLLOW
        root=os.open(self.rec,flags)
        try:
            if os.fstat(root).st_dev!=self.device: raise OSError('Archive changed')
            try: os.mkdir(cid,0o700,dir_fd=root)
            except FileExistsError: pass
            folder=os.open(cid,flags,dir_fd=root)
        finally: os.close(root)
        try:
            info=os.fstat(folder)
            if info.st_dev!=self.device or info.st_uid!=os.getuid() or info.st_mode & 0o077:
                raise OSError('Unsafe archive directory')
            name=f'{int(time.time())}-{secrets.token_hex(8)}.jpg'
            tmp='.'+name+'.tmp'
            fd=os.open(tmp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600,dir_fd=folder)
            try:
                with os.fdopen(fd,'wb') as out:
                    out.write(image)
                    out.flush()
                    os.fsync(out.fileno())
                os.link(tmp,name,src_dir_fd=folder,dst_dir_fd=folder)
            finally: os.unlink(tmp,dir_fd=folder)
            os.fsync(folder)
            self.bytes=used+len(image)
            return name
        finally: os.close(folder)

    def timeline_versions(self,include,start,end):
        """Cheap change tokens for browser polls only. Caller holds the media lock.
        Sample before scanning so a rotation during the scan invalidates the
        token on the next poll. No token is used for media access or deletion.
        """
        self.check_disk()
        versions={}
        if self.device is None: return versions
        if self.rec.is_symlink() or self.rec.stat().st_dev!=self.device:
            raise OSError('Archive unavailable')
        for directory in self.rec.iterdir():
            cid=directory.name
            if not CAMERA.fullmatch(cid) or not include(cid): continue
            try: info=directory.lstat()
            except FileNotFoundError: continue
            if not stat.S_ISDIR(info.st_mode): continue
            job=self.jobs.get((cid,'record'))
            writer=job['prefix'] if job and job['p'].poll() is None else ''
            # A stopped writer can finalize the last clip without creating
            # another. Bound reuse even on mounts with coarse timestamps.
            epoch=(int(time.monotonic())+int(cid[:4],16))//90
            key=(cid,start,end,info.st_dev,info.st_ino,info.st_mtime_ns,
                 info.st_ctime_ns,writer,epoch,self.disk and self.disk['id'])
            versions[cid]=hashlib.blake2s(repr(key).encode(),digest_size=12).hexdigest()
        return versions

    def scan_entries(self,include,photos,after,window):
        """Scan only requested cameras and file types. No stale directory cache."""
        self.check_disk()
        if self.device is None: return
        if self.rec.is_symlink() or self.rec.stat().st_dev!=self.device:
            raise OSError('Archive unavailable')
        for directory in self.rec.iterdir():
            if not CAMERA.fullmatch(directory.name) or (include and not include(directory.name)): continue
            if directory.is_symlink() or not directory.is_dir(): continue
            # Pin the directory without following links. Read metadata once
            # per matching entry, even for a multi-day recording archive.
            fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                with os.scandir(fd) as entries:
                    for entry in entries:
                        name=entry.name
                        photo=name.endswith('.jpg')
                        if photos is not None and photo!=photos: continue
                        if not (PHOTO if photo else CLIP).fullmatch(name): continue
                        try: info=entry.stat(follow_symlinks=False)
                        except FileNotFoundError: continue
                        if after is not None and info.st_mtime<=after: continue
                        # Lists use file times, unlike timelines where a long clip can cross the end.
                        if window is not None and not window[0]<=info.st_mtime<window[1]: continue
                        if not stat.S_ISREG(info.st_mode) or (photo and not self.private_photo(info)): continue
                        yield directory,name,info
            finally: os.close(fd)

    def files(self,*,include=None,photos=None,after=None,window=None):
        files=[(info.st_mtime,info.st_size,directory/name)
               for directory,name,info in self.scan_entries(include,photos,after,window)]
        files.sort()
        return files

    def active(self,clip=None,*,include=None):
        """Only the matching running segmenter can be writing a requested clip."""
        out=set()
        for (cid,kind),j in self.jobs.items():
            if kind!='record': continue
            if include and not include(cid): continue
            if clip is not None and (cid!=clip.parent.name or not clip.name.startswith(j['prefix'])): continue
            if j['p'].poll() is not None: continue
            # For a range request, a later write in this session proves the
            # requested segment has rotated. Full retention scans never use it.
            recent=j.get('recent')
            if (clip is not None and recent and recent.name>clip.name
                    and recent.name.startswith(j['prefix']) and recent.is_file()
                    and not recent.is_symlink()): continue
            # The segment number is zero-padded. Only the greatest name is
            # needed, not a sorted list of Path objects for the entire session.
            with os.scandir(j['path']) as entries:
                latest=max((e.name for e in entries if e.name.startswith(j['prefix'])
                            and CLIP.fullmatch(e.name)),default=None)
            if latest: out.add(j['path']/latest)
        return out
    @staticmethod
    def lock_path(clip):
        return clip.with_name('.'+clip.name+'.lock')

    @staticmethod
    def protected(clip):
        try: Media.lock_path(clip).lstat()
        except FileNotFoundError: return False
        return True  # Unknown or damaged marker also prevents recycling.

    def protect(self,cid,filename,locked):
        with self.lock:
            self.check_disk()
            if not self.enabled or not CAMERA.fullmatch(cid) or not CLIP.fullmatch(filename):
                raise FileNotFoundError()
            clip=self.rec/cid/filename
            if self.rec.is_symlink() or not self.safe_clip(clip) or clip in self.active(clip):
                raise FileNotFoundError()
            info=clip.lstat()
            if (info.st_dev!=self.device or info.st_nlink!=1 or info.st_uid!=os.getuid()
                    or not finalized(clip,info.st_mtime,info.st_size)):
                raise FileNotFoundError()
            marker=self.lock_path(clip)
            tag=b'Couch Pups NVR protected clip v1\n'
            if not self.protected(clip):
                if not locked: return
                fd=os.open(marker,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
                with os.fdopen(fd,'wb') as stream:
                    stream.write(tag)
                    stream.flush()
                    os.fsync(fd)
            else:
                meta=marker.lstat()
                if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink!=1 or meta.st_uid!=os.getuid()
                        or meta.st_size!=len(tag) or marker.read_bytes()!=tag):
                    raise OSError('Unexpected protection marker')
                if locked: return
                marker.unlink()
                self.next_scan=0
            folder=os.open(clip.parent,os.O_DIRECTORY|os.O_NOFOLLOW)
            try: os.fsync(folder)
            finally: os.close(folder)

    def protected_clips(self):
        with self.lock:
            self.check_disk()
            if not self.enabled or self.rec.is_symlink() or self.rec.stat().st_dev!=self.device:
                raise OSError('Archive unavailable')
            items=[]
            for directory in self.rec.iterdir():
                if not CAMERA.fullmatch(directory.name) or directory.is_symlink() or not directory.is_dir(): continue
                for marker in directory.glob('.*.mp4.lock'):
                    filename=marker.name[1:-5]
                    if not CLIP.fullmatch(filename): continue
                    clip=directory/filename
                    try:
                        if not self.safe_clip(clip): continue
                        info=clip.lstat()
                    except FileNotFoundError: continue
                    length=movie_seconds(clip,info.st_mtime,info.st_size)
                    if length:
                        items.append(dict(camera=directory.name,clip=filename,start=info.st_mtime-length,duration=length))
            return sorted(items,key=lambda r:r['start'],reverse=True)

    def prune(self,files=None):
        scanned=files is None
        if scanned: files=self.files()
        active=self.active(); total=sum(s for _,s,_ in files)
        total+=sum(j.get('buffer_size',0) for j in self.jobs.values())
        cutoff={cid:time.time()-int(c['days'])*86400 for cid,c in self.removed.items()}
        cutoff.update({c['id']:time.time()-c['days']*86400 for c in self.cams})
        free=shutil.disk_usage(self.rec).free
        reserve=int(self.minfree*1024**3); cap=int(self.limit*1024**3)
        self.interrupted=0
        # Managed loop mode recycles only under space pressure, with cameras
        # selected. The installer-managed age policy is independent.
        loop=self.loop and self.disk is not None and any(due(c) for c in self.cams)
        for mt,size,p in files:
            if p in active or not p.name.endswith('.mp4'): continue
            if not scanned and not self.safe_clip(p): continue
            if not finalized(p,mt,size):
                # A writer may have finished between inventory and the
                # active-file check. Never recycle a file on that pass.
                try: current=p.lstat()
                except FileNotFoundError: continue
                if ((current.st_mtime,current.st_size)!=(mt,size)
                        and finalized(p,current.st_mtime,current.st_size)): continue
                self.interrupted+=1
                continue
            if not self.enabled or p.parent.name not in cutoff: continue
            pressure=total>=cap or free<reserve
            expired=self.retention and mt<cutoff[p.parent.name]
            if not expired and not (pressure and (self.retention or loop)): continue
            self.check_disk()
            if not self.safe_clip(p): continue
            info=p.lstat()
            if info.st_dev!=self.device or info.st_nlink!=1 or info.st_size!=size: continue
            if scanned and info.st_mtime!=mt: continue
            if self.protected(p): continue
            p.unlink(); total-=size
            self.health["recycled"]+=1
            free=shutil.disk_usage(self.rec).free
        if scanned:
            # Reuse the retention inventory. No extra directory scans, stream
            # connections or probes when an admin opens storage settings.
            self.sample_clip_rates(files,active)
        self.bytes=total
        self.problem='Low disk space' if free<reserve else 'Storage limit' if total>=cap else ''
        return not self.problem
    def sample_clip_rates(self,files,active):
        now=time.time()
        pending={c['id']:c for c in self.cams if c.get('record')}
        samples={}
        for mt,size,path in reversed(files):
            if not pending or now-mt>max(self.segment*5,600): break
            cid=path.parent.name
            if cid not in pending or path in active or path.suffix!='.mp4': continue
            if not finalized(path,mt,size): continue
            seconds,_=movie_info(path,mt,size)
            if seconds<max(2,self.segment*.5): continue
            rows=samples.setdefault(cid,[])
            rows.append((size,seconds))
            if len(rows)>=3: pending.pop(cid)
        self.clip_rates={c['id']:(self.signature(c,'record'),round(sum(x for x,_ in rows)/sum(t for _,t in rows)))
                         for c in self.cams if (rows:=samples.get(c['id']))}

    def retire_live(self,k,now,idle=False):
        # Under the media lock, signal idle workers together and poll for exit
        # later. Waiting here stalls the new monitor behind the old one. Keep
        # ownership until exit so no two workers write the same HLS directory.
        if k[1]=='record': raise ValueError('Only live workers can retire')
        j=self.jobs[k]
        with self.stream_lock:
            # A viewer may have returned since tick checked last use.
            if idle and 'stopping' not in j and now-j['last']<=22:return
            self.published.pop(k,None)
        proc=j['p']
        if proc.poll() is not None:
            self.stop(k)
            return
        try:
            if 'stopping' not in j:
                j['stopping']=now
                proc.send_signal(signal.SIGINT)
            elif now-j['stopping']>=3:
                proc.kill()
        except ProcessLookupError: pass

    def tick(self,now):
        for k,j in list(self.jobs.items()):
            if k[1]!='record' and ('stopping' in j or now-j['last']>22):
                self.retire_live(k,now,idle=True)
        if not self.enabled: return
        self.check_disk()
        for job in self.jobs.values():
            if job.get('buffered'): self.roll(job)
        if self.rec.is_symlink() or self.rec.stat().st_dev!=self.device:
            raise OSError('Archive changed')
        if now>=self.next_scan or shutil.disk_usage(self.rec).free<self.minfree*1024**3:
            self.ok=self.prune()
            self.next_scan=now+12
        for c in self.cams:
            k=(c['id'],'record'); j=self.jobs.get(k)
            if not due(c):
                if j: self.stop(k)
                self.states.pop(k,None)
                continue
            if not self.ok:
                self.stop(k); continue
            timeout=max(35,self.segment*2)
            stalled=False
            if j and j['p'].poll() is None and now-j['born']>timeout:
                if time.time()-self.last_write(j)>=timeout:
                    stalled=True
                    self.stop(k)
            if j and not stalled and j['p'].poll() is None:
                if j.get('buffered'): j['cam']=c.copy()
                continue
            if now<self.states.get(k,{}).get('retry',0): continue
            if j:
                self.health['reconnects']+=1
                self.health['last_retry']=int(time.time())
                # Only fixed descriptions leave the worker. FFmpeg diagnostics
                # can contain camera credentials, so stderr stays discarded.
                reason='Writes stalled' if stalled else 'Recorder worker exited'
                count=self.retries.get(c['id'],{}).get('count',0)
                self.retries[c['id']]=dict(count=count+1,at=self.health['last_retry'],reason=reason)
                if k in self.jobs: self.stop(k)
            try: self.spawn(c,'record','main',now)
            except OSError: self.states[k]={'retry':now+8,'error':'Cannot start recorder'}
    @staticmethod
    def endpoint(c):
        # Only the configured RTSP server. Camera URLs are validated IPv4 literals.
        url=urllib.parse.urlsplit(c.get('main',''))
        return (url.hostname,url.port or 554) if url.hostname else None

    def connectivity(self,c):
        with self.lock:
            if self.demo: return 'Connected'
            link=self.links.get(c['id'])
            if not link or time.monotonic()-link['at']>90: return 'Checking'
            if link['misses']>=3: return 'Disconnected'
            if link['misses']: return 'Checking'
            return 'Connected'

    def check_link(self,c,now):
        cid=c['id']
        target=self.endpoint(c)
        if not target: return
        with self.lock:
            if c not in self.cams: return
            link=self.links.get(cid,{})
            if link.get('next',0)>now: return
            recording=self.enabled and due(c) and self.status(c)=='Recording'
        # Keep all network I/O off the media loop and out of the camera lock.
        # Checking an idle camera needs no credentials or video session.
        try:
            if not recording:
                with socket.create_connection(target,timeout=1): pass
            misses=0
        except OSError:
            misses=min(3,link.get('misses',0)+1)
        with self.lock:
            if c in self.cams:
                self.links[cid]=dict(endpoint=target,at=now,misses=misses,
                                     next=now+(10 if misses in (1,2) else 30))

    def watch_links(self):
        while not self.stopflag.is_set():
            with self.lock: cameras=self.cams.copy()
            for c in cameras:
                if self.stopflag.is_set(): return
                self.check_link(c,time.monotonic())
            self.stopflag.wait(2)

    def check_alerts(self):
        issues={}
        for c in self.cams:
            # Active recording failures already have a timeline incident.
            if self.enabled and due(c) and not self.problem: continue
            if self.connectivity(c)=='Disconnected':
                issues['offline/'+c['id']]=c['name']+' · Camera disconnected'
        if self.enabled:
            if self.problem:
                issues['storage/'+self.problem]='Recording paused · '+self.problem
            elif not (self.loop or self.retention) and self.device is not None:
                try:
                    free=shutil.disk_usage(self.rec).free
                    if self.bytes>=.9*self.limit*1024**3 or free-self.minfree*1024**3<1024**3:
                        issues['capacity']='Low recording space · Check the cap and free-space reserve'
                except OSError:
                    issues['storage/read']='Cannot check recording storage'
            if self.interrupted:
                issues['interrupted']='Incomplete recording files · Check storage'
            for c in self.cams:
                if not due(c): continue
                if c.get('detection',{}).get('triggers'):
                    info=self.event_info(c)
                    if info['status']!='Listening' or not set(c['detection']['triggers'])<=set(info['kinds']):
                        issues['camera/events/'+c['id']]=c['name']+' · Event feed unavailable. Keeping continuous footage.'
                if not self.problem and self.status(c)!='Recording':
                    retry=self.retries.get(c['id'])
                    detail=retry['reason'] if retry and time.time()-retry['at']<30 else 'No recent recording'
                    issues['camera/'+c['id']]=c['name']+' · '+detail
        return issues

    def run(self):
        while not self.stopflag.is_set():
            with self.lock:
                self.sync_listeners()
                try: self.tick(time.monotonic())
                except OSError:
                    self.ok=False; self.next_scan=0; self.problem='Storage unavailable'
                    for k in list(self.jobs):
                        if k[1]=='record': self.stop(k)
                self.sample_health(time.monotonic())
                if self.events: issues=self.check_alerts()
            if self.events: self.events.observe(issues,int(time.time()))
            self.stopflag.wait(3)
    def close(self):
        self.stopflag.set()
        if self.link_thread.is_alive(): self.link_thread.join()
        if self.thread.is_alive(): self.thread.join()
        with self.lock:
            for j in self.jobs.values():
                if 'stopping' not in j and j['p'].poll() is None:
                    try: j['p'].send_signal(signal.SIGINT)
                    except ProcessLookupError: pass
            # FFmpeg treats a second interrupt as an abort, including while
            # moving the MP4 index. Wait for the first request to finish.
            for k in list(self.jobs): self.stop(k,signaled=True)
            for worker in self.listeners.values(): worker.stop.set()
        deadline=time.monotonic()+6
        for worker in self.listeners.values(): worker.thread.join(max(0,deadline-time.monotonic()))
