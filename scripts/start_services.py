"""Foreground, loopback-only ParkFlow service supervisor.

Service secrets are passed via inherited environment *not command-line arguments*.
The supervisor owns all child processes and terminates them on shutdown.
Windows PowerShell wrappers launch this with the project virtualenv Python.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.request

from dotenv import dotenv_values
from application.service_identity import facility_key
from scripts.config_check import validate
from scripts.hyderabad_demo import FACILITIES, credential, gate_prefix
from scripts.facility_registry import configured_facilities

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / 'runtime_data'
STATE = RUNTIME / 'services.pids.json'
STOP = RUNTIME / 'stop.request'
PMS = ROOT / 'modules/network/Parking_Management_System_NETWORK_TRANSPORT'
NETWORK = ROOT / 'modules/network/Parking_Network_Module_HTTP_TRANSPORT/Parking_Network_Module'
PAC = ROOT / 'modules/access/Physical_Access_Control_Module'
PORTS = {'pms-001': 8001, 'pms-002': 8002, 'network': 8010, 'pac': 8003,
         'gateway': 8000, 'agency': 3001, 'admin': 3002}
PORTS.update({f'pms-{f.parking_id[-3:]}': f.port for f in FACILITIES})


def load_configuration(filename: Path) -> dict[str, str]:
    if not filename.is_file():
        raise RuntimeError(f'Configuration missing: {filename}. Copy .env.example to .env and generate unique secrets.')
    # dotenv values are never echoed; .env overrides ambient service settings.
    conf = dict(os.environ)
    conf.update({key: value for key, value in dotenv_values(filename).items() if value is not None})
    errors = validate(conf)
    if errors:
        raise RuntimeError('Invalid local configuration: ' + '; '.join(errors))
    conf['APP_ENV'] = 'development'
    conf.setdefault('PARKFLOW_SANDBOX_REFUNDS', 'true')
    conf['ENABLE_DEV_AUTH'] = 'true'  # local-only, loopback-bound PMS bridge
    conf['ENABLE_BACKGROUND_WORKER'] = 'true'
    conf['PMS_ALLOW_INSECURE_HTTP'] = 'true'
    conf['PMS_ALLOW_LOCAL_DESTINATIONS'] = 'true'
    conf['APP_DATABASE'] = str(RUNTIME / 'users.sqlite')
    conf['BARRIER_CONTROLLER_URL'] = 'http://127.0.0.1:8000'
    return conf


def ensure_ports_free(portals: bool):
    requested = list(PORTS.items()) if portals else [(k, v) for k, v in PORTS.items() if k not in {'agency', 'admin'}]
    for label, port in requested:
        with socket.socket() as sock:
            sock.settimeout(.3)
            if sock.connect_ex(('127.0.0.1', port)) == 0:
                raise RuntimeError(f'Port {port} ({label}) already has a listener. Stop the existing ParkFlow stack.')


class Supervisor:
    def __init__(self, conf: dict[str, str]):
        self.conf = conf
        self.children: dict[str, subprocess.Popen] = {}
        self.logs = []
        self.running = True
        self.agent_worker_env = None
        self.agent_restart_at = {}
        self.agent_restart_count = {}
        self.facilities = {}
        self.private = {}
        self.netenv = {}
        self.pacenv = {}
        self.retry_at = 0.0

    def command(self, title: str, cwd: Path, env: dict[str, str], module: str, port: int, *, wait: bool = True):
        # No secret may occur in these command arguments.
        args = [sys.executable, '-m', 'uvicorn', module, '--host', '127.0.0.1', '--port', str(port), '--no-proxy-headers']
        log_dir = RUNTIME / 'logs'
        log_dir.mkdir(parents=True, exist_ok=True)
        log = (log_dir / f'{title}.log').open('ab')
        self.logs.append(log)
        proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT)
        self.children[title] = proc
        self.save_state()
        if wait:
            self.wait_healthy(title, port, proc)
            print(f'{title}: healthy at http://127.0.0.1:{port}', flush=True)
        return proc

    def save_state(self):
        RUNTIME.mkdir(parents=True, exist_ok=True)
        data = {'supervisor_pid': os.getpid(),
                'children': {title: p.pid for title, p in self.children.items()}}
        STATE.write_text(json.dumps(data, indent=2), encoding='utf-8')

    def wait_healthy(self, name: str, port: int, proc: subprocess.Popen):
        probe = '/health?startup=true' if name == 'gateway' else '/health'
        for _ in range(90):
            if proc.poll() is not None:
                raise RuntimeError(f'{name} exited with code {proc.returncode}; see runtime_data/logs/{name}.log')
            try:
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f'http://127.0.0.1:{port}{probe}', timeout=1) as response:
                    if response.status == 200:
                        return
            except (urllib.error.URLError, OSError):
                pass
            time.sleep(.3)
        raise RuntimeError(f'{name} failed health check on port {port}; see runtime_data/logs/{name}.log')

    def seed(self, cwd: Path, env: dict[str, str], *args: str):
        # Seeding never puts credentials in the command line or stdout.
        subprocess.run([sys.executable, *args], cwd=cwd, env=env, check=True, timeout=90)

    def spawn_agent(self, role):
        title='agent-'+role
        log_dir=RUNTIME/'logs';log_dir.mkdir(parents=True,exist_ok=True)
        log=(log_dir/(title+'.log')).open('ab');self.logs.append(log)
        self.children[title]=subprocess.Popen([sys.executable,'-m','application.agent_platform.worker',role],cwd=ROOT,env=self.agent_worker_env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT)
        self.save_state()

    def recover_agents(self):
        # An agent outage must not shut down the authoritative parking stack.
        now=time.monotonic()
        for name,proc in list(self.children.items()):
            if not name.startswith('agent-') or proc.poll() is None:continue
            if now<self.agent_restart_at.get(name,0):continue
            count=self.agent_restart_count.get(name,0)+1
            self.agent_restart_count[name]=count
            self.agent_restart_at[name]=now+min(30,2**min(count,5))
            try:
                self.spawn_agent(name.removeprefix('agent-'))
                print(f'{name}: restarted independently; durable leases recover abandoned tasks.',flush=True)
            except OSError:
                print(f'{name}: restart failed; parking services remain available.',flush=True)

    def routing(self):
        routes = {pid: f'http://127.0.0.1:{f.port}' for pid, f in self.facilities.items()}
        gates = {f'{gate_prefix(pid)}-{direction.lower()}': {'parking_id': pid, 'direction': direction}
                 for pid in self.facilities for direction in ('ENTRY', 'EXIT')}
        return routes, gates

    def publish_routes(self):
        """Tell the running gateway about its facilities (read by route_registry)."""
        routes, gates = self.routing()
        RUNTIME.mkdir(parents=True, exist_ok=True)
        temporary = RUNTIME / 'facility-routes.tmp'
        temporary.write_text(json.dumps({'routes': routes, 'gates': gates}), encoding='utf-8')
        os.replace(temporary, RUNTIME / 'facility-routes.json')

    def facility_environment(self, pid, facility):
        return {**self.private, 'DATABASE_URL': 'sqlite:///' + (RUNTIME / 'parking' / f'pms_{pid}.sqlite').resolve().as_posix(),
                'FACILITY_ID': pid, 'NETWORK_FACILITY_REF': pid,
                'NETWORK_CREDENTIAL_ID': 'parkflow-' + pid,
                'NETWORK_CREDENTIAL_SECRET': credential(facility, self.conf),
                'FACILITY_NAME': facility.name, 'FACILITY_ADDRESS': facility.address,
                'FACILITY_LATITUDE': str(facility.latitude), 'FACILITY_LONGITUDE': str(facility.longitude),
                'BASE_PRICE_PER_HOUR': str(facility.hourly_price),
                'PARKFLOW_DEMO_FACILITY': facility.payload(),
                # Only this facility's key: its PMS cannot mint identities for another.
                'PARKFLOW_SERVICE_KEY': facility_key(self.conf['PARKFLOW_SERVICE_SECRET'], pid)}

    def start_facility(self, pid, facility):
        env = self.facility_environment(pid, facility)
        self.seed(PMS, env, '-m', 'scripts.seed_hyderabad')
        self.command('pms-' + pid[-3:], PMS, env, 'app.main:app', facility.port)

    def start_initial_facilities(self):
        """Seed independently, spawn all PMS processes, then await health in parallel.

        The previous serial seed-and-wait loop made a 12-facility research copy take
        several minutes to boot. Initial sites have independent databases, so bounded
        parallel seeding and concurrent startup are safe. Live onboarding continues
        to use start_facility() and its per-site health gate.
        """
        jobs = [(pid, facility, self.facility_environment(pid, facility))
                for pid, facility in self.facilities.items()]
        if not jobs:
            return
        workers = min(4, len(jobs))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(self.seed, PMS, env, '-m', 'scripts.seed_hyderabad')
                       for _pid, _facility, env in jobs]
            for future in futures:
                future.result()
        pending = []
        for pid, facility, env in jobs:
            title = 'pms-' + pid[-3:]
            proc = self.command(title, PMS, env, 'app.main:app', facility.port, wait=False)
            pending.append((title, facility.port, proc))
        failures = []
        with ThreadPoolExecutor(max_workers=min(8, len(pending))) as pool:
            checks = [pool.submit(self.wait_healthy, title, port, proc)
                      for title, port, proc in pending]
            for (title, port, proc), future in zip(pending, checks):
                try:
                    future.result()
                    print(f'{title}: healthy at http://127.0.0.1:{port}', flush=True)
                except Exception as exc:
                    failures.append(f'{title}: {type(exc).__name__}')
        if failures:
            raise RuntimeError('PMS startup failed: ' + ', '.join(failures))

    def stop_child(self, title):
        proc = self.children.pop(title, None)
        if proc is None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)

    def add_facilities(self, added):
        """Provision new facilities while every running service stays up.

        Only the gate controller restarts, because it reads its gate list at start-up.
        """
        for pid, facility in added.items():
            title = 'pms-' + pid[-3:]
            try:
                self.start_facility(pid, facility)
                self.facilities[pid] = facility
                _, gates = self.routing()
                self.private['PARKFLOW_GATE_ROUTES_JSON'] = json.dumps(gates)
                self.private['PMS_FACILITY_ROUTES_JSON'] = json.dumps(self.routing()[0])
                self.netenv.update({k: self.private[k] for k in ('PMS_FACILITY_ROUTES_JSON', 'PARKFLOW_GATE_ROUTES_JSON')})
                self.seed(NETWORK, self.netenv, str(ROOT / 'scripts/seed_network.py'))
                self.stop_child('pac')
                self.pacenv.update({k: self.private[k] for k in ('PMS_FACILITY_ROUTES_JSON', 'PARKFLOW_GATE_ROUTES_JSON')})
                self.command('pac', PAC, self.pacenv, 'app.main:app', 8003)
                self.publish_routes()
                print(f'{pid}: added without restarting the platform.', flush=True)
            except (RuntimeError, OSError, subprocess.SubprocessError):
                self.stop_child(title)
                self.facilities.pop(pid, None)
                if 'pac' not in self.children:
                    self.command('pac', PAC, self.pacenv, 'app.main:app', 8003)
                self.retry_at = time.monotonic() + 30
                print(f'{pid}: provisioning failed; other services keep running. Retrying in 30 s.', flush=True)

    def start(self, portals: bool):
        self.facilities = {f.parking_id: f for f in configured_facilities(self.conf['APP_DATABASE'])}
        routes, gates = self.routing()
        if len(self.conf.get('PARKFLOW_SERVICE_SECRET', '')) < 32:
            self.conf['PARKFLOW_SERVICE_SECRET'] = secrets.token_urlsafe(48)  # per launch
        self.conf.update(PMS_FACILITY_ROUTES_JSON=json.dumps(routes), PARKFLOW_GATE_ROUTES_JSON=json.dumps(gates),
                         PARKFLOW_HYDERABAD_DEMO="true",
                         PARKFLOW_ROUTE_REGISTRY=str(RUNTIME / 'facility-routes.json'))
        self.publish_routes()
        self.private = {k: v for k, v in self.conf.items() if k != 'PARKFLOW_SERVICE_SECRET'
                        and not k.startswith(('AGENT_', 'GEMMA_', 'ELEVENLABS_', 'LARA_'))}
        self.start_initial_facilities()
        self.netenv = {**self.private, 'DATABASE_URL': 'sqlite:///' + (RUNTIME / 'network' / 'network.sqlite').resolve().as_posix(),
                       'PMS_ADAPTER_MODE': 'http', 'PARKFLOW_HYDERABAD_DEMO': 'true'}
        self.seed(NETWORK, self.netenv, str(ROOT / 'scripts/seed_network.py'))
        self.command('network', NETWORK, self.netenv, 'app.main:app', 8010)
        self.pacenv = {**self.private, 'PAC_DB_PATH': str(RUNTIME / 'pac.sqlite'),
                       'PAC_ENTRY_GATE': 'demo-entry', 'PAC_EXIT_GATE': 'demo-exit',
                       'PAC_ENABLE_SECONDARY': 'true'}
        self.command('pac', PAC, self.pacenv, 'app.main:app', 8003)
        if self.conf.get('AGENT_PLATFORM_ENABLED')=='true':
            from application.agent_platform.contracts import REGISTRY
            # Workers receive agent-store/model configuration, not business service secrets.
            worker_env={k:v for k,v in self.conf.items() if k in os.environ or k.startswith(('AGENT_','GEMMA_'))}
            for key in list(worker_env):
                if key not in os.environ or key.startswith(('AGENT_','GEMMA_')):continue
                if key in {'PATH','SYSTEMROOT','SystemRoot','WINDIR','TEMP','TMP','HOME','USERPROFILE','PYTHONPATH','LANG','LC_ALL','SSL_CERT_FILE','SSL_CERT_DIR'}:continue
                worker_env.pop(key)
            worker_env['APP_DATABASE']=self.conf['APP_DATABASE']
            subprocess.run([sys.executable,'-m','application.agent_platform.migrate'],cwd=ROOT,env=worker_env,check=True,timeout=45)
            self.agent_worker_env=worker_env
            for role in REGISTRY:
                self.spawn_agent(role)
        self.command('gateway', ROOT, self.conf, 'application.main:app', 8000)
        if portals:
            for mode, port in [('agency', 3001), ('admin', 3002)]:
                self.command(mode, ROOT, {**{k: v for k, v in self.conf.items() if k != 'PARKFLOW_SERVICE_SECRET' and not k.startswith(('ELEVENLABS_', 'LARA_'))}, 'PARKFLOW_PORTAL': mode},
                             'application.portal_server:app', port)
        print('\nParkFlow is running locally. Ctrl+C stops every managed service.', flush=True)
        print('Customer: http://127.0.0.1:8000', flush=True)
        if portals:
            print('Agency:   http://127.0.0.1:3001\nAdmin:    http://127.0.0.1:3002', flush=True)
        while self.running:
            if STOP.exists():
                try:
                    requested = STOP.read_text(encoding='utf-8').strip()
                except OSError:
                    requested = ''
                if requested == str(os.getpid()):
                    STOP.unlink(missing_ok=True)
                    break
            current = configured_facilities(self.conf['APP_DATABASE'])
            added = {f.parking_id: f for f in current if f.parking_id not in self.facilities}
            if added and time.monotonic() >= self.retry_at:
                self.add_facilities(added)
            self.recover_agents()
            stopped = [name for name, p in self.children.items() if not name.startswith('agent-') and p.poll() is not None]
            if stopped:
                raise RuntimeError('Services stopped unexpectedly: ' + ', '.join(stopped))
            time.sleep(.5)

    def close(self):
        for proc in reversed(list(self.children.values())):
            if proc.poll() is None:
                proc.terminate()
        for proc in reversed(list(self.children.values())):
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        for log in self.logs:
            log.close()
        STATE.unlink(missing_ok=True)
        STOP.unlink(missing_ok=True)


def main():
    ap = argparse.ArgumentParser(description='Start and supervise local ParkFlow services')
    ap.add_argument('--without-portals', action='store_true')
    ap.add_argument('--env-file', type=Path, default=ROOT / '.env')
    ap.add_argument('--validate-only', action='store_true')
    ap.add_argument('--agents', action='store_true', help='Use the private local PostgreSQL and Redis profile')
    opts = ap.parse_args()
    config = load_configuration(opts.env_file)
    if opts.agents:
        from scripts.agent_setup import connections
        config.update(connections())
        config['AGENT_ALLOW_SIMULATION']='true' if config.get('GEMMA_MODE')=='deterministic_test' else 'false'
    if config.get('AGENT_PLATFORM_ENABLED')=='true' and config.get('GEMMA_MODE')=='deterministic_test':
        if config.get('AGENT_ALLOW_SIMULATION')!='true':
            raise RuntimeError('Deterministic agent tests require explicit AGENT_ALLOW_SIMULATION=true or --agents')
        print('Test mode. All nine workers use deterministic decisions. No live model calls.', flush=True)
    print('ParkFlow configuration valid; secret values are not displayed.', flush=True)
    if opts.validate_only:
        return 0
    PORTS.update({f'pms-{f.parking_id[-3:]}': f.port for f in configured_facilities(config['APP_DATABASE'])})
    if config.get('LARA_LIVE_VOICE') == 'true':
        from importlib.util import find_spec
        if not config.get('ELEVENLABS_API_KEY') or not config.get('ELEVENLABS_SPEECH_ENGINE_ID'):
            print('ElevenLabs voice needs ELEVENLABS_API_KEY and ELEVENLABS_SPEECH_ENGINE_ID in .env.', flush=True)
        elif not (find_spec('elevenlabs') and find_spec('websockets')):
            print('ElevenLabs voice dependencies are missing. Install deployment/requirements-live-voice.txt.', flush=True)
        else:
            print('ElevenLabs live voice configured. Keep the voice ingress and tunnel running.', flush=True)
    else:
        print('Browser voice selected. Set LARA_LIVE_VOICE=true in .env to use ElevenLabs.', flush=True)
    ensure_ports_free(not opts.without_portals)
    RUNTIME.mkdir(exist_ok=True)
    if STOP.exists():
        STOP.unlink()
    control = Supervisor(config)
    previous_term = signal.getsignal(signal.SIGTERM)

    def stop_requested(_signum, _frame):
        # On POSIX, process managers commonly send SIGTERM rather than Ctrl+C.
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop_requested)
    try:
        control.start(not opts.without_portals)
    except KeyboardInterrupt:
        print('\nStopping ParkFlow services...', flush=True)
    finally:
        signal.signal(signal.SIGTERM, previous_term)
        control.close()
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (RuntimeError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f'ParkFlow startup failed: {exc}', file=sys.stderr)
        sys.exit(1)
