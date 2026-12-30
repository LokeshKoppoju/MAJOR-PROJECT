import asyncio
import datetime as dt
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from application import lara, live_voice
from test_cross_module_e2e import client, vehicle, ROOT


def test_provider_metadata_binds_only_provider_conversation():
    class Provider:
        async def __aiter__(self):
            yield json.dumps({'type': 'conversation_initiation_metadata',
                              'conversation_initiation_metadata_event': {
                                  'conversation_id': 'conv_parkflowfixture',
                                  'user_input_audio_format': 'pcm_16000',
                                  'agent_output_audio_format': 'pcm_24000',
                              }})
            assert live_voice.bindings['conv_parkflowfixture'] is session
            yield json.dumps({'type': 'interruption'})

    class Browser:
        async def send_json(self, event):
            assert event == {'type': 'ready', 'input_rate': 16000, 'output_rate': 24000}

        async def send_text(self, text):
            assert json.loads(text)['type'] == 'interruption'

    session = live_voice.LiveSession(Browser(), 'internal')
    session.cancelled = threading.Event()
    asyncio.run(live_voice.relay_from_provider(session.request, Provider(), session))
    assert not live_voice.bindings
    assert session.cancelled.is_set()


def test_manual_interrupt_marks_server_turn_cancelled_without_forwarding_control():
    async def exchange():
        frames = iter([{'type': 'websocket.receive', 'text': 'interrupt'},
                       {'type': 'websocket.receive', 'bytes': b'\x00\x00'},
                       {'type': 'websocket.disconnect'}])
        sent = []

        class Browser:
            async def receive(self):
                return next(frames)

        class Provider:
            async def send(self, frame):
                sent.append(json.loads(frame))

        browser = Browser()
        session = live_voice.LiveSession(browser, 'fixture', cancelled=threading.Event())
        await live_voice.relay_to_provider(browser, Provider(), session)
        assert session.cancelled.is_set()
        assert sent == [{'user_audio_chunk': 'AAA='}]

    asyncio.run(exchange())


def test_voice_model_cannot_issue_commit():
    with pytest.raises(ValueError):
        lara.TurnPlan(action='confirm_booking')
    with pytest.raises(ValueError):
        lara.TurnPlan(action='select_facility', option=0)


def test_gemma_voice_actions_use_verified_search_hold_and_payment(client, monkeypatch):
    # lara.turn runs in this process, so it must use the running stack's database and secrets.
    from application import main
    stack = json.loads((ROOT / 'runtime_data/integration/test-env.json').read_text())
    monkeypatch.setattr(main, 'DB', Path(stack['APP_DATABASE']))
    monkeypatch.setattr(main, 'APP_SECRET', stack['APP_CONFIRMATION_SECRET'])
    for key, value in stack.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('ENABLE_DEV_AUTH', 'true')
    vehicle(client)
    session = SimpleNamespace(conversation_id=client.get('/api/assistant/chat').json()['conversation_id'],
                              confirmation=None)
    token = client.cookies['parking_session']
    request = Request({'type': 'http', 'headers': [(b'cookie', f'parking_session={token}'.encode())]})
    # Inject structured Gemma decisions. Search, PMS, approval and payment use the local stack.
    steps = iter([
        lara.TurnPlan(action='search', search='near Hyderabad tomorrow at 5 pm for two hours with my car'),
        lara.TurnPlan(action='search', search='at 6 pm'),
        lara.TurnPlan(action='search', search='at 6 pm', prepare_hold=True),
    ])
    monkeypatch.setattr(lara, 'plan_turn', lambda *_: next(steps))

    def say(text):
        result = lara.turn(request, text, session, threading.Event())
        if result.get('confirmation'):
            session.confirmation = result['confirmation']
        return result

    first = say('I’m going to town. Find me a space for my car tomorrow around five for a couple hours.')
    assert first['cards'] and first['cards'][0]['kind'] == 'facility'
    revised = say('Actually make it six')
    assert revised['cards'] and revised['cards'][0]['kind'] == 'facility'
    hold = say('Book a good spot')
    assert hold['confirmation']['tool'] == 'create_hold'
    preview = hold['confirmation']['preview']
    assert dt.datetime.fromisoformat(preview['start_at']).hour == 18
    assert (dt.datetime.fromisoformat(preview['end_at'])-dt.datetime.fromisoformat(preview['start_at'])).total_seconds() == 7200
    assert say('okay')['status'] == 'AWAITING_CONFIRMATION'
    assert not client.get('/api/bookings').json()['reservations']
    payment = say('yes, please')
    assert payment['confirmation']['tool'] == 'confirm_booking'
    assert client.get('/api/bookings').json()['reservations'][0]['status'] == 'HELD'
    assert say('yes')['status'] == 'AWAITING_CONFIRMATION'
    assert client.get('/api/bookings').json()['reservations'][0]['status'] == 'HELD'
    settled = say('yes, pay it')
    assert settled['verified_result']['payment_status'] == 'SUCCEEDED'
    assert settled['verified_result']['qr_token']
    monkeypatch.setattr(lara, 'plan_turn', lambda *_: lara.TurnPlan(action='payment_status'))
    assert 'succeeded' in say('Did that go through?')['message']
    monkeypatch.setattr(lara, 'plan_turn', lambda *_: lara.TurnPlan(action='review_cancellation'))
    cancellation = say('I can’t go now. Cancel it.')
    assert cancellation['confirmation']['tool'] == 'cancel_booking'
    assert say('confirm cancellation')['verified_result']['status'] == 'CANCELLED'


def test_installed_speech_engine_cancels_old_response():
    protocol = pytest.importorskip('elevenlabs.speech_engine.session')

    async def exchange():
        entered, cancelled, answered = asyncio.Event(), asyncio.Event(), asyncio.Event()
        sent = []

        class Socket:
            async def recv(self):
                row = await self.queue.get()
                return json.dumps(row)

            async def send(self, payload):
                data = json.loads(payload)
                sent.append(data)
                if data.get('type') == 'agent_response' and data.get('is_final'):
                    answered.set()

            async def close(self):
                pass

        connection = Socket()
        connection.queue = asyncio.Queue()
        session = protocol.SpeechEngineSession(connection)

        async def speak(transcript):
            if transcript[-1].content == 'old question':
                entered.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
            else:
                await session.send_response('New answer')

        session.on('user_transcript', speak)
        running = asyncio.create_task(session.run())
        try:
            await connection.queue.put({'type': 'init', 'conversation_id': 'conv_test'})
            await connection.queue.put({'type': 'user_transcript', 'event_id': 1,
                                        'user_transcript': [{'role': 'user', 'content': 'old question'}]})
            await asyncio.wait_for(entered.wait(), 1)
            await connection.queue.put({'type': 'user_transcript', 'event_id': 2,
                                        'user_transcript': [{'role': 'user', 'content': 'new question'}]})
            await asyncio.wait_for(answered.wait(), 1)
            assert cancelled.is_set()
            assert all(row.get('event_id') == 2 for row in sent if row['type'] == 'agent_response')
        finally:
            await connection.queue.put({'type': 'close'})
            await asyncio.wait_for(running, 1)

    asyncio.run(exchange())


def test_customer_voice_websocket_origin_is_pinned_to_configured_https_origin():
    from types import SimpleNamespace

    expected = "https://customer.parkflow.example"
    strict_gateway = SimpleNamespace(WEB_SECURITY=SimpleNamespace(
        strict=True, origins={"customer": expected}))

    def browser(origin, host):
        return SimpleNamespace(
            headers={"origin": origin, "host": host},
            scope={"state": {}},
            url=SimpleNamespace(scheme="wss", netloc="customer.parkflow.example"),
        )

    accepted = browser(expected, "customer.parkflow.example")
    assert live_voice.validate_customer_websocket_origin(accepted, strict_gateway)
    assert accepted.scope["state"]["parkflow_surface"] == "customer"
    assert accepted.scope["state"]["parkflow_secure"] is True

    attacker = browser("https://attacker.example", "customer.parkflow.example")
    assert not live_voice.validate_customer_websocket_origin(attacker, strict_gateway)
    host_mismatch = browser(expected, "attacker.example")
    assert not live_voice.validate_customer_websocket_origin(host_mismatch, strict_gateway)
    insecure = browser("http://customer.parkflow.example", "customer.parkflow.example")
    assert not live_voice.validate_customer_websocket_origin(insecure, strict_gateway)
