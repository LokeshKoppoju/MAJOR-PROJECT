"""Kaggle launcher/Windows verifier tests without GPU or remote access."""
from pathlib import Path
import importlib.util
import os
import pytest

ROOT=Path(__file__).resolve().parents[1]

def module(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_gemma_launcher_import_has_no_side_effects(monkeypatch,tmp_path):
    monkeypatch.setenv('KAGGLE_WORKING_DIR',str(tmp_path))
    m=module('parkflow_gemma_start',ROOT/'kaggle/serve_gemma.py')
    assert not (tmp_path/'parkflow-gemma.pid.json').exists()
    with pytest.raises(RuntimeError,match='GEMMA_GGUF_PATH'):
        monkeypatch.setenv('GEMMA_API_KEY','X'*48)
        m.start()
    assert not (tmp_path/'parkflow-gemma.pid.json').exists()


def test_gemma_launcher_refuses_foreign_pid_and_port(monkeypatch,tmp_path):
    monkeypatch.setenv('KAGGLE_WORKING_DIR',str(tmp_path))
    m=module('parkflow_gemma_start_again',ROOT/'kaggle/serve_gemma.py')
    (tmp_path/'parkflow-gemma.pid.json').write_text('{"pid":99999999,"binary":"/foreign/llama-server"}')
    with pytest.raises(RuntimeError,match='Stale/foreign'):
        m.start()
    assert m.owned_process() is None
    with pytest.raises(RuntimeError,match='No verified'):
        m.stop()


def test_bridge_config_requires_real_mode_and_expected_transport(monkeypatch):
    v=module('parkflow_bridge_verify',ROOT/'scripts/verify_gemma_bridge.py')
    monkeypatch.setenv('GEMMA_API_KEY','X'*48)
    monkeypatch.setenv('GEMMA_MODE','deterministic_test')
    with pytest.raises(ValueError,match='kaggle'):
        v.checked_config()
    monkeypatch.setenv('GEMMA_MODE','kaggle')
    monkeypatch.setenv('GEMMA_BASE_URL','http://outside.example/v1')
    with pytest.raises(ValueError,match='HTTPS'):
        v.checked_config()
    monkeypatch.setenv('GEMMA_BASE_URL','https://models.example/v1')
    assert v.checked_config()[2]=='gemma-4-e4b-it'
