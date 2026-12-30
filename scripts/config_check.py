"""Fail-closed local configuration validator. Never prints secret values."""
import os,sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from application.model_config import LIVE_MODES, live_model_config
KEYS=['JWT_SECRET','DEVICE_API_TOKEN','NETWORK_CREDENTIAL_SECRET','NETWORK_CREDENTIAL_SECRET_2',
      'APP_CONFIRMATION_SECRET','PAC_SIGNING_SECRET','PAC_ADMIN_TOKEN','NETWORK_ADMIN_TOKEN',
      'PMS_IDENTITY_BRIDGE_TOKEN','BARRIER_CONTROLLER_TOKEN']

def validate(environ):
    errors=[];values=[]
    for key in KEYS:
        raw=environ.get(key,'')
        if len(raw)<32 or raw.startswith('replace-') or any(c.isspace() for c in raw):errors.append('Missing or weak '+key)
        values.append(raw)
    if len(set(values))!=len(values):errors.append('All service secrets must be different')
    if environ.get('APP_ENV','development') not in {'development','dev','local','test','testing'}:
        errors.append('Local launcher cannot be used in production')
    if environ.get('NETWORK_URL','http://127.0.0.1:8010') not in {'http://127.0.0.1:8010','http://localhost:8010'}:
        errors.append('NETWORK_URL must point at local Network port 8010')
    if environ.get('PAC_URL','http://127.0.0.1:8003') not in {'http://127.0.0.1:8003','http://localhost:8003'}:
        errors.append('PAC_URL must point at local PAC port 8003')
    mode=environ.get('GEMMA_MODE','deterministic_test')
    if mode != 'deterministic_test':
        if mode not in LIVE_MODES:
            errors.append('Unsupported GEMMA_MODE')
        else:
            try:
                live_model_config(environ, mode)
            except ValueError as exc:
                errors.append(str(exc))
    return errors

if __name__=='__main__':
    errors=validate(os.environ)
    if errors:
        for error in errors:print('Configuration error:',error,file=sys.stderr)
        sys.exit(1)
    print('ParkFlow local configuration validated: unique service secrets, trusted destinations, safe model mode. No secrets printed.')
