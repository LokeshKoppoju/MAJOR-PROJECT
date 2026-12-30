from test_cross_module_e2e import client

def test_location_directory_filters_real_registered_data(client):
    response=client.get('/api/customer/locations',params={'q':'Lakeview'})
    assert response.status_code==200
    rows=response.json()['locations']
    assert len(rows)==1 and rows[0]['parking_id']=='PARK-002'
    assert isinstance(rows[0]['latitude'],float)
    assert 'health_status' not in rows[0]
    assert client.get('/api/customer/locations',params={'q':'unregistered-place-xyz'}).json()['locations']==[]
    assert client.get('/api/customer/locations',params={'q':'x'*161}).status_code==422

def test_customer_projection_requires_login():
    import httpx
    assert httpx.get('http://127.0.0.1:8000/api/customer/bookings').status_code==401
    assert httpx.get('http://127.0.0.1:8000/api/customer/locations').status_code==401
