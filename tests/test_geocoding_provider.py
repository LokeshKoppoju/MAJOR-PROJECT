import sqlite3
from types import SimpleNamespace
import httpx,pytest
from fastapi import HTTPException
from application import geocoding as geo

@pytest.fixture
def configured(tmp_path,monkeypatch):
    def dbconn():
        db=sqlite3.connect(tmp_path/'geo.sqlite',isolation_level=None);db.row_factory=sqlite3.Row;return db
    monkeypatch.setattr(geo,'core',lambda:SimpleNamespace(dbconn=dbconn))
    monkeypatch.setenv('PARKFLOW_GEOCODER_URL','https://maps.example.invalid')
    return dbconn

def test_explicit_provider_required(monkeypatch):
    monkeypatch.delenv('PARKFLOW_GEOCODER_URL',raising=False)
    with pytest.raises(HTTPException) as error:geo.provider()
    assert error.value.status_code==503
    monkeypatch.setenv('PARKFLOW_GEOCODER_URL','https://nominatim.openstreetmap.org')
    monkeypatch.delenv('PARKFLOW_PUBLIC_GEOCODER_POLICY_ACCEPTED',raising=False)
    with pytest.raises(HTTPException):geo.provider()

def test_cache_global_throttle_and_safe_projection(configured,monkeypatch):
    calls=[]
    def handler(req):
        calls.append(req)
        return httpx.Response(200,json=[{'lat':'17.4','lon':'78.3','display_name':'Test address','private':'not returned'}])
    original=httpx.Client
    monkeypatch.setattr(geo.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(handler),**kw))
    first=geo.request_provider('search',{'q':'test address'})
    assert first==[{'name':'Test address','latitude':17.4,'longitude':78.3}]
    assert geo.request_provider('search',{'q':'test address'})==first and len(calls)==1
    with pytest.raises(HTTPException) as error:geo.request_provider('search',{'q':'another address'})
    assert error.value.status_code==429 and len(calls)==1

def test_provider_failure_does_not_expose_body(configured,monkeypatch):
    original=httpx.Client
    monkeypatch.setattr(geo.httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(lambda req:httpx.Response(500,text='private-provider-details')),**kw))
    with pytest.raises(HTTPException) as error:geo.request_provider('search',{'q':'test address'})
    assert error.value.status_code==503 and 'private-provider' not in error.value.detail
