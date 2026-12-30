from .conftest import auth

def test_floor_zone_directory_and_nonempty_deletion(client,helpers):
    staff=auth('manager','STAFF')
    assert client.put('/facility/structure/floor/B1',json={'label':'Basement 1','elevation_m':-3.5},headers=staff).status_code==200
    assert client.put('/facility/structure/zone/East',params={'floor':'B1'},json={'label':'East wing'},headers=staff).status_code==200
    assert client.delete('/facility/structure/floor/B1',headers=staff).status_code==409
    assert client.delete('/facility/structure/zone/East',params={'floor':'B1'},headers=staff).status_code==200
    assert client.delete('/facility/structure/floor/B1',headers=staff).status_code==200
    helpers['create_slot']('EXISTING')
    assert client.get('/facility/structure',headers=auth()).json()['floors'][0]['code']=='G'
    assert client.delete('/facility/structure/floor/G',headers=staff).status_code==409
    assert client.put('/facility/structure/floor/G',json={'label':'Ground floor'},headers=auth()).status_code==403
    assert client.put('/facility/structure/zone/East',params={'floor':'missing'},json={'label':'East'},headers=staff).status_code==422
