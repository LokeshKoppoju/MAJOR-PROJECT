"""An isolated copy of the platform with the 12 demonstration facilities. Never touches real data."""
import datetime
import json
import os
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = 'http://127.0.0.1:8000'


class World:
    def __enter__(self):
        self.dir = Path(tempfile.mkdtemp(prefix='parkflow-exp-'))
        self.clients = []
        self.password = secrets.token_urlsafe(24)
        for name in ('application', 'modules', 'scripts', 'research'):
            shutil.copytree(ROOT / name, self.dir / name, ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copy(ROOT / '.env.example', self.dir / '.env.example')
        subprocess.run([sys.executable, '-m', 'scripts.init_local_env'], cwd=self.dir, check=True,
                       stdout=subprocess.DEVNULL)
        with (self.dir / '.env').open('a') as env:
            env.write('\nPARKFLOW_HYDERABAD_DEMO=true\nGEMMA_MODE=deterministic_test\nAGENT_PLATFORM_ENABLED=false\n')
        self.log = (self.dir / 'stack.log').open('w')
        popen_options = {'start_new_session': True} if sys.platform != 'win32' else {
            'creationflags': getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)}
        self.stack = subprocess.Popen([sys.executable, '-u', '-m', 'scripts.start_services', '--without-portals'],
                                      cwd=self.dir, stdout=self.log, stderr=subprocess.STDOUT, **popen_options)
        try:
            self._wait()
            self._progress('service stack healthy; creating isolated experiment identities')
            self._accounts()
            self._progress('experiment identities and facility directory ready')
        except BaseException:
            self.__exit__()
            raise
        tomorrow = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30))) + \
            datetime.timedelta(days=1)
        start = tomorrow.replace(hour=11, minute=0, second=0, microsecond=0)
        self.start_at = start.isoformat()
        self.end_at = (start + datetime.timedelta(hours=2)).isoformat()
        self.longer_end = (start + datetime.timedelta(hours=4)).isoformat()
        return self

    def _progress(self, message):
        if os.getenv('PARKFLOW_RESEARCH_VERBOSE') == '1':
            print(f'[research-http] {message}', file=sys.stderr, flush=True)

    def __exit__(self, *_):
        for c in getattr(self, 'clients', []):
            c.close()
        # A hard timeout can kill this Python runner before the supervisor's finally
        # block executes. Reap only child PIDs recorded by this disposable world.
        state = self.dir / 'runtime_data' / 'services.pids.json'
        try:
            recorded = json.loads(state.read_text(encoding='utf-8')).get('children', {})
        except (OSError, ValueError, AttributeError):
            recorded = {}
        for pid in recorded.values():
            try:
                pid = int(pid)
                if pid > 1 and pid != self.stack.pid:
                    os.kill(pid, signal.SIGTERM)
            except (OSError, TypeError, ValueError):
                pass
        if getattr(self, 'stack', None) is not None and self.stack.poll() is None:
            try:
                if sys.platform != 'win32':
                    os.killpg(self.stack.pid, signal.SIGTERM)
                else:
                    self.stack.terminate()
                self.stack.wait(15)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    if sys.platform != 'win32':
                        os.killpg(self.stack.pid, signal.SIGKILL)
                    else:
                        self.stack.kill()
                except OSError:
                    pass
                try:
                    self.stack.wait(5)
                except subprocess.TimeoutExpired:
                    pass
        log = getattr(self, 'log', None)
        if log is not None and not log.closed:
            log.close()
        shutil.rmtree(getattr(self, 'dir', Path('/__missing_parkflow_world__')), ignore_errors=True)

    def _wait(self):
        for _ in range(600):
            if 'Ctrl+C stops' in (self.dir / 'stack.log').read_text():
                return
            if self.stack.poll() is not None:
                break
            time.sleep(.5)
        raise RuntimeError('experiment stack did not start:\n' + (self.dir / 'stack.log').read_text()[-2000:])

    def _login(self, email):
        c = httpx.Client(base_url=BASE, timeout=30, trust_env=False)
        r = c.post('/api/login', json={'email': email, 'password': self.password})
        r.raise_for_status()
        c.headers['X-CSRF-Token'] = r.json()['csrf_token']
        self.clients.append(c)
        return c

    def _customer(self, number):
        email = f'exp{number}-{uuid.uuid4().hex[:6]}@example.com'
        httpx.post(BASE + '/api/register', json={'email': email, 'password': self.password}, timeout=30).raise_for_status()
        self._progress(f'created experiment customer {number}')
        c = self._login(email)
        vehicles = {}
        for i, kind in enumerate(('CAR', 'MOTORCYCLE')):
            r = c.post('/api/vehicles', json={'plate_number': f'TS09EX{number}{i}00', 'vehicle_type': kind})
            r.raise_for_status()
            vehicles[kind] = r.json()['vehicle_id']
        self._progress(f'created vehicles for experiment customer {number}')
        return c, vehicles

    def _accounts(self):
        self.customers = [self._customer(n) for n in range(4)]
        self.rival = self._customer(9)
        sys.path.insert(0, str(ROOT))
        from application.passwords import hash_password
        salt = secrets.token_hex(16)
        with sqlite3.connect(self.dir / 'runtime_data' / 'users.sqlite', timeout=30) as db:
            db.execute('INSERT INTO users VALUES(?,?,?,?,?)', (uuid.uuid4().hex, 'exp-admin@example.com',
                       salt, hash_password(self.password, salt), 'operator'))
        self.admin = self._login('exp-admin@example.com')
        self._progress('operator account ready; loading facility directory')
        rows = httpx.get('http://127.0.0.1:8010/api/v1/directory?limit=100', timeout=30).json()['results']
        self.places = {r['parking_id']: (float(r['latitude']), float(r['longitude'])) for r in rows}
        self.suspended = set()

    # ----- ground truth and controlled changes ---------------------------------------------
    def facility_rows(self, ids):
        return [{'parking_id': p, 'latitude': self.places[p][0], 'longitude': self.places[p][1]} for p in ids]

    def nearest(self, req):
        from .common import candidate_ids
        return (candidate_ids(req, self.facility_rows(self.places)) or [None])[0]

    def truth(self, req):
        """Read all authoritative facility availability concurrently with a hard request timeout."""
        from concurrent.futures import ThreadPoolExecutor

        c = self.customers[0][0]
        ids = [req.facility_id] if req.facility_id else list(self.places)

        def read(pid):
            response = c.get('/api/availability', params={
                'parking_id': pid, 'start_at': req.start_at, 'end_at': req.end_at,
                'vehicle_type': req.vehicle_type, 'features': ','.join(req.features)},
                timeout=httpx.Timeout(15, connect=4))
            if response.status_code != 200:
                return pid, []
            return pid, [{'slot_code': slot['slot_code'], 'price': float(slot['estimated_amount'])}
                         for slot in response.json()['slots']]

        found = {}
        with ThreadPoolExecutor(max_workers=min(8, max(1, len(ids)))) as pool:
            for pid, slots in pool.map(read, ids):
                if slots:
                    found[pid] = slots
        self._progress(f'authoritative availability oracle checked {len(ids)} facility/facilities')
        return found

    @staticmethod
    def utc_minute(value):
        return datetime.datetime.fromisoformat(value).astimezone(datetime.timezone.utc).isoformat()[:16]

    def _decide(self, pid, decision):
        self.admin.post(f'/api/admin/facility-publications/{pid}/decision',
                        json={'decision': decision, 'reason': 'controlled experiment event'}).raise_for_status()

    def suspend(self, pid):
        self._decide(pid, 'SUSPEND')
        self.suspended.add(pid)

    def steal(self, req, pid, slot):
        from .backend import GatewayBackend
        GatewayBackend(*self.rival).hold(req, parking_id=pid, slot_code=slot)

    def reservations(self, client):
        rows = client.get('/api/bookings').json()['reservations']
        return [r for r in rows if r['status'] in {'HELD', 'CONFIRMED'}]

    def reset(self):
        """Return to the initial state: cancel this run's bookings and lift suspensions."""
        for pid in list(self.suspended):
            self._decide(pid, 'REINSTATE')
            self.suspended.discard(pid)
        for client, _ in [*self.customers, self.rival]:
            for r in self.reservations(client):
                rid = r['reservation_id']
                review = client.post(f'/api/bookings/{rid}/cancel/review').json()
                client.post(f'/api/bookings/{rid}/cancel', json={'receipt': review['receipt']}).raise_for_status()
            if self.reservations(client):
                raise RuntimeError('could not restore the initial state')
