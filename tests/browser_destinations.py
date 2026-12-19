"""Exercise manual switching with two simulated mounts on isolated local storage."""
import os,sys,tempfile,subprocess,time,socket
from pathlib import Path
from playwright.sync_api import sync_playwright,expect
from signin import sign_in,profile_action
from protocol_integration import unused_port,BASE,cleanup

port=unused_port()
secret='synthetic-owner-storage'
with tempfile.TemporaryDirectory() as tmp,sync_playwright() as pw:
    root=Path(tmp)
    for name in ('one','two'):
        (root/name).mkdir()
    fixture="""import app,archive_store,sys
from pathlib import Path
base=Path(sys.argv[-1]).parent
def location(root,target):
    if target not in ('/mnt/one','/mnt/two'):raise archive_store.StorageError('No fixture')
    return base/Path(target).name/'archive',base.stat().st_dev
archive_store.location=location
archive_store.options=lambda root:[dict(target='/mnt/'+key,filesystem='ext4',network=False,free=7*2**30,used=2**30,
    total=9*2**30,usable=True) for key in ('one','two')]
app.main()
"""
    env={k:v for k,v in os.environ.items() if not k.startswith('NVR_')}
    proc=subprocess.Popen([sys.executable,'-c',fixture,'--port',str(port),'--bind','127.0.0.1','--data',str(root/'data')],
        cwd=BASE,env=env|dict(NVR_LAN_HTTP='1',NVR_PASSWORD=secret))
    try:
        for _ in range(80):
            try:
                with socket.create_connection(('127.0.0.1',port),timeout=.2):break
            except OSError:time.sleep(.1)
        b=pw.chromium.launch(executable_path=os.environ['NVR_CHROMIUM'])
        page=b.new_page(viewport=dict(width=390,height=844))
        page.set_default_timeout(6000)
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(f'http://127.0.0.1:{port}/')
        sign_in(page,secret)
        profile_action(page,'Admin settings')
        def click(name):page.get_by_role('button',name=name,exact=True).click()
        click('Storage')
        expect(page.locator('.driveStats')).to_have_count(2)
        expect(page.locator('.driveStats').first.locator('strong')).to_have_text(['1.0 GiB','7.0 GiB','9.0 GiB'])
        expect(page.locator('.driveCard').first).to_contain_text('1.0 GiB reserved')
        click('Set up storage')
        modal=page.locator('.storageDialog')
        modal.get_by_role('button',name='External storage').click()
        def limits(v):
            modal.get_by_label('Recording cap (GiB)').fill(str(v))
            modal.get_by_label('Keep free (GiB)').fill('1')
        limits(2)
        click('Save storage')
        active=page.locator('.diskName')
        expect(active).to_contain_text('/mnt/one')
        expect(page.locator('#healthReport')).to_have_count(0)
        expect(page.get_by_role('button',name='Recording cameras')).to_have_count(0)
        click('Recording')
        expect(page.locator('#healthReport')).to_be_visible()
        expect(page.get_by_text('Add a camera to configure recording.')).to_be_visible()
        click('Storage')
        click('Add destination')
        expect(modal.get_by_label('Mounted storage')).to_have_value('/mnt/two')
        limits(3)
        modal.get_by_label('When storage fills').select_option('loop')
        click('Save destination')
        page.locator('.confirmDialog .primary').click()
        expect(page.locator('.destinationRow')).to_contain_text('Loop')
        expect(active).to_contain_text('/mnt/one')
        simulated=[dict(target='local',filesystem='internal',usable=True,total=24*2**30,free=18*2**30,used=6*2**30),
                   dict(target='/mnt/one',filesystem='ext4',usable=True,total=412*2**30,free=2**30,used=390*2**30),
                   dict(target='/srv/nas',filesystem='nfs',network=True,usable=False,reason='Read-only share')]
        page.route('**/api/storage',lambda r:r.fulfill(json={'options':simulated}),times=1)
        click('Rescan')
        expect(page.locator('.activeDrive')).to_contain_text('/mnt/one')
        expect(page.locator('.driveList')).to_contain_text('Internal storage')
        expect(page.locator('.driveList')).to_contain_text('Network share')
        expect(page.locator('.driveList')).to_contain_text('Read-only share')
        expect(page.locator('.driveList')).to_contain_text('Drive unavailable')
        expect(page.get_by_role('button',name='Switch')).to_be_disabled()
        for width in (320,390,820,1366):
            page.set_viewport_size(dict(width=width,height=840))
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        page.set_viewport_size(dict(width=390,height=844))
        click('Rescan')
        expect(page.locator('.driveCard')).to_have_count(2)
        click('Switch')
        page.locator('.confirmDialog .primary').click()
        expect(active).to_contain_text('/mnt/two')
        page.reload()
        expect(page.get_by_label('When storage fills')).to_have_value('loop')
        click('Switch')
        page.locator('.confirmDialog .primary').click()
        expect(active).to_contain_text('/mnt/one')
        expect(page.get_by_label('When storage fills')).to_have_value('stop')
        click('Forget')
        page.locator('.confirmDialog .primary').click()
        expect(page.locator('.destinationRow')).to_have_count(0)
        assert (root/'two/archive/.couch-pups-volume').is_file()
        assert not errors,errors
        print('PASS saved drives, switch both ways, separate loop settings, forget without deletion')
        b.close()
    finally:cleanup([proc])
