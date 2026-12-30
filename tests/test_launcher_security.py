"""Startup regression: secrets travel in child environment, not process args."""
import pathlib
import pytest
from scripts import start_services as launcher
from scripts.config_check import KEYS


def test_startup_configuration_validation(tmp_path):
    envfile = tmp_path / '.env'
    values = {name: name + '_' + 'x' * 48 for name in KEYS}
    envfile.write_text('APP_ENV=development\nGEMMA_MODE=deterministic_test\n' +
                       ''.join(f'{k}={v}\n' for k, v in values.items()))
    conf = launcher.load_configuration(envfile)
    assert conf['APP_DATABASE'] == str(launcher.RUNTIME / 'users.sqlite')
    assert conf['PMS_IDENTITY_BRIDGE_TOKEN'] == values['PMS_IDENTITY_BRIDGE_TOKEN']
    assert conf['ENABLE_DEV_AUTH'] == 'true'
    envfile.write_text('APP_ENV=production\n' +
                       ''.join(f'{k}={v}\n' for k, v in values.items()))
    with pytest.raises(RuntimeError, match='production'):
        launcher.load_configuration(envfile)


def test_child_command_excludes_every_secret(monkeypatch,tmp_path):
    executed=[]
    class Process:
        pid=123456
        returncode=None
        def poll(self):return None
    def spawn(args,**kwargs):
        executed.append((args,kwargs))
        return Process()
    monkeypatch.setattr(launcher.subprocess,'Popen',spawn)
    monkeypatch.setattr(launcher.Supervisor,'wait_healthy',lambda *args:None)
    monkeypatch.setattr(launcher,'RUNTIME',tmp_path)
    conf={key:key+'_'+('s'*48) for key in KEYS}
    sup=launcher.Supervisor(conf)
    try:
        sup.command('pms-test',pathlib.Path('.'),conf,'app.main:app',8001)
        command,kwargs=executed[0]
        assert kwargs['env']['JWT_SECRET']==conf['JWT_SECRET']
        joined=' '.join(map(str,command))
        assert '--host 127.0.0.1' in joined
        assert all(value not in joined for value in conf.values())
        assert kwargs['stdin'] is launcher.subprocess.DEVNULL
    finally:
        for log in sup.logs:log.close()


def test_agent_profile_private_idempotent_and_isolated(tmp_path):
    from scripts.agent_setup import initialize, connections
    f=tmp_path/'private'/'agents.env'
    initialize(f)
    first=connections(f)
    initialize(f)
    assert connections(f)==first
    assert '127.0.0.1:55432' in first['AGENT_DATABASE_URL']
    assert 'redis:6379' in connections(f,container=True)['AGENT_REDIS_URL']
    f.write_text('AGENT_PLATFORM_ENABLED=true')
    with pytest.raises(ValueError):
        connections(f)
