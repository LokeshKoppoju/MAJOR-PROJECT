"""Provision local agency account; refuse promoting existing accounts."""
import argparse,getpass,secrets,sqlite3,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from application.main import dbconn,pwd
p=argparse.ArgumentParser();p.add_argument('--agency',required=True);p.add_argument('--email');p.add_argument('--role',choices=['manager','attendant'],default='manager');a=p.parse_args()
email=(a.email or input('Agency staff email: ')).strip().lower()
password=getpass.getpass('New password (minimum 12 characters): ')
if '@' not in email or len(password)<12:raise SystemExit('Invalid credentials')
with dbconn() as db:
    if not db.execute("SELECT 1 FROM agencies WHERE agency_id=? AND status='ACTIVE'",(a.agency,)).fetchone():
        raise SystemExit('Agency must first be created by a platform admin.')
    salt=secrets.token_hex(16);uid=secrets.token_hex(12)
    try:
        db.execute('BEGIN IMMEDIATE')
        db.execute('INSERT INTO users VALUES (?,?,?,?,?)',(uid,email,salt,pwd(password,salt),'agency'))
        db.execute('INSERT INTO agency_staff VALUES (?,?,?)',(uid,a.agency,a.role))
        db.commit()
    except sqlite3.IntegrityError:raise SystemExit('Account exists; not modifying or promoting it')
print('Agency staff created:',a.agency,a.role)
