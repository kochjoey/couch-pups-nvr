"""On-demand MP4 excerpts from authorized, finalized local recordings."""
import contextlib
import datetime
import os
from pathlib import Path
import re
import secrets
import selectors
import shutil
import stat
import subprocess
import tempfile
import threading
import time

from archive_store import GIB
from media import movie_seconds, timeline, playback_info


class ExportError(Exception):
    pass


def select_clips(rows, start, end):
    """Keep wall time intact. Never join footage across a missing interval."""
    clips = []
    cursor = start
    for name, begin, length in rows:
        stop = begin + length
        if stop <= cursor or begin >= end:
            continue
        if begin > cursor + .002:
            break
        if clips and begin < cursor - .002:
            raise ExportError('Overlapping clips. Select a range on one side of the overlap.')
        clips.append((name, begin, length))
        cursor = stop
        if cursor >= end - .002:
            if len(clips) > 512:
                raise ExportError('Select a shorter range of up to 512 clips.')
            return clips
    raise ExportError('This range includes missing or unfinished footage. Choose a continuous blue section.')


def prepare_inputs(state, camera, day, start, end, stack, check_space):
    m = state.media
    with m.lock:
        if not m.enabled:
            raise ExportError('Recording storage is unavailable.')
        files = m.files(include=lambda cid: cid == camera, photos=False)
        active = m.active()
        device, root = m.device, m.rec
    # Use exactly the same segment alignment as the displayed local day.
    tracks = timeline(files, active, lambda cid: cid == camera, day, day+27*3600)
    clips = select_clips(tracks.get(camera, []), start, end)
    info = {p.name:(mt,size) for mt,size,p in files if p.parent.name == camera}
    # Pin read-only descriptors for the chosen files across loop recycling.
    # No user-supplied paths or camera names ever reach the concat manifest.
    directory = os.open(root / camera, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stack.callback(os.close, directory)
    lines = ['ffconcat version 1.0']
    inputs = []
    for name, begin, seconds in clips:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        stack.callback(os.close, fd)
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_dev != device or st.st_nlink != 1
                or (st.st_mtime, st.st_size) != info[name]):
            raise ExportError('Footage changed. Refresh the timeline and try again.')
        _, _, patches = playback_info(root / camera / name, st.st_mtime, st.st_size)
        if patches:
            # FFmpeg needs a seekable corrected input. Keep the archive read-only.
            check_space(st.st_size)
            corrected = stack.enter_context(tempfile.TemporaryFile(dir=state.root))
            with os.fdopen(os.dup(fd), 'rb') as original:
                shutil.copyfileobj(original, corrected, 1024*1024)
            if corrected.tell() != st.st_size:
                raise ExportError('Footage changed. Refresh the timeline and try again.')
            for offset, value in patches:
                corrected.seek(offset)
                corrected.write(value)
            corrected.seek(0)
            fd = corrected.fileno()
        lines.extend([f'file file:/proc/self/fd/{fd}', f'duration {seconds:.3f}'])
        inputs.append(fd)
    return inputs, ('\n'.join(lines)+'\n').encode(), start-clips[0][1]


class Export:
    def __init__(self, owner, camera, day, start, end):
        if not 0 < day <= start < end <= day + 27*3600:
            raise ExportError('Choose a start and end on the recording day.')
        self.owner, self.camera = owner, camera
        self.day, self.start, self.end = day, start, end
        self.token = secrets.token_hex(16)
        self.progress = 0
        self.error = ''
        self.output = None
        self.cancel = threading.Event()
        self.touched = time.monotonic()

    def status(self):
        return dict(id=self.token, progress=self.progress, error=self.error, ready=self.output is not None)

    def render(self, state, output):
        with contextlib.ExitStack() as stack:
            reserve = 2*GIB
            if state.root.stat().st_dev == state.media.device:
                reserve = max(reserve, state.minfree*GIB)
            def check_space(extra=0):
                if shutil.disk_usage(state.root).free < reserve + extra + 128*1024**2:
                    raise ExportError('Not enough temporary space. Select a shorter range.')
            fds, manifest, offset = prepare_inputs(state, self.camera, self.day, self.start, self.end, stack, check_space)
            # A seekable manifest with explicit durations lets FFmpeg seek to
            # just before the chosen frame even on a long first segment.
            source = stack.enter_context(tempfile.TemporaryFile(dir=state.root))
            source.write(manifest)
            source.seek(0)
            target = Path('/proc/self/fd') / str(output.fileno())
            seconds = self.end-self.start
            check_space()
            cmd = ['nice','-n','10','ffmpeg','-v','error','-nostdin','-y','-xerror',
                   '-progress','pipe:1','-nostats','-protocol_whitelist','file',
                   '-threads','2','-filter_threads','1','-f','concat','-safe','0',
                   '-ss',f'{max(0,offset):.3f}','-i',f'/proc/self/fd/{source.fileno()}',
                   '-t',str(seconds),'-map','0:v:0','-map','0:a:0?','-map_metadata','-1',
                   '-c:v','libx264','-preset','veryfast','-crf','19','-threads','2',
                   '-pix_fmt','yuv420p','-fps_mode','vfr',
                   # Camera audio packets can overlap the next file's first
                   # packet. Trim overlaps and fill silence at the join.
                   '-af','aresample=async=1:min_hard_comp=0.01:first_pts=0',
                   '-c:a','aac','-b:a','128k',
                   '-f','mp4',str(target)]
            with subprocess.Popen(cmd, pass_fds=(*fds,source.fileno(),output.fileno()),
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  stdin=subprocess.DEVNULL) as process:
                try:
                    with selectors.DefaultSelector() as events:
                        events.register(process.stdout, selectors.EVENT_READ)
                        while process.poll() is None:
                            if self.cancel.is_set() or time.monotonic()-self.touched > 90:
                                raise ExportError('Export canceled.')
                            check_space()
                            if events.select(.5):
                                data = os.read(process.stdout.fileno(),8192)
                                for value in re.findall(rb'out_time_us=(\d+)',data):
                                    self.progress = min(99, int(value)//(10000*seconds))
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.wait()
            st = os.fstat(output.fileno())
            actual = movie_seconds(target, st.st_mtime, st.st_size)
            if process.returncode or not actual or abs(actual-seconds) > .25:
                raise ExportError('Could not trim this footage. Try a shorter range with the same video and audio settings.')


class Exports:
    """One background encoder, anonymous temporary output and bounded lifetime."""
    def __init__(self):
        self.lock = threading.Lock()
        self.jobs = {}
        self.worker = None

    def start(self, state, owner, camera, day, start, end):
        with self.lock:
            if self.worker and self.worker.is_alive():
                raise ExportError('Another export is running. Try again when it finishes.')
            if len(self.jobs) >= 4:
                raise ExportError('Finish an existing download or try again in a few minutes.')
            job = Export(owner,camera,day,start,end)
            self.jobs[job.token] = job
            self.worker = threading.Thread(target=self.run,args=(state,job),daemon=True)
            self.worker.start()
            return job.status()

    def run(self, state, job):
        output = None
        try:
            output = tempfile.TemporaryFile(dir=state.root)
            job.render(state,output)
            with self.lock:
                if not job.cancel.is_set():
                    job.output, output = output, None
                    job.progress = 100
        except ExportError as exc:
            job.error = str(exc)
        except Exception:
            job.error = 'Unable to prepare this video. Check storage and refresh the timeline.'
        finally:
            if output: output.close()
            timer = threading.Timer(300, self.remove, args=(job.token,))
            timer.daemon = True
            timer.start()

    def remove(self, token):
        with self.lock:
            job = self.jobs.pop(token,None)
            if job:
                job.cancel.set()
                if job.output: job.output.close()

    def lookup(self, token, owner, camera, download=False):
        with self.lock:
            job = self.jobs.get(token)
            if not job or job.owner != owner or job.camera != camera:
                raise FileNotFoundError()
            job.touched = time.monotonic()
            if not download: return job.status()
            if not job.output: raise ExportError('Export is not ready.')
            stamp = datetime.datetime.fromtimestamp(job.start,datetime.timezone.utc).strftime('%Y%m%d-%H%M%SZ')
            name = f'camera-{camera[:8]}-{stamp}-{job.end-job.start}s.mp4'
            # Separate open file descriptions support parallel browser ranges.
            return open(f'/proc/self/fd/{job.output.fileno()}','rb'), name

    def close(self):
        for token in list(self.jobs): self.remove(token)
        if self.worker: self.worker.join(timeout=2)
