"""A bounded, shared window of small MP4 fragments per requested camera profile."""
import collections
import secrets
import threading
import time


class Fragments:
    LIMIT=6*1024*1024
    def __init__(self):
        self.lock=threading.Lock()
        self.chunks=collections.deque()
        self.header=b''
        self.seq=secrets.randbits(46)+1
        self.size=0
        self.samples=collections.deque(maxlen=121)
        self.produced=0
        self.updated=time.monotonic()

    def read(self,pipe):
        """Run on the producer thread. Never block FFmpeg on a slow viewer."""
        header=bytearray()
        part=bytearray()
        try:
            with pipe:
                while True:
                    head=pipe.read(8)
                    if len(head)!=8: return
                    length=int.from_bytes(head[:4],'big')
                    if not 8<=length<=self.LIMIT: return
                    block=head+pipe.read(length-8)
                    if len(block)!=length: return
                    tag=head[4:]
                    if tag in (b'ftyp',b'moov'):
                        header.extend(block)
                        if len(header)>262144: return
                    elif tag==b'moof':
                        part=bytearray(block)
                    elif tag==b'mdat' and header and part:
                        if len(part)+length>self.LIMIT: return
                        part.extend(block)
                        with self.lock:
                            if not self.header: self.header=bytes(header)
                            self.updated=time.monotonic()
                            self.produced+=len(part)
                            if not self.samples or self.updated-self.samples[-1][0]>=1:
                                self.samples.append((self.updated,self.produced))
                            self.seq+=1
                            self.chunks.append((self.seq,self.updated,bytes(part)))
                            self.size+=len(part)
                            while self.size>self.LIMIT or self.updated-self.chunks[0][1]>5:
                                self.size-=len(self.chunks.popleft()[2])
                        part.clear()
        except OSError:
            return

    def rate(self):
        with self.lock:
            if not self.samples: return None
            start,initial=self.samples[0]
            elapsed=self.updated-start
            if elapsed<15: return None
            return self.updated,round((self.produced-initial)/elapsed)

    def since(self,cursor):
        with self.lock:
            if not self.chunks or cursor==self.seq: return None
            reset=not self.chunks[0][0]-1<=cursor<self.seq
            parts=[self.header] if reset else []
            parts.extend(data for seq,_,data in self.chunks if reset or seq>cursor)
            return self.seq,self.updated,reset,parts
