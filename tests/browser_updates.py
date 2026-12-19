"""Real login, update API and notification flow with an in-process dummy helper."""
import os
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
import app, updates, updater
def helper(command):
    if command=='check': return dict(available='2099.02.01-1',digest='a'*64)
    assert command=='install 2099.02.01-1 '+'a'*64
    raise updater.UpdateError('Simulated installation stopped.')
updates.packaged=helper
app.main()
"""
port=unused_port()
password='update-owner-fixture'
url=f'http://127.0.0.1:{port}'
with tempfile.TemporaryDirectory() as d,sync_playwright() as pw:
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
        assert p.evaluate("async()=>(await api('/api/backups')).items.length")==0
        assert p.evaluate("""async()=>{try{await api('/api/updates',{action:'install',version:'2099.02.01-1',confirm:true,current:'wrong'});return false}
            catch(e){return e.message.includes('current password')}}""")
        p.wait_for_timeout(3200)
        click('Install update')
        click('Install and restart')
        expect(p.locator('.settingsSide')).to_contain_text('Simulated installation stopped.')
        assert p.evaluate("async()=>(await api('/api/backups')).items.length")==1
        assert not errors,errors
        print('PASS update check, daily preference, mobile, bell, cancellation, admin password and backup before install')
        b.close()
    finally: cleanup([proc])
