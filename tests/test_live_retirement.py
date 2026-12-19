"""Live worker lifecycle checks without cameras or background FFmpeg processes."""
from pathlib import Path
import signal, threading, time
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from media import Media


class LiveRetirement(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.media=Media(Path(tmp.name),True,60)
        self.cam={'id':'a'*16}
        self.media.cams=[self.cam]

    def worker(self,kind,last=0):
        proc=Mock()
        proc.poll.return_value=None
        stream=Mock(updated=last)
        stream.rate.return_value=None
        path=self.media.root/kind
        path.mkdir()
        self.media.jobs[self.cam['id'],kind]=dict(cam=self.cam,p=proc,born=0,last=last,
                                                path=path,stream=stream)
        return proc

    def test_storage_switch_signals_each_writer_before_waiting(self):
        first=self.worker('record')
        second=Mock()
        second.poll.return_value=None
        self.media.jobs['b'*16,'record']=dict(p=second)
        live=self.worker('fast-main')
        first.wait.side_effect=lambda **kw:second.send_signal.assert_called_once_with(signal.SIGINT)
        self.media.finish_recordings()
        for p in (first,second):
            p.send_signal.assert_called_once_with(signal.SIGINT)
            p.wait.assert_called_once()
        live.send_signal.assert_not_called()

    def test_warm_stream_skips_archive_lock_and_expires(self):
        m=self.media
        proc=self.worker('fast-main',time.monotonic())
        key=(self.cam['id'],'fast-main')
        stream=m.jobs[key]['stream']
        stream.since.return_value='frame'
        self.assertEqual(m.fragments(self.cam,'main',1),'frame')
        ready=threading.Event()
        def read():
            if m.fragments(self.cam,'main',2)=='frame':ready.set()
        with m.lock:
            reader=threading.Thread(target=read)
            reader.start()
            self.assertTrue(ready.wait(1))
        reader.join()
        m.retire_live(key,time.monotonic(),idle=True)
        proc.send_signal.assert_not_called()
        m.retire_live(key,time.monotonic())
        self.assertIsNone(m.fragments(self.cam,'main',3))
        self.assertNotIn(key,m.published)
        self.assertEqual(stream.since.call_count,2)

    def test_published_stream_cannot_outlive_removal(self):
        m=self.media
        proc=self.worker('fast-main',time.monotonic())
        m.fragments(self.cam,'main',0)
        proc.poll.return_value=0
        m.setcams([],1,1)
        self.assertFalse(m.published)
        self.assertIsNone(m.fragments(self.cam,'main',1))

    def test_idle_batch_never_waits_under_lock_or_stops_recording(self):
        jobs=[self.worker(kind) for kind in ('main','fast-main','sub','fast-sub')]
        recorder=self.worker('record')
        self.media.tick(23)
        self.media.tick(24)
        recorder.send_signal.assert_not_called()
        for proc in jobs:
            proc.send_signal.assert_called_once_with(signal.SIGINT)
            proc.wait.assert_not_called()
        jobs[0].poll.return_value=0
        self.media.tick(26)
        jobs[0].kill.assert_not_called()
        for proc in jobs[1:]:
            proc.kill.assert_called_once()
            proc.wait.assert_not_called()
            proc.poll.return_value=0
        self.media.tick(29)
        self.assertEqual(list(self.media.jobs),[(self.cam['id'],'record')])
        recorder.kill.assert_not_called()

    def test_return_to_monitor_during_shutdown(self):
        fast=self.worker('fast-main')
        hls=self.worker('main')
        self.media.tick(23)
        with patch('media.time.monotonic',return_value=24),patch.object(self.media,'spawn') as spawn:
            self.assertIsNone(self.media.fragments(self.cam,'main',0))
            self.assertFalse(self.media.keep_live(self.cam,'main'))
            spawn.assert_not_called()
            fast.poll.return_value=hls.poll.return_value=0
            stream=Mock()
            stream.since.return_value='new stream'
            spawn.return_value={'stream':stream}
            self.assertEqual(self.media.fragments(self.cam,'main',0),'new stream')
            self.assertTrue(self.media.keep_live(self.cam,'main'))
            self.assertEqual(spawn.call_count,2)

    def test_stalled_stream_and_final_shutdown_signal_once(self):
        fast=self.worker('fast-main')
        with patch('media.time.monotonic',return_value=15):
            self.assertIsNone(self.media.fragments(self.cam,'main',0))
        fast.wait.assert_not_called()
        self.media.close()
        fast.send_signal.assert_called_once_with(signal.SIGINT)
        fast.wait.assert_called_once()
