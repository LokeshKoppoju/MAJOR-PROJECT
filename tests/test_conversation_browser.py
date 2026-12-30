"""Actual Chromium DOM interactions and live gateway-backed conversational chat.

Chromium in the sandbox blocks localhost navigation; browser fetch requests are
forwarded to the actual five-service stack by httpx, preserving its cookies.
"""
import uuid
from os import getenv
from pathlib import Path
import httpx
import pytest
from playwright.sync_api import sync_playwright

ROOT=Path(__file__).resolve().parents[1]

@pytest.mark.browser
def test_chat_turns_safe_rendering_selection_and_reset():
    with sync_playwright() as p:
        args={'headless':True,'args':['--no-sandbox','--disable-dev-shm-usage']}
        if getenv('PARKFLOW_TEST_CHROMIUM'):args['executable_path']=getenv('PARKFLOW_TEST_CHROMIUM')
        elif Path('/usr/bin/chromium').exists():args['executable_path']='/usr/bin/chromium'
        browser=p.chromium.launch(**args)
        try:
            page=browser.new_page(viewport={'width':1050,'height':860})
            page.set_default_timeout(15000)
            with httpx.Client(base_url='http://127.0.0.1:8000',timeout=30) as session:
                from browser_transport import attach_gateway
                transport=attach_gateway(page)
                email='convo-browser-'+uuid.uuid4().hex+'@example.invalid';password='StrongBrowserChatPassword!2026'
                page.locator('#email').fill(email);page.locator('#password').fill(password)
                page.get_by_role('button',name='Create account').click()
                page.locator('#authMsg').get_by_text('Account created',exact=False).wait_for()
                page.get_by_role('button',name='Sign in').click()
                page.locator('#workspace').wait_for(state='visible')
                page.get_by_role('button',name='AI assistant').click()
                for msg,expect in [('Find parking in Hyderabad tomorrow evening','time'),('Around 6 PM','long'),('Two hours','vehicle'),('Car','matching facilities')]:
                    page.locator('#question').fill(msg)
                    page.locator('#question').press('Enter')
                    try:page.locator('#chatTranscript').get_by_text(expect,exact=False).last.wait_for()
                    except Exception:
                        print('CHAT DOM:',repr(page.locator('#chatTranscript').inner_text()),flush=True)
                        print('CHAT ERROR:',repr(page.locator('#chatError').inner_text()),flush=True)
                        print('MODE:',repr(page.locator('#chatMode').inner_text()),flush=True)
                        raise
                assert page.locator('#chatCards .chat-option').count()>=2
                assert 'proposed_tool_calls' not in page.locator('#chatTranscript').inner_text()
                page.locator('#chatCards .chat-option').first.click()
                page.locator('#chatTranscript').get_by_text('compatible slot',exact=False).last.wait_for()
                assert page.locator('#chatCards .chat-option').count()>=1
                page.get_by_role('button',name='New conversation').click()
                page.locator('#chatTranscript').get_by_text('Hello!',exact=False).wait_for()
                assert page.locator('#chatCards .chat-option').count()==0
                # Untrusted content is rendered through textContent, never as active HTML.
                page.locator('#question').fill('<img src=x onerror=alert(1)>')
                page.get_by_role('button',name='Send message').click()
                page.locator('#chatTranscript').get_by_text('<img src=x onerror=alert(1)>',exact=True).wait_for()
                assert page.locator('#chatTranscript img').count()==0
        finally:
            if "transport" in locals():transport.close()
            browser.close()
