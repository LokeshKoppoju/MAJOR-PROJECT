# ParkFlow SQLite backup and recovery

The local launcher and staging stack use five separate SQLite databases under one runtime directory:

- `users.sqlite`: gateway accounts, approvals, support, notifications and workflow state.
- `network/network.sqlite`: registered parking facilities and Network records.
- `pac.sqlite`: simulated physical-access state and execution records.
- `parking/pms_PARK-001.sqlite` and `parking/pms_PARK-002.sqlite`: facility bookings, payments, sessions and gate records.

The utility deliberately refuses an incomplete set. It does not include `.env`, raw service secrets, tokens from files, logs, PID files, runtime fixtures, databases outside these exact paths, or WAL/SHM files. The databases themselves still contain private user and booking records and may contain credential hashes and encrypted service credentials. Treat both the bundle and any restored copy as sensitive. The utility performs no upload.

## Prepare

- Run from an environment with ParkFlow's Python dependencies installed, including `cryptography`. Use a regular interactive terminal; the password prompt does not accept stdin redirection, environment variables, or password flags. Keep a strong unique passphrase in a separate approved password manager or secret store. Losing it makes the bundle unrecoverable.
- Use an existing **private, local, encrypted filesystem directory** for scratch and the parent of the restore directory. On Windows, use an NTFS directory restricted to the operator and documented service owner. Windows does not enforce the POSIX file modes requested by Python. Do not use shared folders, a cloud-sync directory, or a network volume for plaintext staging.
- Runtime paths and names shown below are examples. When inspecting a staged Docker deployment from the host, point `--runtime` at its actual persistent bind-mount source. Keep enough free space for encrypted output and temporary plaintext copies. An interrupted process may leave `.snapshot-*`, `.verify-*`, or `.restore-*` directories containing plaintext under the designated private staging parent; restrict access while identifying and disposing of your own incomplete temporary files.

## Take a backup

```text
python scripts/backup_runtime.py backup --runtime ./runtime_data --output /private/backups/parkflow-2026-12-10 --scratch-parent /private/drills
```

Each database is copied using SQLite's **online backup API**, preserving a consistent snapshot of the individual database, including committed data still in WAL. Every snapshot passes SQLite's integrity and expected-component schema checks and is encrypted with AES-256-GCM. The bundle authenticates its manifest, includes SHA-256 digests and exact byte lengths, and does not contain plaintext database copies. The utility creates a new output directory; it never overwrites an existing one. `bundle.json` is written last as a completeness marker.

**Online does not mean cross-service atomic.** The five snapshots are taken separately. Changes among gateways, facility PMSs, payment records and PAC acknowledgements may straddle the capture. For planned recovery points, stop accepting requests for all three portals and shut down **all service writers and maintenance workers** first. Verify shutdown, then take the same backup with `--quiesced`. This flag documents the operator's assertion; it does not detect or stop processes. Keep frequent encrypted copies, and document recovery-point and recovery-time objectives from measured drills rather than inferred estimates.

## Verify or drill a restore

```text
python scripts/backup_runtime.py verify --backup /private/backups/parkflow-2026-12-10 --scratch-parent /private/drills
python scripts/backup_runtime.py restore --backup /private/backups/parkflow-2026-12-10 --runtime /private/drills/parkflow-restored
```

The verify and restore commands authenticate each encrypted member, check SHA-256 and size, and run SQLite integrity checks. Restore verifies the full package before creating its target; it will only install into a **new** directory and also verifies installed digests. An unsuccessful restore must not be started. The restore does not rename, delete, replace, mount, or restart any existing runtime. Keep the original data and configuration untouched during drills.

## Controlled cutover checklist

1. Keep public traffic disabled. Verify process shutdown, do not automatically replace the active bind mount, and obtain the separately managed matching configuration and secrets. The backup does not supply the encryption/identity/signing keys necessary to interpret some existing records. Restore into a private new directory, then record the successful verification.
2. Review owner/permissions and restore configuration in a test deployment using a separate isolated runtime and ports. Verify gateway and both portals sign in with non-production test accounts where applicable; verify the Network recognizes both facilities and both PMSs answer. Check the administrator view for subsystem and model health. The operator-only `GET /api/admin/readiness` checks software dependencies and returns 503 if a required local service is unavailable. Gemma does not block core parking readiness. A transport health response does not prove real payment, live model inference, scanner hardware, or a physical gate.
3. Compare database row counts and a few authorized sample bookings and session states against expected recovery records. Verify representative booking, hold expiry, QR entry/exit simulation, and audit flows **only on a disposable test copy**. Never run a destructive seed/reset against restored records.
4. **Reconcile before reopening traffic.** A restore can reintroduce server-side session records or previously unused approval records that were revoked later. Have an authorized operator invalidate restored customer/agency/admin sessions and roll forward pending approval state before exposing the restored stack. Do not change credentials or unresolved executing records as a side effect of bundle verification. Compare open bookings, payment adjustments, active sessions, and any uncertain or executing approvals/PAC commands with their authoritative system records. For real payment or physical interfaces, reconcile with the separately configured external system via its normal operator procedures. Do not replay a payment, access action, or consumed confirmation merely because its result is absent from a restored copy. An online snapshot may require additional manual reconciliation.
5. Only an authorized operator can change the mount/configuration to use the verified runtime and reopen traffic. Retain the previous runtime separately for rollback according to your privacy and retention policy. Record the drill date, backup ID, start/end times, reconciliation results, and any unresolved exceptions, without copying user information into notes.
