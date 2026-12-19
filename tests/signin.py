"""Sign in through the actual local page, including deep links."""
from playwright.sync_api import expect

def sign_in(page, password, name='admin'):
    page.wait_for_selector('#login')
    assert page.url.endswith('/login')
    page.locator('#username').fill(name)
    page.locator('#password').fill(password)
    page.locator('#login [type=submit]').click()
    expect(page.locator('#login')).to_have_count(0)
    expect(page.locator('#profileToggle')).to_be_visible()
    expect(page.locator('#pageTitle')).to_have_text('All cameras')
    assert page.url.endswith('/#all')
    expect(page.locator('main video')).to_have_count(0)

def profile_action(page, label, touch=False):
    for control in (page.locator('#profileToggle'),page.locator('#profileMenu').get_by_role('button',name=label,exact=True)):
        if touch: control.tap()
        else: control.click()
