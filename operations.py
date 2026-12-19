"""Local recorder events, weekly recording windows and private config snapshots."""
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import threading
import time
from contextlib import closing
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from accounts import private_replace


class SettingsError(Exception):
    pass


def schedule(value):
    if value is None:
        return None
    if not isinstance(value,dict):
        raise SettingsError('Choose a weekly schedule.')
    zone=value.get('zone')
    try:
        if not isinstance(zone,str) or len(zone)>80: raise ValueError()
        ZoneInfo(zone)
    except (ValueError,ZoneInfoNotFoundError,OSError):
        raise SettingsError('Choose a recognized time zone.') from None
    windows=value.get('windows')
    if not isinstance(windows,list) or not 1<=len(windows)<=14:
        raise SettingsError('Set between one and fourteen time windows.')
    result=[]
    for row in windows:
        if not isinstance(row,dict): raise SettingsError('Check the time windows.')
        days=row.get('days')
        if (not isinstance(days,list) or not days or len(days)>7 or
                any(type(n)!=int or n not in range(7) for n in days)):
            raise SettingsError('Choose at least one day per window.')
        start,end=row.get('start'),row.get('end')
        if any(not isinstance(v,str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',v,re.ASCII)
               for v in (start,end)) or start==end:
            raise SettingsError('Choose different start and end times.')
        result.append(dict(start=start,end=end,days=sorted(set(days))))
    return dict(zone=zone,windows=result)


def due(camera,stamp=None):
    if not camera.get('record'): return False
    plan=camera.get('schedule')
    if not plan: return True
    local=dt.datetime.fromtimestamp(time.time() if stamp is None else stamp,ZoneInfo(plan['zone']))
    day,clock=local.weekday(),local.strftime('%H:%M')
    for row in plan['windows']:
        days,a,b=row['days'],row['start'],row['end']
        if a<b:
            if day in days and a<=clock<b: return True
        elif (day in days and clock>=a) or ((day-1)%7 in days and clock<b):
            return True
    return False


DIAGNOSTIC_FIELDS={
    'kind':('Script error','Unhandled rejection','Recorder unreachable','Server error','Video error','Resource failed',
            'Low delay failed','Buffered playback stalled','Buffered playback failed','Playlist unavailable'),
    'screen':('Home','Monitor','Camera','Playback','Settings','Administration','Starting','Manual'),
    'type':('','Error','TypeError','ReferenceError','SyntaxError','RangeError','InvalidStateError','NotAllowedError',
            'SecurityError','NetworkError','QuotaExceededError','AbortError'),
    'file':('','app.js','settings.js','direct.js','playback.js','forms.js','hls.min.js','nacl-fast.min.js','manual.js','diagnostics.js')
}


# Browser details are fixed tokens. Even failed requests and offline retries
# must never forward arbitrary exception text, URLs, or form values.
PLAYER_DETAILS={
    'startupTimeout','progressTimeout','manifestLoadError','manifestLoadTimeOut',
    'manifestParsingError','manifestIncompatibleCodecsError','levelLoadError',
    'levelLoadTimeOut','fragLoadError','fragLoadTimeOut','fragParsingError',
    'bufferAppendError','bufferFullError','bufferAddCodecError','bufferStalledError',
    'mediaError','networkError','otherError','muxError','keySystemError'
}
BROWSER_DETAILS=PLAYER_DETAILS|{'nullRead','undefinedRead','notFunction','notDefined',
    'fetchFailed','quota','blockedPlay','invalidJson','scriptLoad','styleLoad'}

DETECTION_GAP=60
DETECTION_HISTORY=30*86400

def group_detections(rows,active,start,end,now):
    """Newest first. Keep each camera and event type independent, even when interleaved."""
    latest={}
    groups=[]
    for event_id,camera,kind,at,ended in rows:
        key=camera,kind
        tick=active.get(event_id,0)
        ongoing=bool(tick and now-15<=tick<end)
        last=max(at,ended,tick)
        if last<start: continue
        first=max(at,start)
        group=latest.get(key)
        if group and group['at']-last<=DETECTION_GAP:
            group['at']=first
            group['count']+=1
        else:
            latest[key]=dict(camera=camera,kind=kind,at=first,until=min(last,end-1),
                             count=1,ongoing=ongoing)
            groups.append(latest[key])
    groups.sort(key=lambda g:g['until'],reverse=True)
    return groups


class Events:
    """Bounded history on the system disk, independent of the recording mount."""
    def __init__(self,root):
        self.path=root/'events.sqlite'
        self.lock=threading.RLock()
        self.active={}
        self.pending={}
        self.report_limits={}
        self.live_detections={}
        self.marker_lock=threading.Lock()
        self.marker_snapshots={}
        self.failed=False
        self.next_try=0
        self.revision=0
        self.unread=self.latest=0
        self.ready=False
        self._run(lambda db: None)

    def _run(self,fn):
        with self.lock:
            if time.monotonic()<self.next_try: return
            try:
                if self.path.is_symlink(): raise OSError()
                if not self.path.exists():
                    os.close(os.open(self.path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600))
                with closing(sqlite3.connect(self.path,timeout=.25)) as db:
                    db.row_factory=sqlite3.Row
                    with db:
                        if not self.ready:
                            db.execute('CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT, message TEXT, opened INTEGER, closed INTEGER, seen INTEGER DEFAULT 0)')
                            db.execute('CREATE TABLE IF NOT EXISTS activity(id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER, actor TEXT, peer TEXT, action TEXT)')
                            db.execute("""CREATE TABLE IF NOT EXISTS diagnostics(id INTEGER PRIMARY KEY AUTOINCREMENT,
                                actor TEXT, peer TEXT, device TEXT, kind TEXT, screen TEXT, type TEXT, file TEXT,
                                line INTEGER, col INTEGER, code INTEGER, at INTEGER, received INTEGER, count INTEGER)""")
                            if not any(c['name']=='detail' for c in db.execute('PRAGMA table_info(diagnostics)')):
                                db.execute("ALTER TABLE diagnostics ADD COLUMN detail TEXT NOT NULL DEFAULT ''")
                            db.execute('CREATE TABLE IF NOT EXISTS receipts(actor TEXT,peer TEXT,batch TEXT,UNIQUE(actor,peer,batch))')
                            db.execute('CREATE TABLE IF NOT EXISTS detections(id INTEGER PRIMARY KEY AUTOINCREMENT, camera TEXT, kind TEXT, at INTEGER)')
                            if not any(c['name']=='ended' for c in db.execute('PRAGMA table_info(detections)')):
                                db.execute('ALTER TABLE detections ADD COLUMN ended INTEGER NOT NULL DEFAULT 0')
                            db.execute('CREATE INDEX IF NOT EXISTS detection_time ON detections(at)')
                            db.execute('CREATE INDEX IF NOT EXISTS detection_end ON detections(ended) WHERE ended>at')
                            self.active={r['key']:dict(r) for r in db.execute('SELECT * FROM alerts WHERE closed IS NULL')}
                            self.unread,self.latest=db.execute('SELECT count(*),max(id) FROM alerts WHERE seen=0').fetchone()
                        result=fn(db)
                self.ready=True
                self.failed=False
                return result
            except (OSError,sqlite3.Error):
                # The recorder must continue even with an unwritable history file.
                self.failed=True
                self.ready=False
                self.next_try=time.monotonic()+30

    def diagnostics(self, through=None, latest=None):
        def read(db):
            if through is not None:
                db.execute('DELETE FROM diagnostics WHERE id<=?',(through,))
            if latest is not None and db.execute('SELECT max(id) FROM diagnostics').fetchone()[0]==latest:
                return 'unchanged'
            return [dict(r) for r in db.execute('SELECT * FROM diagnostics ORDER BY id DESC')]
        return self._run(read)

    def report(self, actor, peer, device, rows, batch=None):
        """Deduplicate retries. Only the recorder supplies identity and receipt time."""
        now=int(time.time()*1000)
        def save(db):
            if batch:
                if db.execute('SELECT 1 FROM receipts WHERE actor=? AND peer=? AND batch=?',
                              (actor,peer,batch)).fetchone(): return True
                db.execute('INSERT INTO receipts VALUES (?,?,?)',(actor,peer,batch))
                db.execute('DELETE FROM receipts WHERE rowid <= (SELECT max(rowid)-1000 FROM receipts)')
            for r in rows:
                fields=(actor,peer,device,r['kind'],r['screen'],r['type'],r['file'],r['line'],r['column'],r['code'],r.get('detail',''))
                last=db.execute("""SELECT id,count FROM diagnostics WHERE actor=? AND peer=? AND device=?
                    AND kind=? AND screen=? AND type=? AND file=? AND line=? AND col=? AND code=? AND detail=?
                    AND received>=? AND abs(at-?)<60000 ORDER BY id DESC LIMIT 1""",(*fields,now-60000,r['at'])).fetchone()
                count=r['count']
                if last:
                    count+=last['count']
                    db.execute('DELETE FROM diagnostics WHERE id=?',(last['id'],))
                saved=db.execute("""INSERT INTO diagnostics(actor,peer,device,kind,screen,type,file,line,col,code,detail,at,received,count)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",(*fields,r['at'],now,count))
                # Keep one unread notice per device/account/category. Only recorder
                # health issues with a real start and end belong in the active set.
                stamp=now//1000
                group=hashlib.sha256(json.dumps(fields[:4]).encode()).hexdigest()[:24]
                prefix='diagnostic/'+group+'/'
                key=prefix+str(saved.lastrowid)
                label=device if device=='Recorder' else device+' · '+peer
                message=' · '.join([r['kind'],r['screen'],actor,label])
                updated=db.execute("""UPDATE alerts SET key=?,message=?,closed=?
                    WHERE seen=0 AND key LIKE ?""",(key,message,stamp,prefix+'%'))
                if not updated.rowcount:
                    db.execute('INSERT INTO alerts(key,message,opened,closed) VALUES(?,?,?,?)',
                               (key,message,stamp,stamp))
            self._trim(db)
            db.execute('DELETE FROM diagnostics WHERE id <= (SELECT id FROM diagnostics ORDER BY id DESC LIMIT 1 OFFSET 500)')
            return True
        with self.lock:
            result=self._run(save)
            if result: self._refresh()
            return result

    def browser_report(self,actor,peer,agent,data):
        if (not isinstance(data.get('batch'),str) or not re.fullmatch('[0-9a-f]{32}',data['batch'])
                or not isinstance(data.get('rows'),list) or not 1<=len(data['rows'])<=12):
            raise SettingsError('Invalid report.')
        rows=[]
        for r in data['rows']:
            if not isinstance(r,dict) or set(r)-{'detail'}!=set(DIAGNOSTIC_FIELDS)|{'at','line','column','code','count'}:
                raise SettingsError('Invalid report fields.')
            if 'detail' in r and (not isinstance(r['detail'],str) or r['detail'] not in BROWSER_DETAILS):
                raise SettingsError('Invalid report detail.')
            for field,allowed in DIAGNOSTIC_FIELDS.items():
                if r[field] not in allowed: raise SettingsError('Invalid category.')
            for field,lo,hi in [('at',1,8640000000000000),('line',0,10000000),('column',0,10000000),
                                ('code',0,599),('count',1,9999)]:
                if type(r[field])!=int or not lo<=r[field]<=hi: raise SettingsError('Invalid report value.')
            rows.append(r)
        browser=next((name for tag,name in [('Edg/','Edge'),('Firefox/','Firefox'),('FxiOS/','Firefox'),
            ('Chrome/','Chrome'),('CriOS/','Chrome'),('Safari/','Safari')] if tag in agent),'Browser')
        platform=next((name for name in ('iPhone','iPad','Android','Windows','Macintosh','Linux') if name in agent),'')
        with self.lock:
            now=time.monotonic()
            self.report_limits={k:v for k,v in self.report_limits.items() if v[0]>now}
            until,n=self.report_limits.get(peer,(now+60,0))
            if n>=30: return 'busy'
            self.report_limits[peer]=(until,n+1)
            return self.report(actor,peer,(browser+' '+platform).strip(),rows,data['batch'])

    def log(self,actor,peer,action):
        stamp=int(time.time())
        def save(db):
            db.execute('INSERT INTO activity(at,actor,peer,action) VALUES(?,?,?,?)',
                       (stamp,actor,peer,action))
            db.execute('DELETE FROM activity WHERE id <= (SELECT max(id)-2000 FROM activity)')
            if action!='Sign-in failed': return False
            # One historical notification per burst, never include entered names.
            key='signin/'+peer
            if db.execute('SELECT 1 FROM alerts WHERE key=? AND opened>?',(key,stamp-300)).fetchone():
                return False
            count=db.execute('SELECT count(*) FROM activity WHERE peer=? AND action=? AND at>?',
                             (peer,action,stamp-300)).fetchone()[0]
            if count<5: return False
            db.execute('INSERT INTO alerts(key,message,opened,closed) VALUES(?,?,?,?)',
                       (key,'Repeated sign-in failures · '+peer+' · 5 or more in 5 minutes',stamp,stamp))
            self._trim(db)
            return True
        with self.lock:
            if self._run(save): self._refresh()

    def _refresh(self):
        self.ready=False
        self._run(lambda db: None)
        self.revision+=1

    @staticmethod
    def _trim(db):
        db.execute('DELETE FROM alerts WHERE closed IS NOT NULL AND seen=1 AND id NOT IN (SELECT id FROM alerts WHERE closed IS NOT NULL AND seen=1 ORDER BY id DESC LIMIT 300)')

    def read(self,kind):
        def load(db):
            if kind=='activity':
                return [dict(r) for r in db.execute('SELECT * FROM activity ORDER BY id DESC LIMIT 2000')]
            return [dict(r) for r in db.execute('SELECT * FROM alerts ORDER BY closed IS NULL DESC,id DESC')]
        rows=self._run(load)
        if rows is None: raise SettingsError('History is unavailable. Check the system disk.')
        return rows

    def summary(self):
        with self.lock:
            return dict(active=[r.copy() for r in self.active.values()],unread=self.unread,latest=self.latest,
                        failed=self.failed,revision=self.revision)

    def acknowledge(self,through,*,single=False):
        def mark(db):
            db.execute('UPDATE alerts SET seen=1 WHERE id=?' if single else
                       'UPDATE alerts SET seen=1 WHERE id<=?',(through,))
            self._trim(db)
            return True
        with self.lock:
            if not self._run(mark): raise SettingsError('Could not update alert history.')
            self._refresh()

    def update_notice(self,version):
        """One shared notification per version, even after Clear all or a restart."""
        def save(db):
            db.execute("CREATE TABLE IF NOT EXISTS update_notice(version TEXT)")
            if version and db.execute("SELECT 1 FROM update_notice WHERE version=?",(version,)).fetchone():
                return False
            changed=db.execute("UPDATE alerts SET seen=1 WHERE key LIKE 'update/%' AND seen=0").rowcount
            if version:
                db.execute("DELETE FROM update_notice")
                db.execute("INSERT INTO update_notice VALUES(?)",(version,))
                stamp=int(time.time())
                db.execute("INSERT INTO alerts(key,message,opened,closed) VALUES(?,?,?,?)",
                           ('update/'+version,'Couch Pups NVR '+version+' is available',stamp,stamp))
            self._trim(db)
            return changed or bool(version)
        with self.lock:
            if self._run(save): self._refresh()

    def detect(self,camera,kind,stamp,notify):
        def save(db):
            cid=camera['id']
            row=db.execute('INSERT INTO detections(camera,kind,at) VALUES(?,?,?)',(cid,kind,stamp))
            if row.lastrowid%100==1:
                db.execute('DELETE FROM detections WHERE id<=?',(row.lastrowid-50000,))
                db.execute('DELETE FROM detections WHERE at<?',(stamp-DETECTION_HISTORY,))
            if notify:
                # One unread notice per camera and type. A fresh id prevents
                # a clear-through request from swallowing a newer event.
                key='detection/'+cid+'/'+kind
                db.execute('DELETE FROM alerts WHERE key=? AND seen=0',(key,))
                db.execute('INSERT INTO alerts(key,message,opened,closed) VALUES(?,?,?,?)',
                    (key,camera['name']+' · '+kind.title()+' detected',stamp,stamp))
            return row.lastrowid
        with self.lock:
            event_id=self._run(save)
            if event_id and notify: self._refresh()
            return event_id

    def detection_progress(self,event_id,stamp,finished=False):
        # Live duration uses the last healthy pull. Write once on release
        # rather than writing to the system disk on every camera poll.
        with self.lock:
            if finished:
                self.live_detections.pop(event_id,None)
                self._run(lambda db:db.execute('UPDATE detections SET ended=? WHERE id=?',(stamp,event_id)))
            else:
                self.live_detections[event_id]=stamp

    def marker_changes(self,visible,start,end,kind,known):
        # Only a matching visibility scope and interval can reuse browser rows.
        scope=(None if visible is None else tuple(sorted(visible)),start,end,kind)
        with self.marker_lock:
            previous=self.marker_snapshots.get(known)
        if previous and previous[0]!=scope: previous=None
        with self.lock:
            now=int(time.time())
            # Sample before the read. Cross-process writes, ongoing durations,
            # freshness expiry and the moving retention boundary invalidate reuse.
            stamp=None
            if self.ready and not self.failed:
                try:
                    info=self.path.lstat()
                    if stat.S_ISREG(info.st_mode) and not self.path.with_name(self.path.name+'-wal').exists():
                        live=tuple((i,t,t>=now-15) for i,t in self.live_detections.items())
                        stamp=(info.st_dev,info.st_ino,info.st_ctime_ns,info.st_mtime_ns,info.st_size,
                               live,max(start,now-DETECTION_HISTORY))
                except OSError: pass
            if stamp and previous and previous[1]==stamp:
                return dict(version=known,unchanged=True)
            rows=self.detections(visible,start,end,kind,markers=True,grouped=True)

        # Keep the exact server order, including ties. A changed run sends its
        # new rows, an unchanged run just references the previous response.
        keys=tuple((r['camera'],r['kind'],r['at'],r['until'],r['count'],r['ongoing']) for r in rows)
        version=secrets.token_hex(12)
        with self.marker_lock:
            while self.marker_snapshots and (len(self.marker_snapshots)>=8 or
                    sum(len(v[2]) for v in self.marker_snapshots.values())+len(keys)>100200):
                self.marker_snapshots.pop(next(iter(self.marker_snapshots)))
            self.marker_snapshots[version]=(scope,stamp,keys)
        if not previous: return dict(version=version,items=rows)
        if keys==previous[2]: return dict(version=version,unchanged=True)
        offsets={key:i for i,key in enumerate(previous[2])}
        reuse=[]; items=[]
        for i,key in enumerate(keys):
            old=offsets.get(key)
            if old is None: items.append(rows[i])
            elif reuse and reuse[-1][0]+reuse[-1][2]==i and reuse[-1][1]+reuse[-1][2]==old:
                reuse[-1][2]+=1
            else: reuse.append([i,old,1])
        return dict(version=version,items=items,reuse=reuse)

    def detections(self,visible,start,end,kind='',page=0,markers=False,grouped=False):
        now=int(time.time())
        start=max(start,now-DETECTION_HISTORY)
        def load(db):
            source='detections'
            where='at>=? AND at<?'
            args=[start,end]
            if grouped and (end-start>27*3600 or start<now-DETECTION_HISTORY//2):
                # For full history and older dates, scanning by start time avoids
                # walking the end index over most of the remaining history.
                live=list(self.live_detections)
                carry=' OR id IN ('+','.join('?' for _ in live)+')' if live else ''
                where='at<? AND (at>=? OR ended>=?'+carry+')'
                args=[end,start,start,*live]
            elif grouped:
                # Keep the common day lookup bounded. Earlier events only matter
                # if they continued across the boundary or are still live.
                before=min(start,end)
                parts=['SELECT * FROM detections WHERE at>=? AND at<?',
                       'SELECT * FROM detections INDEXED BY detection_end WHERE ended>at AND ended>=? AND at<?']
                args.extend([start,before])
                if self.live_detections:
                    slots=','.join('?' for _ in self.live_detections)
                    parts.append(f'SELECT * FROM detections WHERE id IN ({slots}) AND at<? AND ended<?')
                    args.extend([*self.live_detections,before,start])
                source='('+' UNION ALL '.join(parts)+')'
                where='1'
            if kind:
                where+=' AND kind=?'
                args.append(kind)
            if visible is not None:
                if not visible: return []
                where+=' AND camera IN ('+','.join('?' for _ in visible)+')'
                args.extend(visible)
            if grouped:
                sql='SELECT id,camera,kind,at,ended FROM '+source+' WHERE '+where+' ORDER BY at DESC,id DESC'
                rows=db.cursor()
                rows.row_factory=None
                groups=group_detections(rows.execute(sql,args),self.live_detections,start,end,now)
                return groups if markers else groups[page*40:page*40+41]
            sql='SELECT camera,kind,at FROM detections WHERE '+where+' ORDER BY at DESC,id DESC'
            if not markers:
                sql+=' LIMIT 41 OFFSET ?'
                args.append(page*40)
            return [dict(row) for row in db.execute(sql,args)]
        rows=self._run(load)
        if rows is None: raise SettingsError('Camera event history is unavailable.')
        return rows

    def observe(self,issues,stamp):
        """Latch camera outages across short-lived FFmpeg reconnect attempts."""
        with self.lock:
            if not self.ready:
                self._run(lambda db: None)
                if not self.ready: return
            self.pending={k:self.pending.get(k,stamp) for k in issues}
            wanted={k:v for k,v in issues.items()
                    if k in self.active or not k.startswith('camera/') or stamp-self.pending[k]>=20}
            opening=wanted.keys()-self.active.keys()
            ending=self.active.keys()-wanted.keys()
            if not opening and not ending: return
            def sync(db):
                for k in ending:
                    db.execute('UPDATE alerts SET closed=? WHERE id=?',(stamp,self.active[k]['id']))
                for k in sorted(opening):
                    db.execute('INSERT INTO alerts(key,message,opened) VALUES(?,?,?)',
                               (k,wanted[k],self.pending[k]))
                self._trim(db)
                return True
            if self._run(sync):
                self._refresh()


def backup_dir(root):
    path=root/'config-backups'
    path.mkdir(mode=0o700,exist_ok=True)
    info=path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid!=os.getuid():
        raise SettingsError('Check backup folder permissions.')
    return path


def backup_file(root,key):
    if not isinstance(key,str) or not re.fullmatch(r'[0-9a-f]{32}',key):
        raise SettingsError('Select an existing backup.')
    return backup_dir(root)/(key+'.json')


def read_backup(root,key):
    path=backup_file(root,key)
    info=path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_mode & 0o077 or
            info.st_uid!=os.getuid() or info.st_size>4*1024**2):
        raise SettingsError('Invalid backup file.')
    try:
        doc=json.loads(path.read_bytes())
        data=doc['data']
        if doc['version']!=1 or hashlib.sha256(data.encode()).hexdigest()!=doc['digest']: raise ValueError()
        config=json.loads(data)
        summary=dict(id=key,at=int(doc['at']),label=str(doc['label']),cameras=len(config['cams']),
                     monitors=len(config['monitors']),recording=sum(bool(c['record']) for c in config['cams']))
        return summary,config
    except (AttributeError,KeyError,TypeError,ValueError,RecursionError):
        raise SettingsError('Backup integrity check failed.') from None


def list_backups(root):
    rows=[]
    for p in backup_dir(root).glob('*.json'):
        if not re.fullmatch('[0-9a-f]{32}',p.stem): continue
        try: rows.append(read_backup(root,p.stem)[0])
        except (SettingsError,OSError): rows.append(dict(id=p.stem,at=0,invalid=True))
    return sorted(rows,key=lambda r:r['at'],reverse=True)


def snapshot(root,config,label):
    if len(list_backups(root))>=30:
        raise SettingsError('Remove an old configuration backup to make space. Restoring needs one free slot.')
    data=json.dumps(config,sort_keys=True)
    key=secrets.token_hex(16)
    doc=dict(version=1,at=int(time.time()),label=label,data=data,
             digest=hashlib.sha256(data.encode()).hexdigest())
    text=json.dumps(doc)
    if len(text)>4*1024**2: raise SettingsError('Configuration exceeds the backup size limit.')
    private_replace(backup_file(root,key),text)
    return read_backup(root,key)[0]
