"""Safe local demonstration reset. Must not be called while any portal/service is listening."""
import argparse,pathlib,socket
from scripts.hyderabad_demo import FACILITIES
from scripts.facility_registry import configured_facilities
ROOT=pathlib.Path(__file__).resolve().parents[1]
FILES=['users.sqlite','pac.sqlite','network/network.sqlite'] + [f'parking/pms_{f.parking_id}.sqlite' for f in FACILITIES]
def reset(confirm):
    runtime=ROOT/'runtime_data'
    facilities=configured_facilities(runtime/'users.sqlite')
    for port in (3001,3002,8000,8003,8010,*(facility.port for facility in facilities)):
        with socket.socket() as s:
            s.settimeout(.3)
            if s.connect_ex(('127.0.0.1',port))==0:
                raise SystemExit(f'Refusing reset: port {port} has an active service')
    if confirm!='RESET ALL':raise SystemExit('Pass --confirm "RESET ALL" (case-sensitive) to delete all LOCAL demo SQLite files')
    removed=[]
    for relative in FILES + [f'parking/pms_{f.parking_id}.sqlite' for f in facilities[len(FACILITIES):]]:
        for suffix in ('','-wal','-shm'):
            path=runtime/(relative+suffix)
            if path.exists():
                if not path.resolve().is_relative_to(runtime.resolve()):raise RuntimeError('Path outside runtime dir')
                path.unlink();removed.append(str(path.relative_to(ROOT)))
    return removed
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--confirm',default='');a=p.parse_args()
    for item in reset(a.confirm):print('Removed:',item)
