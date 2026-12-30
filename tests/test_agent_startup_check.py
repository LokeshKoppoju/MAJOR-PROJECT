from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from scripts import agent_setup


def test_postgres_authentication_error_explains_profile_without_echoing_credentials(tmp_path, monkeypatch, capsys):
    profile = tmp_path / 'agents.env'
    agent_setup.initialize(profile)
    disposed = []

    def denied():
        class BadPassword(Exception):
            sqlstate = '28P01'

        raise OperationalError('SELECT 1', None, BadPassword('private error details'))

    monkeypatch.setattr('sqlalchemy.create_engine',
                        lambda *args, **kwargs: SimpleNamespace(connect=denied, dispose=lambda: disposed.append(True)))
    with pytest.raises(SystemExit, match='Restore the profile used with the existing Docker volume') as caught:
        agent_setup.check_postgres(profile)
    assert 'private error details' not in str(caught.value)
    assert not capsys.readouterr().out
    assert disposed == [True]
