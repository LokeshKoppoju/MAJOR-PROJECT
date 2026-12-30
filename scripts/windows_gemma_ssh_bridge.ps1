# Run in a separate Windows PowerShell terminal AFTER the Kaggle reverse SSH tunnel.
# SSH must be installed; trust the bastion's host key through an independently pinned known_hosts entry.
param([Parameter(Mandatory=$true)][string]$BastionHost,
      [Parameter(Mandatory=$true)][string]$BastionUser,
      [Parameter(Mandatory=$true)][string]$IdentityFile)
$ErrorActionPreference='Stop'
if ($BastionHost -notmatch '^[A-Za-z0-9.-]+$' -or $BastionUser -notmatch '^[A-Za-z0-9_.-]+$') { throw 'Invalid bastion identity' }
if (!(Test-Path -LiteralPath $IdentityFile)) { throw 'SSH identity file not found' }
& ssh -N -T -i $IdentityFile -o BatchMode=yes -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=20 -L 127.0.0.1:18081:127.0.0.1:19081 "$BastionUser@$BastionHost"
