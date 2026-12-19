"""Real login, update API and notification flow with an in-process dummy helper."""
import os
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

from playwright.sync_api import sync_playwright,expect
from protocol_integration import BASE,cleanup,unused_port
from signin import sign_in,profile_action

fixture="""
import app, updates, updater, time, sys
from pathlib import Path
root=Path(sys.argv[sys.argv.index('--data')+1])
updater.PUBLIC_KEY=(root/'test.pub').read_text()
def helper(command):
    if isinstance(command,bytes):
        assert command==(root/'update.cpupdate').read_bytes()
        raise updater.UpdateError('Simulated offline installation stopped.')
    if command=='check': return dict(available='2099.02.01-1',digest='a'*64)
    assert command=='install 2099.02.01-1 '+'a'*64
    if (root/'restart').exists():
        time.sleep(45)
    raise updater.UpdateError('Simulated installation stopped.')
updates.packaged=helper
app.main()
"""
port=unused_port()
password='update-owner-fixture'
url=f'http://127.0.0.1:{port}'
with tempfile.TemporaryDirectory() as d,sync_playwright() as pw:
    # Sign an isolated, non-executable dummy package for the upload flow.
    root=Path(d)
    control=root/'package/DEBIAN'
    control.mkdir(parents=True)
    version='2099.02.02-1'
    (control/'control').write_text('Package: couch-pups-nvr\nArchitecture: all\nVersion: '+version+
                                  '\nMaintainer: Fixture <admin@example.invalid>\nDescription: Test\n')
    subprocess.run(['dpkg-deb','--root-owner-group','-b',root/'package',root/'test.deb'],check=True)
    package=(root/'test.deb').read_bytes()
    sha=hashlib.sha256(package).hexdigest()
    (root/'message').write_text(f'couch-pups-nvr\n{version}\n{sha}\n')
    subprocess.run(['openssl','genpkey','-algorithm','ED25519','-out',root/'test.key'],check=True)
    subprocess.run(['openssl','pkey','-in',root/'test.key','-pubout','-out',root/'test.pub'],check=True)
    signature=subprocess.check_output(['openssl','pkeyutl','-sign','-rawin','-in',root/'message','-inkey',root/'test.key'])
    bundle=json.dumps(dict(version=version,sha256=sha,signature=signature.hex())).encode()+b'\n'+package
    (root/'update.cpupdate').write_bytes(bundle)
    env={k:v for k,v in os.environ.items() if not k.startswith('NVR_')}
    proc=subprocess.Popen([sys.executable,'-c',fixture,'--demo','--data',d,'--port',str(port)],
        cwd=BASE,env=env|dict(NVR_LAN_HTTP='1',NVR_PASSWORD=password,NVR_UPDATE_MODE='package'))
    try:
        for _ in range(100):
            try:
                with socket.create_connection(('127.0.0.1',port),timeout=.2):break
            except OSError: time.sleep(.1)
        b=pw.chromium.launch(executable_path=os.environ['NVR_CHROMIUM'])
        p=b.new_page(viewport=dict(width=1366,height=790))
        errors=[]
        p.on('pageerror',lambda e:errors.append(str(e)))
        p.set_default_timeout(7500)
        def click(label):p.get_by_role('button',name=label,exact=True).click()
        p.goto(url)
        sign_in(p,password)
        profile_action(p,'Admin settings')
        click('App updates')
        box=p.get_by_label('Check daily and notify administrators')
        expect(box).to_be_checked()
        expect(p.get_by_role('button',name='Check for updates')).to_be_enabled()
        expect(p.locator('.settingsSide')).not_to_contain_text('Connect GitHub')
        box.uncheck()
        expect(box).to_be_enabled()
        p.reload()
        expect(box).not_to_be_checked()
        with p.expect_file_chooser() as chooser: click('Upload update')
        chooser.value.set_files(dict(name='bad.cpupdate',mimeType='application/octet-stream',buffer=bundle+b'x'))
        expect(p.locator('.settingsSide')).to_contain_text('verification failed')
        expect(p.locator('.updateDetails')).to_be_empty()
        with p.expect_file_chooser() as chooser: click('Upload update')
        chooser.value.set_files(root/'update.cpupdate')
        expect(p.locator('.updateDetails')).to_contain_text('Uploaded version '+version)
        click('Cancel upload')
        expect(p.locator('.updateDetails')).to_be_empty()
        with p.expect_file_chooser() as chooser: click('Upload update')
        chooser.value.set_files(root/'update.cpupdate')
        expect(p.locator('.updateDetails')).to_contain_text('Uploaded version '+version)
        if os.getenv('NVR_SHOTS'):p.screenshot(path=os.environ['NVR_SHOTS']+'upload.png',full_page=True)
        assert p.evaluate("async()=>(await api('/api/backups')).items.length")==0
        p.get_by_label('Current admin password').fill(password)
        click('Install update')
        click('Install and restart')
        expect(p.locator('.settingsSide')).to_contain_text('Simulated offline installation stopped.')
        click('Check for updates')
        expect(p.locator('.updateDetails')).to_contain_text('2099.02.01-1',timeout=7000)
        for width in (1366,320,390):
            p.set_viewport_size(dict(width=width,height=830))
            assert p.evaluate('document.documentElement.scrollWidth<=innerWidth')
            if os.getenv('NVR_SHOTS'):p.screenshot(path=os.environ['NVR_SHOTS']+str(width)+'.png',full_page=True)
        click('Home')
        p.evaluate('()=>refresh()')
        p.locator('#alertsLink').click()
        p.locator('.newNotice').filter(has_text='2099.02.01-1').click()
        expect(p.locator('.updateDetails')).to_contain_text('2099.02.01-1')
        assert p.url.endswith('#admin/updates')
        p.get_by_label('Current admin password').fill(password)
        click('Install update')
        click('Cancel')
        assert p.evaluate("async()=>(await api('/api/backups')).items.length")==1
        assert p.evaluate("""async()=>{try{await api('/api/updates',{action:'install',version:'2099.02.01-1',confirm:true,current:'wrong'});return false}
            catch(e){return e.message.includes('current password')}}""")
        p.wait_for_timeout(3200)
        click('Install update')
        click('Install and restart')
        expect(p.locator('.settingsSide')).to_contain_text('Simulated installation stopped.')
        assert p.evaluate("async()=>(await api('/api/backups')).items.length")==2
        expect(p.locator('.updateProgress')).to_have_count(0)
        # A separate attempt stays busy until the disposable recorder is stopped.
        (Path(d)/'restart').touch()
        p.get_by_label('Current admin password').fill(password)
        click('Install update')
        click('Install and restart')
        modal=p.locator('.updateProgress')
        expect(modal).to_contain_text('Installing update')
        p.keyboard.press('Escape')
        p.mouse.click(5,5)
        expect(modal).to_be_visible()
        p.wait_for_function("async()=> (await api('/api/updates')).busy==='install'")
        cleanup([proc])
        expect(modal).to_contain_text('Reconnecting to the recorder',timeout=10000)
        if os.getenv('NVR_SHOTS'):p.screenshot(path=os.environ['NVR_SHOTS']+'reconnect.png')
        assert p.evaluate('document.documentElement.scrollWidth<=innerWidth')
        expect(p.locator('#recordAlert')).not_to_contain_text('connection lost')
        expect(p.locator('.settingsSide')).not_to_contain_text('Failed to fetch')
        assert 'Recorder unreachable' not in p.evaluate("sessionStorage.getItem('nvr.reportQueue.v1')||''")
        proc=subprocess.Popen(proc.args,cwd=BASE,env=env|dict(NVR_LAN_HTTP='1',NVR_PASSWORD=password,NVR_UPDATE_MODE='package'))
        expect(p.locator('#login')).to_be_visible(timeout=15000)
        assert p.url==url+'/login'
        assert not errors,errors
        print('PASS offline upload and verification, update check, daily preference, mobile, bell, cancellation, password, backup, failure, restart and sign-in')
        b.close()
    finally: cleanup([proc])
