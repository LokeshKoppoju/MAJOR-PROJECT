"""Exercise Lara's running gateway with synthetic, read-only conversational turns."""
import argparse
import getpass
import json
import time

import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--email', required=True, help='An existing local test customer')
    args = parser.parse_args()
    password = getpass.getpass('ParkFlow password: ')
    with httpx.Client(base_url='http://127.0.0.1:8000', timeout=120, trust_env=False) as client:
        auth = client.post('/api/login', json={'email': args.email, 'password': password})
        if auth.status_code != 200:
            parser.exit(1, 'Login failed. Use an existing test customer.\n')
        client.headers['X-CSRF-Token'] = auth.json()['csrf_token']
        current = client.get('/api/assistant/chat')
        if current.status_code != 200:
            parser.exit(1, 'Conversation unavailable.\n')
        state = current.json()
        if state.get('status') == 'AWAITING_CONFIRMATION' or state.get('pending_payment'):
            parser.exit(1, 'Use a test customer with no active review or payment.\n')
        samples = [
            'Hii Lara',
            'I’m visiting Hitech City tomorrow at 5 PM. Find me EV charging parking for two hours.',
            'Car',
            'Which one is closest?',
            'Actually, make it 6 PM',
            'Is the cheaper one covered?',
        ]
        for text in samples:
            started = time.monotonic()
            response = client.post('/api/assistant/chat', json={
                'text': text, 'revision': state['revision'],
                'conversation_id': state['conversation_id'],
            })
            if response.status_code != 200:
                parser.exit(1, f'Turn returned HTTP {response.status_code}.\n')
            state = response.json()
            print(json.dumps({'utterance': text, 'reply': state['message'], 'status': state['status'],
                              'mode': state['mode'], 'cards': len(state.get('cards', [])),
                              'seconds': round(time.monotonic()-started, 2)}, ensure_ascii=True))
            if state.get('confirmation'):
                parser.exit(1, 'Unexpected approval preview. No commit submitted.\n')


if __name__ == '__main__':
    main()
