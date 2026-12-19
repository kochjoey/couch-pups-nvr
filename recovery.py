"""Couch Pups encrypted backups v1. Standalone recovery requires Python 3 and libsodium."""
import argparse
import ctypes as ct
from ctypes.util import find_library
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import struct

MAGIC=b'CPNVR\x01'
BLOCK=1024**2
MAX_CONFIG=4*BLOCK
FINAL=3
OVERHEAD=17
INVALID='Wrong backup passphrase, incomplete file or damaged backup.'


class BackupError(Exception):
    pass


def sodium():
    runtime=Path.home()/'.local/opt/couch-pups-nvr/usr/lib/x86_64-linux-gnu/libsodium.so.23'
    try:
        lib=ct.CDLL(str(runtime) if runtime.is_file() else find_library('sodium') or 'libsodium.so.23')
        if lib.sodium_init()<0: raise OSError()
        p,n=ct.c_void_p,ct.c_ulonglong
        lib.crypto_pwhash.argtypes=[p,n,p,n,p,n,ct.c_size_t,ct.c_int]
        lib.sodium_memzero.argtypes=[p,ct.c_size_t]
        lib.sodium_memzero.restype=None
        prefix='crypto_secretstream_xchacha20poly1305_'
        for name,args in [('init_push',[p,p,p]),('init_pull',[p,p,p]),
                          ('push',[p,p,p,p,n,p,n,ct.c_ubyte]),('pull',[p,p,p,p,p,n,p,n])]:
            getattr(lib,prefix+name).argtypes=args
        lib.crypto_secretstream_xchacha20poly1305_statebytes.restype=ct.c_size_t
        return lib
    except (OSError,AttributeError):
        raise BackupError('Recovery requires libsodium with secretstream support.') from None


def exact(source,size):
    data=source.read(size)
    if len(data)!=size: raise BackupError(INVALID)
    return data


class Stream:
    """Fixed Argon2id13 parameters, random salt and secretstream header per file."""
    def __init__(self,password,file,writing):
        lib=self.lib=sodium()
        self.file=file
        self.state=ct.create_string_buffer(lib.crypto_secretstream_xchacha20poly1305_statebytes())
        if writing:
            salt=secrets.token_bytes(16)
            header=ct.create_string_buffer(24)
        else:
            if exact(file,len(MAGIC))!=MAGIC: raise BackupError('Choose a Couch Pups v1 backup.')
            salt=exact(file,16)
            header=exact(file,24)
        key=ct.create_string_buffer(32)
        pw=password.encode('utf-8')
        try:
            if lib.crypto_pwhash(key,32,pw,len(pw),salt,2,64*BLOCK,lib.crypto_pwhash_alg_argon2id13()):
                raise BackupError('Insufficient memory for backup encryption.')
            init=(lib.crypto_secretstream_xchacha20poly1305_init_push if writing
                  else lib.crypto_secretstream_xchacha20poly1305_init_pull)
            if init(self.state,header,key): raise BackupError(INVALID)
            if writing: file.write(MAGIC+salt+header.raw)
        finally:
            lib.sodium_memzero(key,len(key))

    def push(self,data,tag=0):
        buf=ct.create_string_buffer(len(data)+OVERHEAD)
        if self.lib.crypto_secretstream_xchacha20poly1305_push(
                self.state,buf,None,data,len(data),None,0,tag):
            raise BackupError('Encryption failed.')
        self.file.write(struct.pack('>I',len(buf)))
        self.file.write(buf.raw)

    def pull(self,maximum):
        length=struct.unpack('>I',exact(self.file,4))[0]
        if not OVERHEAD<=length<=maximum+OVERHEAD: raise BackupError(INVALID)
        data=exact(self.file,length)
        buf=ct.create_string_buffer(length-OVERHEAD)
        tag=ct.c_ubyte()
        if self.lib.crypto_secretstream_xchacha20poly1305_pull(
                self.state,buf,None,ct.byref(tag),data,length,None,0):
            raise BackupError(INVALID)
        if tag.value==FINAL and not buf.raw: return None
        if tag.value!=0: raise BackupError(INVALID)
        return buf.raw


def document(data):
    try:
        obj=json.loads(data)
        if isinstance(obj,dict): return obj
    except (TypeError,ValueError,RecursionError):
        pass
    raise BackupError(INVALID)


def recover(file,password,directory=None):
    """Only publish verified results. A media extraction never writes camera secrets."""
    stream=Stream(password,file,False)
    config=document(stream.pull(MAX_CONFIG))
    if not isinstance(config.get('cams'),list) or not isinstance(config.get('monitors'),list):
        raise BackupError(INVALID)
    counts=dict(locked=0,snapshots=0,bytes=0,cameras=len(config['cams']))
    seen=set()
    labels={}
    while True:
        record=stream.pull(512)
        if record is None:
            if file.read(1): raise BackupError(INVALID)
            if directory:
                # Map opaque folder IDs without writing connection details.
                with (directory/'cameras.json').open('x') as index:
                    json.dump(labels,index,indent=2)
            return config,counts
        meta=document(record)
        camera,name,size=(meta.get(k) for k in ('camera','name','size'))
        if (not isinstance(camera,str) or not re.fullmatch('[a-f0-9]{16}',camera)
                or not isinstance(name,str) or not re.fullmatch(
                    r'[0-9]{10}-(?:[a-f0-9]{8}-[0-9]{6}\.mp4|[a-f0-9]{16}\.jpg)',name)
                or type(size)!=int or size<=0 or (camera,name) in seen):
            raise BackupError(INVALID)
        seen.add((camera,name))
        kind='locked' if name.endswith('.mp4') else 'snapshots'
        counts[kind]+=1
        counts['bytes']+=size
        output=None
        if directory:
            if camera not in labels:
                rows=[c for c in config['cams'] if isinstance(c,dict) and c.get('id')==camera]
                removed=config.get('removed',{})
                item=rows[0] if rows else removed.get(camera,{}) if isinstance(removed,dict) else {}
                label=item.get('name') if isinstance(item,dict) else None
                labels[camera]=label if isinstance(label,str) else camera
            parent=directory/kind/camera
            parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            output=(parent/name).open('xb')
        try:
            while size:
                amount=min(size,BLOCK)
                block=stream.pull(amount)
                if not block or len(block)!=amount: raise BackupError(INVALID)
                if output: output.write(block)
                size-=amount
        finally:
            if output: output.close()
        stamp=meta.get('mtime_ns')
        if directory and type(stamp)==int and 0<stamp<2**63:
            os.utime(parent/name,ns=(stamp,stamp))


def extract(path,password,target=None):
    with path.open('rb') as file:
        if target is None: return recover(file,password)[1]
        target.mkdir(mode=0o700)
        try:
            return recover(file,password,target)[1]
        except BaseException:
            shutil.rmtree(target)
            raise


if __name__=='__main__':
    parser=argparse.ArgumentParser(description='Verify a Couch Pups backup or recover media. Import configuration in Admin settings → Backups.')
    parser.add_argument('backup',type=Path)
    parser.add_argument('--media',type=Path,help='Extract MP4 and JPEG files into a NEW private folder')
    args=parser.parse_args()
    os.umask(0o077)
    try:
        print('Verified',extract(args.backup,getpass.getpass('Backup passphrase: '),args.media))
    except BackupError as exc: parser.error(str(exc))
    except OSError: parser.error('Check input, free space and permissions. The destination must not already exist.')
