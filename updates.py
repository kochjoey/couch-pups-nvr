"""Update status and scheduling. Never run network checks on a recording thread."""
import json
import os
import socket
import threading
import time

from accounts import private_replace
import updater
from updater import UpdateError, VERSION


def packaged(request):
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
        conn.settimeout(120)
        try: conn.connect(updater.SOCKET)
        except OSError: raise UpdateError('Update service unavailable. Check the recorder.') from None
        conn.sendall(request.encode('ascii')+b'\n')
        with conn.makefile('rb') as stream: result=json.loads(stream.readline(2048))
    if 'error' in result: raise UpdateError(result['error'])
    return result


class Updates:
    def __init__(self,state,mode,call):
        self.state,self.mode,self.call=state,mode,call
        self.path=state.root/'updates.json'
        self.lock=threading.Lock()
        self.busy=''
        try: self.cache=json.loads(self.path.read_text())
        except (OSError,ValueError,RecursionError): self.cache={}
        if not isinstance(self.cache,dict) or type(self.cache.get('checked',0)) is not int:
            self.cache={}
        if self.cache.get('version')!=VERSION:
            self.cache=dict(version=VERSION,daily=self.cache.get('daily',True))
            state.events.update_notice('')
        elif self.cache.pop('installing',None):
            self.cache.update(error='Installation was interrupted. Check the recorder before retrying.')
            try: self.save()
            except OSError: pass  # Status persistence must never block recorder startup.

    def save(self):
        private_replace(self.path,json.dumps(self.cache))

    def status(self):
        with self.lock:
            result={k:v for k,v in self.cache.items() if k not in ('digest','installing')}
            result.update(mode=self.mode,busy=self.busy)
        return result

    def start(self,action,version=None,daily=None,*,scheduled=False):
        with self.lock:
            if not self.call: raise UpdateError('This installation does not support updates.')
            if scheduled and not self.cache['daily']: return
            if self.busy: raise UpdateError('Another update is running.')
            if action=='schedule' and type(daily) is bool:
                self.cache['daily']=daily
                self.save()
                return
            if action=='install':
                if not version or version!=self.cache.get('available') or not self.cache.get('digest'):
                    raise UpdateError('Check for updates again.')
                request=f"install {version} {self.cache['digest']}"
                self.state.backups(dict(action='create',label='Before update to '+version))
                self.cache['installing']=version
                self.save()
            elif action=='check': request=action
            else: raise UpdateError('Unknown update action.')
            self.busy=action
            threading.Thread(target=self.run,args=(request,),daemon=True).start()

    def run(self,request):
        try:
            result=self.call(request)
            if request=='check':
                self.state.events.update_notice(result['available'])
            else:
                # A successful service restart terminates this process.
                if self.state.media.stopflag.wait(60): return
                raise UpdateError('Restart not confirmed. Check the recorder before trying again.')
        except UpdateError as e: result=dict(error=str(e))
        except Exception: result=dict(error='Update failed. Check the recorder and try again.')
        with self.lock:
            try:
                self.cache.pop('installing',None)
                self.cache.pop('error',None)
                if request=='check':
                    self.cache.update(checked=int(time.time()),available='',digest='')
                self.cache.update(result)
                self.save()
            finally: self.busy=''

    def due(self,now):
        with self.lock:
            elapsed=now-self.cache.get('checked',0)
            return self.cache['daily'] and not self.busy and (elapsed>=86400 or elapsed<0)

    def monitor(self,stop):
        # Check off the recording thread after startup, then once a day.
        delay=60
        while not stop.wait(delay):
            delay=900
            try:
                if self.due(time.time()): self.start('check',scheduled=True)
            except (OSError,ValueError,UpdateError): pass


def setup(state):
    mode=os.getenv('NVR_UPDATE_MODE')
    if mode=='package': call=packaged
    elif mode=='pilot':
        from ops.pilot_update import request as call
    else: mode,call='source',None
    state.updates=Updates(state,mode,call)
    if call: threading.Thread(target=state.updates.monitor,args=(state.media.stopflag,),daemon=True).start()
