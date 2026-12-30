import os
from scripts.config_check import validate,KEYS

def valid():
    base={k:(k+'-'+'x'*48) for k in KEYS}
    base.update({'APP_ENV':'development','NETWORK_URL':'http://127.0.0.1:8010',
                 'PAC_URL':'http://127.0.0.1:8003','GEMMA_MODE':'deterministic_test'})
    return base

def test_configuration_validation_no_secret_prints():
    assert validate(valid())==[]
    wrong=valid();wrong[KEYS[0]]=wrong[KEYS[1]]
    assert any('different' in e for e in validate(wrong))
    wrong=valid();wrong['APP_ENV']='production'
    assert any('production' in e for e in validate(wrong))
    wrong=valid();wrong['GEMMA_MODE']='kaggle_ssh';wrong['GEMMA_BASE_URL']='http://0.0.0.0:18081/v1'
    assert any('loopback' in e for e in validate(wrong))
    wrong=valid();wrong['NETWORK_URL']='https://example.invalid'
    assert any('NETWORK_URL' in e for e in validate(wrong))
