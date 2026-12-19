"""Use a new isolated state and the real setup-code command on a local terminal."""
import os, pty, re, socket, subprocess, sys, tempfile, time
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from protocol_integration import BASE, cleanup, unused_port
from signin import sign_in

port=unused_port()
url=f'http://127.0.0.1:{port}'
password='fixture administrator password'
env={k:v for k,v in os.environ.items() if not k.startswith('NVR_')}|dict(NVR_LAN_HTTP='1')
with tempfile.TemporaryDirectory() as d, sync_playwright() as pw:
    root=Path(d)
    cmd=[sys.executable,'app.py','--data',d]
    def launch():
        server=subprocess.Popen(cmd+['--port',str(port)],cwd=BASE,env=env)
        for _ in range(100):
            try:
                with socket.create_connection(('127.0.0.1',port),timeout=.3):return server
            except OSError:
                if server.poll() is not None: break
                time.sleep(.1)
        cleanup([server])
        raise RuntimeError('Local recorder did not start')
    def get_code():
        master,slave=pty.openpty()
        try:
            subprocess.run(cmd+['--setup-code'],cwd=BASE,env=env,stdout=slave,check=True)
            return re.search(rb'[0-9a-f]{4}(?:-[0-9a-f]{4}){3}',os.read(master,1024))[0].decode()
        finally:
            os.close(slave)
            os.close(master)
    proc=launch()
    try:
        b=pw.chromium.launch(executable_path=os.environ['NVR_CHROMIUM'])
        p=b.new_page(viewport=dict(width=320,height=700))
        p.set_default_timeout(6500)
        errors=[]
        p.on('pageerror',lambda e:errors.append(e.name))
        p.goto(url)
        expect(p.locator('#firstLogin')).to_be_visible()
        expect(p.locator('#firstLogin')).to_contain_text('Each code expires 15 minutes after you generate it')
        assert p.evaluate('document.documentElement.scrollWidth<=innerWidth')
        assert p.evaluate("()=>fetch('/api/status').then(r=>r.status)")==401
        submit=p.locator('#login [type=submit]')
        p.locator('#setupCode').fill('invalid')
        p.locator('#password').fill('short')
        p.locator('#confirmPassword').fill('short')
        expect(submit).to_be_disabled()
        p.locator('#password').fill(password)
        expect(submit).to_be_disabled()
        p.locator('#confirmPassword').fill(password)
        submit.click()
        expect(p.locator('#login .error')).to_contain_text('expired')
        code=get_code()
        assert code not in p.content() and code not in (root/'.setup-pending').read_text()
        p.locator('#setupCode').fill(code)
        with p.expect_request('**/api/sign-up') as request: submit.click()
        assert code not in request.value.post_data and password not in request.value.post_data
        expect(p.locator('#pageTitle')).to_have_text('All cameras')
        assert not (root/'.setup-pending').exists()
        assert not (root/'admin-password').exists()
        assert password not in (root/'users.json').read_text()
        assert p.evaluate("()=>fetch('/api/sign-up',{method:'POST'}).then(r=>r.status)")==409
        p.close()
        cleanup([proc])
        proc=launch()
        p=b.new_page()
        p.goto(url)
        expect(p.locator('#firstLogin')).to_be_hidden()
        sign_in(p,password)
        assert not errors,errors
        b.close()
        print('PASS setup code on private terminal, mobile sign-up, protected form, setup closed, restart and login')
    finally: cleanup([proc])
