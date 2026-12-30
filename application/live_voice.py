"""Session-bound ElevenLabs Speech Engine transport for Lara."""
import asyncio
import base64
import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from starlette.responses import JSONResponse

from . import conversation_manager as chat
from . import lara
from .agent_platform.gateway import enabled
from .model_config import LIVE_MODES

router = APIRouter()
logger = logging.getLogger(__name__)
PROVIDER = 'https://api.elevenlabs.io'
MAX_SESSION = 600
tickets = {}
active = {}
bindings = {}
ticket_lock = threading.Lock()


@dataclass
class LiveSession:
    request: WebSocket
    conversation_id: str
    confirmation: dict | None = None
    upstream_active: bool = False
    cancelled: threading.Event | None = None


def provider_config():
    key = os.getenv('ELEVENLABS_API_KEY', '')
    engine_id = os.getenv('ELEVENLABS_SPEECH_ENGINE_ID', '')
    if not key or not re.fullmatch(r'seng_[a-zA-Z0-9]+', engine_id):
        raise HTTPException(503, 'Live voice requires an ElevenLabs key and Speech Engine ID.')
    return key, engine_id


@router.post('/api/assistant/live/ticket')
def ticket(request: Request):
    from . import main as gateway

    if os.getenv('LARA_LIVE_VOICE') != 'true':
        return JSONResponse({'enabled': False}, headers={'Cache-Control': 'no-store'})
    if gateway.WEB_SECURITY.strict:
        from .web_security import secure_context
        if not secure_context(request):
            raise HTTPException(403, 'Live voice requires the configured secure customer origin.')
    provider_config()
    if gateway.services.MODE not in LIVE_MODES or not enabled():
        raise HTTPException(503, 'Live Lara requires live Gemma and the independent agent workers.')
    user = gateway.identity(request, role='customer')
    key = gateway.digest(request.cookies['parking_session'])
    with chat.locked(key):
        state = chat.load(gateway.dbconn, key, user['id'])
        chat.save(gateway.dbconn, key, user['id'], state)
    token = secrets.token_urlsafe(32)
    now = time.monotonic()
    with ticket_lock:
        for stale, (owner, _, expiry) in list(tickets.items()):
            if expiry < now or owner == key:
                tickets.pop(stale)
        if len(tickets) >= 100:
            raise HTTPException(429, 'Voice is busy. Please try again.')
        tickets[token] = (key, state.conversation_id, now+120)
    return JSONResponse({'enabled': True, 'ticket': token}, headers={'Cache-Control': 'no-store'})


async def signed_provider_url():
    key, engine_id = provider_config()
    async with httpx.AsyncClient(trust_env=False, timeout=8) as client:
        response = await client.get(PROVIDER+'/v1/convai/conversation/get-signed-url',
                                    headers={'xi-api-key': key}, params={'agent_id': engine_id})
        response.raise_for_status()
    url = response.json()['signed_url']
    parts = urlsplit(url)
    if (parts.scheme, parts.netloc, parts.path) != ('wss', 'api.elevenlabs.io', '/v1/convai/conversation'):
        raise ValueError('Unexpected voice endpoint')
    return url


def valid_format(format_name):
    match = re.fullmatch(r'pcm_(16000|22050|24000|32000|44100|48000)', format_name or '')
    if not match:
        raise ValueError('Expected PCM audio')
    return int(match[1])


async def relay_to_provider(browser, provider, session):
    while True:
        frame = await browser.receive()
        if frame['type'] == 'websocket.disconnect':
            return
        if frame.get('text') == 'interrupt':
            if session.cancelled:
                session.cancelled.set()
            continue
        message = frame.get('bytes')
        if not message or len(message) > 8192 or len(message) % 2:
            raise ValueError('Invalid audio packet')
        await provider.send(json.dumps({'user_audio_chunk': base64.b64encode(message).decode('ascii')}))


async def relay_from_provider(browser, provider, session):
    conversation = None
    try:
        async for raw in provider:
            event = json.loads(raw)
            kind = event['type']
            if kind == 'ping':
                await provider.send(json.dumps({'type': 'pong', 'event_id': event['ping_event']['event_id']}))
            elif kind == 'conversation_initiation_metadata':
                if conversation is not None:
                    raise ValueError('Repeated voice initialization')
                meta = event['conversation_initiation_metadata_event']
                conversation = meta['conversation_id']
                if not re.fullmatch(r'conv_[a-zA-Z0-9]+', conversation) or conversation in bindings:
                    raise ValueError('Invalid voice conversation')
                input_rate = valid_format(meta['user_input_audio_format'])
                output_rate = valid_format(meta['agent_output_audio_format'])
                # Only this trusted provider connection can bind its ID to a ParkFlow user.
                bindings[conversation] = session
                await browser.send_json({'type': 'ready', 'input_rate': input_rate, 'output_rate': output_rate})
            elif conversation and kind in {'audio', 'interruption', 'user_transcript'}:
                if kind == 'interruption' and session.cancelled:
                    session.cancelled.set()
                await browser.send_text(raw)
    finally:
        if conversation and bindings.get(conversation) is session:
            bindings.pop(conversation)
        if session.cancelled:
            session.cancelled.set()


def validate_customer_websocket_origin(browser: WebSocket, gateway) -> bool:
    """Bind customer audio sockets to the authenticated customer portal origin."""
    origin_value = browser.headers.get('origin', '')
    origin = urlsplit(origin_value)
    if gateway.WEB_SECURITY.strict:
        expected = gateway.WEB_SECURITY.origins.get('customer', '')
        expected_parts = urlsplit(expected)
        if (origin_value != expected or origin.scheme != 'https'
                or browser.headers.get('host', '') != expected_parts.netloc):
            return False
        # WebSocket scopes bypass the HTTP-only security middleware. Set only
        # the state that is proven by the exact configured Origin and Host.
        state = browser.scope.setdefault('state', {})
        state['parkflow_surface'] = 'customer'
        state['parkflow_secure'] = True
        return True
    return origin.scheme in {'http', 'https'} and origin.netloc == browser.url.netloc


@router.websocket('/api/assistant/live/audio')
async def voice_audio(browser: WebSocket):
    from . import main as gateway

    if os.getenv('LARA_LIVE_VOICE') != 'true' or not validate_customer_websocket_origin(browser, gateway):
        await browser.close(code=1008)
        return
    try:
        gateway.identity(browser, role='customer')
    except HTTPException:
        await browser.close(code=1008)
        return
    from websockets.asyncio.client import connect
    session = None
    key = gateway.digest(browser.cookies['parking_session'])
    await browser.accept()
    try:
        raw = await asyncio.wait_for(browser.receive_text(), 8)
        with ticket_lock:
            record = tickets.pop(raw, None) if len(raw) <= 60 else None
        if (not record or record[0] != key or record[2] < time.monotonic() or key in active
                or len(active) >= 4):
            await browser.close(code=1008)
            return
        session = LiveSession(browser, record[1])
        active[key] = session
        url = await signed_provider_url()
        async with connect(url, max_size=512_000, open_timeout=8, close_timeout=2, proxy=None) as provider:
            await provider.send(json.dumps({'type': 'conversation_initiation_client_data'}))
            tasks = [asyncio.create_task(relay_to_provider(browser, provider, session)),
                     asyncio.create_task(relay_from_provider(browser, provider, session))]
            try:
                done, _ = await asyncio.wait(tasks, timeout=MAX_SESSION, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except WebSocketDisconnect:
        return
    except Exception as exc:
        logger.warning('Lara audio connection ended (%s)', type(exc).__name__)
        if isinstance(exc, httpx.HTTPStatusError):
            try:
                await browser.send_json({'type': 'voice_error', 'status': exc.response.status_code})
            except (RuntimeError, WebSocketDisconnect):
                pass
    finally:
        if session and active.get(key) is session:
            active.pop(key)
        try:
            await browser.close()
        except (RuntimeError, WebSocketDisconnect):
            pass


async def fetch_engine():
    from elevenlabs.client import AsyncElevenLabs

    key, engine_id = provider_config()
    client = AsyncElevenLabs(api_key=key, timeout=6)
    return await client.speech_engine.get(engine_id, request_options={'max_retries': 0})


class SDKSocket:
    """Expose the send/receive interface expected by the Speech Engine SDK."""
    def __init__(self, ws):
        self.ws = ws
        self.latest_event_id = -1

    async def send(self, data):
        await self.ws.send_text(data)

    async def recv(self):
        while True:
            raw = await self.ws.receive_text()
            if len(raw) > 512_000:
                raise ValueError('Oversized voice event')
            event = json.loads(raw)
            if not isinstance(event, dict):
                raise ValueError('Invalid voice event')
            if event.get('type') != 'user_transcript':
                return raw
            event_id = event.get('event_id')
            if type(event_id) is int and event_id > self.latest_event_id:
                self.latest_event_id = event_id
                return raw

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return await self.recv()
        except WebSocketDisconnect:
            raise StopAsyncIteration from None

    async def close(self):
        await self.ws.close()

    # SDK releases can use either the websockets or the Starlette interface.
    send_text = send
    receive_text = recv


@router.websocket('/lara/elevenlabs/upstream')
async def speech_upstream(ws: WebSocket):
    if os.getenv('LARA_LIVE_VOICE') != 'true':
        await ws.close(code=1008)
        return
    try:
        engine = await fetch_engine()
        verified = engine.verify_request(dict(ws.headers))
        if not verified:
            await ws.close(code=1008)
            return
    except Exception as exc:
        logger.warning('Lara upstream authorization failed (%s)', type(exc).__name__)
        await ws.close(code=1011)
        return
    await ws.accept()
    provider_session = engine.create_session(SDKSocket(ws))
    current = None

    async def transcript(messages):
        nonlocal current
        if not messages or messages[-1].role != 'user':
            return
        text = messages[-1].content.strip()
        if not text or len(text) > 1500:
            return
        # The provider may open its upstream just before delivering browser metadata.
        for _ in range(30):
            candidate = bindings.get(provider_session.conversation_id)
            if candidate:
                break
            await asyncio.sleep(.1)
        else:
            return
        if current is None:
            if candidate.upstream_active:
                return
            current = candidate
            current.upstream_active = True
        if candidate is not current:
            return
        started = time.monotonic()
        cancelled = threading.Event()
        current.cancelled = cancelled

        async def response_stream():
            work = asyncio.create_task(asyncio.to_thread(lara.turn, current.request, text, current, cancelled))
            try:
                done, _ = await asyncio.wait([work], timeout=1.4)
                if not done:
                    yield ('I’ll check what’s available. ' if re.search(r'\b(find|search|available|closest)\b', text, re.I)
                           else 'Let me check that. ')
                result = await work
                if result and not cancelled.is_set():
                    await current.request.send_json({'type': 'parkflow_turn', 'state': result})
                    if result.get('confirmation'):
                        current.confirmation = result['confirmation']
                    logger.info('Lara verified turn completed in %.2f seconds', time.monotonic()-started)
                    yield result['message']
            except asyncio.CancelledError:
                cancelled.set()
                raise
            except Exception as exc:
                logger.warning('Lara turn failed (%s)', type(exc).__name__)
                yield 'I couldn’t verify the result. Check My bookings before trying the action again.'
            finally:
                cancelled.set()
                if not work.done():
                    work.cancel()

        await provider_session.send_response(response_stream())

    provider_session.on('user_transcript', transcript)
    try:
        async with asyncio.timeout(MAX_SESSION+15):
            await provider_session.run()
    except (WebSocketDisconnect, TimeoutError):
        pass
    finally:
        if current:
            current.upstream_active = False
            if current.cancelled:
                current.cancelled.set()
