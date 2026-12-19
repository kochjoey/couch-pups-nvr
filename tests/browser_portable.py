"""Encrypted backups against a loopback recorder with synthetic media only."""
import sys,os,time,subprocess,tempfile,socket
from pathlib import Path
from signin import sign_in,profile_action
from playwright.sync_api import sync_playwright,expect
from protocol_integration import BASE,cleanup,unused_port
sys.path.insert(0,str(BASE))

port=unused_port()
url=f'http://127.0.0.1:{port}'
password='private-owner-fixture'
with tempfile.TemporaryDirectory() as d, sync_playwright() as pw:
    proc=subprocess.Popen([sys.executable,'app.py','--demo','--data',d,'--port',str(port),'--segment','4'],
        cwd=BASE,env={k:v for k,v in os.environ.items() if not k.startswith('NVR_')}|dict(NVR_LAN_HTTP='1',NVR_PASSWORD=password))
    try:
        for _ in range(80):
            try:
                with socket.create_connection(('127.0.0.1',port),timeout=.2):break
            except OSError:time.sleep(.1)
        b=pw.chromium.launch(executable_path=os.environ['NVR_CHROMIUM'])
        p=b.new_page(viewport=dict(width=1366,height=780))
        errors=[]
        p.on('pageerror',lambda e:errors.append(str(e)))
        p.set_default_timeout(5500)
        def click(label):p.get_by_role('button',name=label,exact=True).click()
        def shot(name):
            if os.getenv('NVR_SHOTS'):p.screenshot(path=os.environ['NVR_SHOTS']+name+'.png',full_page=True)
            assert p.evaluate('document.documentElement.scrollWidth<=innerWidth'),name
        p.goto(url)
        assert p.evaluate("async()=> (await fetch(document.querySelector('link[rel=icon]').href)).headers.get('Content-Type')")=='image/svg+xml'
        sign_in(p,password)
        clip=p.evaluate("""async()=>{
          let row;for(let i=0;i<40&&!row;i++){row=(await api('/api/recordings')).items[0];if(!row)await new Promise(resolve=>setTimeout(resolve,500));}
          await api('/api/clip-locks/'+row.camera+'/'+row.id,{locked:true});
          const canvas=document.createElement('canvas');
          const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/jpeg'));
          const r=await fetch('/api/snapshots/'+row.camera,{method:'POST',body:blob,headers:{'X-NVR-Request':'1','Content-Type':'image/jpeg'}});
          if(!r.ok)throw Error('snapshot');
          return row;
        }""")
        profile_action(p,'Admin settings')
        click('Backups')
        expect(p.locator('.portable')).to_contain_text('1 locked clip')
        action=p.get_by_label('Backup action')
        action.select_option('drive')
        expect(p.get_by_role('button',name='Save and verify')).to_be_disabled()
        expect(p.locator('.portable')).to_contain_text('Recording drives are excluded')
        action.select_option('download')
        p.get_by_label('Include 1 snapshot').check()
        shot('desktop')
        phrase='private-backup-fixture'
        def enter(secret=phrase,confirm=False):
            p.get_by_label('Current admin password').fill(password)
            p.get_by_label('Backup passphrase',exact=True).fill(secret)
            if confirm:p.get_by_label('Confirm passphrase').fill(secret)
        enter(confirm=True)
        with p.expect_download() as event, p.expect_request('**/api/portable') as form:
            click('Download backup')
        assert phrase not in form.value.post_data and password not in form.value.post_data
        downloaded=event.value
        root=Path(d)
        file=root/downloaded.suggested_filename
        downloaded.save_as(file)
        from recovery import extract
        dest=root/'recovered'
        summary=extract(file,phrase,dest)
        assert summary['locked']==summary['snapshots']==1
        video=dest/'locked'/clip['camera']/clip['id']
        assert video.read_bytes()==(root/'recordings'/clip['camera']/clip['id']).read_bytes()
        for media in [video,next(dest.rglob('*.jpg'))]:
            subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(media),'-frames:v','1','-f','null','-'],check=True)
        action.select_option('verify')
        p.get_by_label('Encrypted backup file').set_input_files(file)
        p.set_viewport_size(dict(width=320,height=760))
        shot('verify')
        enter('wrong-passphrase-test')
        click('Verify file')
        expect(p.locator('.backupResult')).to_contain_text('Wrong backup')
        enter()
        click('Verify file')
        expect(p.locator('.backupResult')).to_contain_text('Verified')
        assert not p.locator('.eventRow').count()
        with p.expect_download() as tool:
            p.locator('.portable summary').click()
            p.get_by_text('Download recovery tool').click()
        assert tool.value.path().read_bytes()==(BASE/'recovery.py').read_bytes()
        action.select_option('import')
        enter()
        click('Import configuration')
        expect(p.locator('.backupResult')).to_contain_text('Configuration added')
        expect(p.locator('.eventRow')).to_contain_text('Imported encrypted backup')
        click('Restore')
        click('Restore configuration')
        expect(p.locator('.eventRows')).to_contain_text('Before restore')
        assert p.evaluate("async()=> (await api('/api/clip-locks')).items.length===1")
        assert not errors,errors
        b.close()
        print('PASS encrypted download, media recovery, verify, import, restore and lock retention')
    finally: cleanup([proc])
