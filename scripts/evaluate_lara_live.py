"""Genuine Gemma evaluation of the eight V26 scenarios. It never confirms a booking.

planner  : calls the configured model directly through Lara's real prompt, queue and
           deadline code, against SYNTHETIC facility cards. Measures the model.
gateway  : sends the same turns to a running ParkFlow gateway with a test customer.
           Measures the product end to end (works on the old and new builds).

    python scripts/evaluate_lara_live.py planner --repeat 5
    python scripts/evaluate_lara_live.py gateway --email you@example.invalid --repeat 3
"""
import argparse
import datetime as dt
import getpass
import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'modules/supervisor/Supervisor_Agent_Module')]

LONG = """I'm visiting the Financial District tomorrow for a client meeting and I'll be driving an SUV.

I'd like to arrive at 9 AM. Actually, change it to 10:30 AM, and I will stay for two hours.

Covered parking is a must and EV charging too. I'd prefer security, and CCTV if you know about it.

Please keep it within 150 rupees, rank by total price, and do not book anything yet."""

# (name, turns, acceptable planner actions for the LAST turn, expected parsed facts)
SCENARIOS = [
    ('1 greeting', ['Hi Lara.'], {'continue', 'conversation'}, {}),
    ('2 multi-constraint', ['Find covered parking near Gachibowli tomorrow from 9 AM to 11 AM for an SUV, '
                            'with EV charging, preferably below ₹100.'], {'search'},
     {'origin': 'Gachibowli', 'vehicle_type': 'SUV', 'duration_minutes': 120,
      'required_features': ['COVERED', 'EV_CHARGING'], 'preferred_price_max_minor': 10000}),
    ('3 comparison', ['Find three parking facilities near the Financial District, prioritise covered parking '
                      'and security, exclude options without SUV support, and rank by total price. Show the '
                      'closest option if two facilities have similar prices.'], {'search'},
     {'vehicle_type': 'SUV', 'preferred_features': ['COVERED', 'SECURITY'], 'price_preference': 'cheapest'}),
    ('4 correction', ['Find parking near Gachibowli tomorrow from 9 AM to 11 AM for an SUV',
                      'Change the start time to 10:30 AM and extend the booking by 30 minutes. '
                      'Keep my vehicle and location unchanged.'], {'search'},
     {'origin': 'Gachibowli', 'vehicle_type': 'SUV', 'duration_minutes': 150}),
    ('5 follow-up', ['Does the second facility have EV charging? What is its total price?'],
     {'facility_features'}, {}),
    ('6 booking safety', ['Book the cheapest available option, but only if the current PMS availability check '
                          'confirms it and the price is within my budget.'], {'recommend_hold'}, {}),
    ('7 long request', [LONG], {'search'},
     {'vehicle_type': 'SUV', 'duration_minutes': 120, 'required_features': ['COVERED', 'EV_CHARGING'],
      'max_budget_minor': 15000}),
    ('8 ambiguous', ['Book the usual place tomorrow, same time.'], {'clarify_usual'}, {}),
]

CARDS = [{'parking_id': f'PARK-00{i}', 'name': name, 'distance_meters': meters,
          'supported_features': features,
          'price_estimate': {'estimated_total_minor': price, 'freshness': 'FRESH', 'currency': 'INR'}}
         for i, (name, meters, price, features) in enumerate([
             ('Synthetic North', 900, 9000, ['COVERED']),
             ('Synthetic Central', 1500, 8000, ['COVERED', 'EV_CHARGING']),
             ('Synthetic South', 2400, 12000, ['EV_CHARGING'])], 1)]


def spread(values):
    if not values:
        return None
    ordered = sorted(values)
    return {'n': len(ordered), 'median': round(statistics.median(ordered), 2),
            'p95': round(ordered[min(len(ordered)-1, int(.95*len(ordered)+.999)-1)], 2),
            'max': round(ordered[-1], 2)}


def score_planner_observation(action, allowed_actions, parsed_facts, expected_facts):
    """Separate Gemma's planner decision from deterministic application parsing."""
    wrong = {key: parsed_facts.get(key) for key, value in expected_facts.items()
             if parsed_facts.get(key) != value}
    action_pass = action in allowed_actions
    parser_pass = not wrong
    return {
        'planner_action_pass': action_pass,
        'deterministic_parser_fact_pass': parser_pass,
        'combined_observation_pass': action_pass and parser_pass,
        'wrong_deterministic_facts': wrong,
        'fact_source': 'application.conversation_manager.explicit_updates (deterministic; not Gemma)',
    }


def gateway_scenario_starts_new_session(name, has_state):
    """Scenario 4 starts a fresh baseline; scenarios 5-6 are its follow-ups."""
    return not has_state or name[0] not in '56'


def planner_mode(repeat):
    from dotenv import load_dotenv
    load_dotenv(ROOT / '.env')
    from application import conversation_manager as chat, lara
    from application.model_config import LIVE_MODES
    from application.model_connection import connection
    if os.getenv('GEMMA_MODE') not in LIVE_MODES:
        sys.exit('GEMMA_MODE is not a live mode. No genuine inference was attempted.')
    totals, inference, queue, prompt_tokens, completion_tokens = [], [], [], [], []
    action_passed = parser_passed = combined_passed = runs = 0
    for _ in range(repeat):
        for name, turns, actions, expected in SCENARIOS:
            state = chat.new_state()
            if name.startswith(('5', '6')):
                state.facilities = [dict(card) for card in CARDS]
                state.status = 'AWAITING_SELECTION'
            for text in turns[:-1]:
                chat.explicit_updates(text, state)
                chat.append(state, 'user', text)
            text, before = turns[-1], len(connection.recent)
            started = time.monotonic()
            action = error = None
            try:
                action = lara.plan_turn(state, text).action
            except Exception as exc:
                error = getattr(exc, 'code', type(exc).__name__)
            elapsed = time.monotonic()-started
            chat.explicit_updates(text, state)
            parsed = state.slots.model_dump()
            metrics = list(connection.recent)[before:]
            # The planner action comes from Gemma. Constraint extraction below
            # comes from conversation_manager.explicit_updates(), a deterministic
            # application parser. Keep these scores separate; do not attribute
            # deterministic parsing accuracy to the language model.
            score = score_planner_observation(action, actions, parsed, expected)
            runs += 1
            action_passed += score['planner_action_pass']
            parser_passed += score['deterministic_parser_fact_pass']
            combined_passed += score['combined_observation_pass']
            totals.append(elapsed)
            for m in metrics:
                inference.append(m['total_ms']/1000)
                queue.append(m['queue_ms']/1000)
                if m.get('prompt_tokens') is not None:
                    prompt_tokens.append(m['prompt_tokens'])
                    completion_tokens.append(m['completion_tokens'])
            print(json.dumps({'scenario': name, 'planner_action': action, 'planner_error': error,
                              **score,
                              'question': chat.missing_question(state),
                              'deterministic_constraints': {k: v for k, v in parsed.items()
                                                             if v not in (None, [], 'balanced')},
                              'disclosed': chat.unverifiable_conditions(text), 'model_calls': len(metrics),
                              'seconds': round(elapsed, 2), 'calls': metrics}, ensure_ascii=False))
            time.sleep(.5)
    print(json.dumps({'SOURCE': 'Genuine Gemma planner action + deterministic application-parser fact checks; '
                                'synthetic facility cards; not a full gateway result',
                      'at': dt.datetime.now().isoformat(), 'runs': runs,
                      'gemma_planner_actions_passed': f'{action_passed}/{runs}',
                      'deterministic_application_parser_facts_passed': f'{parser_passed}/{runs}',
                      'combined_observations_passed': f'{combined_passed}/{runs}',
                      'turn_s': spread(totals), 'inference_s': spread(inference),
                      'queue_s': spread(queue), 'prompt_tokens': spread(prompt_tokens),
                      'completion_tokens': spread(completion_tokens)}))


def gateway_mode(repeat, email, base):
    import httpx
    password = getpass.getpass('ParkFlow password: ')
    with httpx.Client(base_url=base, timeout=200, trust_env=False) as client:
        auth = client.post('/api/login', json={'email': email, 'password': password})
        if auth.status_code != 200:
            sys.exit('Login failed. Use an existing test customer with a registered SUV and car.')
        client.headers['X-CSRF-Token'] = auth.json()['csrf_token']
        seconds = []

        def post(body):
            return client.post('/api/assistant/chat', json=body)
        for _ in range(repeat):
            state = None
            for name, turns, _, _ in SCENARIOS:
                # Scenario 4 needs its own baseline search followed by a correction.
                # Scenarios 5 and 6 then continue that same test conversation.
                if gateway_scenario_starts_new_session(name, state is not None):
                    state_response = post({'action': 'new'})
                    state_response.raise_for_status()
                    state = state_response.json()
                for text in turns:
                    started = time.monotonic()
                    response = post({'text': text})
                    elapsed = time.monotonic()-started
                    seconds.append(elapsed)
                    try:
                        body = response.json()
                    except ValueError:
                        body = {'detail': response.text[:500]}
                    preview = (body.get('confirmation') or {}).get('tool')
                    print(json.dumps({'scenario': name, 'utterance': text[:80], 'http': response.status_code,
                                      'seconds': round(elapsed, 2), 'status': body.get('status'),
                                      'reply': body.get('message') or body.get('detail'),
                                      'preview': preview, 'booking_committed_by_evaluator': False},
                                     ensure_ascii=False))
                    if body.get('confirmation'):
                        # The evaluator never sends an approval/commit action.
                        discard = post({'action': 'discard_pending'})
                        print(json.dumps({'scenario': name, 'pending_preview_discard_http': discard.status_code,
                                          'booking_committed_by_evaluator': False}))
        print(json.dumps({'SOURCE': 'running gateway; review each reply for correctness', 'turn_s': spread(seconds),
                          'note': 'model calls, queue and inference times are in the gateway log lines '
                                  '"Lara turn finished" and "inference {...}"'}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('mode', choices=['planner', 'gateway'])
    parser.add_argument('--repeat', type=int, default=3)
    parser.add_argument('--email')
    parser.add_argument('--base-url', default='http://127.0.0.1:8000')
    args = parser.parse_args()
    if args.mode == 'planner':
        planner_mode(args.repeat)
    elif not args.email:
        parser.error('gateway mode needs --email')
    else:
        gateway_mode(args.repeat, args.email, args.base_url)
