"""A bounded, shared window of small MP4 fragments per requested camera profile."""
import collections
import itertools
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
        moof=b''
        try:
            with pipe:
                while True:
                    head=pipe.read(8)
                    if len(head)!=8: return
                    length=int.from_bytes(head[:4],'big')
                    if not 8<=length<=self.LIMIT: return
                    payload=pipe.read(length-8)
                    if len(payload)!=length-8: return
                    tag=head[4:]
                    if tag in (b'ftyp',b'moov'):
                        header.extend(head)
                        header.extend(payload)
                        if len(header)>262144: return
                    elif tag==b'moof':
                        moof=head+payload
                    elif tag==b'mdat' and header and moof:
                        if len(moof)+length>self.LIMIT: return
                        # Assemble immutable bytes once, outside the viewer lock.
                        part=b''.join((moof,head,payload))
                        moof=payload=b''
                        with self.lock:
                            if not self.header: self.header=bytes(header)
                            self.updated=time.monotonic()
                            self.produced+=len(part)
                            if not self.samples or self.updated-self.samples[-1][0]>=1:
                                self.samples.append((self.updated,self.produced))
                            self.seq+=1
                            self.chunks.append((self.seq,self.updated,part))
                            self.size+=len(part)
                            while self.size>self.LIMIT or self.updated-self.chunks[0][1]>5:
                                self.size-=len(self.chunks.popleft()[2])
                        del part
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
            if reset:
                parts=[self.header]
                parts.extend(data for _,_,data in self.chunks)
            elif cursor==self.seq-1:
                parts=[self.chunks[-1][2]]
            else:
                # Contiguous sequence numbers let a viewer read just the new tail.
                parts=[data for _,_,data in itertools.islice(reversed(self.chunks),self.seq-cursor)]
                parts.reverse()
            return self.seq,self.updated,reset,parts
