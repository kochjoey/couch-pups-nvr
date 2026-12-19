"""Restart using a synthetic archive. Check v4 recovery with separate throwaway data."""
import base64,json,os,secrets,shutil,socket,subprocess,sys,tempfile,time,urllib.request
from pathlib import Path
base=Path(__file__).resolve().parents[1]
secret=secrets.token_hex(24)
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
def exercise(code,data,old=None):
    with socket.socket() as s:
        s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    launched=subprocess.Popen([sys.executable,'app.py','--demo','--data',str(data),'--port',str(port),'--segment','4'],
        cwd=code,env={k:v for k,v in os.environ.items() if not k.startswith('NVR_')}|{'NVR_PASSWORD':secret,'PYTHONDONTWRITEBYTECODE':'1'})
    def get(path):
        req=urllib.request.Request(f'http://127.0.0.1:{port}'+path,headers={'Authorization':'Basic '+base64.b64encode(('admin:'+secret).encode()).decode()})
        with opener.open(req,timeout=5) as r:return r.read()
    try:
        for _ in range(80):
            if launched.poll() is not None:raise RuntimeError('test instance failed')
            try: rows=json.loads(get('/api/recordings'))['items']
            except OSError:time.sleep(.25);continue
            if rows and (not old or any(row['camera']==old[0] and row['id'].split('-')[1]!=old[1] for row in rows)):break
            time.sleep(.25)
        else:raise RuntimeError('No completed segment after restart')
        first=rows[0]
        clip='/media/'+first['camera']+'/'+first['id']
        if old:assert get(old[2])==old[3]
        return first['camera'],first['id'].split('-')[1],clip,get(clip)
    finally:
        launched.terminate()
        assert launched.wait(timeout=20)==0
with tempfile.TemporaryDirectory() as t:
    root=Path(t)
    prior=exercise(base,root/'state')
    exercise(base,root/'state',prior)
    print('PASS graceful restart, new recording session, old clip byte-for-byte identical')
    baseline=base/'.rollback/v4'
    if baseline.exists():
        subprocess.run(['sha256sum','--quiet','-c','SHA256SUMS'],check=True,cwd=baseline)
        restored=root/'restore'
        shutil.copytree(baseline,restored)
        exercise(restored,root/'v4-test-only')
        print('PASS v4 source checksum, isolated restore, loopback demo clip')
