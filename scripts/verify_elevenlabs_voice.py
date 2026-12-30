"""Check that ElevenLabs will authorize the configured Speech Engine."""
import asyncio
import os
import socket

import httpx
from dotenv import load_dotenv
from fastapi import HTTPException


def main():
    load_dotenv(override=True)
    if os.getenv('LARA_LIVE_VOICE') != 'true':
        print('ElevenLabs is disabled in .env. Set LARA_LIVE_VOICE=true.')
        return 1
    from application.live_voice import signed_provider_url
    try:
        asyncio.run(signed_provider_url())
    except HTTPException as error:
        print(error.detail)
        return 1
    except httpx.HTTPStatusError as error:
        print(f'ElevenLabs rejected the Speech Engine request (HTTP {error.response.status_code}).')
        return 1
    except (httpx.RequestError, ValueError, KeyError):
        print('Could not validate the ElevenLabs connection.')
        return 1
    print('ElevenLabs accepted the Speech Engine credentials.')
    try:
        with socket.create_connection(('127.0.0.1', 8099), timeout=2):
            pass
    except OSError:
        print('The local voice ingress on port 8099 is not listening.')
        return 1
    print('Local voice ingress is listening. Test audio and the public tunnel in the browser.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
