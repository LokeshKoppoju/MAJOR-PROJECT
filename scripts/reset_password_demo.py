"""Local operator-assisted password reset. Never exposes reset tokens via HTTP."""
import argparse,getpass,secrets,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from application.main import dbconn,pwd
args=argparse.ArgumentParser(description='Offline-only account password reset (local demo)')
args.add_argument('--email',required=True)
a=args.parse_args()
print('This is a LOCAL DEMO operator action, not a remote identity verification flow.')
password=getpass.getpass('New password (12+ characters): ')
if len(password)<12:raise SystemExit('Password too short')
with dbconn() as db:
    row=db.execute('SELECT id FROM users WHERE email=?',(a.email.lower(),)).fetchone()
    if not row:raise SystemExit('No account with that email')
    if input('Type RESET PASSWORD to revoke all sessions and change this account: ')!='RESET PASSWORD':raise SystemExit('Cancelled')
    salt=secrets.token_hex(16)
    db.execute('BEGIN IMMEDIATE')
    db.execute('UPDATE users SET salt=?,password=? WHERE id=?',(salt,pwd(password,salt),row['id']))
    db.execute('DELETE FROM sessions WHERE user_id=?',(row['id'],))
    db.commit()
print('Password changed; all sessions revoked.')
