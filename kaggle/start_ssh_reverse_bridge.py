"""Optional outbound, host-key-pinned reverse SSH tunnel from Kaggle to your bastion.

Requires SSH access, noninteractive key authentication and a pre-pinned known_hosts
file.  Remote listener binds BASTION LOOPBACK ONLY, never 0.0.0.0.
"""
import os,pathlib,subprocess,sys

host=os.environ.get('PARKFLOW_BASTION_HOST','').strip()
user=os.environ.get('PARKFLOW_BASTION_USER','').strip()
identity=pathlib.Path(os.environ.get('PARKFLOW_SSH_IDENTITY',''))
known=pathlib.Path(os.environ.get('PARKFLOW_SSH_KNOWN_HOSTS',''))
if not host or not user or not identity.is_file() or not known.is_file():
    sys.exit('Configure bastion host/user, SSH identity and independently verified pinned known_hosts')
if any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-' for c in host):
    sys.exit('Invalid bastion host')
if any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.' for c in user):
    sys.exit('Invalid SSH user')
command=['ssh','-N','-T','-i',str(identity),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
         '-o','UserKnownHostsFile='+str(known),'-o','ExitOnForwardFailure=yes',
         '-o','ServerAliveInterval=20','-o','ServerAliveCountMax=2',
         '-R','127.0.0.1:19081:127.0.0.1:8081',user+'@'+host]
print('Opening authenticated reverse tunnel to an existing SSH bastion; no model credentials are placed in SSH arguments.')
subprocess.run(command,check=True)
