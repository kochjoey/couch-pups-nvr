import fcntl, gzip, hashlib, secrets, sqlite3, ssl, tempfile
import argparse, base64, datetime, functools, hmac, ipaddress, json, mimetypes, os, re
import urllib.error
import shutil, signal, subprocess, threading, time, urllib.parse, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from accounts import prepare_owner, issue_setup_code, MONITOR_GRANTS, access, Accounts, AccountError, Sessions, verifier, MIN_PASSWORD
from media import Media, TimelineIndex, finalized, movie_seconds, playback_info
from clip_timing import patch_range
from video_export import Exports, ExportError
from onvif import Client, PresetError
import discovery
import detection
import archive_store
import operations
import portable
import updates

BASE=Path(__file__).resolve().parent
WEB=BASE/'web'
CID=re.compile(r'[a-f0-9]{16}')
LIVE=re.compile(r'index\.m3u8|seg-\d+\.ts')
LAN=tuple(map(ipaddress.ip_network,('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')))


def request_failure(exc,method,path):
    """Keep the application frame and system reason without exception arguments."""
    tb=exc.__traceback__
    file,line='',0
    while tb:
        source=Path(tb.tb_frame.f_code.co_filename)
        if source.parent==BASE:
            file,line=source.name,tb.tb_lineno
        tb=tb.tb_next
    route=path.split('?',1)[0].split('/')
    endpoints={'status','cameras','camera-streams','test-stream','discover','storage','monitors',
               'recordings','snapshots','timeline','detections','users','backups','portable','updates',
               'diagnostics','alerts','clip-locks','profile','activity','order','export'}
    action='/api/'+route[2] if len(route)>2 and route[1]=='api' and route[2] in endpoints else 'request'
    detail=method+' '+action
    if isinstance(exc,OSError) and isinstance(exc.errno,int) and 0<exc.errno<4096:
        detail+=f' · errno {exc.errno} · {os.strerror(exc.errno)}'
    elif isinstance(exc,subprocess.CalledProcessError):
        detail+=f' · Process exit status {exc.returncode}'
    elif isinstance(exc,subprocess.TimeoutExpired):
        detail+=' · Process timed out'
    elif isinstance(exc,sqlite3.Error) and getattr(exc,'sqlite_errorname',None):
        detail+=' · '+exc.sqlite_errorname
    return dict(at=int(time.time()*1000),kind='Request failed',screen='Server',
                type=type(exc).__name__,detail=detail,file=file,line=line,column=0,code=500,count=1)


class InputError(Exception): pass

def accepts_gzip(header):
    for item in header.lower().split(','):
        match=re.fullmatch(r'\s*gzip\s*(?:;\s*q\s*=\s*([01](?:\.\d{0,3})?))?\s*',item)
        if match and 0<float(match[1] or 1)<=1: return True
    return False

@functools.lru_cache(maxsize=32)
def web_asset(path,inode,mtime_ns,ctime_ns,size,compressed):
    # Only fixed UI assets. Hash the exact representation, once per file change.
    data=path.read_bytes()
    if compressed: data=gzip.compress(data,compresslevel=5,mtime=0)
    return data,'"'+hashlib.sha256(data).hexdigest()+'"'

def lanurl(v, formats, optional=False):
    if not isinstance(v,str) or len(v)>2048: raise InputError('Invalid camera URL')
    v=v.strip()
    if not v and optional: return ''
    if any(x.isspace() or ord(x)<32 for x in v): raise InputError('Use a URL without whitespace. Encode special characters in passwords.')
    try:
        p=urllib.parse.urlsplit(v); ip=ipaddress.ip_address(p.hostname or '')
        if p.port==0 or '%' in p.netloc.rsplit('@',1)[-1] or chr(127) in v: raise ValueError()
    except ValueError: raise InputError('Use the camera’s private IPv4 address, not a hostname')
    if p.scheme not in formats or not any(ip in n and ip not in (n.network_address,n.broadcast_address) for n in LAN):
        raise InputError('Camera URL must use the expected protocol and a private LAN address')
    if '\\' in v or v.count('@')>1 or p.fragment or (p.scheme in ('http','https') and (p.username is not None or p.query)):
        raise InputError('Use separate ONVIF login fields and omit ONVIF queries and URL fragments')
    return v

def allowed_url(url,nets):
    if url and not any(ipaddress.IPv4Address(urllib.parse.urlsplit(url).hostname) in n for n in nets):
        raise InputError('Camera address outside the configured camera networks.')
    return url

def validate_cam(c,nets):
    for field in ('main','sub','onvif'):
        allowed_url(c[field],nets)
    return c

def login(d,old,nets):
    endpoint=allowed_url(lanurl(d.get('onvif',''),('http','https'),True),nets)
    if not endpoint:
        return dict(onvif='',onvif_user='',onvif_password='',profile='')
    same=endpoint==old.get('onvif')
    user=txt(d,'onvif_user',old.get('onvif_user','') if same else '')
    keep=same and user==old.get('onvif_user')
    if old.get('onvif_password') and not keep and 'onvif_password' not in d:
        raise InputError('Enter the login again for the new ONVIF endpoint or user, or clear the saved password.')
    return dict(onvif=endpoint,onvif_user=user,onvif_password=txt(d,'onvif_password',old.get('onvif_password','') if keep else '',256))

def txt(d,k,default='',limit=96):
    v=d.get(k,default)
    if not isinstance(v,str) or len(v)>limit or any(ord(ch)<32 for ch in v):
        raise InputError(f'Invalid {k.replace("_"," ")}')
    return v
def num(v,low,high):
    if type(v) not in (int,str): raise InputError('Enter a whole number')
    try: i=int(v)
    except (ValueError,TypeError,OverflowError): raise InputError('Enter a whole number')
    if not low<=i<=high: raise InputError(f'Enter a value between {low} and {high}')
    return i
def boolean(d,k,default=False):
    x=d.get(k,default)
    if not isinstance(x,bool): raise InputError(f'Invalid {k}')
    return x
def public(c,media):
    return {k:c[k] for k in ('id','name','room','grid_quality','sub_fps','main_fps','record','days','audio','transcode','record_h264','profile')} | {
        'sub_aspect':c.get('sub_aspect','auto'),'main_aspect':c.get('main_aspect','auto'),
        'event_only':bool(c.get('detection',{}).get('triggers')),'preview_tag':media.previews.get(c['id'],{}).get('tag'),
        'main_set':bool(c.get('main') or c.get('sample')),'sub_set':bool(c.get('sub') or c.get('sample')),
        'onvif':c['onvif'],'onvif_user_set':bool(c['onvif_user']),'onvif_password_set':bool(c['onvif_password']),
        'ptz_axes':c.get('ptz_axes','auto'),'smooth':c.get('smooth',False),'demo':bool(c.get('sample')),'status':media.status(c),'connection':media.connectivity(c),
        'host': urllib.parse.urlsplit(c['main']).hostname if c.get('main') else ''}
def makecam(d,old):
    name=txt(d,'name',old.get('name','')).strip(); room=txt(d,'room',old.get('room','')).strip()
    if room.casefold()=='all cameras': raise InputError('Choose another room name')
    if not name: raise InputError('Enter a camera name')
    grid_quality=txt(d,'grid_quality',old.get('grid_quality','sub'))
    if grid_quality not in ('sub','main'): raise InputError('Choose a valid live grid stream')
    rates={}
    for key in ('sub_aspect','main_aspect'):
        ratio=d.get(key,old.get(key,'auto'))
        if ratio not in ('auto','16:9','4:3','3:2','1:1','9:16','3:4'):
            raise InputError('Choose a valid stream aspect ratio.')
        rates[key]=ratio
    for key in ('sub_fps','main_fps'):
        rate=num(d.get(key,old.get(key,0)),0,25)
        if rate not in (0,10,15,20,25): raise InputError('Choose a live frame rate')
        rates[key]=rate
    cred=txt(d,'onvif_password',old.get('onvif_password',''),256)
    main=lanurl(d.get('main',old.get('main','')),('rtsp',),bool(old.get('sample')))
    sub=lanurl(d.get('sub',old.get('sub','')),('rtsp',),True)
    # Only default to smoothing for the affected H.264 main-stream format.
    default=bool(re.search(r'/(?:h264)?Preview_\d+_main$',urllib.parse.urlsplit(main).path,re.I))
    rates['smooth']=boolean(d,'smooth',old.get('smooth',default))
    axes=txt(d,'ptz_axes',old.get('ptz_axes','auto'))
    if axes not in ('auto','normal','pan','tilt','both'): raise InputError('Choose a PTZ direction.')
    rates['ptz_axes']=axes
    # Preset labels are NVR metadata. Only carry them forward from the
    # stored camera, never from a generic camera edit or a changed endpoint.
    endpoint=lanurl(d.get('onvif',old.get('onvif','')),('http','https'),True)
    if endpoint and endpoint==old.get('onvif') and old.get('preset_names'):
        rates['preset_names']=old['preset_names']
    return {**rates,'detection':detection.policy(old.get('detection',{})),'schedule':operations.schedule(old.get('schedule')),'id':old.get('id',uuid.uuid4().hex[:16]),'name':name,'room':room,'grid_quality':grid_quality,'main':main,'sub':sub,
      'onvif':endpoint,
      'onvif_user':txt(d,'onvif_user',old.get('onvif_user','')), 'onvif_password':cred,
      'profile':txt(d,'profile',old.get('profile',''),256),
      'audio':boolean(d,'audio',old.get('audio',False)), 'transcode':boolean(d,'transcode',old.get('transcode',False)),
      'record':boolean(d,'record',old.get('record',bool(old.get('sample')))),
      'record_h264':boolean(d,'record_h264',old.get('record_h264',False)),
      'days':num(d.get('days',old.get('days',7)),1,90),
      **({'sample':old['sample']} if old.get('sample') else {})}

def checked_ids(values,valid):
    if (not isinstance(values,list) or any(not isinstance(i,str) or i not in valid for i in values)
            or len(set(values))!=len(values)):
        raise InputError('Camera or monitor list changed. Refresh and try again.')
    return values

def monitor_record(data,mid,cams,others):
    name=txt(data,'name').strip()
    if not name or name.casefold()=='all cameras':
        raise InputError('Choose a monitor name other than All cameras.')
    if any(m['id']==mid or m['name'].casefold()==name.casefold() for m in others):
        raise InputError('A monitor with that name already exists.')
    return dict(id=mid,name=name,cameras=checked_ids(data.get('cameras'),{c['id'] for c in cams}))

def migrate_rooms(cams,demo):
    # Old pilot assigned all new cameras to a built-in room without asking.
    groups={}
    for c in cams:
        label=c['room']
        if not demo and label in ('Living Room','Workshop'):
            c['room']=''
        elif label:
            groups.setdefault(label.casefold(),dict(id=uuid.uuid4().hex[:16],name=label,cameras=[]))['cameras'].append(c['id'])
    return list(groups.values())

def viewing_preferences(data,monitors,cameras,archive,strict=False,removed=frozenset()):
    """Filter stored IDs against current access, reject invalid edits."""
    result={}
    members={m['id']:set(m['cameras']) for m in monitors}
    if not isinstance(data,dict): raise InputError('Invalid viewing preferences.')
    for key,v in data.items():
        if not archive and key in ('markerTypes','playbackOrder','range','skip'):
            if strict: raise InputError('Playback access required.')
            continue
        if key in ('showName','showTime') and type(v) is bool:
            result[key]=v
        elif key in ('overlayCorner','nameCorner','timeCorner') and v in ('top-left','top-right','bottom-left','bottom-right'):
            result[key]=v
        elif key=='range' and type(v) is int and v in (0,60,300,900,3600,21600):
            result[key]=v
        elif key=='skip' and type(v) is int and v in (5,10,15,30,60):
            result[key]=v
        elif key=='markerTypes' and v is None:
            result[key]=None
        elif key in ('homeOrder','galleryOrder','playbackOrder','markerTypes') and isinstance(v,list):
            valid={'homeOrder':cameras,'galleryOrder':members,'playbackOrder':cameras|removed,
                   'markerTypes':detection.KINDS}[key]
            values=list(dict.fromkeys(i for i in v if isinstance(i,str) and i in valid))
            if strict and (values!=v or (key in ('homeOrder','galleryOrder') and v and len(v)!=len(valid))):
                raise InputError('List changed. Refresh and try again.')
            result[key]=values
        elif key in ('grids','featured') and isinstance(v,dict):
            values={mid:item for mid,item in v.items() if mid in members and isinstance(item,str)
                    and (item in ('equal','left','right') if key=='grids' else item in members[mid])}
            if strict and values!=v: raise InputError('Monitor changed. Refresh and try again.')
            result[key]=values
        elif strict:
            raise InputError('Invalid viewing preference.')
    return result


class State:
    def __init__(self,root,demo,segment,nets=(),archive=None,retention=False):
        self.root=root; self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
        self.config=root/'config.json'; self.lock=threading.RLock()
        if root.stat().st_mode & 0o077 or root.stat().st_uid!=os.geteuid():
            raise SystemExit('Use a private data directory owned by the recorder (mode 0700).')
        self.lease=(root/'.lock').open('a')
        try: fcntl.flock(self.lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: raise SystemExit('Another recorder is using this data directory.')
        self.limit=10; self.minfree=1; self.cams=[]; self.removed={}; self.drafts={}
        self.nets=nets
        self.monitors=[]
        self.custom_order=False
        self.monitor_custom=False
        migrate=demo
        self.manage_storage=not (demo or archive is not None or retention)
        self.disk=None
        self.saved_disks={}
        self.loop=False
        self.clip_seconds=segment
        self.enabled=demo or archive is not None
        self.retention=demo or retention
        self.configured=demo
        if self.config.exists():
            try:
                if self.config.is_symlink() or self.config.stat().st_mode & 0o077: raise ValueError()
                d=json.loads(self.config.read_bytes())
                self.limit=num(d['limit'],1,1048576); self.minfree=num(d['minfree'],1,1048576)
                self.custom_order=boolean(d,'custom_order',False)
                self.monitor_custom=boolean(d,'monitor_custom',False)
                for entry in d.get('destinations',[]):
                    disk=entry['disk']
                    if not self.manage_storage or not archive_store.valid_disk(disk): raise ValueError()
                    target=disk['target']
                    if target in self.saved_disks: raise ValueError()
                    self.saved_disks[target]=dict(disk=disk,limit=num(entry['limit'],1,1048576),
                        reserve=num(entry['reserve'],1,1048576),loop=boolean(entry,'loop'),
                        clip_seconds=num(entry['clip_seconds'],4,900))
                self.disk=d.get('disk')
                if self.disk is not None:
                    if not self.manage_storage or not archive_store.valid_disk(self.disk): raise ValueError()
                    self.enabled=True
                    self.loop=boolean(d,'loop',False)
                    self.clip_seconds=num(d.get('clip_seconds',segment),4,900)
                self.configured=demo or boolean(d,'configured',False)
                self.removed=d.get('removed',{})
                if not isinstance(self.removed,dict): raise ValueError()
                for cid,item in self.removed.items():
                    if not CID.fullmatch(cid): raise ValueError()
                    txt(item,'name'); num(item['days'],1,90)
                seen=set()
                if not isinstance(d['cams'],list) or len(d['cams'])>16: raise ValueError()
                if boolean(d,'demo',any(c.get('sample') for c in d['cams']))!=demo: raise ValueError()
                for row in d['cams']:
                    cid=row['id']
                    if not CID.fullmatch(cid) or cid in seen or bool(row.get('sample'))!=demo: raise ValueError()
                    seen.add(cid)
                    self.cams.append(validate_cam(makecam(row,row),() if demo else nets))
                migrate='monitors' not in d
                if migrate:
                    self.monitors=migrate_rooms(self.cams,demo)
                else:
                    if not isinstance(d['monitors'],list): raise ValueError()
                    for item in d['monitors']:
                        if not CID.fullmatch(item['id']): raise ValueError()
                        self.monitors.append(monitor_record(item,item['id'],self.cams,self.monitors))
            except (ValueError,TypeError,KeyError,InputError,AttributeError,operations.SettingsError):
                raise SystemExit('Invalid or unsafe config. Check permissions, demo mode and allowed camera addresses.') from None
        elif demo:
            for n,room,nm in ((1,'Living Room','Living Room Wide'),(2,'Workshop','Workshop Wide')):
                self.cams.append(makecam({'name':nm,'room':room},{'sample':n}))
            self.monitors=migrate_rooms(self.cams,True)
        self.exports=Exports()
        self.transfers=portable.Transfers()
        self.media=Media(root,demo,segment,archive,retention=self.retention)
        if migrate: self.persist()
        else: self.apply()
        self.events=self.media.events=operations.Events(root)
        self.media.thread.start()
    def apply(self):
        with self.media.lock:
            if self.manage_storage:
                self.media.select_disk(self.disk)
                self.media.loop=self.loop
                self.media.set_segment(self.clip_seconds)
            self.media.setcams(self.cams,self.limit,self.minfree,enabled=self.enabled and self.configured,removed=self.removed)

    def destinations(self):
        # The active configuration is authoritative, including for older
        # installations with no saved list. Do not poll inactive NAS mounts.
        entries=self.saved_disks.copy()
        if self.disk:
            entries[self.disk['target']]=dict(disk=self.disk,limit=self.limit,
                reserve=self.minfree,loop=self.loop,clip_seconds=self.clip_seconds)
        return entries

    def destination_list(self):
        with self.lock:
            return [dict(target=t,limit=v['limit'],reserve=v['reserve'],loop=v['loop'],
                         clip_seconds=v['clip_seconds']) for t,v in self.destinations().items()]

    def change_destination(self,d,op):
        target=txt(d,'target',limit=1024)
        current=self.disk['target'] if self.disk else None
        if target==current: raise InputError('This is already the active destination.')
        if op=='add':
            if target in self.saved_disks: raise InputError('This destination is already saved.')
            limit=num(d.get('limit'),1,1048576)
            reserve=num(d.get('reserve'),1,1048576)
            loop=boolean(d,'loop')
            if loop and not boolean(d,'confirm_loop'): raise InputError('Confirm loop recording.')
            length=num(d.get('clip_seconds',self.clip_seconds),4,900)
            if length not in (60,120,300,self.clip_seconds): raise InputError('Select a supported clip length.')
            disk=archive_store.prepare(self.root,target,limit,reserve)
            if any(item['disk']['id']==disk['id'] for item in self.saved_disks.values()):
                raise InputError('This archive is already saved at another mount.')
            self.saved_disks[target]=dict(disk=disk,limit=limit,reserve=reserve,loop=loop,clip_seconds=length)
            return
        item=self.saved_disks.get(target)
        if not item: raise InputError('Destination no longer saved. Refresh and try again.')
        if op=='forget':
            del self.saved_disks[target]
            return
        if not boolean(d,'confirm_switch') or d.get('previous')!=current:
            raise InputError('Review the active destination and confirm the switch.')
        if item['loop'] and not boolean(d,'confirm_loop'):
            raise InputError('Confirm loop recording on this destination.')
        # Validate the private folder and the original volume marker before
        # touching the active recorder. Never prepare or adopt a replacement.
        path,_=archive_store.verify(self.root,item['disk'])
        archive_store.check_limits(path,item['limit'],item['reserve'],reopening=True)
        if not item['loop'] and any(c['record'] for c in self.cams):
            archive_store.check_limits(path,item['limit'],item['reserve'])
        self.disk=item['disk']
        self.limit,self.minfree=item['limit'],item['reserve']
        self.loop,self.clip_seconds=item['loop'],item['clip_seconds']
        self.enabled=self.configured=True

    def storage(self,d):
        with self.lock:
            op=d.get('action','limits')
            if op not in ('limits','record','schedule','detection') and not self.manage_storage: raise InputError('This archive is managed by the installer.')
            prior=self.limit,self.minfree,self.disk,self.enabled,self.configured,self.cams,self.loop,self.clip_seconds
            previous_disks=self.saved_disks
            self.saved_disks=self.destinations()
            try:
                if op=='detection':
                    cid=txt(d,'id')
                    cam=self.get(cid)
                    if not cam or d.get('confirm') is not True: raise InputError('Confirm camera event settings.')
                    cfg=detection.policy(d.get('detection'))
                    if cfg['enabled'] and not cam.get('onvif'): raise InputError('Configure ONVIF first.')
                    selected=set(cfg['triggers']+cfg['notify'])
                    old=cam['detection']
                    known=set(self.media.event_info(cam)['kinds'])|set(old['notify']+old['triggers'])
                    if selected-known: raise InputError('Choose events reported by this camera.')
                    if cfg['triggers'] and not (self.enabled and self.configured):
                        raise InputError('Set up recording storage first.')
                    self.cams=[dict(c,detection=cfg) if c['id']==cid else c for c in self.cams]
                elif op=='schedule':
                    cid=txt(d,'id')
                    if not self.get(cid) or 'schedule' not in d or d.get('confirm') is not True:
                        raise InputError('Choose a camera and confirm the schedule.')
                    plan=operations.schedule(d['schedule'])
                    enable=boolean(d,'enabled',True)
                    if enable and self.enabled and self.configured and self.disk:
                        path,_=archive_store.verify(self.root,self.disk)
                        archive_store.check_limits(path,self.limit,self.minfree,reopening=self.loop)
                    self.cams=[dict(c,schedule=plan,record=enable and self.enabled and self.configured)
                               if c['id']==cid else c for c in self.cams]
                elif op in ('add','switch','forget'):
                    self.change_destination(d,op)
                elif op in ('setup','limits'):
                    limit=num(d.get('limit'),1,1048576); reserve=num(d.get('reserve'),1,1048576)
                    if self.manage_storage:
                        length=num(d.get('clip_seconds',self.clip_seconds),4,900)
                        if length not in (60,120,300,self.clip_seconds):
                            raise InputError('Select a supported clip length.')
                        self.clip_seconds=length
                        loop=boolean(d,'loop',self.loop)
                        if loop and not boolean(d,'confirm_loop',False):
                            raise InputError('Confirm that loop recording may delete the oldest completed clips.')
                        self.loop=loop
                    if op=='setup':
                        if self.disk: raise InputError('Disconnect your current storage first.')
                        target=txt(d,'target',limit=1024)
                        if target in self.saved_disks:
                            archive_store.verify(self.root,self.saved_disks[target]['disk'])
                        self.disk=archive_store.prepare(self.root,target,limit,reserve)
                        self.enabled=True
                        self.cams=[dict(c,record=False) for c in self.cams]
                    elif not self.enabled: raise InputError('Set up recording storage first.')
                    elif self.disk:
                        path,_=archive_store.verify(self.root,self.disk)
                        archive_store.check_limits(path,limit,reserve,reopening=True)
                    self.limit,self.minfree,self.configured=limit,reserve,True
                elif op=='disconnect' and self.disk:
                    self.disk=None; self.enabled=False; self.configured=False; self.loop=False
                    self.cams=[dict(c,record=False) for c in self.cams]
                elif op=='record':
                    # Apply one camera atomically so simultaneous operators cannot
                    # accidentally overwrite one another's recording selections.
                    cid=txt(d,'id')
                    if not self.get(cid): raise InputError('Camera is no longer available.')
                    if type(d.get('enabled')) is not bool: raise InputError('Choose start or stop.')
                    if d['enabled']:
                        if not self.enabled or not self.configured: raise InputError('Set up storage first.')
                        if self.disk:
                            path,_=archive_store.verify(self.root,self.disk)
                            archive_store.check_limits(path,self.limit,self.minfree,reopening=self.loop)
                    self.cams=[dict(c,record=d['enabled']) if c['id']==cid else c for c in self.cams]
                elif op=='cameras' and self.disk:
                    ids=checked_ids(d.get('cameras'),{c['id'] for c in self.cams})
                    if ids:
                        path,_=archive_store.verify(self.root,self.disk)
                        archive_store.check_limits(path,self.limit,self.minfree,reopening=self.loop)
                    self.cams=[dict(c,record=c['id'] in ids) for c in self.cams]
                else: raise InputError('Select a recording destination first.')
                self.persist()
            except Exception:
                self.limit,self.minfree,self.disk,self.enabled,self.configured,self.cams,self.loop,self.clip_seconds=prior
                self.saved_disks=previous_disks
                raise


    def configuration(self):
        return dict(limit=self.limit,minfree=self.minfree,custom_order=self.custom_order,monitor_custom=self.monitor_custom,cams=self.cams,removed=self.removed,monitors=self.monitors,
                  configured=self.configured,demo=self.media.demo,disk=self.disk,loop=self.loop,clip_seconds=self.clip_seconds,
                  destinations=list(self.destinations().values()))
    def persist(self):
        data=self.configuration()
        fd,stage=tempfile.mkstemp(dir=self.root)
        try:
            with os.fdopen(fd,'w') as f:
                json.dump(data,f,indent=2)
                f.flush(); os.fsync(f.fileno())
            os.replace(stage,self.config)
        finally:
            Path(stage).unlink(missing_ok=True)
        self.apply()
    def validate_restore(self,data,staging=False):
        # Revalidate against current LAN restrictions. Do not create another
        # State or start workers until the whole restore has been verified.
        try:
            if data['demo']!=self.media.demo or len(data['cams'])>16: raise ValueError()
            cams=[]; seen=set()
            for row in data['cams']:
                cid=row['id']
                if cid in seen or not CID.fullmatch(cid) or bool(row.get('sample'))!=self.media.demo:
                    raise ValueError()
                seen.add(cid)
                cam=validate_cam(makecam(row,row),() if self.media.demo else self.nets)
                if not staging and cam['record'] and not (self.enabled and self.configured):
                    raise InputError('Set up storage before restoring enabled cameras.')
                cams.append(cam)
            monitors=[]
            for row in data['monitors']:
                if not CID.fullmatch(row['id']): raise ValueError()
                monitors.append(monitor_record(row,row['id'],cams,monitors))
            removed={**data['removed'],**self.removed}
            for c in self.cams:
                removed[c['id']]={k:c[k] for k in ('name','days')}
            for cid in seen: removed.pop(cid,None)
            for cid,row in removed.items():
                if not CID.fullmatch(cid): raise ValueError()
                txt(row,'name'); num(row['days'],1,90)
            custom=boolean(data,'custom_order')
        except (AttributeError,KeyError,ValueError,TypeError):
            raise InputError('Backup configuration cannot be restored.') from None
        return cams,monitors,removed,custom

    def backups(self,d):
        with self.lock:
            action=d.get('action')
            if action=='create':
                return operations.snapshot(self.root,self.configuration(),txt(d,'label','',64).strip() or 'Manual backup')
            if d.get('confirm') is not True: raise InputError('Confirm the backup action.')
            key=d.get('id')
            if action=='delete':
                operations.backup_file(self.root,key).unlink()
                return dict(ok=True)
            if action!='restore': raise InputError('Choose a backup action.')
            _,data=operations.read_backup(self.root,key)
            cams,monitors,removed,custom=self.validate_restore(data)
            # Never enable loop deletion or change volumes during a restore.
            prior=self.cams,self.monitors,self.removed,self.custom_order,self.monitor_custom
            operations.snapshot(self.root,self.configuration(),'Before restore')
            self.monitor_custom=boolean(data,'monitor_custom',False)
            self.cams,self.monitors,self.removed,self.custom_order=cams,monitors,removed,custom
            try: self.persist()
            except Exception:
                self.cams,self.monitors,self.removed,self.custom_order,self.monitor_custom=prior
                raise
            self.drafts.clear()
            return dict(ok=True)

    def preset_labels(self,cam,profile,menu,rename=None):
        # GetPresets has already finished. Never wait on the network with the
        # configuration lock held, or send a display name back as PresetName.
        with self.lock:
            current=self.get(cam['id'])
            if not current or current['onvif']!=cam['onvif']:
                raise InputError('Camera changed. Reopen the controls.')
            names=current.get('preset_names',{})
            labels=names.get(profile,{})
            items=menu['presets']
            if 'removed' in menu and menu['removed'] in labels:
                labels=labels.copy()
                del labels[menu['removed']]
            elif rename is not None:
                token=txt(rename,'preset',limit=256)
                original=txt(rename,'name',limit=256)
                label=txt(rename,'label',limit=32).strip()
                if not label: raise InputError('Enter a name for this preset.')
                if not any(p['token']==token and p['name']==original for p in items):
                    raise InputError('Preset changed. Reopen the list.')
                if labels.get(token,original)!=txt(rename,'previous',limit=256):
                    raise InputError('Name changed. Reopen the list.')
                if label!=original and any(p['token']!=token and label.casefold() in
                        (p['name'].strip().casefold(),labels.get(p['token'],'').casefold()) for p in items):
                    raise InputError('That preset name is already in use.')
                labels=labels.copy()
                if label==original: labels.pop(token,None)
                else: labels[token]=label
            if labels!=names.get(profile,{}):
                names=names.copy()
                if labels: names[profile]=labels
                else: names.pop(profile,None)
                current['preset_names']=names
                previous=self.cams
                self.cams=[current if c['id']==cam['id'] else c for c in previous]
                try: self.persist()
                except Exception:
                    self.cams=previous
                    if 'removed' in menu:
                        raise InputError('Camera preset deleted, but its display name could not be cleared.')
                    raise InputError('Could not save this display name. Check recorder storage.')
            for item in items:
                item['label']=labels.get(item['token'],item['name'])
            return menu

    def order_cameras(self,data):
        with self.lock:
            previous=self.custom_order,self.cams
            custom=boolean(data,'custom',False)
            cameras={c['id']:c for c in self.cams}
            ids=checked_ids(data.get('cameras'),cameras)
            if len(ids)!=len(cameras): raise InputError('Camera list changed. Reopen the order settings.')
            self.custom_order=custom
            if custom: self.cams=[cameras[cid] for cid in ids]
            try: self.persist()
            except Exception:
                self.custom_order,self.cams=previous
                raise

    def order_monitors(self,data):
        with self.lock:
            previous=self.monitors,self.monitor_custom
            rows={m['id']:m for m in self.monitors}
            ids=checked_ids(data.get('ids'),rows)
            if len(ids)!=len(rows): raise InputError('Monitor list changed. Refresh and try again.')
            self.monitor_custom=boolean(data,'custom')
            self.monitors=[rows[i] for i in ids]
            try: self.persist()
            except Exception:
                self.monitors,self.monitor_custom=previous
                raise

    def change_monitor(self,data):
        with self.lock:
            before=self.monitors
            mid=txt(data,'id')
            if mid and not any(m['id']==mid for m in before):
                raise InputError('Monitor no longer exists')
            others=[m for m in before if m['id']!=mid]
            action=data.get('action','save')
            if action=='remove' and mid:
                self.monitors=others
            elif action=='save':
                item=monitor_record(data,mid or uuid.uuid4().hex[:16],self.cams,others)
                self.monitors=[item if m['id']==mid else m for m in before] if mid else [*before,item]
                mid=item['id']
            else: raise InputError('Unknown monitor action')
            try: self.persist()
            except Exception:
                self.monitors=before
                raise
            return mid
    def assign(self,cid,selected):
        checked_ids(selected,{m['id'] for m in self.monitors})
        result=[]
        for m in self.monitors:
            ids=list(m['cameras'])
            if m['id'] in selected:
                if cid not in ids: ids.append(cid)
            elif cid in ids: ids.remove(cid)
            result.append({**m,'cameras':ids})
        self.monitors=result
    def draft(self,auth,found):
        # Camera-supplied paths and queries can carry credentials. Keep them server-side.
        urls={}
        for key in ('main','sub'):
            url=lanurl(found[key],('rtsp',),key=='sub')
            if url and auth['onvif_user']:
                quoted=[urllib.parse.quote(auth[k],safe='') for k in ('onvif_user','onvif_password')]
                url='rtsp://'+':'.join(quoted)+'@'+url[7:]
            urls[key]=url
        token=secrets.token_urlsafe(24)
        with self.lock:
            now=time.monotonic()
            self.drafts={k:v for k,v in self.drafts.items() if v[0]>now}
            if len(self.drafts)>=16: self.drafts.pop(next(iter(self.drafts)))
            self.drafts[token]=(now+600,auth,urls)
        return dict(draft=token,sub_set=bool(urls['sub']),profile=found['profile'],
                    main_codec=found['main_codec'],sub_codec=found['sub_codec'])
    def streams(self,d,auth=None):
        if not d.get('draft'): return {}
        with self.lock:
            exp,saved,urls=self.drafts.get(txt(d,'draft'),(0,None,None))
            if exp<=time.monotonic() or (auth is not None and auth!=saved):
                raise InputError('Camera details changed or expired. Load streams again.')
            return urls
    def get(self,cid):
        with self.lock: return next((c.copy() for c in self.cams if c['id']==cid),None)

@functools.lru_cache(maxsize=256)
def duration(path,mtime,size):
    seconds=movie_seconds(path,mtime,size)
    if seconds and finalized(path,mtime,size): return seconds
    try:
        r=subprocess.run(['ffprobe','-v','error','-show_entries','format=duration',
              '-of','default=nk=1:nw=1',str(path)],capture_output=True,text=True,timeout=3,check=True)
        return max(0,float(r.stdout.strip()))
    except (ValueError,subprocess.SubprocessError,OSError): return 0

class Server(ThreadingHTTPServer):
    daemon_threads=True
    request_queue_size=48
    tls=None
    sessions=None
    accounts=None
    digest=None
    form_boxes=None
    def finish_request(self,request,client_address):
        if not self.tls: return super().finish_request(request,client_address)
        request.settimeout(10)
        try:
            with self.tls.wrap_socket(request,server_side=True) as conn:
                super().finish_request(conn,client_address)
        except (ssl.SSLError,ConnectionError,TimeoutError): pass
class App(BaseHTTPRequestHandler):
    server_version='CouchPupsNVR'
    sys_version=''
    disable_nagle_algorithm=True
    live_requests=0

    def handle_one_request(self):
        # A subsequent request may carry a new session or target a different
        # endpoint. Never inherit credentials or authorization from a prior poll.
        self.protocol_version='HTTP/1.0'
        for field in ('token','username','identity','audit'):
            self.__dict__.pop(field,None)
        try: return super().handle_one_request()
        except ConnectionError:
            # A viewer can close a reused socket while we await the next poll.
            self.close_connection=True
    def setup(self):
        self.request.settimeout(15)
        super().setup()
    def log_message(self,*args): pass
    def respond_headers(self,code,kind,length,extra=None,*,cache_control='no-store'):
        if 200<=code<300 and getattr(self,'audit',None):
            self.server.state.events.log(self.username,self.client_address[0],self.audit)
            self.audit=None
        self.send_response(code)
        self.send_header('Content-Type',kind)
        self.send_header('Content-Length',str(length))
        self.send_header('Cache-Control',cache_control)
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' blob:; media-src 'self' blob:; worker-src 'self' blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if extra:
            for k,v in extra.items(): self.send_header(k,v)
        self.end_headers()
    def json(self,code,value,extra=None):
        b=json.dumps(value,allow_nan=False,separators=(',',':')).encode()
        self.respond_headers(code,'application/json; charset=utf-8',len(b),extra)
        if self.command!='HEAD': self.wfile.write(b)
    def timeline_json(self,tracks,versions):
        return self.metadata_json(dict(tracks=tracks,versions=versions))
    def metadata_json(self,value):
        # Only compress non-secret recording metadata. Keep the original
        # tracks format for old clients and uncompressed command-line tools.
        data=json.dumps(value,allow_nan=False,separators=(',',':')).encode()
        headers={'Vary':'Accept-Encoding'}
        if len(data)>2048 and accepts_gzip(self.headers.get('Accept-Encoding','')):
            data=gzip.compress(data,compresslevel=1,mtime=0)
            headers['Content-Encoding']='gzip'
        self.respond_headers(200,'application/json; charset=utf-8',len(data),headers)
        if self.command!='HEAD': self.wfile.write(data)
    def cookie(self,token):
        value='cp_session='+token+'; Path=/; HttpOnly; SameSite=Strict'
        if self.server.tls: value+='; Secure'
        if not token: value+='; Max-Age=0'
        return {'Set-Cookie':value}

    def browser(self,peer):
        sessions=self.server.sessions
        path=urllib.parse.urlsplit(self.path).path
        match=re.search(r'(?:^|;\s*)cp_session=([0-9a-f]{64})(?:;|$)',self.headers.get('Cookie',''))
        self.token=match[1] if match else ''
        if self.command=='POST' and path in ('/api/sign-in','/api/sign-up'):
            setup=path=='/api/sign-up'
            if setup and not self.server.accounts.pending():
                self.json(409,{'error':'Setup is complete. Reload to sign in.'})
                return False
            data=self.body()
            name,pw=data.get('username'),data.get('password')
            if setup: name='admin'
            if not isinstance(name,str) or not isinstance(pw,str): raise InputError('Enter your username and password.')
            try: token=sessions.create(peer,name,pw,data if setup else None)
            except AccountError as e:
                limited=str(e).startswith('Too many')
                if setup and not limited: self.server.state.events.log('admin',peer,'First-time setup failed')
                self.json(429 if limited else 400,{'error':str(e)})
                return False
            if not token:
                known=name if self.server.accounts.lookup(name) else 'Unknown'
                self.server.state.events.log(known,peer,'Sign-in failed')
                self.json(401,{'error':'Incorrect username or password.'})
                return False
            if setup: self.server.state.events.log(name,peer,'Created administrator account')
            if name=='admin' and (self.server.state.root/'.first-login').is_file():
                (self.server.state.root/'.first-login').unlink(missing_ok=True)
            self.server.state.events.log(name,peer,'Signed in')
            if sessions.lookup(peer,self.token): sessions.end(self.token)
            self.json(200,{'ok':True},self.cookie(token))
            return False
        if self.command!='POST':
            if path=='/api/sign-in-key':
                boxes=self.server.form_boxes
                self.json(200,boxes.issue(peer) if boxes else {'key':None})
                return False
            if path in ('/favicon.svg','/app.css','/nacl-fast.min.js','/forms.js','/login.js'):
                p=WEB/path[1:]
                self.file(p,mimetypes.guess_type(p.name)[0])
                return False
        user=sessions.lookup(peer,self.token)
        if self.command!='POST' and path=='/login':
            if user:
                self.respond_headers(303,'text/plain',0,{'Location':'/#all'})
            else:
                login=WEB/'login.html'
                if self.server.accounts.pending():
                    page=login.read_bytes().replace(b'id="firstLogin" hidden',b'id="firstLogin"')
                    if not os.getenv('NVR_LEGACY_PASSWORD_FILE'):
                        command=(b'runuser -u couch-nvr -- python3 /opt/couch-pups-nvr/app.py --data /var/lib/couch-pups-nvr --setup-code'
                                 if BASE==Path('/opt/couch-pups-nvr') else b'python3 app.py --data DATA_DIRECTORY --setup-code')
                        page=page.replace(b'couch-pups-nvr setup-code',command)
                        if BASE!=Path('/opt/couch-pups-nvr'):
                            page=page.replace(b'root console',b'console as the service user').replace(b'Each code expires',b'Use your recorder data directory. Each code expires')
                    self.respond_headers(200,'text/html; charset=utf-8',len(page))
                    if self.command!='HEAD': self.wfile.write(page)
                else:
                    self.file(login,'text/html; charset=utf-8')
            return False
        if user:
            self.username,self.identity=user
            return True
        if self.command!='POST' and path in ('/','/manual'):
            self.respond_headers(303,'text/plain',0,{'Location':'/login'})
        else:
            # No WWW-Authenticate on browser responses, even for expired media.
            self.json(401,{'error':'Sign in to Couch Pups NVR'})
        return False

    def auth(self):
        ip=ipaddress.ip_address(self.client_address[0])
        if not ip.is_loopback and not any(ip in n for n in self.server.allow):
            self.json(403,{'error':'This client is not on an allowed local network'}); return False
        # Keep HTTP authentication for command-line health checks and API clients.
        # Ignore cached browser credentials, including after an explicit sign-out.
        if self.server.sessions and ('Cookie' in self.headers or self.path.startswith('/api/sign-')
                or not self.path.startswith(('/api/','/live/','/preview/','/media/','/snapshots/'))
                or ('Accept' in self.headers and self.headers.get('X-NVR-Client')!='api')):
            return self.browser(self.client_address[0])
        self.username='admin'
        self.identity=('admin',None)
        if self.server.digest:
            peer=self.client_address[0]
            principal,stale=self.server.digest.authenticate(peer,self.command,self.path,self.headers.get('Authorization',''))
            if principal:
                self.username,self.identity=principal
                return True
            self.json(401,{'error':'Sign in to Couch Pups NVR'},
                      {'WWW-Authenticate':self.server.digest.challenge(peer,stale)})
            return False
        auth=self.headers.get('Authorization','')
        if self.server.accounts:
            if auth.startswith('Basic '):
                try:
                    name,pw=base64.b64decode(auth[6:],validate=True).decode().split(':',1)
                    user=self.server.accounts.lookup(name)
                    if user and hmac.compare_digest(user[1],verifier(name,pw)):
                        self.username,self.identity=name,user
                        return True
                except ValueError: pass
        elif hmac.compare_digest(auth.encode(),self.server.auth): return True
        self.json(401,{'error':'Sign in to Couch Pups NVR'},{'WWW-Authenticate':'Basic realm="Couch Pups NVR", charset="UTF-8"'})
        return False
    def file(self,p,kind,download=None):
        if (p.parent==WEB and p.suffix in ('.js','.css','.html') and 'Range' not in self.headers
                and self.command in ('GET','HEAD')):
            info=p.stat()
            compressed=accepts_gzip(self.headers.get('Accept-Encoding',''))
            data,tag=web_asset(p,info.st_ino,info.st_mtime_ns,info.st_ctime_ns,info.st_size,compressed)
            headers={'Vary':'Accept-Encoding'}
            if compressed: headers['Content-Encoding']='gzip'
            else: headers['Accept-Ranges']='bytes'
            code,policy=200,'no-store'
            if p.suffix in ('.js','.css'):
                # Revalidate on every use, after the usual access check. Never store
                # account data, pages, camera media or API responses in this cache.
                policy='private, no-cache, must-revalidate'
                headers['ETag']=tag
                if any(t.strip() in (tag,'W/'+tag,'*') for t in self.headers.get('If-None-Match','').split(',')):
                    code=304
            self.respond_headers(code,kind,len(data),headers,cache_control=policy)
            if code==200 and self.command!='HEAD': self.wfile.write(data)
            return
        with p.open('rb') as f:
            return self.send_file(f,kind,download)
    def send_file(self,f,kind,download,patches=()):
        size=os.fstat(f.fileno()).st_size
        start,end=0,size-1; code=200
        extra={'Accept-Ranges':'bytes'}
        if download: extra['Content-Disposition']=f'attachment; filename="{download}"'
        rng=self.headers.get('Range')
        if rng:
            m=re.fullmatch(r'bytes=(\d{0,16})-(\d{0,16})',rng)
            if not m or not any(m.groups()):
                return self.json(416,{'error':'Range not satisfiable'},{'Content-Range':f'bytes */{size}'})
            lo,hi=m.groups()
            if lo: start=int(lo); end=min(int(hi),end) if hi else end
            else: start=max(0,size-int(hi))
            if not 0<=start<=end:
                return self.json(416,{'error':'Range not satisfiable'},{'Content-Range':f'bytes */{size}'})
            code=206; extra['Content-Range']=f'bytes {start}-{end}/{size}'
        remaining=max(0,end-start+1); self.respond_headers(code,kind,remaining,extra)
        if self.command=='HEAD': return
        # Preserve the patching path for timestamp repairs. Plain HTTP can
        # send ordinary MP4 byte ranges directly from the open file.
        if kind=='video/mp4' and not patches and remaining and not isinstance(self.connection,ssl.SSLSocket):
            self.wfile.flush()
            self.connection.sendfile(f,offset=start,count=remaining)
            return
        f.seek(start)
        while remaining:
            b=f.read(min(65536,remaining))
            if not b: break
            if patches: b=patch_range(b,end+1-remaining,patches)
            self.wfile.write(b); remaining-=len(b)
    def body(self):
        if self.headers.get('X-NVR-Request')!='1':
            raise InputError('Missing request header')
        if self.headers.get('Content-Type','').split(';')[0]!='application/json':
            raise InputError('Expected JSON')
        size=num(self.headers.get('Content-Length',0),2,24576 if self.server.form_boxes else 16384)
        data=json.loads(self.rfile.read(size))
        if not isinstance(data,dict): raise InputError('Expected a JSON object')
        if self.server.form_boxes:
            try: return self.server.form_boxes.open(self.client_address[0],self.path,data)
            except (TypeError,ValueError):
                raise InputError('Could not verify this form. Reload the page and try again.') from None
        return data
    def do_GET(self): self.dispatch()
    def do_HEAD(self): self.dispatch()
    def do_POST(self): self.dispatch()
    def dispatch(self):
        self.audit=None
        try:
            if not self.auth(): return
            self.route()
        except (BrokenPipeError,ConnectionResetError,TimeoutError): self.close_connection=True
        except FileNotFoundError: self.json(404,{'error':'Not found'})
        except (operations.SettingsError,archive_store.StorageError,AccountError,ExportError,InputError,json.JSONDecodeError,UnicodeDecodeError) as ex: self.json(400,{'error':str(ex)})
        except Exception as exc:
            # Avoid persisting exception text, argument values, paths or request content.
            if getattr(self,'identity',None):
                try:
                    self.server.state.events.report(self.username,self.client_address[0],'Recorder',
                        [request_failure(exc,self.command,self.path)])
                except Exception: pass
            self.json(500,{'error':'Local operation failed. Check disk permissions and camera settings.'})
    def snapshot(self,cid):
        s=self.server.state
        m=s.media
        if not m.enabled: raise InputError('Set up recording storage first.')
        if self.headers.get('X-NVR-Request')!='1' or self.headers.get('Content-Type')!='image/jpeg':
            raise InputError('Expected a snapshot.')
        size=num(self.headers.get('Content-Length',0),32,8*1024*1024)
        if not m.snapshot_slots.acquire(blocking=False):
            return self.json(429,{'error':'Snapshot busy. Try again.'})
        try:
            disk=m.disk
            image=self.rfile.read(size)
            if (len(image)!=size or not image.startswith(b'\xff\xd8\xff')
                    or not image.endswith(b'\xff\xd9')):
                raise InputError('Incomplete JPEG snapshot.')
            with s.lock,m.lock:
                if not s.get(cid): raise FileNotFoundError()
                if disk!=m.disk: raise InputError('Storage changed. Try again.')
                try: name=m.save_photo(cid,image)
                except OSError: raise InputError('Cannot save snapshot. Check recording storage.') from None
            return self.json(201,{'id':name})
        finally: m.snapshot_slots.release()

    def portable(self,path):
        s=self.server.state
        transfers=s.transfers
        owner=(self.username,self.token)
        if self.command=='GET' and path=='/api/portable':
            with transfers.busy():
                package=portable.Package(s,True)
                return self.json(200,dict(package.counts,photo_bytes=package.photo_bytes,drives=portable.options(s)))
        if self.command=='GET' and path=='/api/portable/recovery':
            return self.file(BASE/'recovery.py','application/octet-stream','recovery.py')
        if self.command=='POST' and path=='/api/portable':
            data=self.body()
            action=data.get('action')
            if action not in ('download','drive','verify','import'): raise InputError('Choose a backup action.')
            password=transfers.authorize(owner,self.identity,data)
            photos=boolean(data,'snapshots')
            if action in ('download','drive') and data.get('confirm')!=password:
                raise InputError('Backup passphrases must match.')
            if action=='drive':
                with transfers.busy():
                    package=portable.Package(s,photos)
                    result=portable.mounted_copy(s,package,data.get('target'),data.get('device'),password)
                    self.audit='Saved and verified an encrypted backup on external storage'
                    return self.json(201,result)
            return self.json(200,transfers.issue(owner,action,password,photos))
        match=re.fullmatch('/api/portable/([a-f0-9]{48})',path)
        if not match or self.command=='HEAD': raise FileNotFoundError()
        download=self.command=='GET'
        if not download and (self.headers.get('X-NVR-Request')!='1'
                or self.headers.get('Content-Type')!='application/octet-stream'
                or 'Transfer-Encoding' in self.headers):
            raise InputError('Expected an encrypted backup.')
        with transfers.busy():
            action,password,photos=transfers.take(match[1],owner,download)
            if download:
                package=portable.Package(s,photos)
                self.audit='Started an encrypted backup download'
                self.respond_headers(200,'application/octet-stream',package.size,
                    {'Content-Disposition':f'attachment; filename="{package.name}"'})
                try: package.write(self.wfile,password)
                except Exception:
                    # Close short of Content-Length. Never append a JSON error to a download.
                    self.close_connection=True
                    s.events.log(self.username,self.client_address[0],'Encrypted download interrupted')
                return
            upload=portable.Upload(self.rfile,num(self.headers.get('Content-Length'),1,2**50))
            config,counts=portable.recover(upload,password)
            self.audit='Verified an encrypted backup'
            if action=='import':
                with s.lock:
                    # Only stage an authenticated, compatible configuration for explicit Restore.
                    if len(operations.list_backups(s.root))>=29:
                        raise InputError('Free two backup slots for import and rollback.')
                    try:
                        cams,monitors,_,custom=s.validate_restore(config,staging=True)
                        config=dict(cams=cams,monitors=monitors,custom_order=custom,monitor_custom=boolean(config,'monitor_custom',False),
                                    demo=s.media.demo,removed=config['removed'])
                    except (AttributeError,KeyError,TypeError,ValueError,InputError,operations.SettingsError):
                        raise InputError('Configuration is incompatible with this recorder or its camera networks.') from None
                    operations.snapshot(s.root,config,'Imported encrypted backup')
                    self.audit='Imported a verified configuration for later restore'
            return self.json(200,counts)

    def route(self):
        u=urllib.parse.urlsplit(self.path)
        path=u.path; query=urllib.parse.parse_qs(u.query)
        s=self.server.state; m=s.media
        accounts=self.server.accounts
        admin=self.identity[0]=='admin'
        rules=access(self.identity)
        grants=rules['permissions']
        scope=rules['cameras']
        def visible(cid):
            return scope is None or cid in scope
        def accessible_monitors():
            if scope is None: return s.monitors
            return [dict(row,cameras=[i for i in row['cameras'] if visible(i)])
                    for row in s.monitors if any(visible(i) for i in row['cameras'])]
        def forbidden():
            return self.json(403,{'error':'Access denied for this account.'})
        if path=='/api/diagnostics-key' and self.command=='GET':
            boxes=self.server.form_boxes
            key=boxes.issue(self.client_address[0]) if boxes else {'key':None}
            return self.json(200,dict(key,account=self.username))
        if path=='/api/diagnostics':
            if self.command=='POST':
                body=self.body()
                if 'through' in body:
                    if not admin: return forbidden()
                    rows=s.events.diagnostics(num(body['through'],1,2**63-1))
                    if rows is not None: self.audit='Cleared diagnostics'
                else:
                    saved=s.events.browser_report(self.username,self.client_address[0],self.headers.get('User-Agent',''),body)
                    if saved=='busy': return self.json(429,{'error':'Try again in one minute.'})
                    if saved: return self.json(200,{'ok':True})
                    rows=None
            elif admin:
                latest=num(query['latest'][0],1,2**63-1) if 'latest' in query else None
                rows=s.events.diagnostics(latest=latest)
                if rows=='unchanged': return self.json(200,{'unchanged':True})
            else: return forbidden()
            if rows is None: return self.json(503,{'error':'Diagnostics storage unavailable.'})
            return self.json(200,{'items':rows})
        if path=='/api/updates/upload':
            if not admin or not getattr(self,'token',None): return forbidden()
            if (self.command!='POST' or self.headers.get('X-NVR-Request')!='1'
                    or self.headers.get('Content-Type')!='application/octet-stream'
                    or 'Transfer-Encoding' in self.headers or len(self.headers.get_all('Content-Length',[]))!=1):
                raise InputError('Expected an update file.')
            try:
                result=s.updates.upload((self.username,self.token),self.rfile,
                                        num(self.headers['Content-Length'],1,updates.MAX_UPLOAD))
            except updates.UpdateError as exc: raise InputError(str(exc)) from None
            self.audit='Verified uploaded update '+result['available']
            return self.json(200,result)
        if path=='/api/updates':
            if not admin or not getattr(self,'token',None): return forbidden()
            if self.command!='POST': return self.json(200,s.updates.status())
            data=self.body()
            action=data.get('action')
            try:
                if action=='install':
                    if data.get('confirm') is not True: raise InputError('Confirm the interruption first.')
                    s.transfers.verify_current((self.username,self.token),self.identity,data)
                upload=(data['upload'],(self.username,self.token)) if 'upload' in data else None
                s.updates.start(action,data.get('version'),data.get('daily'),upload=upload)
            except (portable.BackupError,updates.UpdateError) as exc: raise InputError(str(exc)) from None
            self.audit={'check':'Requested a GitHub update check','schedule':'Changed daily update checks',
                        'discard':'Discarded uploaded update',
                        'install':'Requested app update to '+str(data.get('version'))}[action]
            return self.json(202,s.updates.status())
        if path=='/api/portable' or path.startswith('/api/portable/'):
            if not admin or not getattr(self,'token',None): return forbidden()
            try: return self.portable(path)
            except portable.BackupError as exc: raise InputError(str(exc)) from None
            except OSError:
                raise InputError('Backup failed. Check both drives, permissions, free space and connection.') from None
        export=re.fullmatch(r'/api/exports/([a-f0-9]{16})(?:/([a-f0-9]{32})(/file|/cancel)?)?',path)
        if export:
            cid,token,action=export.groups()
            if not visible(cid) or not (admin or 'archive' in grants): return forbidden()
            owner=(getattr(self,'username',None),getattr(self,'token',None))
            if self.command=='POST':
                data=self.body()
                if not token:
                    day=num(data.get('day'),1,4102444800)
                    start=num(data.get('start'),1,4102444800)
                    end=num(data.get('end'),1,4102444800)
                    self.audit="Requested a recording export"
                    return self.json(202,s.exports.start(s,owner,cid,day,start,end))
                if action=='/cancel':
                    s.exports.lookup(token,owner,cid)
                    s.exports.remove(token)
                    return self.json(200,{'ok':True})
            elif token and action!='/cancel':
                result=s.exports.lookup(token,owner,cid,download=action=='/file')
                if not action: return self.json(200,result)
                self.audit="Downloaded a recording export"
                stream,name=result
                with stream: return self.send_file(stream,'video/mp4',name)
            raise FileNotFoundError()
        if self.command=='POST':
            if path=='/api/sign-out' and hasattr(self,'token'):
                self.body()
                self.audit="Signed out"
                self.server.sessions.end(self.token)
                return self.json(200,{'ok':True},self.cookie(''))
            photo=re.fullmatch(r'/api/snapshots/([a-f0-9]{16})',path)
            control=re.fullmatch(r'/api/cameras/([a-f0-9]{16})/(inspect|ptz)',path)
            if not admin and not (
                    path in ('/api/password','/api/profile','/api/profile/preferences')
                    or (path=='/api/monitors' and any(g in grants for g in MONITOR_GRANTS) and scope is None)
                    or (photo and 'snapshot' in grants and visible(photo[1]))
                    or (control and 'ptz' in grants and visible(control[1]))):
                return forbidden()
            if photo:
                self.audit='Saved a snapshot'
                return self.snapshot(photo[1])
            d=self.body()
            if path=='/api/profile/preferences' and accounts:
                with s.lock:
                    monitors=accessible_monitors()
                    cameras={c['id'] for c in s.cams if visible(c['id'])}
                    removed={i for i in s.removed if visible(i)}
                patch=viewing_preferences(d.get('changes'),monitors,cameras,'archive' in grants,strict=True,removed=removed)
                with accounts.lock:
                    if accounts.lookup(self.username)!=self.identity: return forbidden()
                    accounts.save_preferences(self.username,patch,boolean(d,'seed'))
                return self.json(200,dict(ok=True))
            if path=='/api/profile' and accounts:
                with accounts.lock:
                    if accounts.lookup(self.username)!=self.identity: return forbidden()
                    accounts.set_icon(self.username,d.get('icon'),d.get('color'),d.get('photo'))
                    avatar=accounts.avatar(self.username)
                return self.json(200,dict(ok=True,avatar=avatar))
            if path=='/api/alerts' and admin:
                single='id' in d
                s.events.acknowledge(num(d.get('id' if single else 'through'),1,2**63-1),single=single)
                self.audit='Cleared a notification' if single else 'Cleared notifications'
                return self.json(200,dict(ok=True))
            if path=='/api/backups' and admin:
                result=s.backups(d)
                self.audit={'create':'Created configuration backup','delete':'Removed configuration backup',
                            'restore':'Restored configuration'}[d['action']]
                return self.json(200,result)
            if control and control[2]=='ptz' and d.get('op') in ('save_preset','rename_preset','delete_preset','goto'):
                self.audit='Used or changed a PTZ preset'
            if control and control[2]=='ptz' and d.get('op') in ('save_preset','rename_preset','delete_preset') and not admin:
                return forbidden()
            protection=re.fullmatch(r'/api/clip-locks/([a-f0-9]{16})/([0-9]{10}-[a-f0-9]{8}-[0-9]{6}\.mp4)',path)
            if protection:
                if not admin: return forbidden()
                locked=d.get('locked')
                if not isinstance(locked,bool) or (not locked and d.get('confirm') is not True):
                    raise InputError('Confirm the change to clip protection.')
                try: m.protect(protection[1],protection[2],locked)
                except FileNotFoundError: raise InputError('Select a completed clip that is still available.') from None
                except OSError: raise InputError('Cannot change protection. Check recording storage.') from None
                self.audit='Locked a clip' if locked else 'Unlocked a clip'
                return self.json(200,{'locked':locked})
            delete=re.fullmatch(r'/api/snapshots/([a-f0-9]{16})/([0-9]{10}-[a-f0-9]{16}\.jpg)',path)
            if delete:
                if d.get('confirm') is not True: raise InputError('Confirm snapshot deletion.')
                with m.lock:
                    p=m.photo(delete[1],delete[2])
                    self.audit="Removed a snapshot"
                    p.unlink()
                    m.next_scan=0
                return self.json(200,{'ok':True})
            if accounts and path in ('/api/users','/api/password'):
                if path=='/api/password': d['action']='password'
                if d.get('action') in ('add','access') and d.get('cameras') is not None:
                    with s.lock: checked_ids(d['cameras'],{c['id'] for c in s.cams}|set(s.removed))
                with accounts.lock:
                    accounts.change(self.username,self.identity,d)
                    self.audit=('Changed password' if d['action']=='password' else
                                'User '+d['name']+' · '+d['action'])
                    if self.server.sessions:
                        self.server.sessions.revoke(self.username if d.get('action')=='password' else d['name'])
                return self.json(200,{'ok':True})
            if m.demo and path not in ('/api/order','/api/cameras','/api/discover','/api/storage','/api/monitors'):
                raise InputError('Real camera operations are disabled in demo mode.')
            if path=='/api/discover':
                if m.demo: return self.json(200,{'cameras':[],'demo':True})
                if not self.server.camera_nets:
                    return self.json(400,{'error':'Discovery is off until the installer sets a permitted camera subnet.'})
                if not self.server.discovery_guard.acquire(blocking=False):
                    return self.json(429,{'error':'A camera search is already running.'})
                try:
                    with s.lock:
                        known=[urllib.parse.urlsplit(c.get('onvif') or c['main']).hostname for c in s.cams]
                    cameras=discovery.find(self.server.camera_nets,self.server.discovery_interface,known=known)
                    return self.json(200,{'cameras':cameras})
                except OSError:
                    return self.json(502,{'error':'Could not send a local discovery request. Check the guest network and firewall.'})
                finally: self.server.discovery_guard.release()
            if path=='/api/camera-streams':
                old=s.get(d.get('id')) if d.get('id') else {}
                if old is None: return self.json(404,{'error':'Camera not found'})
                cam=login(d,old,self.server.camera_nets)
                if not cam['onvif']: raise InputError('Enter the ONVIF endpoint.')
                if not self.server.onvif_guard.acquire(blocking=False):
                    return self.json(429,{'error':'Another camera operation is in progress'})
                try:
                    found=Client(cam).streams()
                    return self.json(200,s.draft(cam,found))
                except urllib.error.HTTPError as e:
                    if e.code in (401,403): return self.json(502,{'error':'Camera rejected the ONVIF login. Check the account and camera time.'})
                    return self.json(502,{'error':'Camera did not accept the ONVIF request.'})
                except Exception:
                    return self.json(502,{'error':'Could not read stream profiles. Check ONVIF credentials and camera settings, or enter the RTSP URL manually.'})
                finally: self.server.onvif_guard.release()
            if path=='/api/test-stream':
                if m.demo:
                    raise InputError('Use camera setup outside synthetic demo mode to test a real stream.')
                quality=d.get('quality','main')
                if quality not in ('main','sub'): raise InputError('Unknown quality')
                old=s.get(d.get('id')) if d.get('id') else {}
                if old is None: return self.json(404,{'error':'Camera not found'})
                url=d.get('url') or s.streams(d).get(quality,old.get(quality,''))
                addr=allowed_url(lanurl(url,('rtsp',)),self.server.camera_nets)
                if not self.server.probe_guard.acquire(blocking=False):
                    return self.json(429,{'error':'Another stream test is already running.'})
                try:
                    args=['ffprobe','-v','error','-rtsp_transport','tcp','-timeout','5000000',
                        '-analyzeduration','2000000','-probesize','2000000','-select_streams','v:0',
                        '-threads','1','-skip_frame','nokey','-read_intervals','%+4','-show_frames','-show_entries','frame=width,height:stream=codec_name','-of','json','-/i','/dev/stdin']
                    res=subprocess.run(args,input=addr.encode(),capture_output=True,check=True,timeout=11,
                         env={k:os.environ[k] for k in ('HOME','PATH','LANG','LD_LIBRARY_PATH') if k in os.environ})
                    report=json.loads(res.stdout); stream=report['streams'][0]
                    if stream['codec_name'] not in ('h264','hevc'):
                        return self.json(502,{'error':'Unverified video format. Use an H.264 or H.265 RTSP stream.'})
                    frame=report['frames'][0]
                    width,height=int(frame['width']),int(frame['height'])
                    if not (width>0 and height>0): raise ValueError('No decodable video dimensions')
                    return self.json(200,{'codec':stream.get('codec_name','unknown'),'width':width,'height':height})
                except subprocess.CalledProcessError as err:
                    reason='Camera rejected the RTSP login.' if b'401' in (err.stderr or b'') else 'Camera unavailable. Check the RTSP address and login.'
                    return self.json(502,{'error':reason})
                except (subprocess.SubprocessError,ValueError,KeyError,IndexError,TypeError):
                    return self.json(502,{'error':'No video received. Check the stream URL, camera login, and RTSP setting.'})
                finally: self.server.probe_guard.release()
            if path=='/api/order':
                if accounts: raise InputError('Refresh the page to save camera order to your account.')
                self.audit='Reordered cameras'
                s.order_cameras(d)
                return self.json(200,{'ok':True})
            if path=='/api/monitors' and d.get('action')=='order':
                if not admin: return forbidden()
                s.order_monitors(d)
                self.audit='Changed monitor order'
                return self.json(200,{'ok':True})
            if path=='/api/monitors':
                needed='monitor_remove' if d.get('action')=='remove' else ('monitor_edit' if d.get('id') else 'monitor_create')
                if not admin and (scope is not None or needed not in grants): return forbidden()
                self.audit='Changed monitors'
                return self.json(200,{'ok':True,'id':s.change_monitor(d)})
            if path=='/api/cameras':
                self.audit='Updated cameras'
                mode=d.get('action','save')
                with s.lock:
                    old=s.get(d.get('id')) if d.get('id') else {}
                    if old is None: return self.json(404,{'error':'Camera not found'})
                    prior=s.cams,s.removed.copy(),s.monitors
                    if mode=='remove':
                        if not old: raise InputError('Camera not found')
                        s.cams=[c for c in s.cams if c['id']!=old['id']]
                        s.assign(old['id'],[])
                        s.removed[old['id']]={k:old[k] for k in ('name','days')}
                    elif mode=='save':
                        if len(s.cams)>=16 and not old: raise InputError('Maximum 16 cameras')
                        if m.demo and not old: raise InputError('Adding real cameras is disabled in demo mode.')
                        auth=login({'onvif':old.get('onvif',''),**d},old,self.server.camera_nets)
                        c=validate_cam(makecam({**s.streams(d,auth),**d,**auth},old),() if m.demo else self.server.camera_nets)
                        if not c['onvif'] and c['detection']['triggers']:
                            raise InputError('Switch off event-only recording before removing ONVIF.')
                        if 'schedule' in d:
                            c['schedule']=operations.schedule(d['schedule'])
                            if 'record' not in d and c['schedule']: c['record']=True
                        if c['record'] and not (s.enabled and s.configured) and not old.get('record'):
                            raise InputError('Recording is disabled until archive storage and limits are configured.')
                        if 'monitor_ids' in d: s.assign(c['id'],d['monitor_ids'])
                        s.cams=[c if x['id']==c['id'] else x for x in s.cams] if old else [*s.cams,c]
                    else: raise InputError('Unknown action')
                    try: s.persist()
                    except Exception: s.cams,s.removed,s.monitors=prior; raise
                    self.audit=('Removed camera · '+old['name'] if mode=='remove' else 'Saved camera · '+c['name'])
                    if mode=='save' and d.get('draft'): s.drafts.pop(d['draft'],None)
                return self.json(200,{'ok':True,'id':c['id'] if mode=='save' else old['id']})
            if path=='/api/storage':
                self.audit={'record':('Enabled' if d.get('enabled') else 'Disabled')+' recording',
                            'detection':'Changed detection settings','cameras':'Changed recording cameras','schedule':'Changed recording schedule',
                            'switch':'Switched archive','disconnect':'Disconnected storage',
                            'forget':'Forgot storage','add':'Added storage'}.get(d.get('action'),'Changed storage settings')
                if d.get('action') in ('record','schedule','detection'):
                    target=s.get(d.get('id'))
                    if target: self.audit+=' · '+target['name']
                try: s.storage(d)
                except OSError: raise InputError('Storage unavailable. Check the disk and NVR folder permissions.') from None
                return self.json(200,{'ok':True})
            a=control
            if a:
                c=s.get(a[1])
                if not c: return self.json(404,{'error':'Camera not found'})
                if not c['onvif']: raise InputError('Set the ONVIF endpoint in camera settings first')
                if not self.server.onvif_guard.acquire(blocking=False):
                    return self.json(429,{'error':'Another camera operation is in progress'})
                try:
                    cli=Client(c)
                    if a[2]=='inspect':
                        info=cli.info()
                        if not admin:
                            info={**{k:info[k] for k in ('Manufacturer','Model') if k in info},
                                  'profiles':[{k:p[k] for k in ('token','zoom','relative','ptz') if k in p}
                                              for p in info.get('profiles',[])]}
                        return self.json(200,info)
                    profile=txt(d,'profile',c['profile'],256)
                    if not profile: raise InputError('Select a PTZ-capable profile first')
                    op=txt(d,'op')
                    if op=='presets':
                        return self.json(200,s.preset_labels(c,profile,cli.preset_menu(profile,admin)))
                    if op in ('save_preset','rename_preset','delete_preset'):
                        if not self.server.preset_guard.acquire(blocking=False):
                            return self.json(429,{'error':'Another preset change is in progress. Try again shortly.'})
                        try:
                            current=s.get(c['id'])
                            if not current or current['onvif']!=c['onvif']:
                                raise InputError('Camera changed. Reopen the controls.')
                            if op=='rename_preset':
                                menu=cli.preset_menu(profile,admin)
                                result=s.preset_labels(c,profile,menu,d)
                            else:
                                token=txt(d,'preset',limit=256)
                                name=txt(d,'name',limit=256)
                                labels=current.get('preset_names',{}).get(profile,{})
                                if not token and any(n.casefold()==name.strip().casefold() for n in labels.values()):
                                    raise InputError('That preset name is already in use.')
                                if token and labels.get(token,name)!=txt(d,'previous',name,256):
                                    raise InputError('Name changed. Reopen the preset list.')
                                change=dict(name=name,preset=token,confirm=d.get('confirm'),remove=op=='delete_preset')
                                result=s.preset_labels(c,profile,cli.preset_menu(profile,admin,change))
                        finally: self.server.preset_guard.release()
                        return self.json(200,result)
                    if op=='goto' and not txt(d,'preset',limit=256):
                        raise InputError('Choose a position first.')
                    return self.json(200,{'presets':cli.action(op,profile,d)})
                except PresetError as e: raise InputError(str(e)) from None
                except InputError: raise
                except Exception:
                    return self.json(502,{'error':'Camera did not accept the ONVIF request. Check endpoint, credentials, camera time, and profile support.'})
                finally: self.server.onvif_guard.release()
            return self.json(404,{'error':'Not found'})
        if path=='/api/form-key' and self.server.form_boxes:
            return self.json(200,self.server.form_boxes.issue(self.client_address[0]))
        preview=re.fullmatch(r'/preview/([a-f0-9]{16})\.jpg',path)
        if preview:
            if not visible(preview[1]): return forbidden()
            c=s.get(preview[1])
            if not c: raise FileNotFoundError()
            cached=query.get('cached')==['1']
            result=m.preview(c,cached=cached)
            if not result and cached:return self.respond_headers(204,'image/jpeg',0)
            if not result: return self.json(503,{'error':'Preview unavailable'})
            captured,jpeg=result
            self.respond_headers(200,'image/jpeg',len(jpeg),{'X-Preview-Time':str(captured)})
            if self.command!='HEAD': self.wfile.write(jpeg)
            return
        compat=re.fullmatch(r'/live/([a-f0-9]{16})/compat[.]jpg',path)
        if compat:
            if not visible(compat[1]): return forbidden()
            c=s.get(compat[1])
            if not c: raise FileNotFoundError()
            frame=m.jpeg(c)
            if not frame:return self.respond_headers(204,'image/jpeg',0)
            self.respond_headers(200,'image/jpeg',len(frame))
            if self.command!='HEAD': self.wfile.write(frame)
            return
        if path=='/live/fragments':
            # One authenticated request covers the grid, even on HTTP/1.0.
            tracks=query.get('track',[])
            if self.command!='GET' or not 1<=len(tracks)<=32:
                raise InputError('Invalid live request')
            requests=[]; seen=set()
            for item in tracks:
                match=re.fullmatch(r'([a-f0-9]{16})\.(main|sub)\.([0-9]{1,16})',item)
                if not match or match.groups()[:2] in seen: raise InputError('Invalid live profile')
                cid,q,seq=match.groups()
                if not visible(cid): return forbidden()
                seen.add((cid,q))
                c=s.get(cid)
                if c: requests.append((len(seen)-1,c,q,int(seq)))
            packets=[]
            for index,c,q,seq in requests:
                try: result=m.fragments(c,q,seq)
                except OSError: continue
                if result: packets.append((index,*result))
            now=time.monotonic()
            table=[]; payload=[]
            for index,seq,updated,reset,parts in packets:
                table.append([index,seq,round(1000*(now-updated)),reset,sum(map(len,parts))])
                payload.extend(parts)
            prefix=json.dumps(table,separators=(',',':')).encode()+b'\n'
            # Reuse the browser socket only after a successful bodyless live GET.
            # All other endpoints retain one request per connection. Bound idle
            # time with the existing socket timeout and periodically retire busy sockets.
            self.live_requests+=1
            reuse=(self.request_version=='HTTP/1.1' and self.live_requests<256
                   and 'Content-Length' not in self.headers and 'Transfer-Encoding' not in self.headers
                   and all(h.strip().lower()=='keep-alive' for h in self.headers.get_all('Connection',[])))
            if reuse: self.protocol_version='HTTP/1.1'
            self.respond_headers(200,'application/octet-stream',len(prefix)+sum(map(len,payload)))
            self.wfile.write(prefix)
            for block in payload: self.wfile.write(block)
            self.close_connection=not reuse
            return
        static={'/diagnostics.js':'diagnostics.js','/favicon.svg':'favicon.svg','/settings.js':'settings.js','/direct.js':'direct.js','/nacl-fast.min.js':'nacl-fast.min.js','/':'index.html','/app.css':'app.css','/app.js':'app.js','/playback.js':'playback.js','/hls.min.js':'hls.min.js'}
        if path=='/manual':
            return self.file(WEB/'manual.html','text/html; charset=utf-8')
        if re.fullmatch(r'/guide/[a-z0-9-]+\.png',path):
            return self.file(WEB/path[1:],'image/png')
        if path=='/manual.js': return self.file(WEB/'manual.js','text/javascript')
        if path=='/manual.css': return self.file(WEB/'manual.css','text/css')
        if path in static:
            p=WEB/static[path]; return self.file(p,mimetypes.guess_type(p.name)[0] or 'application/octet-stream')
        if path in ('/api/alerts','/api/activity','/api/backups'):
            if not admin: return forbidden()
            if path=='/api/backups':
                with s.lock: return self.json(200,dict(items=operations.list_backups(s.root)))
            return self.json(200,dict(items=s.events.read(path.split('/')[-1])))
        if path=='/api/clip-locks':
            if not admin: return forbidden()
            try: items=m.protected_clips() if s.enabled else []
            except OSError: return self.json(503,{'error':'Recording storage unavailable.'})
            return self.json(200,{'items':items})
        if path=='/api/storage' and admin and s.manage_storage:
            return self.json(200,{'options':archive_store.options(s.root)})
        if path=='/api/users' and admin and accounts:
            return self.json(200,{'users':accounts.listing()})
        if path in ('/api/profile/photo','/api/users/photo') and accounts:
            owner=self.username
            if path=='/api/users/photo':
                if not admin: return forbidden()
                owner=query.get('name',[''])[0]
            with accounts.lock:
                if accounts.lookup(self.username)!=self.identity: return forbidden()
                image=accounts.avatar_image(owner,query.get('v',[None])[0])
            self.respond_headers(200,'image/jpeg',len(image))
            if self.command!='HEAD': self.wfile.write(image)
            return
        if path=='/api/status':
            with s.lock:
                cams=[public(c,m) for c in s.cams if visible(c['id'])]
                if admin:
                    for item,cam in zip(cams,s.cams):
                        item['schedule']=cam.get('schedule')
                        item['detection']=cam['detection']
                        item['event_info']=m.event_info(cam)
                        item['last_retry']=m.retries.get(cam['id'])
                if admin and s.manage_storage:
                    for item,cam in zip(cams,s.cams):
                        item['bytes_per_second']=m.recording_rate(cam)
                monitors=accessible_monitors()
                custom=s.custom_order
                removed=[dict(id=k,name=v['name']+' (removed)') for k,v in s.removed.items() if visible(k)]
            preferences=viewing_preferences(accounts.preferences.get(self.username,{}),monitors,
                {c['id'] for c in cams},'archive' in grants,removed={c['id'] for c in removed}) if accounts else {}
            account=dict(name=self.username,role=self.identity[0],avatar=accounts.avatar(self.username),**rules) if accounts else None
            if not admin:
                for c in cams:
                    ptz=bool(c.get('onvif') and 'ptz' in grants)
                    for k in ('host','onvif','onvif_user_set','onvif_password_set','days','record_h264','room'):
                        c.pop(k,None)
                    if ptz: c['onvif']=True
                    else:
                        c.pop('profile',None)
                        c.pop('ptz_axes',None)
                storage='archive' in grants or 'snapshot' in grants
                return self.json(200,dict(account=account,cameras=cams,monitors=monitors,preferences=preferences,monitor_custom=s.monitor_custom,custom_order=custom,direct=True,
                    boxed=bool(self.server.form_boxes),archive=storage and s.enabled,configured=storage and s.configured,
                    removed=removed if 'archive' in grants else [],demo=m.demo))
            used=m.bytes
            try: free=shutil.disk_usage(m.rec).free if s.enabled and m.device is not None else None
            except OSError: free=None
            return self.json(200,{'account':account,'cameras':cams,'custom_order':custom,'monitors':monitors,'preferences':preferences,'monitor_custom':s.monitor_custom,'limit':s.limit,'reserve':s.minfree,'bytes':used,
                    'direct':True,'boxed':bool(self.server.form_boxes),'free':free,'demo':m.demo,'archive':s.enabled,'configured':s.configured,
                    'manage_storage':s.manage_storage,'destinations':s.destination_list(),'target':s.disk['target'] if s.disk else None,
                    'retention':s.retention,'loop':s.loop,'clip_seconds':s.clip_seconds,'problem':m.problem,'interrupted':m.interrupted,'health':m.health.copy(),'alerts':s.events.summary(),
                    'removed':removed})
        if not admin and not path.startswith('/live/'):
            if 'archive' not in grants or not (path in ('/api/recordings','/api/snapshots','/api/timeline','/api/detections')
                    or path.startswith(('/media/','/snapshots/'))):
                return forbidden()
        if path=='/api/detections':
            start=num(query.get('from',[0])[0],0,4102444800)
            end=num(query.get('to',[4102444800])[0],1,4102444800)
            page=num(query.get('page',[0])[0],0,2000)
            kind=query.get('kind',[''])[0]
            cid=query.get('camera',[''])[0]
            markers=query.get('markers')==['1']
            if kind and kind not in detection.KINDS: raise InputError('Invalid event type')
            if cid and not visible(cid): return forbidden()
            if cid and not CID.fullmatch(cid): raise InputError('Invalid camera')
            if end<=start or (markers and end-start>27*3600): raise InputError('Invalid event interval')
            allowed=[cid] if cid else scope
            grouped=query.get('grouped')==['1']
            if markers and grouped and query.get('delta')==['1']:
                known=query.get('known',[''])[0]
                return self.metadata_json(s.events.marker_changes(allowed,start,end,kind,known))
            rows=s.events.detections(allowed,start,end,kind,page,markers,grouped=grouped)
            if markers: return self.metadata_json({'items':rows})
            return self.json(200,{'items':rows[:40],'more':len(rows)>40})
        if 'download' in query:
            if path.startswith('/media/'): self.audit='Downloaded a recording'
            if path.startswith('/snapshots/'): self.audit='Downloaded a snapshot'
        photo=re.fullmatch(r'/snapshots/([a-f0-9]{16})/([0-9]{10}-[a-f0-9]{16}\.jpg)',path)
        if photo:
            if not visible(photo[1]): return forbidden()
            with m.lock: p=m.photo(photo[1],photo[2])
            return self.file(p,'image/jpeg',p.name if 'download' in query else None)
        if path in ('/api/recordings','/api/snapshots','/api/timeline'):
            snapshots=path=='/api/snapshots'
            cid=query.get('camera',[''])[0]; day=query.get('day',[''])[0]
            if cid and not visible(cid): return forbidden()
            if cid and not CID.fullmatch(cid): raise InputError('Invalid camera')
            if day and not re.fullmatch(r'\d{4}-\d{2}-\d{2}',day): raise InputError('Invalid date')
            page=num(query.get('page',[0])[0],0,10000); items=[]
            lower=query.get('from',[''])[0]; upper=query.get('to',[''])[0]
            if lower or upper:
                start=num(lower,0,4102444800); end=num(upper,0,4102444800)
                if not 0<end-start<=27*3600: raise InputError('Invalid recording day interval')
            else: start,end=0,4102444800
            if path=='/api/timeline':
                if not start: raise InputError('Select a recording day.')
                # No server-side session cache. Only a browser already holding
                # a track can request its omission. Recheck scope on every poll.
                known=set(query.get('known',[''])[0].split(',')[:64])
                def include(camera): return visible(camera) and (not cid or camera==cid)
                try:
                    with m.lock:
                        if not s.enabled: return self.timeline_json({},{})
                        versions=m.timeline_versions(include,start,end)
                        changed={k for k,v in versions.items() if v not in known}
                        if changed:
                            index=TimelineIndex(m)
                            index.scan(m,changed.__contains__,start)
                            active=m.active(include=changed.__contains__)
                except OSError: return self.json(503,{'error':'Recording storage unavailable.'})
                tracks=index.tracks(active,start,end) if changed else {}
                return self.timeline_json(tracks,versions)
            with s.lock:
                names={k:v['name']+' (removed)' for k,v in s.removed.items()}
                names.update({c['id']:c['name'] for c in s.cams})
            with m.lock:
                if not s.enabled: return self.json(200,{'items':[],'more':False,'total':0})
                def include(camera): return visible(camera) and (not cid or camera==cid)
                try:
                    files=m.files(include=include,photos=snapshots,window=(start,end))
                    active=set() if snapshots else m.active(include=include)
                except OSError: return self.json(503,{'error':'Recording storage unavailable.'})
            # Count all matching items for pagination but only retain the requested page.
            total=0
            ordered=files if snapshots and query.get('order')==['old'] else reversed(files)
            for mt,sz,p in ordered:
                if sz<=0 or p in active: continue
                if day and datetime.datetime.fromtimestamp(mt,datetime.timezone.utc).date().isoformat()!=day: continue
                if not snapshots and not finalized(p,mt,sz): continue
                total+=1
                if not page*20<total<=(page+1)*20: continue
                # Finalized recording time is file modification time; no synchronous probe per grid row.
                items.append({'id':p.name,'camera':p.parent.name,'name':names.get(p.parent.name,'Removed camera'),
                              'ended_at':mt,'bytes':sz})
            return self.json(200,{'items':items,'total':total,'more':total>(page+1)*20})
        a=re.fullmatch(r'/media/([a-f0-9]{16})/(\d{10}-[a-f0-9]{8}-\d{6}\.mp4)',path)
        if a:
            if not visible(a[1]): return forbidden()
            with m.lock:
                if not s.enabled: raise FileNotFoundError()
                try: m.check_disk()
                except OSError: return self.json(503,{'error':'Recording storage unavailable.'})
                p=m.rec/a[1]/a[2]
                if p in m.active(p): return self.json(423,{'error':'Recording is still being written'})
            if not m.safe_clip(p) or m.rec.is_symlink() or m.rec.stat().st_dev!=m.device: raise FileNotFoundError()
            with p.open('rb') as stream:
                st=os.fstat(stream.fileno())
                if duration(p,st.st_mtime,st.st_size)==0:
                    return self.json(422,{'error':'Segment was interrupted before it finalized'})
                _,_,patches=playback_info(p,st.st_mtime,st.st_size)
                return self.send_file(stream,'video/mp4',a[2] if 'download' in query else None,patches)
        a=re.fullmatch(r'/live/([a-f0-9]{16})/(main|sub)/(master\.m3u8|index\.m3u8|seg-\d+\.ts)',path)
        if a:
            if not visible(a[1]): return forbidden()
            c=s.get(a[1])
            if not c: raise FileNotFoundError()
            if not m.keep_live(c,a[2]):
                return self.json(503,{'error':'Camera reconnecting'},{'Retry-After':'2'})
            if a[3]=='master.m3u8':
                # A separate master keeps the first media playlist refresh on
                # the segment cadence. The single variant has no ABR switching.
                peak=8000000 if a[2]=='main' else 2000000
                body=f'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH={peak}\nindex.m3u8\n'.encode()
                self.respond_headers(200,'application/vnd.apple.mpegurl',len(body))
                if self.command!='HEAD': self.wfile.write(body)
                return
            p=m.live/a[1]/a[2]/a[3]
            # Avoid rounding the first keyframe wait up to a browser retry interval.
            if a[3]=='index.m3u8' and not p.exists():
                deadline=time.monotonic()+3
                while not p.exists() and time.monotonic()<deadline and not m.stopflag.wait(.08): pass
            if p.is_symlink() or not p.exists(): return self.json(503,{'error':'Waiting for camera video'},{'Retry-After':'2'})
            return self.file(p,'application/vnd.apple.mpegurl' if a[3].endswith('m3u8') else 'video/mp2t')
        return self.json(404,{'error':'Not found'})

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--bind',default=os.getenv('NVR_BIND','127.0.0.1'))
    p.add_argument('--port',type=int,default=int(os.getenv('NVR_PORT','8787')))
    p.add_argument('--data',default=os.getenv('NVR_DATA','./data'))
    p.add_argument('--demo',action='store_true')
    p.add_argument('--segment',type=int,default=int(os.getenv('NVR_SEGMENT_SECONDS','60')))
    p.add_argument('--setup-code',action='store_true',help='Issue a one-time code on the recorder console')
    a=p.parse_args()
    root=Path(a.data).resolve()
    if a.setup_code:
        import sys
        if not sys.stdout.isatty(): p.error('Use a private terminal on the recorder.')
        try: print('Setup code (valid for 15 minutes):',issue_setup_code(root))
        except (AccountError,OSError) as e: p.error(str(e))
        return
    legacy=os.getenv('NVR_LEGACY_PASSWORD_FILE')
    if legacy and Path(legacy).exists():
        os.environ.update(NVR_PASSWORD_FILE=legacy,NVR_MANAGE_PASSWORD_FILE='1')
    pw=os.getenv('NVR_PASSWORD','')
    if not pw and os.getenv('NVR_PASSWORD_FILE'):
        pw=Path(os.environ['NVR_PASSWORD_FILE']).read_text().rstrip('\r\n')
    if a.demo and a.bind not in ('127.0.0.1','localhost'):
        p.error('Demo mode binds to local loopback only')
    if 'NVR_PASSWORD' not in os.environ and 'NVR_PASSWORD_FILE' not in os.environ:
        pw=None
    elif len(pw)<MIN_PASSWORD or any(ord(ch)<32 for ch in pw):
        p.error(f'Set NVR_PASSWORD or NVR_PASSWORD_FILE to a password of at least {MIN_PASSWORD} characters')
    try:
        nets=tuple(ipaddress.ip_network(x.strip()) for x in os.getenv('NVR_ALLOW_SUBNETS','').split(',') if x.strip())
        if any(not any(n.subnet_of(lan) for lan in (*LAN,ipaddress.ip_network('100.64.0.0/10'))) for n in nets): raise ValueError()
    except (ValueError,TypeError): p.error('NVR_ALLOW_SUBNETS must be comma-separated private IPv4 networks')
    if a.bind not in ('127.0.0.1','localhost') and not nets:
        p.error('Binding to LAN requires NVR_ALLOW_SUBNETS with your trusted subnet')
    if not (4<=a.segment<=900): p.error('Segment length must be 4–900 seconds')
    if not (shutil.which('ffmpeg') and shutil.which('ffprobe')): p.error('FFmpeg and ffprobe are required')
    if not (WEB/'hls.min.js').is_file(): p.error('Local hls.js bundle is missing')
    os.umask(0o077)
    tls=None
    lan_http=os.getenv('NVR_LAN_HTTP')=='1'
    if lan_http:
        if os.getenv('NVR_TLS_CERT') or os.getenv('NVR_TLS_KEY'):
            p.error('Choose either TLS or explicit LAN HTTP, never both')
        try: address=ipaddress.IPv4Address(a.bind)
        except ValueError: p.error('Use a specific private IPv4 address')
        if not address.is_loopback and not any(address in network for network in LAN):
            p.error('Use a specific private IPv4 address')
        if not (WEB/'nacl-fast.min.js').is_file(): p.error('Local form protection library missing')
        from lan_http import Digest, FormBoxes
        try: boxes=FormBoxes()
        except (RuntimeError,OSError): p.error('LAN HTTP requires libsodium for camera forms')
    elif a.bind not in ('127.0.0.1','localhost') or os.getenv('NVR_TLS_CERT'):
        try:
            if a.bind!='localhost' and not any(ipaddress.IPv4Address(a.bind) in net for net in (*LAN,ipaddress.ip_network('127.0.0.0/8'))):
                raise ValueError()
            tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.minimum_version=ssl.TLSVersion.TLSv1_2
            tls.load_cert_chain(os.environ['NVR_TLS_CERT'],os.environ['NVR_TLS_KEY'])
        except (OSError,KeyError,ValueError):
            p.error('Use a specific private LAN address and set NVR_TLS_CERT and NVR_TLS_KEY for HTTPS.')
    srv=Server((a.bind,a.port),App); srv.tls=tls
    try:
        srv.camera_nets=discovery.nets(os.getenv('NVR_CAMERA_SUBNETS',''))
        srv.discovery_interface=os.getenv('NVR_DISCOVERY_INTERFACE','')
        if srv.discovery_interface and not any(ipaddress.IPv4Address(srv.discovery_interface) in n for n in LAN):
            raise ValueError()
    except ValueError: p.error('Invalid camera subnet or discovery interface')
    srv.discovery_guard=threading.Lock(); srv.probe_guard=threading.Lock()
    if lan_http:
        srv.form_boxes=boxes
    srv.allow=nets; srv.onvif_guard=threading.BoundedSemaphore(3)
    srv.preset_guard=threading.Lock()
    archive=None
    if not a.demo and os.getenv('NVR_ARCHIVE'):
        archive=Path(os.environ['NVR_ARCHIVE'])
        if not archive.is_absolute() or archive.resolve()!=archive: p.error('Use an absolute archive path without symlinks.')
    if pw is None: prepare_owner(root)
    srv.state=State(root,a.demo,a.segment,srv.camera_nets,archive,
                    os.getenv('NVR_AUTO_DELETE')=='1')
    managed=None
    if os.getenv('NVR_MANAGE_PASSWORD_FILE')=='1':
        if not os.getenv('NVR_PASSWORD_FILE') or os.getenv('NVR_PASSWORD'):
            p.error('Managing a password file requires a single file-based login.')
        managed=Path(os.environ['NVR_PASSWORD_FILE'])
        if managed.is_symlink() or managed.stat().st_mode & 0o077 or managed.stat().st_uid!=os.getuid():
            p.error('Use a private admin password file owned by the recorder.')
    srv.accounts=Accounts(srv.state.root,pw,managed)
    srv.sessions=Sessions(srv.accounts)
    updates.setup(srv.state)
    if not a.demo: srv.state.media.link_thread.start()
    if lan_http: srv.digest=Digest(pw,srv.accounts)
    def shutdown(*args): threading.Thread(target=srv.shutdown,daemon=True).start()
    for sig in (signal.SIGINT,signal.SIGTERM): signal.signal(sig,shutdown)
    scheme='https' if tls else 'http'
    print(f'Couch Pups NVR ready on {scheme}://{a.bind}:{a.port}',flush=True)
    try: srv.serve_forever()
    finally: srv.server_close(); srv.state.media.close(); srv.state.exports.close(); srv.state.lease.close()
if __name__=='__main__': main()
