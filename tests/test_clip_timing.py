"""Tiny MP4 header fixtures for read-only playback timing corrections."""
from pathlib import Path
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clip_timing import patch_range
from media import playback_info, raw_movie_info, timeline
from video_export import select_clips, ExportError


def words(*values):
    return struct.pack('>' + 'I'*len(values), *values)


def box(tag, data):
    return words(len(data)+8) + tag + data


def fixture(fps=20, collapse=True, audio=False, mismatch=False, variable=False, reordered=False):
    # Ten seconds with a two-second run of squeezed packets in the middle.
    def track(kind, rate, compressed):
        scale = 120000
        step = scale // rate
        last = step*2 if variable else step
        runs = [(4*rate, step), (2*rate, 1 if compressed else step), (4*rate, last)]
        ticks = sum(n*d for n,d in runs)
        duration = round(ticks*1000/scale)
        stts = box(b'stts', words(0, len(runs)) + b''.join(words(*r) for r in runs))
        stsz = box(b'stsz', words(0, 1, 10*rate))
        ctts = box(b'ctts', words(0, 0)) if reordered else b''
        mdhd = box(b'mdhd', words(0,0,0,scale,ticks))
        hdlr = box(b'hdlr', words(0,0) + kind)
        media = box(b'mdia', mdhd + hdlr + box(b'minf', box(b'stbl', stts + stsz + ctts)))
        edits = box(b'edts', box(b'elst', words(0,1,duration,0,65536)))
        tkhd = box(b'tkhd', words(3,0,0,1,0,duration))
        return duration, box(b'trak', tkhd + edits + media)

    tracks = [track(b'vide', fps, collapse)]
    if audio:
        tracks.append(track(b'soun', 50, collapse and not mismatch))
    mvhd = box(b'mvhd', words(0,0,0,1000,max(t[0] for t in tracks)))
    moov = box(b'moov', mvhd + b''.join(t[1] for t in tracks))
    return box(b'ftyp', b'isom') + moov + box(b'mdat', b'unmodified payload')


class ClipTiming(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)

    def clip(self, number, end, data, session='aabbccdd'):
        p = self.root/f'1700000000-{session}-{number:06d}.mp4'
        p.write_bytes(data)
        os.utime(p, (end, end))
        return end, len(data), p

    def test_rates_audio_and_split_ranges(self):
        for i, (fps, audio) in enumerate([(12,False), (24,True), (30,False), (60,True)]):
            with self.subTest(fps=fps, audio=audio):
                first = self.clip(2*i, 1000, fixture(fps, False, audio))
                damaged = fixture(fps, True, audio)
                end, size, path = second = self.clip(2*i+1, 1010, damaged)
                length, sound, patches = playback_info(path, end, size)
                self.assertTrue(patches)
                self.assertEqual((length,sound), (10,audio))
                rows = timeline([first,second], set(), lambda _:True, 990,1010)[self.root.name]
                self.assertEqual(len(select_clips(rows, 999,1004)), 2)
                # Every byte boundary, including inside a four-byte field.
                whole = patch_range(damaged, 0, patches)
                self.assertEqual(whole, fixture(fps, False, audio))
                self.assertEqual(whole, b''.join(patch_range(bytes([x]), j, patches)
                                                for j,x in enumerate(damaged)))
                self.assertEqual(path.read_bytes(), damaged)
                self.assertLess(raw_movie_info(path,end,size)[0], 8.01)

    def test_real_gaps_and_ambiguous_inputs_stay_unchanged(self):
        cases = [
            (fixture(collapse=False), 1012),  # actual two-second outage
            (fixture(), 1014),               # additional missing time
            (fixture(), 1008),               # no wall clock discrepancy
            (fixture(audio=True, mismatch=True), 1012),
            (fixture(variable=True), 1014),
            (fixture(reordered=True), 1010),
            (fixture().replace(b'stts', b'junk'), 1010),
            (fixture().replace(words(40,1), words(0xffffffff,1)), 1010),
        ]
        for i, (data, end) in enumerate(cases):
            first = self.clip(2*i, 1000, fixture(collapse=False))
            _, size, path = second = self.clip(2*i+1, end, data)
            self.assertFalse(playback_info(path,end,size)[2])
            if i == 0:
                rows = timeline([first, second], set(), lambda _:True, 990,1020)[self.root.name]
                with self.assertRaises(ExportError):
                    select_clips(rows, 999, 1004)

    def test_missing_previous_file_and_new_session(self):
        self.clip(1,1000,fixture(collapse=False))
        self.clip(5,1000,b'incomplete')
        for n, session in [(3,'aabbccdd'),(2,'eeeeffff'), (0,'ffffffff'), (6,'aabbccdd')]:
            end, size, path = self.clip(n,1010,fixture(),session)
            self.assertFalse(playback_info(path,end,size)[2])
