"""Exercise local roles and password changes in an isolated loopback pilot."""
import os, sys, tempfile, subprocess, time
from pathlib import Path
from signin import sign_in, profile_action
from playwright.sync_api import sync_playwright, expect
from protocol_integration import unused_port, BASE, cleanup

port = unused_port()
url = f'http://127.0.0.1:{port}'
initial, updated = 'fixture-owner-before', 'owner-test12'
first, second = 'fixture-viewer-original', 'viewer-12345'

with tempfile.TemporaryDirectory() as d, sync_playwright() as pw:
    root = Path(d)
    secret = root/'password'
    secret.write_text(initial)
    secret.chmod(0o600)
    env = {k:v for k,v in os.environ.items() if not k.startswith('NVR_')}
    def launch():
        proc = subprocess.Popen([sys.executable,'app.py','--demo','--data',d,'--port',str(port)],
            cwd=BASE,env=env|dict(NVR_LAN_HTTP='1',NVR_MANAGE_PASSWORD_FILE='1',NVR_PASSWORD_FILE=str(secret)))
        import socket
        for _ in range(100):
            try:
                with socket.create_connection(('127.0.0.1',port),timeout=.2): return proc
            except OSError:
                if proc.poll() is not None: break
                time.sleep(.1)
        cleanup([proc])
        raise RuntimeError('Loopback account fixture failed to start.')

    def login(user,pw):
        p = b.new_page(viewport=dict(width=390,height=844))
        p.on('pageerror',lambda exc:errors.append(str(exc)))
        p.set_default_timeout(7000)
        p.goto(url+('/#room=Workshop' if user=='admin' else '/login'))
        assert p.url==url+'/login'
        if not errors and user=='admin' and pw==initial:
            assert p.evaluate("()=>fetch('/api/status').then(r=>r.status===401&&!r.headers.has('WWW-Authenticate'))")
            p.locator('#username').fill('admin')
            p.locator('#password').fill('incorrect-fixture')
            p.locator('#reveal').click()
            expect(p.locator('#password')).to_have_attribute('type','text')
            p.locator('#login [type=submit]').click()
            expect(p.locator('#login .error')).to_be_visible()
            expect(p.locator('#password')).to_have_attribute('type','password')
        with p.expect_request('**/api/sign-in') as request:
            sign_in(p,pw,user)
        assert pw not in request.value.post_data
        assert not p.evaluate('document.cookie')
        assert p.context.cookies()[0]['sameSite']=='Strict'
        if pw==initial:
            p.goto(url+'/login')
            expect(p.locator('#pageTitle')).to_have_text('All cameras')
            assert p.url==url+'/#all'
        expect(p.locator('.primaryNav')).not_to_contain_text('Settings')
        p.locator('#profileToggle').press('ArrowDown')
        expect(p.locator('#profileMenu')).to_be_visible()
        p.keyboard.press('Escape')
        expect(p.locator('#profileToggle')).to_be_focused()
        expect(p.locator('#profileMenu')).to_be_hidden()
        p.locator('#profileToggle').click()
        p.locator('#pageTitle').click()
        expect(p.locator('#profileMenu')).to_be_hidden()
        profile_action(p,'Settings')
        expect(p.locator('.accounts')).to_be_visible()
        return p

    def submit(p,action,pw,current=None,name=None):
        if current: profile_action(p,'Settings')
        else:
            profile_action(p,'Admin settings')
            p.get_by_role('button',name=action,exact=True).click()
        f = p.locator('.accountForm')
        if name: f.locator('[name=name]').fill(name)
        if current: f.locator('[name=current]').fill(current)
        submit_button=f.locator('[type=submit]')
        expect(submit_button).to_be_disabled()
        for bad in ['a'*11,' '+'b'*11,'c'*11+' ','d'*129]+([current] if current else []):
            for key in ('password','confirm'): f.locator(f'[name={key}]').fill(bad)
            expect(submit_button).to_be_disabled()
        f.locator('[name=password]').fill(pw)
        expect(submit_button).to_be_disabled()
        f.locator('[name=confirm]').fill(pw)
        expect(f.locator('.passwordRules .met')).to_have_count(4 if current else 3)
        expect(submit_button).to_be_enabled()
        with p.expect_request(lambda r:r.method=='POST') as req:
            f.get_by_role('button',name=action,exact=True).click()
        assert pw not in req.value.post_data
        expect(f).not_to_be_visible()
        if current: expect(p.locator('#login')).to_be_visible()

    proc = launch()
    try:
        errors = []
        b = pw.chromium.launch(executable_path=os.environ['NVR_CHROMIUM'])
        owner = login('admin',initial)
        submit(owner,'Add user',first,name='desk')
        expect(owner.locator('.userRow')).to_have_count(2)
        assert first not in (root/'users.json').read_text()
        assert (root/'users.json').stat().st_mode & 0o077 == 0
        viewer = login('desk',first)
        assert viewer.evaluate("()=>fetch('/api/portable',{method:'POST'}).then(r=>r.status)")==403
        expect(viewer.locator('.camerasPanel')).not_to_be_visible()
        expect(viewer.get_by_role('button',name='Add user')).to_have_count(0)
        for route in ('/api/updates/upload','/api/updates','/api/backups','/api/activity','/api/alerts','/api/users','/api/recordings','/api/detections','/api/timeline','/api/storage','/api/snapshots'):
            assert viewer.evaluate('path=>fetch(path).then(r=>r.status)',route)==403
        for route in ('/api/updates/upload','/api/updates','/api/backups','/api/alerts','/api/exports/0000000000000000','/api/users','/api/cameras','/api/monitors','/api/storage','/api/discover','/api/order','/api/snapshots/0000000000000000','/api/cameras/0000000000000000/ptz'):
            assert viewer.evaluate("path=>fetch(path,{method:'POST'}).then(r=>r.status)",route)==403
        viewer.get_by_role('button',name='Home',exact=True).click()
        expect(viewer.locator('.standby img')).to_have_count(2)
        expect(viewer.locator('#allPlayback, main video')).to_have_count(0)
        # A viewer's Home order follows the account, including to a clean browser.
        viewer.get_by_role('button',name='Camera order',exact=True).click()
        expect(viewer.get_by_label('Order by')).to_have_value('name')
        expect(viewer.locator('.orderList')).not_to_contain_text('192.168.')
        viewer.get_by_role('button',name='Move Workshop Wide up').click()
        viewer.get_by_role('button',name='Save order').click()
        expect(viewer.locator('.cardMeta strong').first).to_have_text('Workshop Wide')
        other=b.new_page(storage_state={'cookies':viewer.context.cookies(),'origins':[]})
        other.goto(url+'/#all')
        expect(other.locator('.cardMeta strong').first).to_have_text('Workshop Wide')
        other.close()
        assert owner.evaluate("async()=>!(await api('/api/status')).preferences.homeOrder")
        viewer.locator('.cardOpen').first.click()
        viewer.wait_for_function("()=>document.querySelector('#focus video')?.currentTime>0",timeout=15000)
        viewer.get_by_role('button',name='Back to cameras').click()
        expect(viewer.locator('main video')).to_have_count(0)
        expect(viewer.locator('#pageTitle')).to_have_text('All cameras')
        submit(viewer,'Change password',second,first)
        viewer.close()
        submit(owner,'Change password',updated,initial)
        owner.close()
        assert secret.read_text().strip()==updated and secret.stat().st_mode & 0o077 == 0
        proc.terminate()
        proc.wait(timeout=10)
        proc=launch()
        owner=login('admin',updated)
        viewer=login('desk',second)
        viewer.locator('.iconPanel summary').click()
        viewer.locator('.iconPanel input[type=file]').set_input_files(str(BASE/'web/guide/home.png'))
        expect(viewer.locator('.cropGuide')).to_be_visible()
        viewer.get_by_role('button',name='Save icon').click()
        viewer.wait_for_function("()=>document.querySelector('#avatar img')?.naturalWidth===128")
        photo=viewer.locator('#avatar img').get_attribute('src')
        assert owner.evaluate("path=>fetch(path).then(r=>r.status)",photo)==404
        assert owner.evaluate("path=>fetch(path+'&name=desk').then(r=>r.status)",photo)==404
        assert owner.evaluate("async()=> (await api('/api/users')).users.every(u=>!u.avatar?.photo&&!u.photo)")
        profile_action(owner,'Admin settings')
        owner.locator('.adminNav').get_by_role('button',name='Users',exact=True).click()
        owner.wait_for_function("()=>document.querySelector('.directoryIcon img')?.naturalWidth===128")
        assert owner.locator('.directoryIcon img').evaluate('n=>n.parentElement.offsetWidth===38 && n.width===n.parentElement.clientWidth && n.height===n.width')
        thumb=owner.locator('.directoryIcon img').get_attribute('src')
        assert viewer.evaluate("path=>fetch(path).then(r=>r.status)",thumb)==403
        assert owner.evaluate('''async()=>{
            const member=(await api('/api/users')).users.find(u=>u.name==='desk')
            try{await api('/api/profile',member.avatar);return false}
            catch{return (await api('/api/status')).account.avatar===null}
        }''')
        profile_action(owner,'Settings')
        owner.locator('.iconPanel summary').click()
        expect(owner.locator('.iconPanel img')).to_have_count(0)
        assert viewer.evaluate("path=>fetch(path).then(r=>r.status)",photo)==200
        profile_action(viewer,'Sign out')
        expect(viewer.locator('#login')).to_be_visible()
        assert viewer.url==url+'/login'
        viewer.reload()
        expect(viewer.locator('#login')).to_be_visible()
        viewer.close()
        submit(owner,'Reset password',first)
        viewer=login('desk',first)
        viewer.wait_for_function("()=>document.querySelector('#avatar img')?.naturalWidth===128")
        owner.get_by_role('button',name='Permissions',exact=True).click()
        owner.get_by_label('Camera access').select_option('selected')
        owner.locator('.accessCameras input').first.check()
        owner.locator('.grantList [value=archive]').check()
        owner.locator('.grantList [value=snapshot]').check()
        owner.locator('.grantList [value=ptz]').check()
        expect(owner.locator('.grantList [value=monitor_create]')).to_be_disabled()
        owner.get_by_role('button',name='Save permissions').click()
        expect(owner.get_by_text('Permissions saved.')).to_be_visible()
        assert viewer.evaluate("()=>fetch('/api/status').then(r=>r.status)")==401
        viewer.close()
        viewer=login('desk',first)
        viewer.goto(url+'/#admin/users')
        expect(viewer.locator('.accounts')).to_be_visible()
        expect(viewer.locator('nav[aria-label=Administration]')).to_have_count(0)
        expect(viewer.get_by_role('button',name='Report Logs')).to_have_count(0)
        viewer.get_by_role('button',name='Home',exact=True).click()
        expect(viewer.locator('.pausedCard')).to_have_count(1)
        # A locked-down viewer contributes diagnostics but cannot read or erase them.
        assert viewer.evaluate("""async()=>{try{await api('/api/diagnostics',{through:99});return false}
            catch(e){return e.message.includes('Access denied')}}""")
        # A viewer can adjust personal settings, but cannot save hidden IDs
        # or update another account by supplying a name.
        assert viewer.evaluate("""async()=>{
            await api('/api/profile/preferences',{name:'admin',changes:{showTime:true,skip:15}});
            const prefs=(await api('/api/status')).preferences;
            return prefs.showTime&&prefs.skip===15;
        }""")
        assert owner.evaluate("async()=>!(await api('/api/status')).preferences.showTime")
        assert viewer.evaluate("""async id=>{
            try{await api('/api/profile/preferences',{changes:{playbackOrder:[id]}});return false}
            catch{return true}
        }""",owner.evaluate('state.cameras[1].id'))
        viewer.context.set_offline(True)
        viewer.evaluate("""()=>window.dispatchEvent(new ErrorEvent('error',{
            error:new TypeError('secret detail'),filename:location.origin+'/app.js',lineno:177,colno:9}))""")
        viewer.wait_for_timeout(800)
        assert 'secret detail' not in viewer.evaluate("JSON.stringify(sessionStorage)")
        viewer.context.set_offline(False)
        viewer.wait_for_function("()=>!sessionStorage.getItem('nvr.reportQueue.v1')")
        owner.wait_for_function("""async()=> (await api('/api/diagnostics')).items.some(r=>
            r.actor==='desk'&&r.peer==='127.0.0.1'&&r.device.includes('Chrome')&&r.line===177)""")
        assert owner.evaluate("""async()=> (await api('/api/alerts')).items.some(r=>
            r.key.startsWith('diagnostic/')&&!r.seen&&r.message.includes('desk'))""")
        assert viewer.evaluate("()=>fetch('/api/alerts').then(r=>r.status)")==403
        audit=b.new_page(storage_state=owner.context.storage_state())
        audit.goto(url+'/#admin/diagnostics')
        expect(audit.locator('#browserDiagnostics')).to_contain_text('desk · Chrome')
        expect(audit.locator('#browserDiagnostics')).to_contain_text('app.js:177:9')
        report=audit.locator('.reportEntry').filter(has_text='app.js:177:9')
        expect(report.locator('.reportBody')).to_be_hidden()
        report.locator('summary').click()
        expect(report.locator('.reportBody')).to_be_visible()
        expect(report).to_contain_text('What to check')
        expect(report).not_to_contain_text('secret detail')
        audit.set_viewport_size(dict(width=320,height=720))
        assert audit.evaluate('document.documentElement.scrollWidth<=innerWidth')
        audit.get_by_label('Filter by device').select_option(index=1)
        expect(audit.get_by_role('button',name='Clear log')).to_be_disabled()
        audit.close()
        allowed,blocked=owner.evaluate("()=>state.cameras.map(c=>c.id)")
        assert viewer.evaluate("()=>state.cameras.length===1&&state.monitors.length===1")
        assert viewer.evaluate("()=>state.preferences.homeOrder")==[allowed]
        assert viewer.evaluate("""async id=>{
            try{await api('/api/profile/preferences',{changes:{homeOrder:[id]}});return false}
            catch{return true}
        }""",blocked)
        viewer.locator('.primaryNav').get_by_role('button',name='Monitors').click()
        expect(viewer.locator('.monitorCard')).to_have_count(1)
        expect(viewer.locator('.monitorMosaic .standby')).to_have_count(1)
        expect(viewer.locator('.monitorMosaic .standby')).to_have_attribute('data-id',allowed)
        viewer.get_by_role('button',name='Home',exact=True).click()
        viewer.locator('#profileToggle').click()
        expect(viewer.locator('#profileMenu')).not_to_contain_text('Admin settings')
        expect(viewer.locator('#profileMenu')).not_to_contain_text('Change password')
        viewer.keyboard.press('Escape')
        for path in ['/api/diagnostics','/api/portable','/api/portable/recovery',f'/live/{blocked}/compat.jpg',f'/api/detections?camera={blocked}',f'/preview/{blocked}.jpg',f'/preview/{blocked}.jpg?cached=1',f'/live/{blocked}/main/master.m3u8',
                     f'/live/fragments?track={allowed}.main.0&track={blocked}.main.0',
                     f'/api/recordings?camera={blocked}',f'/api/timeline?camera={blocked}', f'/api/snapshots?camera={blocked}',
                     f'/media/{blocked}/1700000000-abcdef12-000000.mp4',
                     f'/snapshots/{blocked}/1700000000-aaaaaaaaaaaaaaaa.jpg']:
            assert viewer.evaluate("p=>fetch(p).then(r=>r.status)",path)==403,path
        assert viewer.evaluate("""async blocked=>{
            const t=Math.floor(Date.now()/1000);
            const day=await api('/api/timeline?from='+(t-600)+'&to='+(t+1));
            return !(blocked in day.versions)&&!(blocked in day.tracks)&&
              state.cameras.every(c=>!('last_retry' in c));
        }""",blocked)
        for op in ['save_preset','rename_preset','delete_preset']:
            assert viewer.evaluate('''async ([cid,op])=>{
                try{await api('/api/cameras/'+cid+'/ptz',{op,profile:'main',name:'Denied',confirm:true})}
                catch(e){return e.message}
            }''',[allowed,op])=='Access denied for this account.'
        for kind in ['recordings','snapshots']:
            assert viewer.evaluate("async p=>(await (await fetch(p)).json()).items.every(i=>i.camera===state.cameras[0].id)",'/api/'+kind)
        viewer.get_by_role('button',name='Recordings',exact=True).click()
        expect(viewer.locator('.archiveTypes')).to_be_visible()
        expect(viewer.get_by_role('button',name='Locked',exact=True)).to_have_count(0)
        expect(viewer.locator('.tileLock')).to_have_count(0)
        assert viewer.evaluate("()=>fetch('/api/clip-locks').then(r=>r.status)")==403
        assert viewer.evaluate("()=>fetch('/api/clip-locks/0000000000000000/1700000000-abcdef01-000000.mp4',{method:'POST',headers:{'X-NVR-Request':'1'}}).then(r=>r.status)")==403
        expect(viewer.get_by_role('button',name='Recording cameras')).to_have_count(0)
        for path in [f'/api/exports/{blocked}',f'/api/snapshots/{blocked}',f'/api/snapshots/{allowed}/1700000000-aaaaaaaaaaaaaaaa.jpg',
                     f'/api/cameras/{blocked}/inspect','/api/monitors']:
            assert viewer.evaluate("path=>fetch(path,{method:'POST'}).then(r=>r.status)",path)==403
        owner.get_by_role('button',name='Permissions',exact=True).click()
        owner.get_by_label('Camera access').select_option('all')
        owner.locator('.grantList [value=monitor_create]').check()
        owner.get_by_role('button',name='Save permissions').click()
        expect(owner.locator('.accountForm')).to_have_count(0)
        viewer.close()
        viewer=login('desk',first)
        viewer.get_by_role('button',name='Shared monitors').click()
        viewer.locator('.settingsSide').get_by_role('button',name='New monitor').click()
        viewer.get_by_label('Monitor name').fill('Shared')
        expect(viewer.locator('#addToMonitor')).to_be_hidden()
        viewer.get_by_role('button',name='Save monitor').click()
        expect(viewer.locator('.settingsSide').get_by_role('button',name='Shared',exact=True)).to_be_visible()
        def denied(action):
            status=viewer.evaluate("""async action=>{
                const path='/api/monitors',key=(await api('/api/form-key')).key;
                const data={name:"Denied",cameras:[],action:action==='remove'?'remove':'save'};
                if(action==='order'){data.action='order';data.ids=state.monitors.map(m=>m.id);data.custom=true;}
                if(action!=='create')data.id=state.monitors[0].id;
                return fetch(path,{method:'POST',headers:{'X-NVR-Request':'1','Content-Type':'application/json'},
                    body:JSON.stringify(protectForm(path,data,key))}).then(r=>r.status);
            }""",action)
            assert status==403,(action,status)
        denied('order')
        denied('edit')
        denied('remove')
        def grant_only(permission):
            owner.get_by_role('button',name='Permissions',exact=True).click()
            for grant in ('create','edit','remove'):
                owner.locator('.grantList [value=monitor_'+grant+']').set_checked(grant==permission)
            owner.get_by_role('button',name='Save permissions').click()
            expect(owner.locator('.accountForm')).to_have_count(0)
            viewer.close()
            account=login('desk',first)
            account.get_by_role('button',name='Shared monitors').click()
            return account
        viewer=grant_only('edit')
        denied('create')
        denied('remove')
        viewer.get_by_role('button',name='Edit monitor Shared').click()
        expect(viewer.locator('#removeMonitor')).to_be_hidden()
        viewer.get_by_label('Monitor name').fill('Renamed')
        viewer.get_by_role('button',name='Save monitor').click()
        expect(viewer.get_by_role('button',name='Edit monitor Renamed')).to_be_visible()
        viewer=grant_only('remove')
        denied('create')
        denied('order')
        denied('edit')
        viewer.get_by_role('button',name='Delete monitor Renamed').click()
        expect(viewer.locator('#monitorForm [type=submit]')).to_be_hidden()
        viewer.locator('#removeMonitor').click()
        viewer.locator('.confirmDialog .primary').click()
        expect(viewer.locator('#monitorEditor')).to_be_hidden()
        expect(viewer.get_by_role('button',name='Delete monitor Renamed')).to_have_count(0)
        assert viewer.evaluate("()=>fetch('/api/users').then(r=>r.status)")==403
        viewer.get_by_role('button',name='Home',exact=True).click()
        expect(viewer.locator('.recordButton:visible')).to_have_count(0)
        owner.get_by_role('button',name='Remove',exact=True).click()
        owner.locator('.confirmDialog .primary').click()
        expect(owner.locator('.userRow')).to_have_count(1)
        assert viewer.evaluate("()=>fetch('/api/status').then(r=>r.status)")==401
        assert not errors,errors
        b.close()
        print('PASS local accounts, encrypted forms, live-only role, reset, revocation, owner rotation and restart')
    finally:
        proc.terminate()
        proc.wait(timeout=10)
