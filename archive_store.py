"""Recording destinations are server-selected. No device or mount operations."""
import os
import pwd
from pathlib import Path
import re
import secrets
import shutil
import stat

GIB = 1024**3
MARKER = '.couch-pups-volume'
NETWORK = {'cifs','smb3','nfs','nfs4'}
FILESYSTEMS = {'ext2','ext3','ext4','xfs','btrfs','zfs','f2fs','bcachefs'}


class StorageError(Exception):
    pass


def mounts():
    """Read only mount metadata. Never contact other mounts during a volume check."""
    result = {}
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        fields, fs = line.split(' - ',1)
        fields = fields.split()
        kind = fs.split()[0]
        if kind not in FILESYSTEMS | NETWORK: continue
        target = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1],8)), fields[4])
        path = Path(target)
        if len(path.parts)<2 or path.parts[1] not in ('mnt','srv','media','recordings','storage'):
            continue
        result[target]=(kind,'rw' in fields[5].split(',') and 'rw' in fs.split()[2].split(','))
    return result


def mounted(root,target,table):
    if target not in table:
        raise StorageError('External storage unavailable. Check the mount and rescan.')
    path=Path(target)
    info=path.stat()
    if (info.st_dev in (root.stat().st_dev,Path('/').stat().st_dev)
            or path.resolve()!=path or not stat.S_ISDIR(info.st_mode)):
        raise StorageError('Use a separate mounted filesystem for external storage.')
    return path/'couch-pups-nvr',info.st_dev


def location(root, target):
    if target=='local':
        return root/'local-archive', root.stat().st_dev
    table=mounts()
    path,device=mounted(root,target,table)
    if not table[target][1]: raise StorageError('The selected mount is read-only.')
    return path,device


def creation_command(path):
    """Offer only a create-if-absent recipe. Never change an existing folder."""
    user=pwd.getpwuid(os.getuid()).pw_name
    if not re.fullmatch('[a-z_][a-z0-9_-]*',user) or not re.fullmatch(r'/[a-zA-Z0-9_./-]+',str(path)):
        return None
    return (f'mountpoint -q {path.parent} && mkdir -m 700 {path} && '
            f'chown {user}:{os.getgid()} {path}')


def empty_archive(path):
    # Ignore only empty, hidden service metadata directories. They cannot
    # match camera IDs and will never be used for recording or retention.
    if (path/MARKER).exists(): return False
    for item in path.iterdir():
        if not item.name.startswith('.') or item.is_symlink() or not item.is_dir() or any(item.iterdir()):
            return False
    return True


def folder_status(path,device):
    account=pwd.getpwuid(os.getuid()).pw_name
    if path.is_symlink():
        raise StorageError('The archive folder cannot be a symbolic link.')
    if not path.exists():
        if not os.access(path.parent,os.W_OK|os.X_OK|os.R_OK):
            raise StorageError(f'{account} cannot create {path}. Ask the system administrator to create this folder for {account} with mode 0700, then rescan.')
        return False
    info=path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_dev!=device:
        raise StorageError('The archive path must be a folder on the selected volume.')
    if info.st_uid!=os.getuid():
        raise StorageError(f'{path} belongs to UID {info.st_uid}. The archive folder must belong to {account} (UID {os.getuid()}).')
    if info.st_mode & 0o077 or not os.access(path,os.W_OK|os.X_OK|os.R_OK):
        raise StorageError(f'{account} needs private read and write access to {path}. Set the folder mode to 0700.')
    if empty_archive(path): return False
    try: identify(path,device)
    except (OSError,StorageError):
        raise StorageError('The folder contains files without a valid Couch Pups volume ID. Choose an empty private folder or reconnect the original archive.') from None
    return True


def options(root):
    rows=[]
    table=mounts()
    for target in ['local',*sorted(table)]:
        kind,writable=table.get(target,('internal',True))
        row=dict(target=target,filesystem=kind,network=kind in NETWORK,
                 total=None,free=None,usable=False,existing=False)
        try:
            path,device=location(root,target) if target=='local' else mounted(root,target,table)
            usage=shutil.disk_usage(path.parent)
            # Filesystem-reserved blocks are neither used files nor available space.
            row.update(total=usage.total,used=usage.used,free=usage.free)
            if not writable or os.statvfs(path.parent).f_flag & os.ST_RDONLY:
                raise StorageError('This mount is read-only. Make it writable on the recorder, then rescan.')
            if (target!='local' and not row['network'] and not path.is_symlink()
                    and not path.exists() and not os.access(path.parent,os.W_OK|os.X_OK|os.R_OK)):
                row['command']=creation_command(path)
            row.update(existing=folder_status(path,device),usable=True)
        except StorageError as e:
            row['reason']=str(e)
        except OSError:
            row['reason']='Cannot access the volume. Check the mount and folder permissions, then rescan.'
        rows.append(row)
    return rows


def valid_disk(disk):
    return (isinstance(disk,dict) and isinstance(disk.get('target'),str)
            and isinstance(disk.get('id'),str) and re.fullmatch('[a-f0-9]{32}',disk['id']))


def private(path,device):
    info=path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_dev!=device or info.st_uid!=os.getuid()
            or info.st_mode & 0o077 or not os.access(path,os.W_OK|os.X_OK|os.R_OK)):
        raise StorageError('The archive folder needs to be private and writable by the NVR account.')


def identify(path,device):
    private(path,device)
    marker=path/MARKER
    info=marker.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size!=32 or info.st_uid!=os.getuid() or info.st_mode & 0o077:
        raise StorageError('Invalid recording drive identifier.')
    token=marker.read_bytes()
    if not re.fullmatch(b'[a-f0-9]{32}',token):
        raise StorageError('Invalid recording drive identifier.')
    return token.decode('ascii')


def verify(root,disk):
    path,device=location(root,disk['target'])
    if identify(path,device)!=disk['id']:
        raise StorageError('Recording drive changed.')
    return path,device


def check_limits(directory,limit,reserve,reopening=False):
    space=shutil.disk_usage(directory)
    if (limit+reserve)*GIB > space.total:
        raise StorageError('The cap and reserve together exceed the size of this disk.')
    if not reopening and reserve*GIB >= space.free:
        raise StorageError('The free space is already below this reserve.')


def prepare(root,target,limit,reserve):
    path,device=location(root,target)
    reopening=False
    if path.exists():
        private(path,device)
        if not empty_archive(path):
            identify(path,device)
            reopening=True
    check_limits(path.parent,limit,reserve,reopening)
    if not reopening and (limit+reserve)*GIB>shutil.disk_usage(path.parent).free:
        raise StorageError('Choose a recording cap and reserve that fit in the current free space.')
    # Hold the selected mount through setup and never create its parent.
    fd=os.open(path.parent,os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        if os.fstat(fd).st_dev!=device:
            raise StorageError('The selected disk changed. Rescan and try again.')
        if not path.exists():
            try: os.mkdir(path.name,0o700,dir_fd=fd)
            except FileExistsError: pass
        folder=Path('/proc/self/fd')/str(fd)/path.name
        private(folder,device)
        if empty_archive(folder):
            with (folder/MARKER).open('xb') as f:
                os.fchmod(f.fileno(),0o600)
                f.write(secrets.token_hex(16).encode())
                f.flush()
                os.fsync(f.fileno())
        disk=dict(target=target,id=identify(folder,device))
        verify(root,disk)
        return disk
    finally:
        os.close(fd)
