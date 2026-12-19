"""Four synthetic archived cameras with staggered cuts. Loopback only."""
import datetime,socket,json,os,shutil,subprocess,sys,tempfile,time
from pathlib import Path
from playwright.sync_api import sync_playwright,expect
from protocol_integration import unused_port, BASE, cleanup
from signin import sign_in,profile_action

password='local-timeline-fixture'
port=unused_port()
url=f'http://127.0.0.1:{port}'
def fixture(root):
    now=datetime.datetime.now()
    base=int(now.replace(hour=11,minute=40,second=0,microsecond=0).timestamp())
    src=root/'sample.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=480x270:rate=12:duration=10',
        '-c:v','libx264','-g','12','-preset','ultrafast','-movflags','faststart',str(src)],check=True)
    sound=root/'audio.mp4'
    subprocess.run(['ffmpeg','-v','error','-i',str(src),'-f','lavfi','-i','sine=frequency=432:duration=10',
        '-c:v','copy','-c:a','aac','-movflags','faststart',str(sound)],check=True)
    cams=[]
    for i,name in enumerate(['Yard 10','Lobby','Yard 2','Workshop']):
        cid=f'{i+1:016x}'
        cams.append(dict(id=cid,name=name,record=False,days=7,sample=i+1))
        path=root/'recordings'/cid
        path.mkdir(parents=True)
        for n in range(7):
            if n==3:continue
            t=base+(n+1)*10+i*.15
            target=path/f'{base}-12345678-{n:06d}.mp4'
            shutil.copy(sound if i in (1,3) else src,target)
            os.utime(target,(t,t))
    config=root/'config.json'
    config.write_text(json.dumps(dict(cams=cams,monitors=[dict(id='e'*16,name='Doors',cameras=[cams[2]['id'],cams[1]['id']])],limit=10,minfree=1,configured=True,demo=True,custom_order=True)))
    config.chmod(0o600)
    return base
with tempfile.TemporaryDirectory() as d,sync_playwright() as pw:
    base=fixture(Path(d))
    proc=subprocess.Popen([sys.executable,'app.py','--demo','--data',d,'--port',str(port),'--segment','5'],cwd=BASE,
        env={k:v for k,v in os.environ.items() if not k.startswith('NVR_')}|dict(NVR_PASSWORD=password))
    try:
        browser=pw.chromium.launch(executable_path=os.environ['NVR_CHROMIUM'])
        page=browser.new_page(has_touch=True,viewport={'width':1366,'height':820})
        errors=[]
        page.on('pageerror',lambda e:(errors.append(str(e)),print(e,flush=True)))
        page.set_default_timeout(7000)
        def click(name):page.get_by_role('button',name=name,exact=True).click()
        def ready(n):
            page.wait_for_function('''n=>{let vs=[...document.querySelectorAll('.reviewTile video')];
                return vs.length===n&&vs.every(v=>v.readyState>=2&&!v.seeking&&!v.hidden)}''',arg=n)
        for _ in range(100):
            if proc.poll() is not None:raise RuntimeError('Fixture stopped')
            try:
                with socket.create_connection(('127.0.0.1',port),timeout=.2):break
            except OSError:time.sleep(.05)
        page.goto(url)
        sign_in(page,password)
        expect(page.locator('.cardMeta strong')).to_have_text(['Lobby','Workshop','Yard 2','Yard 10'])
        profile_action(page,'Admin settings')
        click('Cameras')
        expect(page.locator('.settingsCamera strong')).to_have_text(['Lobby','Workshop','Yard 2','Yard 10'])
        click('Edit Lobby')
        page.mouse.click(2,2)
        expect(page.locator('#editor')).to_be_hidden()
        page.evaluate('state.manage_storage=true')
        # Hold a cold day request. Recent footage stays interactive, and
        # the eventual full response cannot move the playhead or selection.
        cold=[]
        page.evaluate('t=>{window.realClock=Date.now;Date.now=()=>t}',(base+100)*1000)
        page.route('**/api/timeline?*',lambda route:cold.append(route),times=1)
        click('Recordings')
        ready(4)
        assert len(cold)==1
        expect(page.locator('.review')).not_to_contain_text('Loading earlier footage')
        click('Select Workshop')
        page.get_by_label('Go to local time').fill('11:40:12')
        held_at=page.evaluate('playbackPosition.at')
        page.evaluate('Date.now=window.realClock')
        with page.expect_response(lambda r:r.url==cold[0].request.url) as full_day:
            cold[0].continue_()
        full_day.value.finished()
        expect(page.locator('.review')).not_to_contain_text('Loading earlier footage')
        assert page.evaluate('playbackPosition.at')==held_at
        expect(page.locator('.reviewTile.selected .reviewName')).to_have_text('Workshop')
        expect(page.get_by_role('button',name='Recording cameras')).to_have_count(0)
        selected=page.locator('.reviewTile.selected')
        selected.dispatch_event('wheel',dict(deltaY=-100,clientX=320,clientY=160))
        expect(selected.locator('.zoomReset')).to_be_visible()
        expect(page.locator('.reviewTile:not(.selected) .zoomReset:visible')).to_have_count(0)
        selected.locator('.zoomReset').click()
        expect(selected.locator('.zoomReset')).to_be_hidden()
        assert page.evaluate('playbackPosition.at')==held_at
        # A quiet refresh reuses only unchanged tracks. Test one new file,
        # one deleted file, a conditional poll and a full manual read.
        url_day=f'/api/timeline?from={base-60}&to={base+240}'
        snapshot=page.evaluate('p=>api(p)',url_day)
        assert len(snapshot['tracks'])==len(snapshot['versions'])==4
        def delta(previous):
            known=','.join(previous['versions'].values())
            return page.evaluate('p=>api(p)',url_day+'&known='+known)
        same=delta(snapshot)
        assert all(k in same['tracks'] or same['versions'][k]==v for k,v in snapshot['versions'].items())
        cid='0000000000000004'
        folder=Path(d)/'recordings'/cid
        added=folder/f'{base}-12345678-000007.mp4'
        shutil.copy(Path(d)/'sample.mp4',added)
        os.utime(added,(base+80,base+80))
        update=delta(same)
        assert len(update['tracks'][cid])==7
        added.unlink()
        assert len(delta(update)['tracks'][cid])==6
        with page.expect_response(lambda r:'/api/timeline?' in r.url and 'known=' in r.url):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        ready(4)
        with page.expect_response(lambda r:'/api/timeline?' in r.url and 'known=' not in r.url):
            click('Refresh')
        ready(4)
        clock=page.get_by_label('Go to local time')
        clock.fill('11:40:15')
        ready(4)
        click('Select Lobby')
        expect(page.locator('.reviewTile.selected .reviewName')).to_have_text('Lobby')
        expect(page.locator('.reviewTile')).to_have_count(4)
        click('Select Workshop')
        expect(page.locator('.reviewTile.selected .reviewName')).to_have_text('Workshop')
        expect(page.locator('.reviewLane.selected')).to_have_attribute('data-id',cid)
        assert page.evaluate('playbackPosition.at')==base+15
        click('Next clip')
        assert abs(page.evaluate('playbackPosition.at')-(base+20.45))<.2
        click('Previous clip')
        assert abs(page.evaluate('playbackPosition.at')-(base+10.45))<.2
        clock.fill('11:40:15')
        clock.focus()
        page.keyboard.press('ArrowRight')
        assert page.evaluate('playbackPosition.at')==base+15
        page.get_by_label('Recording timeline',exact=True).focus()
        for key,offset in [('ArrowRight',25),('Shift+ArrowRight',26),('Shift+ArrowLeft',25),('ArrowLeft',15)]:
            page.keyboard.press(key)
            assert page.evaluate('playbackPosition.at')==base+offset
        ready(4)
        click('Lock clip for Lobby')
        expect(page.locator('.lockedSpan')).to_have_count(1)
        expect(page.locator('.reviewTile.selected .reviewName')).to_have_text('Workshop')
        expect(page.locator('.reviewTile')).to_have_count(4)
        click('Unlock clip for Lobby')
        click('Cancel')
        expect(page.locator('.tileLock.locked')).to_have_count(1)
        click('Lock clip for Workshop')
        expect(page.locator('.tileLock.locked')).to_have_count(2)
        clock.fill('11:40:25')
        expect(page.locator('.tileLock.locked')).to_have_count(0)
        clock.fill('11:40:15')
        expect(page.locator('.tileLock.locked')).to_have_count(2)
        click('Previous day')
        expect(page.locator('.reviewTile')).to_have_count(0)
        click('Locked')
        expect(page.locator('.lockedRow')).to_have_count(2)
        for w in [1366,390,320]:
            page.set_viewport_size(dict(width=w,height=800))
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'),w
            if os.getenv('NVR_SHOTS'):page.screenshot(path=os.environ['NVR_SHOTS']+'locked-'+str(w)+'.png')
        page.locator('.lockFilters select').first.select_option(label='Lobby')
        expect(page.locator('.lockedRow')).to_have_count(1)
        page.locator('.lockedRow button').first.click()
        page.wait_for_function("()=>document.querySelector('.lockedPlayer video')?.readyState>=2")
        page.mouse.click(2,2)
        expect(page.locator('.lockedPlayer')).to_have_count(0)
        with page.expect_download() as clip_download:page.locator('.lockedRow a').click()
        assert clip_download.value.suggested_filename.endswith('.mp4')
        page.locator('.lockedRow button').last.click()
        page.locator('.confirmDialog .primary').click()
        expect(page.locator('.lockedRow')).to_have_count(1)
        expect(page.locator('.lockedRow strong')).to_have_text('Workshop')
        click('Video')
        click('Next day')
        clock.fill('11:40:15')
        ready(4)
        click('Unlock clip for Workshop')
        page.locator('.confirmDialog .primary').click()
        expect(page.locator('.tileLock.locked')).to_have_count(0)
        click('Locked')
        expect(page.get_by_text('No locked clips yet')).to_be_visible()
        click('Video')
        ready(4)
        expect(page.locator('.reviewControls .markerFilter + [aria-label="Playback speed"]')).to_be_visible()
        expect(page.locator('.laneLabels .markerFilter')).to_have_count(0)
        for width,height in [(1512,780),(1366,820),(1171,768),(1111,768),(1041,768),(931,768),(821,750),(781,750),(720,740),(390,844),(320,700)]:
            page.set_viewport_size(dict(width=width,height=height))
            page.wait_for_timeout(120)
            bar=page.locator('.reviewBar').bounding_box()
            assert page.locator('.cameraDropdown').bounding_box()['width']>=32,width
            assert page.locator('.reviewControls').evaluate('c=>c.scrollWidth<=c.clientWidth'),width
            assert page.get_by_label('Playback speed').bounding_box()['width']>=52,width
            assert bar['height']<=(60 if width>780 else 100),(width,bar)
            assert page.evaluate("document.querySelector('.reviewBar').scrollWidth<=document.querySelector('.reviewBar').clientWidth"),width
            if os.getenv('NVR_SHOTS'):page.screenshot(path=os.environ['NVR_SHOTS']+str(width)+'.png',full_page=True)
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'),width
        for w,h in [(390,844),(844,390),(667,375),(568,320),(812,375),(932,430)]:
            page.set_viewport_size(dict(width=w,height=h))
            expect(page.locator('.reviewStage.stacked')).to_be_visible()
            assert page.locator('.reviewStage').evaluate('s=>s.scrollHeight>s.clientHeight')
            assert page.locator('.reviewTile').first.bounding_box()['width']>=w-56
            assert page.locator('.reviewStage').evaluate('s=>s.firstElementChild.clientHeight<=s.clientHeight'),w
            if w>h:
                assert page.locator('.reviewTimeline').evaluate('t=>t.getBoundingClientRect().bottom<=innerHeight'),w
                assert page.locator('.reviewControls').evaluate('c=>c.scrollWidth<=c.clientWidth'),w
                assert page.locator('[aria-label="Timeline range"]').bounding_box()['width']>=64,w
            click('Show grid')
            expect(page.locator('.reviewStage.stacked')).to_have_count(0)
            click('Stack videos')
        page.set_viewport_size(dict(width=390,height=844))
        page.get_by_label('Timeline range').select_option('900')
        strip=page.locator('.reviewStrip')
        rect=strip.bounding_box()
        x=rect['x']+rect['width']/2
        y=rect['y']+10
        page.mouse.move(x,y)
        page.mouse.wheel(32,0)
        page.wait_for_timeout(220)
        assert page.evaluate('playbackPosition.at')>base+30
        strip.dispatch_event('wheel',dict(deltaY=-60,ctrlKey=True,clientX=x,clientY=y,cancelable=True))
        page.wait_for_timeout(100)
        old=page.evaluate('playbackPosition.span')
        assert 60<old<900
        cdp=page.context.new_cdp_session(page)
        def touch(phase,*xs):
            cdp.send('Input.dispatchTouchEvent',dict(type='touch'+phase,touchPoints=[dict(x=t,y=y,id=i+1) for i,t in enumerate(xs)]))
        touch('Start',x-22,x+22)
        touch('Move',x-63,x+63)
        touch('End')
        page.wait_for_timeout(120)
        assert page.evaluate('playbackPosition.span')<old
        t=page.evaluate('playbackPosition.at')
        touch('Start',x+70)
        touch('Move',x+30)
        touch('End')
        page.wait_for_timeout(120)
        assert page.evaluate('playbackPosition.at')>t+3
        clock.fill('11:40:15')
        page.set_viewport_size(dict(width=1366,height=820))
        page.get_by_label('Timeline range').select_option('60')
        strip=page.locator('.reviewStrip')
        rect=strip.bounding_box()
        page.mouse.move(rect['x']+rect['width']*.5,rect['y']+8)
        page.mouse.down()
        page.mouse.move(rect['x']+rect['width']*.56,rect['y']+8,steps=10)
        page.mouse.up()
        ready(4)
        assert abs(page.evaluate('playbackPosition.at')-base-18.6)<.2
        def audible():
            return page.locator('.reviewTile').evaluate_all('''tiles=>tiles.filter(t=>!t.querySelector('video').muted).map(t=>t.querySelector('.reviewName').textContent)''')
        assert not audible()
        page.evaluate("displayPrefs().rememberAudio=true;saveDisplay()")
        click('Playback audio')
        expect(page.get_by_label('Listen to Yard 10')).to_be_disabled()
        page.get_by_label('Listen to Workshop').check()
        page.get_by_label('Listen to Lobby').check()
        assert audible()==['Lobby','Workshop']
        expect(page.locator('.listeningBadge:visible')).to_have_count(2)
        if os.getenv('NVR_SHOTS'):page.screenshot(path=os.environ['NVR_SHOTS']+'audio.png')
        page.keyboard.press('Escape')
        page.get_by_label('Playback speed').select_option('2')
        click('Play')
        page.wait_for_function('''()=>[...document.querySelectorAll('.reviewTile video')].every(v=>!v.paused&&v.currentSrc.endsWith("000002.mp4")&&v.currentTime>.2)''')
        click('Pause')
        readings=page.locator('.reviewTile video').evaluate_all('vs=>vs.map(v=>v.currentTime)')
        assert max(readings)-min(readings)<1, readings
        assert audible()==['Lobby','Workshop']
        t=page.evaluate('playbackPosition.at')
        if page.get_by_role('button',name='Select Lobby',exact=True).count():click('Select Lobby')
        expect(page.locator('.reviewTile')).to_have_count(4)
        click('Expand Lobby')
        expect(page.locator('.review.solo')).to_be_visible()
        assert audible()==['Lobby']
        click('Switch playback camera')
        page.get_by_role('radio',name='Workshop').check()
        ready(1)
        expect(page.locator('.reviewName')).to_have_text('Workshop')
        click('Back to grid')
        ready(4)
        assert page.evaluate('playbackPosition.at')==t
        assert set(audible())=={'Lobby','Workshop'}
        click('Playback audio')
        click('Listen only to Lobby')
        assert audible()==['Lobby']
        assert page.evaluate("displayPrefs().reviewAudio.length===1")
        page.keyboard.press('Escape')
        click('Snapshots')
        click('Video')
        ready(4)
        assert audible()==['Lobby']
        click('Playback audio')
        click('Mute all')
        assert not audible()
        assert page.evaluate("displayPrefs().reviewAudio.length===0")
        page.mouse.click(2,2)
        expect(page.locator('.soundMenu')).to_be_hidden()
        click('Choose playback cameras')
        page.get_by_role('checkbox',name='Lobby').uncheck()
        ready(3)
        page.locator('#playbackMenu').get_by_role('button',name='Doors').click()
        ready(2)
        def verify_order(expected):
            assert page.locator('.reviewTile').evaluate_all('''nodes=>nodes.sort((a,b)=>a.offsetTop-b.offsetTop||a.offsetLeft-b.offsetLeft).map(n=>n.querySelector('.reviewName').textContent)''')==expected
            assert page.locator('.laneLabels button').all_text_contents()==expected
            assert page.locator('.gridOption input:checked').evaluate_all('nodes=>nodes.map(n=>n.getAttribute("aria-label"))')==expected
        click('Choose playback cameras')
        verify_order(['Lobby','Yard 2'])
        click('Move Yard 2 up')
        verify_order(['Yard 2','Lobby'])
        expect(page.locator('.cameraDropdown')).to_contain_text('Doors')
        assert page.evaluate('state.monitors[0].cameras[0]===state.cameras[2].id')
        page.get_by_role('checkbox',name='Lobby').uncheck()
        page.get_by_role('checkbox',name='Lobby').check()
        verify_order(['Yard 2','Lobby'])
        page.wait_for_function('()=>pendingPreferences===0')
        assert page.evaluate("async()=>JSON.stringify((await api('/api/status')).preferences.playbackOrder)===JSON.stringify(displayPrefs().playbackOrder)")
        click('Reset A–Z')
        verify_order(['Lobby','Yard 2'])
        click('All with footage')
        ready(4)
        click('Choose playback cameras')
        page.mouse.click(2,2)
        expect(page.locator('#playbackMenu')).to_be_hidden()
        grip=page.locator('.timelineGrip').bounding_box()
        page.mouse.move(grip['x']+60,grip['y']+6)
        page.mouse.down()
        page.mouse.move(grip['x']+60,grip['y']+82,steps=8)
        page.mouse.up()
        expect(page.locator('.reviewLane')).to_have_count(1)
        page.locator('.timelineGrip').click()
        expect(page.locator('.reviewLane')).to_have_count(4)
        clock.fill('11:40:15')
        click('Export range')
        rect=strip.bounding_box()
        x=rect['x'];y=rect['y']+12
        page.mouse.move(x+rect['width']*.40,y)
        page.mouse.down()
        page.mouse.move(x+rect['width']*.65,y,steps=10)
        page.mouse.up()
        if os.getenv('NVR_SHOTS'):
            for w,h in [(1366,820),(390,844),(320,700),(844,390),(667,375),(568,320)]:
                page.set_viewport_size(dict(width=w,height=h))
                page.wait_for_timeout(160)
                page.screenshot(path=os.environ['NVR_SHOTS']+'range-'+str(w)+'.png',full_page=True)
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'),w
            page.set_viewport_size(dict(width=1366,height=820))
        strip.dispatch_event('wheel',dict(deltaY=45,ctrlKey=True,clientX=x+150,clientY=y,cancelable=True))
        page.wait_for_timeout(80)
        expect(page.get_by_label('Export start')).to_have_value('11:40:09')
        expect(page.get_by_label('Export end')).to_have_value('11:40:24')
        page.get_by_label('Export end').fill('11:40:43')
        expect(page.get_by_role('button',name='Download MP4')).to_be_disabled()
        page.get_by_label('Export end').fill('11:40:24')
        with page.expect_download(timeout=16000) as export:click('Download MP4')
        file=export.value.path()
        duration=subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration','-of','default=nw=1:nk=1',file])
        assert abs(float(duration)-15)<.2
        click('Cancel export')
        for w,h in [(390,844),(320,700)]:
            page.set_viewport_size(dict(width=w,height=h))
            click('Export range')
            page.wait_for_timeout(180)
            assert strip.bounding_box()['y']+strip.bounding_box()['height']<h-58
            click('Cancel export')
            page.get_by_role('button',name='Select Workshop',exact=True).or_(page.get_by_role('button',name='Select Yard 2',exact=True)).first.tap()
            page.get_by_role('button',name='Select Lobby',exact=True).tap()
            expect(page.locator('.reviewTile')).to_have_count(4)
            page.get_by_role('button',name='Expand Lobby',exact=True).tap()
            click('Export range')
            assert page.evaluate('document.querySelector(".review.solo").scrollWidth<=innerWidth')
            assert strip.bounding_box()['y']+strip.bounding_box()['height']<=h
            assert page.evaluate('document.querySelector(".soundChoice").getBoundingClientRect().bottom<=document.querySelector(".rangeBar").getBoundingClientRect().top')
            if os.getenv('NVR_SHOTS'):page.screenshot(path=os.environ['NVR_SHOTS']+'solo-'+str(w)+'.png')
            click('Playback audio')
            page.get_by_label('Listen to Lobby').check()
            assert audible()==['Lobby']
            if os.getenv('NVR_SHOTS'):page.screenshot(path=os.environ['NVR_SHOTS']+'sound-'+str(w)+'.png')
            click('Mute all')
            page.keyboard.press('Escape')
            click('Cancel export')
            click('Back to grid')
        page.set_viewport_size(dict(width=1366,height=820))
        clock.fill('11:40:35')
        expect(page.locator('.reviewTile video:visible')).to_have_count(0)
        expect(page.locator('.tileLock:visible')).to_have_count(0)
        click('Play')
        ready(4)
        click('Pause')
        assert base+40<=page.evaluate('playbackPosition.at')<base+50
        click('Previous day')
        expect(page.locator('.reviewStage')).to_contain_text('No recordings')
        click('Next day')
        ready(4)
        clock.fill('11:40:15')
        click('Lock clip for Lobby')
        expect(page.locator('.tileLock.locked')).to_have_count(1)
        click('Locked')
        page.locator('.lockedRow button').first.click()
        click('View on timeline')
        ready(1)
        expect(page.locator('.tileLock.locked')).to_have_count(1)
        assert base+10 <= page.evaluate('playbackPosition.at') < base+20
        # A locked clip is temporary. Presets and checkbox edits survive reload.
        click('Home')
        click('Recordings')
        ready(4)
        click('Choose playback cameras')
        page.locator('#playbackMenu').get_by_role('button',name='Doors').click()
        ready(2)
        page.reload()
        ready(2)
        expect(page.locator('.cameraDropdown')).to_contain_text('Doors')
        # Use the middle of a shared clip. The preset can land before Workshop's next segment.
        page.get_by_label('Go to local time').fill('11:40:15')
        ready(2)
        click('Choose playback cameras')
        verify_order(['Lobby','Yard 2'])
        page.get_by_role('checkbox',name='Workshop').check()
        ready(3)
        page.reload()
        ready(3)
        click('Choose playback cameras')
        verify_order(['Lobby','Workshop','Yard 2'])
        page.keyboard.press('Escape')
        assert not errors,errors
        click('Home')
        expect(page.locator('.recordButton')).to_have_count(0)
        expect(page.locator('#allPlayback, main video')).to_have_count(0)
        click('Doors')
        if not page.locator('.card').nth(1).evaluate("el=>el.classList.contains('toolsOpen')"):click('Controls for Lobby')
        click('Start recording for Lobby')
        page.mouse.click(2,2)
        assert page.evaluate('state.cameras.every(c=>!c.record)')
        if not page.locator('.card').nth(1).evaluate("el=>el.classList.contains('toolsOpen')"):click('Controls for Lobby')
        click('Start recording for Lobby')
        click('Start recording')
        page.wait_for_function('()=>state.cameras.filter(c=>c.record).length===1')
        click('Open Lobby')
        page.locator('#focus .recordButton').click()
        click('Stop recording')
        page.wait_for_function('()=>state.cameras.every(c=>!c.record)')
        assert not errors,errors
        browser.close()
        print('PASS four-camera playback, camera and audio selection, export, scrub, gap, boundary, day, focus, dialog dismissal, recording controls and independent ordering')
    finally:
        cleanup([proc])
