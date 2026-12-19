"""Camera-reported events. PullPoint requests stay on the configured ONVIF origin."""
from collections import deque
from datetime import datetime
import re
import threading
import time
from urllib.parse import urlsplit, urlunsplit
import uuid
from onvif import Client, N, ET, first, esc, list_local
from operations import SettingsError

TOPICS={
    'pet':'dogcat|dog|cat|animal|pet',
    'person':'person|human|people',
    'vehicle':'vehicle|car|truck',
    'package':'package|parcel',
    'sound':'sound|audioalarm|soundlevel',
    'tampering':'tamper|tampering|cameratampering|videotamper',
    'intrusion':'intrusion|fieldintrusion',
    'crossing':'linecrossing|crossline|crossedline',
    'motion':'motion|cellmotion|videomotion',
}
KINDS=tuple(TOPICS)
def policy(data):
    if not isinstance(data,dict): raise SettingsError('Check detection settings.')
    result={'enabled':data.get('enabled',True)}
    if type(result['enabled'])!=bool: raise SettingsError('Choose whether to collect camera events.')
    for key in ('notify','triggers'):
        values=data.get(key,[])
        if not isinstance(values,list) or len(values)>len(KINDS) or any(x not in KINDS for x in values):
            raise SettingsError('Choose supported event types.')
        result[key]=[k for k in KINDS if k in values]
    for key,default,allowed in [('before',10,(5,10,15,30)),('after',20,(10,20,30,60))]:
        n=data.get(key,default)
        if type(n)!=int or n not in allowed: raise SettingsError('Choose a valid recording buffer.')
        result[key]=n
    if not result['enabled'] and (result['triggers'] or result['notify']):
        raise SettingsError('Enable detection before selecting events.')
    return result

def kind(topic):
    # Classify topic semantics, never manufacturer or model.
    leaf=re.sub('[^a-z0-9]','',topic.split('/')[-1].split(':')[-1].lower())
    for k,terms in TOPICS.items():
        if re.fullmatch(r'(?:is|has)?(?:'+terms+r')(?:alarm|event|state|detector|detect|detected|detection)?',leaf):
            return k

def advertised(xml):
    return {k for n in list_local(xml,'TopicSet') for e in n.iter()
            if (k:=kind(e.tag.rsplit('}',1)[-1]))}

def messages(xml):
    for n in list_local(xml,'NotificationMessage'):
        topic=first(n,'Topic').strip()
        op=next((m.get('PropertyOperation') for m in list_local(n,'Message') if m.get('PropertyOperation')),'')
        source=tuple((s.get('Name','')[:64],s.get('Value','')[:128])
                     for part in list_local(n,'Source')+list_local(n,'Key')
                     for s in list_local(part,'SimpleItem')[:8])
        for d in list_local(n,'Data'):
            for item in list_local(d,'SimpleItem'):
                field=item.get('Name','').lower()
                k=kind(topic) or kind(field)
                if not k or (field not in ('state','active','isactive','value','status','alarm','logicalstate','boolean') and not kind(field)): continue
                v=item.get('Value','').strip().lower()
                if v not in ('1','true','on','active','yes','0','false','off','inactive','no'): continue
                yield k,(topic[:200],source,field),v in ('1','true','on','active','yes') and op!='Deleted',op=='Initialized'

def call(c,url,op,payload='',ref=''):
    ns='ev'
    port='EventPortType' if op.startswith(('Create','Get')) else 'PullPointSubscription'
    action=N['ev']+'/'+port+'/'+op+'Request'
    if op in ('Unsubscribe','Renew'):
        ns='wsnt'
        action='http://docs.oasis-open.org/wsn/bw-2/SubscriptionManager/'+op+'Request'
    header=(f'<wsa:Action s:mustUnderstand="1">{action}</wsa:Action>'
            f'<wsa:MessageID>urn:uuid:{uuid.uuid4()}</wsa:MessageID><wsa:To>{esc(url)}</wsa:To>'
            f'<wsa:ReplyTo><wsa:Address>{N["wsa"]}/anonymous</wsa:Address></wsa:ReplyTo>{ref}')
    return c.call(url,ns,op,payload,header=header,action=action,timeout=11 if op=='PullMessages' else 5)

def reference(c,sub):
    node=list_local(sub,'SubscriptionReference')[0]
    base=urlsplit(c.url)
    u=urlsplit(first(node,'Address'))
    if not u.path.startswith('/') or u.path.startswith('//') or u.username is not None:
        raise ValueError('Invalid event subscription')
    ref=''
    for params in list_local(node,'ReferenceParameters'):
        for v in params:
            v.set('{'+N['wsa']+'}IsReferenceParameter','true')
            ref+=ET.tostring(v,encoding='unicode')
    return urlunsplit((base.scheme,base.netloc,u.path,u.query,'')),ref

def renewal(xml):
    try:
        end,now=[datetime.fromisoformat(first(xml,k).replace('Z','+00:00')) for k in ('TerminationTime','CurrentTime')]
        seconds=(end-now).total_seconds()
    except (ValueError,TypeError): seconds=60
    return time.monotonic()+max(5,min(180,seconds*.7))

class Listener:
    def __init__(self,camera,events):
        self.cam=camera
        self.events=events
        self.stop=threading.Event()
        self.lock=threading.Lock()
        self.support=set()
        self.active={k:set() for k in KINDS}
        self.last={}
        self.open_events={}
        self.windows=deque(maxlen=256)
        self.ready=False
        self.status='Checking'
        self.last_batch=0
        self.thread=threading.Thread(target=self.run,daemon=True)

    def info(self):
        with self.lock:
            return dict(status=self.status,kinds=sorted(self.support),active=[k for k in KINDS if self.active[k] and self.ready])

    def accept(self,xml,now):
        records=[]
        with self.lock:
            cfg=self.cam['detection']
            self.ready=True
            self.last_batch=now
            for k,key,on,initial in messages(xml):
                self.support.add(k)
                active=self.active[k]
                was=bool(active)
                if on:
                    if len(active)<128: active.add(key)
                else: active.discard(key)
                # Two motion topics frequently describe a single transition.
                if not initial and on and not was and now-self.last.get(k,-100)>2:
                    self.last[k]=now
                    records.append((k,True))
                if was and not active:
                    records.append((k,False))
                if k in cfg['triggers'] and (on or was):
                    self.extend(now)
            if any(self.active[k] for k in cfg['triggers']): self.extend(now)
            self.status='Listening' if self.support else 'Waiting for events'
        # Only the listener thread changes open_events. Do database work
        # outside the recording lock, including a start and stop in one pull.
        stamp=int(now)
        for k,started in records:
            if started and not self.stop.is_set():
                event_id=self.events.detect(self.cam,k,stamp,k in cfg['notify'])
                if event_id: self.open_events[k]=event_id
            elif not started and k in self.open_events:
                self.events.detection_progress(self.open_events.pop(k),stamp,finished=True)
        for event_id in self.open_events.values():
            self.events.detection_progress(event_id,stamp)

    def close_events(self):
        for event_id in self.open_events.values():
            self.events.detection_progress(event_id,int(self.last_batch),finished=True)
        self.open_events.clear()

    def extend(self,now):
        cfg=self.cam['detection']
        start,end=now-cfg['before'],now+cfg['after']
        if self.windows and self.windows[-1][1]>=start:
            start=min(start,self.windows.pop()[0])
        self.windows.append((start,end))

    def keep(self,start,end):
        with self.lock:
            cfg=self.cam['detection']
            # Keep footage through any listener outage, including reconnect.
            if not self.ready or time.time()-self.last_batch>15 or not self.support.issuperset(cfg['triggers']):
                return True
            return any(b>=start and a<=end for a,b in self.windows)

    def listen(self):
        c=Client(self.cam)
        end=c.endpoints().get('Events')
        if not end: raise ValueError('Events unavailable')
        try:
            supported=advertised(call(c,end,'GetEventProperties'))
            with self.lock: self.support.update(supported)
        except Exception: pass  # Some devices provide only actual messages.
        sub=call(c,end,'CreatePullPointSubscription','<ev:InitialTerminationTime>PT240S</ev:InitialTerminationTime>')
        target,ref=reference(c,sub)
        deadline=renewal(sub)
        try:
            while not self.stop.is_set():
                if time.monotonic()>=deadline:
                    deadline=renewal(call(c,target,'Renew','<wsnt:TerminationTime>PT240S</wsnt:TerminationTime>',ref))
                started=time.monotonic()
                xml=call(c,target,'PullMessages','<ev:Timeout>PT4S</ev:Timeout><ev:MessageLimit>50</ev:MessageLimit>',ref)
                if self.stop.is_set(): break
                if not list_local(xml,'PullMessagesResponse'): raise ValueError('Invalid pull response')
                self.accept(xml,time.time())
                self.stop.wait(max(0,.3-(time.monotonic()-started)))
        finally:
            try: call(c,target,'Unsubscribe',ref=ref)
            except Exception: pass

    def run(self):
        delay=5
        while not self.stop.is_set():
            try:
                try: self.listen()
                finally: self.close_events()
            except Exception:
                with self.lock:
                    if self.ready: delay=5
                    self.ready=False
                    self.status='Unavailable · retrying'
                    for row in self.active.values(): row.clear()
                    if self.cam['detection']['triggers']: self.extend(time.time())
                self.stop.wait(delay)
                delay=min(180,delay*2)
