"""Controlled browser event tests. Device speech quality requires a microphone."""
import os
from pathlib import Path
import pytest
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[1]
@pytest.fixture
def page():
    with sync_playwright() as pw:
        options=dict(headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        if os.getenv('PARKFLOW_TEST_CHROMIUM'):options['executable_path']=os.environ['PARKFLOW_TEST_CHROMIUM']
        browser=pw.chromium.launch(**options)
        page=browser.new_page()
        # set_content keeps the real inline application DOM/scripts but avoids
        # a hostname navigation that the sandbox browser policy blocks.
        page.set_content((ROOT/'application/static/index.html').read_text(), wait_until='domcontentloaded')
        # set_content does not run Playwright init scripts on every version;
        # install deterministic media/voice shims explicitly after the real app DOM loads.
        page.evaluate('''() => {
          window.fetch=async()=>new Response('{}',{status:401});
          window.voiceTests={level:0,recognizers:[],spoken:[],sent:[]};
          Object.defineProperty(navigator,'mediaDevices',{configurable:true,value:{getUserMedia:async()=>({getTracks:()=>[{stop(){}}]})}});
          window.AudioContext=class{resume(){return Promise.resolve()}close(){return Promise.resolve()}createMediaStreamSource(){return {connect(){}}}createAnalyser(){return {fftSize:512,getFloatTimeDomainData(a){a.fill(window.voiceTests.level)}}}};
          window.SpeechRecognition=class{constructor(){window.voiceTests.recognizers.push(this)}start(){}stop(){}abort(){this.aborted=true}};
          Object.defineProperty(window,'speechSynthesis',{configurable:true,value:{cancel(){},getVoices(){return []},speak(m){window.voiceTests.spoken.push(m)}}});
          window.SpeechSynthesisUtterance=class{constructor(text){this.text=text}};
          window.sendChat=async text=>window.voiceTests.sent.push(text);
          $('auth').classList.add('hidden');$('workspace').classList.remove('hidden');
          document.querySelectorAll('.view').forEach(e=>e.classList.add('hidden'));$('ai').classList.remove('hidden');
        }''')
        yield page
        browser.close()
def emit(page,text):
    page.evaluate("text=>{const item=[{transcript:text}];item.isFinal=true;voiceTests.recognizers.at(-1).onresult?.({resultIndex:0,results:[item]})}",text)
def test_silence_never_submits(page):
    page.evaluate('startVoice()');page.wait_for_timeout(15000);emit(page,'invented during silence')
    assert page.evaluate('voiceTests.sent.length')==0
def test_sustained_speech_submits_once(page):
    page.evaluate('startVoice()');page.evaluate('voiceTests.level=.1');page.wait_for_timeout(180)
    emit(page,'Find parking');emit(page,'Find parking')
    assert page.evaluate('voiceTests.sent')==['Find parking']
def test_playback_rejects_late_callbacks(page):
    page.evaluate('startVoice()');page.evaluate('voiceTests.level=.1');page.wait_for_timeout(180)
    page.evaluate("()=>{window.lateResult=voiceTests.recognizers.at(-1).onresult;speakAssistant('Choose your parking space.');const item=[{transcript:'Choose your parking space'}];item.isFinal=true;lateResult({results:[item]})}")
    assert page.evaluate('voiceTests.recognizers[0].aborted') is True
    assert page.evaluate('voiceTests.sent.length')==0
    assert page.locator('#voiceOrb').get_attribute('data-state')=='speaking'
def test_interrupt_stop_blocks_old_end_event(page):
    page.evaluate('startVoice()');page.evaluate("speakAssistant('Hello there. How can I help?')")
    page.evaluate('interruptVoice();stopVoice();voiceTests.spoken[0].onend()');page.wait_for_timeout(1000)
    assert page.evaluate('voiceActive') is False
    assert page.evaluate('recognition') is None
    assert page.evaluate('voiceTests.spoken.length')==1
def test_confirmation_scope_and_retention(page):
    page.evaluate("renderChat({conversation_id:'a',status:'AWAITING_CONFIRMATION',confirmation:{receipt:'receipt',tool:'confirm_booking',expires_in_seconds:120,preview:{}},messages:[]})")
    page.evaluate("renderChat({conversation_id:'a',status:'AWAITING_CONFIRMATION',messages:[]})")
    assert page.evaluate('chatReceipt')=='receipt'
    assert page.evaluate("isCurrentApproval('confirm payment','confirm_booking')")
    assert not page.evaluate("isCurrentApproval('do not confirm payment','confirm_booking')")
    page.evaluate("renderChat({conversation_id:'b',status:'AWAITING_CONFIRMATION',messages:[]})")
    assert page.evaluate('chatReceipt') is None
def test_booking_uses_safe_text_nodes(page):
    page.evaluate("()=>{$('bookingList').append(bookingSummary({reservation_code:'TEST',parking_id:'<img src=x onerror=alert(1)>',status:'CONFIRMED',start_at:'2026-12-21T10:00:00Z',end_at:'2026-12-21T11:00:00Z',payment_status:'SUCCEEDED',amount_paid:40}))}")
    assert page.locator('#bookingList pre,#bookingList img').count()==0
    assert 'Payment completed' in page.locator('#bookingList').text_content()

def test_speech_keeps_decimal_prices_intact(page):
    page.evaluate("()=>{$('speakReplies').checked=true;speakAssistant('The charge is 40.50 rupees. Confirm payment?')}")
    assert page.evaluate('voiceTests.spoken[0].text')=='The charge is 40.50 rupees.'
