"""Capture only synthetic camera output."""
import os
from signin import sign_in
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    args={'args':['--no-sandbox','--autoplay-policy=no-user-gesture-required']}
    if os.getenv('NVR_CHROMIUM'): args['executable_path']=os.environ['NVR_CHROMIUM']
    b=p.chromium.launch(**args)
    page=b.new_page(viewport={'width':1365,'height':850},device_scale_factor=1)
    page.goto(os.environ['NVR_TEST_URL'])
    sign_in(page,os.environ['NVR_TEST_PASSWORD'])
    page.get_by_text('SYNTHETIC DEMO').wait_for()
    page.evaluate("location.hash='monitor=wall'")
    page.wait_for_function('() => [...document.querySelectorAll("main video")].length === 2 && [...document.querySelectorAll("main video")].every(v => v.currentTime > 0)',timeout=25000)
    page.screenshot(path=os.getenv('NVR_PREVIEW_PATH','couch-pups-nvr-preview.png'))
    if os.getenv('NVR_PHONE_PATH'):
        phone=b.new_page(viewport={'width':390,'height':844},device_scale_factor=1,is_mobile=True,has_touch=True)
        phone.goto(os.environ['NVR_TEST_URL']+'/#room=Workshop')
        sign_in(phone,os.environ['NVR_TEST_PASSWORD'])
        phone.locator('#rooms button').filter(has_text='Workshop').click()
        phone.wait_for_function('() => document.querySelector("main video")?.currentTime > 0',timeout=25000)
        phone.screenshot(path=os.environ['NVR_PHONE_PATH'])
    print('Captured dashboard with both synthetic feeds playing')
