"""Bounded, multi-viewer MP4 delivery. No camera connections."""
import io,sys,time,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from fragments import Fragments

def atom(tag,payload=b''):
    return (8+len(payload)).to_bytes(4,'big')+tag+payload

class FragmentTests(unittest.TestCase):
    header=atom(b'ftyp')+atom(b'moov',b'test')
    part=atom(b'moof')+atom(b'mdat',b'picture')

    def test_independent_viewer_cursors(self):
        s=Fragments()
        s.read(io.BytesIO(self.header+self.part*3))
        seq,_,reset,data=s.since(0)
        self.assertTrue(reset)
        self.assertEqual(data,[self.header]+[self.part]*3)
        self.assertIsNone(s.since(seq))
        self.assertEqual(s.since(seq-1)[2:],(False,[self.part]))
        self.assertEqual(s.since(seq+5)[2:],(True,data))
        self.assertEqual(s.since(0)[-1],data)

    def test_expired_and_partial_data(self):
        s=Fragments()
        with patch('fragments.time.monotonic',side_effect=[1,2,9]):
            s.read(io.BytesIO(self.header+self.part*3+self.part[:-1]))
        self.assertEqual(s.since(0)[-1],[self.header,self.part])
        self.assertTrue(s.since(s.seq-2)[2])
        s=Fragments()
        s.read(io.BytesIO(self.header+b'\xff'*8))
        self.assertIsNone(s.since(0))

    def test_rate_does_not_count_repeated_viewers(self):
        s=Fragments()
        with patch('fragments.time.monotonic',side_effect=range(21)):
            s.read(io.BytesIO(self.header+self.part*10))
            self.assertIsNone(s.rate())
            s.read(io.BytesIO(self.header+self.part*11))
        s.since(0)
        s.since(0)
        self.assertEqual(s.rate(),(20,len(self.part)))

    def test_limits(self):
        s=Fragments()
        s.LIMIT=len(self.part)*2
        s.read(io.BytesIO(self.header+self.part*5))
        self.assertEqual(s.size,s.LIMIT)
        self.assertEqual(s.since(0)[-1],[self.header,self.part,self.part])
