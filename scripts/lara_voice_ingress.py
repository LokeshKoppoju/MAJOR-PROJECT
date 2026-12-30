"""Expose only the provider callback through a dedicated local tunnel origin."""
import asyncio

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)


@app.websocket('/lara/elevenlabs/upstream')
async def forward(ws: WebSocket):
    headers = {name: value for name, value in ws.headers.items()
               if name in {'x-elevenlabs-speech-engine-authorization', 'x-elevenlabs-speech-engine-signature'}}
    if not headers:
        await ws.close(code=1008)
        return
    try:
        async with connect('ws://127.0.0.1:8000/lara/elevenlabs/upstream',
                           additional_headers=headers, proxy=None, open_timeout=10,
                           max_size=512_000) as internal:
            await ws.accept()

            async def incoming():
                async for message in ws.iter_text():
                    if len(message) > 512_000:
                        return
                    await internal.send(message)

            async def outgoing():
                async for message in internal:
                    await ws.send_text(message)

            tasks = [asyncio.create_task(incoming()), asyncio.create_task(outgoing())]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except (ConnectionClosed, InvalidHandshake, WebSocketDisconnect, OSError, TimeoutError):
        pass
    finally:
        try:
            await ws.close()
        except (WebSocketDisconnect, RuntimeError):
            pass
