"""On-demand, admin-only portable backups. Never change recorder selection or locks."""
from contextlib import contextmanager
import hmac
import json
import os
from pathlib import Path
import secrets
import stat
import threading
import time

import archive_store as store
import recovery
from accounts import verifier
from media import CAMERA,CLIP,PHOTO
from recovery import Stream,BackupError,BLOCK,MAX_CONFIG,FINAL,OVERHEAD,MAGIC,recover,exact

CHANGED='Recording storage or a selected file changed. Check storage and retry.'
FOLDER='couch-pups-backups'


class Transfers:
    """An expiring single-use handoff from the protected form to the binary request."""
    def __init__(self):
        self.lock=threading.Lock()
        self.slot=threading.Lock()
        self.pending={}
        self.retry=0

    def verify_current(self,owner,identity,data):
        with self.lock:
            current=data.get('current')
            if time.monotonic()<self.retry: raise BackupError('Wait a few seconds before retrying.')
            if (identity[0]!='admin' or not isinstance(current,str)
                    or not hmac.compare_digest(identity[1],verifier(owner[0],current))):
                self.retry=time.monotonic()+3
                raise BackupError('Check your current password.')

    def authorize(self,owner,identity,data):
        self.verify_current(owner,identity,data)
        current=data.get('current')
        password=data.get('password')
        if not isinstance(password,str) or not 12<=len(password.strip())<=256 or len(password)>256:
            raise BackupError('Use 12–256 characters for the backup passphrase.')
        if password==current and data.get('action') in ('drive','download'): raise BackupError('Choose a separate passphrase for backups.')
        return password

    def issue(self,owner,action,password,photos):
        recovery.sodium()
        token=secrets.token_hex(24)
        with self.lock:
            if len(self.pending)>=8: raise BackupError('Too many pending transfers. Try again in one minute.')
            self.pending[token]=(owner,action,password,photos,time.monotonic()+60)
        timer=threading.Timer(60,self.discard,(token,))
        timer.daemon=True
        timer.start()
        return dict(token=token)

    def discard(self,token):
        with self.lock: self.pending.pop(token,None)

    def take(self,token,owner,download):
        with self.lock:
            record=self.pending.get(token)
            if (not record or record[0]!=owner or record[4]<=time.monotonic()
                    or (record[1]=='download')!=download):
                raise BackupError('Transfer expired. Start again.')
            del self.pending[token]
            return record[1:4]

    @contextmanager
    def busy(self):
        if not self.slot.acquire(False): raise BackupError('Another backup is in progress.')
        try: yield
        finally: self.slot.release()


def encode(data):
    return json.dumps(data,separators=(',',':'),allow_nan=False).encode()


def fingerprint(info):
    return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns


class Package:
    def __init__(self,state,photos):
        self.files=[]
        self.photo_bytes=0
        self.counts=dict(locked=0,snapshots=0,bytes=0)
        media=state.media
        with state.lock,media.lock:
            config=state.configuration()
            self.config=encode(dict(monitor_custom=config.get('monitor_custom',False)) | {k:config[k] for k in ('cams','monitors','removed','custom_order','demo')})
            if len(self.config)>MAX_CONFIG: raise BackupError('Configuration too large.')
            self.counts['cameras']=len(config['cams'])
            self.device=media.device
            self.archive=None
            if media.enabled:
                media.check_disk()
                self.device=media.device
                self.archive=media.rec
                if self.archive.is_symlink() or self.archive.stat().st_dev!=self.device:
                    raise BackupError(CHANGED)
                for directory in self.archive.iterdir():
                    if not CAMERA.fullmatch(directory.name): continue
                    if directory.is_symlink() or directory.stat().st_dev!=self.device:
                        raise BackupError(CHANGED)
                    with os.scandir(directory) as entries:
                        for entry in entries:
                            name=entry.name
                            if name.startswith('.') and name.endswith('.mp4.lock') and CLIP.fullmatch(name[1:-5]):
                                self.add(directory/name[1:-5],'locked')
                            elif photos and PHOTO.fullmatch(name):
                                self.add(directory/name,'snapshots')
        # The final tag is mandatory even when there is no media.
        self.size=len(MAGIC)+40+len(self.config)+2*(4+OVERHEAD)
        for meta,info,path in self.files:
            size=info[2]
            self.size+=len(meta)+size+(1+(size+BLOCK-1)//BLOCK)*(4+OVERHEAD)
        self.name=time.strftime('couch-pups-%Y%m%d-%H%M%SZ-',time.gmtime())+secrets.token_hex(5)+'.cpnvr'

    def add(self,path,kind):
        info=path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_dev!=self.device
                or info.st_uid!=os.getuid() or info.st_size<=0
                or (kind=='snapshots' and info.st_mode & 0o077)):
            raise BackupError(CHANGED)
        if kind=='snapshots': self.photo_bytes+=info.st_size
        self.counts[kind]+=1
        self.counts['bytes']+=info.st_size
        meta=encode(dict(camera=path.parent.name,name=path.name,size=info.st_size,mtime_ns=info.st_mtime_ns))
        self.files.append((meta,fingerprint(info),path))

    def write(self,out,password):
        stream=Stream(password,out,True)
        stream.push(self.config)
        for meta,info,path in self.files:
            folder=os.open(path.parent,os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                fd=os.open(path.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=folder)
            finally: os.close(folder)
            with os.fdopen(fd,'rb') as f:
                if fingerprint(os.fstat(fd))!=info: raise BackupError(CHANGED)
                stream.push(meta)
                left=info[2]
                while left:
                    data=exact(f,min(BLOCK,left))
                    stream.push(data)
                    left-=len(data)
                if fingerprint(os.fstat(fd))!=info: raise BackupError(CHANGED)
        stream.push(b'',FINAL)


def destination(state,target):
    if not isinstance(target,str) or target=='local': raise BackupError('Choose a separate backup mount.')
    base,device=store.location(state.root,target)
    with state.lock:
        if target in state.destinations() or device==state.media.device:
            raise BackupError('Use a drive separate from recording storage.')
    if base.exists() or base.is_symlink():
        raise BackupError('Choose a drive without a recording archive.')
    return base.parent/FOLDER,device


def options(state):
    result=[]
    for target in sorted(store.mounts()):
        try:
            folder,device=destination(state,target)
            if folder.is_symlink(): continue
            command=None
            if folder.exists(): store.private(folder,device)
            elif not os.access(folder.parent,os.W_OK|os.X_OK):
                command=store.creation_command(folder) or 'Create a private '+str(folder)+' folder for the recorder.'
            result.append(dict(target=target,device=str(device),command=command))
        except (OSError,store.StorageError,BackupError): continue
    return result


def mounted_copy(state,package,target,expected,password):
    folder,device=destination(state,target)
    if str(device)!=expected: raise BackupError('Backup drive changed. Rescan drives.')
    root=os.open(folder.parent,os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        if os.fstat(root).st_dev!=device: raise BackupError('Backup drive changed.')
        try: os.mkdir(folder.name,0o700,dir_fd=root)
        except FileExistsError: pass
        fd=os.open(folder.name,os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=root)
    finally: os.close(root)
    try:
        info=os.fstat(fd)
        if info.st_dev!=device or info.st_uid!=os.getuid() or info.st_mode & 0o077:
            raise BackupError('Use a private backup folder owned by the recorder (0700).')
        space=os.fstatvfs(fd)
        if space.f_bavail*space.f_frsize<package.size+store.GIB:
            raise BackupError('Insufficient backup space. Leave at least 1 GiB free.')
        tmp='.'+package.name+'.partial'
        handle=os.open(tmp,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
        try:
            with os.fdopen(handle,'w+b') as out:
                package.write(out,password)
                out.flush()
                os.fsync(handle)
                if out.tell()!=package.size: raise BackupError('Incomplete backup.')
                out.seek(0)
                if recover(out,password)[1]!=package.counts: raise BackupError('Verification failed.')
            if destination(state,target)!=(folder,device) or not os.path.samestat(folder.lstat(),info):
                raise BackupError('Backup drive changed.')
            # Publish atomically without ever replacing a previous backup.
            os.link(tmp,package.name,src_dir_fd=fd,dst_dir_fd=fd,follow_symlinks=False)
            os.fsync(fd)
        finally: os.unlink(tmp,dir_fd=fd)
    finally: os.close(fd)
    return dict(package.counts,name=package.name)


class Upload:
    """Bound reads to the HTTP body, including the trailing-data check."""
    def __init__(self,file,size):
        self.file=file
        self.left=size

    def read(self,n):
        n=min(n,self.left)
        data=self.file.read(n)
        if len(data)!=n: raise BackupError('Incomplete upload.')
        self.left-=n
        return data
