"""Create or update the operator's private ElevenLabs Speech Engine."""
import argparse
import os
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tunnel', help='HTTPS origin for the dedicated Lara ingress')
    parser.add_argument('voice_id')
    args = parser.parse_args()
    load_dotenv()
    origin = urlsplit(args.tunnel)
    if (origin.scheme != 'https' or not origin.hostname or origin.username or origin.password
            or origin.path not in {'', '/'} or origin.query or origin.fragment):
        parser.error('Provide only the HTTPS tunnel origin')
    key = os.getenv('ELEVENLABS_API_KEY', '')
    engine = os.getenv('ELEVENLABS_SPEECH_ENGINE_ID', '')
    if not key:
        parser.error('ELEVENLABS_API_KEY is required in .env')
    config = {
        'name': 'ParkFlow Lara',
        'speech_engine': {'ws_url': f'wss://{origin.netloc}/lara/elevenlabs/upstream'},
        'asr': {'user_input_audio_format': 'pcm_16000', 'keywords': ['ParkFlow', 'Hitech City', 'Madhapur', 'Gachibowli']},
        'tts': {'voice_id': args.voice_id, 'agent_output_audio_format': 'pcm_16000'},
        'vad': {'background_voice_detection': True},
        'auth': {'enable_auth': True},
        'conversation': {'max_duration_seconds': 600, 'client_events': ['audio', 'interruption', 'user_transcript']},
        'privacy': {'record_voice': False},
        'call_limits': {'bursting_enabled': False},
        'language': 'en',
    }
    with httpx.Client(timeout=15, trust_env=False) as client:
        try:
            response = client.request('PATCH' if engine else 'POST',
                                      'https://api.elevenlabs.io/v1/speech-engine'+('/'+engine if engine else ''),
                                      headers={'xi-api-key': key}, json=config)
            response.raise_for_status()
            engine_id = response.json().get('speech_engine_id') or engine
            if not engine_id:
                raise ValueError()
        except httpx.HTTPStatusError as error:
            parser.exit(1, f'ElevenLabs returned HTTP {error.response.status_code}. Check key permissions and voice access.\n')
        except (httpx.RequestError, ValueError):
            parser.exit(1, 'Could not configure Speech Engine. Check connectivity and provider settings.\n')
    print('ELEVENLABS_SPEECH_ENGINE_ID='+engine_id)


if __name__ == '__main__':
    main()
