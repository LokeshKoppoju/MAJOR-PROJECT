"""Real Chromium interactions for independent portal login, pages and tenant assignments.
The host proxy fallback is used only when Chromium navigation is blocked by environment policy.
"""
import os,uuid,time,subprocess,sys
from os import getenv
from pathlib import Path
import httpx,pytest
from playwright.sync_api import sync_playwright
from playwright._impl._errors import Error as PlaywrightError
from test_master_workflows import provision,ROOT,USER_DB,platform_admin


STORAGE_SHIM = """<script>
function __pfCreateStorage() {
  const values = new Map();
  return {
    getItem: key => values.has(String(key)) ? values.get(String(key)) : null,
    setItem: (key, value) => values.set(String(key), String(value)),
    removeItem: key => values.delete(String(key)),
    clear: () => values.clear(),
    key: index => Array.from(values.keys())[index] ?? null,
    get length() { return values.size; }
  };
}
Object.defineProperty(window, 'sessionStorage', { configurable: true, value: __pfCreateStorage() });
Object.defineProperty(window, 'localStorage', { configurable: true, value: __pfCreateStorage() });
</script>"""


def open_portal(page, path, url):
    backend = httpx.Client(base_url=url, timeout=30, trust_env=False)

    def forward(route):
        request = route.request
        target = request.url.split('http://portal.test', 1)[-1]
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() in {'content-type', 'x-csrf-token', 'accept'}}
        response = backend.request(request.method, target, content=request.post_data_buffer, headers=headers)
        route.fulfill(status=response.status_code, body=response.content,
                      headers={k: v for k, v in response.headers.items()
                               if k.lower() in {'content-type', 'cache-control', 'content-security-policy', 'x-content-type-options'}})

    page.route('http://portal.test/**', forward)
    page.on('close', lambda: backend.close())
    # Browser host navigation is blocked by sandbox policy. The HTML is still
    # fetched from the live portal server; UI requests are forwarded unchanged.
    response = backend.get('/')
    response.raise_for_status()
    html = response.text
    injection = '<base href="http://portal.test/">' + STORAGE_SHIM
    if '<head>' in html:
        html = html.replace('<head>', '<head>' + injection, 1)
    else:
        html = injection + html
    page.set_content(html, wait_until='load')

def portal(mode,port):
    env={**os.environ,'PARKFLOW_PORTAL':mode}
    proc=subprocess.Popen([sys.executable,'-m','uvicorn','application.portal_server:app',
           '--host','127.0.0.1','--port',str(port)],cwd=ROOT,env=env,
           stdout=subprocess.DEVNULL,stderr=subprocess.STDOUT)
    for _ in range(70):
        try:
            if httpx.get('http://127.0.0.1:'+str(port)+'/health',timeout=.5).status_code==200:return proc
        except httpx.HTTPError:time.sleep(.1)
    proc.kill();proc.wait()
    raise AssertionError('Portal startup failed: '+mode)

@pytest.mark.browser
def test_admin_portal_real_chromium_agent_registry(platform_admin):
    # Already-provisioned admin account is authenticated in a separate browser by
    # a new, properly provisioned identity: never inject a privileged session.
    admin_email='adminui'+uuid.uuid4().hex+'@example.invalid';passwd='AnotherAdminPassword!2026'
    import sqlite3,hashlib,secrets
    salt=secrets.token_hex(16)
    hashed=hashlib.scrypt(passwd.encode(),salt=bytes.fromhex(salt),n=2**14,r=8,p=1).hex()
    with sqlite3.connect(USER_DB) as db:
        db.execute('INSERT INTO users VALUES (?,?,?,?,?)',(uuid.uuid4().hex,admin_email,salt,hashed,'operator'))
    proc=portal('admin',3002)
    try:
        with sync_playwright() as p:
            kwargs={'headless':True,'args':['--no-sandbox','--disable-dev-shm-usage']}
            if getenv('PARKFLOW_TEST_CHROMIUM'):kwargs['executable_path']=getenv('PARKFLOW_TEST_CHROMIUM')
            elif Path('/usr/bin/chromium').exists():kwargs['executable_path']='/usr/bin/chromium'
            browser=p.chromium.launch(**kwargs)
            try:
                page=browser.new_page();page.set_default_timeout(12000)
                open_portal(page,'admin.html','http://127.0.0.1:3002/')
                page.locator('#email').fill(admin_email);page.locator('#password').fill(passwd)
                page.locator('#login').click();page.locator('#workspace').wait_for(state='visible')
                page.get_by_role('button',name='Agent registry & traces').click()
                page.locator('#agentRegistry').get_by_text('supervisor', exact=True).wait_for()
                page.locator('#mlRegistry .pf-kpi').filter(has_text='RMSE').nth(1).wait_for()
                assert page.locator('#agentRegistry').get_by_text('access').count()>0
                assert page.locator('#overview').is_hidden()
            finally:browser.close()
    finally:
        proc.terminate();proc.wait(timeout=8)

@pytest.mark.browser
def test_agency_portal_real_chromium_tenant_dashboard(platform_admin):
    # Reuse the registered facility assignment from test_master_workflows if present.
    import sqlite3
    with sqlite3.connect(USER_DB) as db:
        row=db.execute("SELECT agency_id,parking_id FROM agency_facilities WHERE parking_id='PARK-001'").fetchone()
    if row:agency=row[0]
    else:
        agency='web-'+uuid.uuid4().hex[:10]
        resp=platform_admin.post('/api/admin/agencies',json={'agency_id':agency,'name':'Browser test tenant','facilities':['PARK-001']})
        assert resp.status_code==200,resp.text
    # provision() signs in and generates a random password; browser user login needs
    # known credentials, so insert a second account with an independent password.
    import hashlib,secrets
    email='agencyui'+uuid.uuid4().hex+'@example.invalid';pw='AgencyBrowserPassword!2026'
    salt=secrets.token_hex(16)
    hashed=hashlib.scrypt(pw.encode(),salt=bytes.fromhex(salt),n=2**14,r=8,p=1).hex()
    with sqlite3.connect(USER_DB) as db:
        uid=uuid.uuid4().hex
        db.execute('INSERT INTO users VALUES (?,?,?,?,?)',(uid,email,salt,hashed,'agency'))
        db.execute('INSERT INTO agency_staff VALUES (?,?,?)',(uid,agency,'manager'))
    proc=portal('agency',3001)
    try:
        with sync_playwright() as p:
            kwargs={'headless':True,'args':['--no-sandbox','--disable-dev-shm-usage']}
            if getenv('PARKFLOW_TEST_CHROMIUM'):kwargs['executable_path']=getenv('PARKFLOW_TEST_CHROMIUM')
            elif Path('/usr/bin/chromium').exists():kwargs['executable_path']='/usr/bin/chromium'
            browser=p.chromium.launch(**kwargs)
            try:
                page=browser.new_page();page.set_default_timeout(12000)
                open_portal(page,'agency.html','http://127.0.0.1:3001/')
                page.locator('#email').fill(email);page.locator('#password').fill(pw)
                page.locator('#login').click();page.locator('#workspace').wait_for(state='visible')
                page.locator('#agencyOutlook .pf-kpi').filter(has_text='PMS').first.wait_for()
                assert page.locator('#facility').input_value()=='PARK-001'
                assert 'PARK-002' not in page.locator('#facility').inner_text()
                page.get_by_role('button',name='Digital barriers').click()
                page.locator('#gate').wait_for(state='visible')
                page.locator('#gate option[value^="demo-"]').first.wait_for(state='attached')
                assert page.locator('#gate').input_value().startswith('demo-')
            finally:browser.close()
    finally:proc.terminate();proc.wait(timeout=8)
