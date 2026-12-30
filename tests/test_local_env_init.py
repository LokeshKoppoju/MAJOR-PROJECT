import pytest
from dotenv import dotenv_values
from scripts.config_check import KEYS, validate
from scripts.init_local_env import write_config


def test_writes_valid_local_env_without_overwriting(tmp_path):
    dest = tmp_path / 'parkflow.env'
    write_config(dest)
    old = dest.read_bytes()
    env = dotenv_values(dest)
    assert not validate(env)
    assert len({env[key] for key in KEYS}) == len(KEYS)
    assert env['GEMMA_MODE'] == 'deterministic_test'
    with pytest.raises(FileExistsError):
        write_config(dest)
    assert dest.read_bytes() == old
