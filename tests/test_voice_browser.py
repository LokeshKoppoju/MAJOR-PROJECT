"""Chromium runs actual ParkFlow voice UI with a controlled speech-recognition
adapter. Recognizer text is passed to the real Supervisor/Safety/PMS stack.
This does NOT claim a microphone or browser cloud-speech backend was tested.
"""
from os import getenv
from pathlib import Path
import uuid
import httpx,pytest
from playwright.sync_api import sync_playwright

ROOT=Path(__file__).resolve().parents[1]

@pytest.mark.browser
def test_recognized_voice_text_routes_to_actual_supervisor_and_pms():
    with sync_playwright() as p:
        opts={'headless':True,'args':['--no-sandbox','--disable-dev-shm-usage']}
        if getenv('PARKFLOW_TEST_CHROMIUM'):opts['executable_path']=getenv('PARKFLOW_TEST_CHROMIUM')
        elif Path('/usr/bin/chromium').exists():opts['executable_path']='/usr/bin/chromium'
        browser=p.chromium.launch(**opts)
        try:
            page=browser.new_page(viewport={'width':1120,'height':850});page.set_default_timeout(12000)
            from browser_transport import attach_gateway
            client=attach_gateway(page)
            email='speech'+uuid.uuid4().hex+'@example.invalid'
            page.locator('#email').fill(email);page.locator('#password').fill('TestingVoiceSecure!2026')
            page.get_by_role('button',name='Create account').click()
            page.locator('#authMsg').get_by_text('Account created',exact=False).wait_for()
            page.get_by_role('button',name='Sign in').click()
            page.locator('#workspace').wait_for(state='visible')
            page.get_by_role('button',name='AI assistant').click()
            page.evaluate("""()=>{
              window.voiceCapture=[];
              Object.defineProperty(navigator,'mediaDevices',{value:{getUserMedia:async()=>({getTracks:()=>[{stop(){}}]})}});
              window.AudioContext=class{resume(){return Promise.resolve()}close(){return Promise.resolve()}createMediaStreamSource(){return {connect(){}}}createAnalyser(){return {fftSize:512,getFloatTimeDomainData(a){a.fill(.1)}}}};
              window.SpeechRecognition=class{constructor(){voiceCapture.push(this)}start(){}abort(){}};
            }""")
            page.locator('#listenButton').click()
            page.wait_for_timeout(200)
            page.evaluate("""()=>{let line=[{transcript:'Find parking'}];line.isFinal=true;voiceCapture.at(-1).onresult({resultIndex:0,results:[line]})}""")
            page.locator('#voiceTranscript').get_by_text('Find parking').wait_for()
            page.locator('#chatTranscript').get_by_text('Which area',exact=False).wait_for()
            answer=page.locator('#chatTranscript').inner_text()
            assert 'Find parking' in answer and 'Which area' in answer
            assert 'proposed_tool_calls' not in answer and 'run_id' not in answer
        finally:
            if "client" in locals():client.close()
            browser.close()
