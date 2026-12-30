"""Summarize an owned operator's actual distributed workflow journal."""
import argparse
import getpass
import json
from collections import Counter
import httpx


def summarize(events):
    times = [e['at'] for e in events]
    counts = Counter(e['event'] for e in events)
    inference = []
    executions = []
    for event in events:
        detail = event.get('detail') or {}
        if isinstance(detail, str):
            detail = json.loads(detail)
        if 'inference_ms' in detail:
            inference.append({'role': event['role'], 'ms': detail['inference_ms']})
        if event['event'] == 'TASK_EXECUTION_TIME':
            executions.append({'role': event['role'], 'ms': detail.get('elapsed_ms')})
    successes, failures = counts['TASK_SUCCEEDED'], counts['TASK_FAILED']
    return {'event_span_ms': round((max(times)-min(times))*1000) if times else None,
            'distinct_tasks': len({e['task'] for e in events if e.get('task')}),
            'successful_tasks': successes, 'failed_tasks': failures,
            'success_rate': successes/(successes+failures) if successes+failures else None,
            'retry_events': counts['RETRY_SCHEDULED'],
            'inference': inference, 'execution_attempts': executions,
            'event_counts': dict(counts)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, help='Workflow root from customer agent progress')
    parser.add_argument('--email', required=True, help='Operator email')
    parser.add_argument('--url', default='http://127.0.0.1:8000')
    args = parser.parse_args()
    with httpx.Client(base_url=args.url, trust_env=False, timeout=20) as client:
        client.post('/api/login', json={'email': args.email,
                    'password': getpass.getpass('Operator password: ')}).raise_for_status()
        response = client.get('/api/admin/distributed-agents/' + args.root)
        response.raise_for_status()
        print(json.dumps(summarize(response.json()['events']), indent=2))


if __name__ == '__main__':
    main()
