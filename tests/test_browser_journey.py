"""Real Chromium UI journey, backed by network, PMS and PAC HTTP services.
Requires: pip install playwright; python -m playwright install chromium OR installed Chromium.
"""
import datetime,uuid
from os import getenv
from pathlib import Path
import httpx
from playwright._impl._errors import Error as PlaywrightError
import pytest
from playwright.sync_api import sync_playwright

@pytest.mark.browser
def test_customer_journey_through_browser():
    with sync_playwright() as p:
        options={'headless':True,'args':['--no-sandbox','--disable-dev-shm-usage']}
        if getenv('PARKFLOW_TEST_CHROMIUM'):options['executable_path']=getenv('PARKFLOW_TEST_CHROMIUM')
        elif Path('/usr/bin/chromium').exists():options['executable_path']='/usr/bin/chromium'
        browser=p.chromium.launch(**options)
        page=browser.new_page(viewport={'width':1280,'height':850},accept_downloads=False)
        page.set_default_timeout(12000)
        errors=[]
        page.on("pageerror",lambda error:errors.append(str(error)))
        try:
            from browser_transport import attach_gateway
            client=attach_gateway(page)
            email='web'+uuid.uuid4().hex[:12]+'@example.invalid';plate='TS'+uuid.uuid4().hex[:9].upper()
            page.locator('#email').fill(email);page.locator('#password').fill('BrowserSecurePassword!2026')
            page.get_by_role('button',name='Create account').click()
            page.locator('#authMsg').get_by_text('Account created',exact=False).wait_for()
            page.get_by_role('button',name='Sign in').click()
            page.locator('#workspace').wait_for(state='visible')
            page.get_by_role('button',name='Vehicles',exact=True).click()
            page.locator('#plate').fill(plate)
            page.get_by_role('button',name='Add vehicle').click()
            page.locator('#vehicleList').get_by_text(plate,exact=False).wait_for()
            page.locator('nav').get_by_role('button',name='Find parking',exact=True).click()
            a=datetime.datetime.now()+datetime.timedelta(minutes=4)
            b=a+datetime.timedelta(minutes=45)
            page.locator('#start').fill(a.strftime('%Y-%m-%dT%H:%M'))
            page.locator('#end').fill(b.strftime('%Y-%m-%dT%H:%M'))
            page.locator('#locationSearch').fill('Central')
            page.get_by_role('button',name='Search locations',exact=True).click()
            page.locator('#locationChoices button').first.click()
            page.get_by_role('button',name='Find available spaces',exact=True).click()
            page.locator('#discovery .facility-card').first.wait_for()
            assert page.locator('#discovery .facility-card').count()>=2
            page.locator('#discovery button').first.click()
            page.locator('#available button').first.wait_for()
            page.locator('#layoutScene .spatial-slot').first.wait_for()
            assert page.locator('#layoutScene .state-free').count()>0
            page.locator('#insights .pf-kpi').first.wait_for()
            assert page.locator('#layoutZone option').count()>1
            page.locator('#layoutZone').select_option(index=1)
            assert page.locator('#layoutScene .spatial-zone').count()==1
            page.locator('#layoutZone').select_option(index=0)
            page.locator('#layoutAngle').fill('0')
            assert 'rotateX(0deg)' in page.locator('#layoutScene').get_attribute('style')
            page.locator('#available button').first.click()
            page.locator('#review').wait_for(state='visible')
            page.get_by_role('button',name='Confirm this booking hold').click()
            page.locator('#bookings').wait_for(state='visible')
            page.get_by_role('button',name='Review payment').first.wait_for()
            page.once('dialog',lambda dialog:dialog.accept())
            page.get_by_role('button',name='Review payment').first.click()
            page.locator('#credential').wait_for(state='visible')
            assert page.locator('#qr').input_value()
            assert page.locator('#scanPlate').input_value()==plate
            # Customers only hold a QR pass: there is no self-service gate button.
            # Entry and exit go through the same authorised gate API with this session.
            assert page.get_by_role('button',name='Entry / Exit').count()==0
            token=client.get('/api/csrf').json()['csrf_token']
            for direction,gate in (('entry','demo-entry'),('exit','demo-exit')):
                response=client.post('/api/gate/'+direction,headers={'X-CSRF-Token':token},json={
                    'qr_token':page.locator('#qr').input_value(),'observed_plate':plate,'gate_id':gate})
                assert response.status_code==200 and response.json()['pac_acknowledged'],response.text
            page.get_by_role('button',name='My bookings',exact=True).click()
            page.locator('#bookingList').get_by_text('Completed',exact=False).first.wait_for()
            assert page.locator('#bookingList pre').count()==0
            page.locator('nav').get_by_role('button',name='My profile',exact=True).click()
            page.locator('#accountDisplayName').wait_for()
            assert '"id"' not in page.locator('#profileDetails').inner_text()
            page.locator('nav').get_by_role('button',name='Notifications',exact=True).click()
            assert page.locator('#notifications').is_visible()
            page.set_viewport_size({'width':390,'height':844})
            assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
            page.set_viewport_size({'width':1280,'height':850})
            assert not errors,errors
            # Emulates a fresh tab/reload with the cookie but no tab-local CSRF token.
            # The real UI must recover a synchronizer token before a new write.
            page.evaluate("sessionStorage.removeItem('parkflow_csrf')")
            page.get_by_role('button',name='Vehicles',exact=True).click()
            another='TS'+uuid.uuid4().hex[:9].upper()
            page.locator('#plate').fill(another)
            page.get_by_role('button',name='Add vehicle').click()
            page.locator('#vehicleList').get_by_text(another,exact=False).wait_for()
        finally:
            if "client" in locals(): client.close()
            browser.close()
