"""Explicit local operator provisioning; do not expose as a web endpoint."""
import getpass, secrets, sqlite3, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from application.main import dbconn,pwd
email=input('Operator email: ').strip().lower()
password=getpass.getpass('Operator password (minimum 12 characters): ')
if '@' not in email or len(password)<12:raise SystemExit('Invalid email or short password')
salt=secrets.token_hex(16)
with dbconn() as db:
    try:db.execute('INSERT INTO users VALUES (?,?,?,?,?)',(secrets.token_hex(12),email,salt,pwd(password,salt),'operator'));db.commit()
    except sqlite3.IntegrityError:raise SystemExit('Account already exists. Not promoting an existing user.')
print('Operator created')
