"""Exercise the actual customer support asset over the local gateway."""
from os import getenv
from pathlib import Path
from uuid import uuid4

import pytest
import httpx
from playwright._impl._errors import Error as PlaywrightError
from playwright.sync_api import sync_playwright


@pytest.mark.browser
def test_customer_can_submit_and_reopen_support_view():
    with sync_playwright() as browser_tools:
        opts = {'headless': True, 'args': ['--no-sandbox', '--disable-dev-shm-usage']}
        chromium = getenv('PARKFLOW_TEST_CHROMIUM')
        if chromium:
            opts['executable_path'] = chromium
        elif Path('/usr/bin/chromium').exists():
            opts['executable_path'] = '/usr/bin/chromium'
        browser = browser_tools.chromium.launch(**opts)
        try:
            page = browser.new_page()
            page.set_default_timeout(12000)
            client=None
            try:
                page.goto('http://127.0.0.1:8000/', wait_until='domcontentloaded')
            except PlaywrightError as exc:
                if 'ERR_BLOCKED_BY_ADMINISTRATOR' not in str(exc):raise
                client=httpx.Client(base_url='http://127.0.0.1:8000',timeout=15)
                def forward(_source,url,method,body,headers):
                    response=client.request(method,url,content=body,headers=headers)
                    return {'status':response.status_code,'text':response.text}
                def reopen():
                    # New document/window; same real HTTP session, as a browser reload.
                    new_page=browser.new_page();new_page.set_default_timeout(12000)
                    new_page.expose_binding('_parkflow_http',forward)
                    new_page.set_content('<html><body></body></html>')
                    new_page.evaluate("""()=>{const storage=new Map();Object.defineProperty(window,'sessionStorage',{configurable:true,value:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)}});window.fetch=async(u,opt={})=>{let r=await window._parkflow_http(u,opt.method||'GET',opt.body||null,opt.headers||{});return new Response(r.text,{status:r.status,headers:{'Content-Type':'application/json'}})}}""")
                    html=client.get('/').text
                    for name in ('support','account'):
                        asset=client.get('/parkflow-'+name+'.js');asset.raise_for_status()
                        html=html.replace('<script src="/parkflow-'+name+'.js" defer></script>','<script>'+asset.text+'</script>')
                    new_page.set_content(html,wait_until='domcontentloaded')
                    return new_page
                page.close();page=reopen()
            page.locator('#email').fill(f'support-{uuid4().hex}@example.invalid')
            page.locator('#password').fill('LocalSupportBrowser2026!')
            page.get_by_role('button', name='Create account').click()
            page.locator('#authMsg').get_by_text('Account created', exact=False).wait_for()
            page.get_by_role('button', name='Sign in').click()
            page.locator('#workspace').wait_for(state='visible')
            page.get_by_role('button', name='Support & feedback').click()
            page.locator('#supportKind').select_option('COMPLAINT')
            page.locator('#supportSubject').fill('Test complaint about finding a slot')
            page.locator('#supportDetails').fill('Please review this request sent through the real customer portal.')
            page.evaluate("sessionStorage.setItem('parkflow_csrf', 'stale-test-token')")
            page.locator('#support').get_by_role('button', name='Submit').click()
            page.locator('#support').get_by_text('Saved. Reference', exact=False).wait_for()
            if client is None:page.reload(wait_until='domcontentloaded')
            else:page.close();page=reopen()
            page.locator('#workspace').wait_for(state='visible')
            page.get_by_role('button', name='Support & feedback').click()
            page.locator('#support').get_by_text('Test complaint about finding a slot', exact=True).wait_for()
        finally:
            if client is not None:client.close()
            browser.close()
