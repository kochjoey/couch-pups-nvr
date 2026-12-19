"""Exercise the real API against the loopback-only synthetic demo."""
import base64,json,os,time,urllib.request,urllib.error
BASE=os.getenv('NVR_TEST_URL','http://127.0.0.1:8787')
PASS=os.getenv('NVR_TEST_PASSWORD','synthetic-test-secret')
AUTH='Basic '+base64.b64encode(('admin:'+PASS).encode()).decode()
OPENER=urllib.request.build_opener(urllib.request.ProxyHandler({}))
def call(path,code=200,data=None,auth=True,csrf=True,more=None):
    headers={'Authorization':AUTH} if auth else {}
    if data is not None:
        headers['Content-Type']='application/json'
        if csrf:headers['X-NVR-Request']='1'
    headers.update(more or {})
    req=urllib.request.Request(BASE+path,data=json.dumps(data).encode() if data is not None else None,headers=headers)
    try:r=OPENER.open(req,timeout=6)
    except urllib.error.HTTPError as e:r=e
    with r:
        assert r.status==code,(path,r.status,code,r.read())
        return r.headers,r.read()
call('/api/status',401,auth=False)
status=json.loads(call('/api/status')[1])
assert json.loads(call('/api/discover',200,{})[1])=={'cameras':[],'demo':True}
assert status['demo'] and {x['room'] for x in status['cameras']}=={'Living Room','Workshop'}
call('/api/cameras',400,{'name':'Invalid','room':'Workshop','main':'rtsp://example.com/stream'})
call('/api/storage',400,{'limit':10,'reserve':1},csrf=False)
cid=status['cameras'][0]['id']
for _ in range(15):
    items=json.loads(call('/api/recordings?camera='+cid)[1])['items']
    if items:break
    time.sleep(1)
assert items
url='/media/'+cid+'/'+items[0]['id']
call(url,401,auth=False)
h,b=call(url,206,more={'Range':'bytes=0-31'})
assert len(b)==32 and h['Content-Range'].startswith('bytes 0-31/') and b'ftyp' in b
call(url,416,more={'Range':'bytes=999999999999-'})
print('PASS: local authentication, trusted URL validation, write checks, archive listing and MP4 byte-ranges')
