# ParkFlow restricted single-host staging (Docker Compose)

This is for private demos and integration rehearsal on one workstation, **not public or production hosting**. All three published ports bind only to the Docker host's IPv4 loopback. Use a current Docker Engine (28 or newer; [earlier versions have a documented localhost publishing caveat](https://docs.docker.com/engine/network/port-publishing/)) and Docker Compose v2 on a trusted Linux host with a local filesystem. This configuration is separate from the optional staging HTTPS web-security configuration documented elsewhere. Do not put this loopback HTTP bundle behind a public proxy or change its bindings.

## Start

From the source ZIP's root, using your ordinary, non-root user:

```sh
export PARKFLOW_UID="$(id -u)" PARKFLOW_GID="$(id -g)"
export PARKFLOW_HOME="$HOME/.local/share/parkflow-staging"
export PARKFLOW_RUNTIME_DIR="$PARKFLOW_HOME/runtime_data"
export PARKFLOW_STAGING_CONFIG="$PARKFLOW_HOME/staging.env"
install -d -m 700 "$PARKFLOW_HOME" "$PARKFLOW_RUNTIME_DIR"
# One time only: generates unique backend secrets without printing them.
# Requires Python 3.12 and the project's pip requirements first.
python -m scripts.init_local_env --output "$PARKFLOW_STAGING_CONFIG"
chmod 600 "$PARKFLOW_STAGING_CONFIG"
docker compose -f deployment/compose.yaml config --quiet
docker compose -f deployment/compose.yaml up --build --wait
docker compose -f deployment/compose.yaml ps
```

Run every Compose command from the project root or pass an absolute Compose file path. On Linux, [file-backed Compose secrets](https://docs.docker.com/reference/compose-file/services/#secrets) retain host file ownership, so the mapped container UID must be able to read the private file and write the runtime directory. Do not use `chmod 777`. Keep both paths outside the source/build tree. On a rootless, remapped or SELinux-managed engine, owner mapping/labels may need explicit administrator setup. Do not replace the private file with an environment-level Docker secret or commit it.

| App | URL |
| --- | --- |
| Customer | http://127.0.0.1:18000 |
| Agency | http://127.0.0.1:13001 |
| Admin | http://127.0.0.1:13002 |

Local portal cookies now use distinct names; sign in separately on each portal. Provision the first operator locally with `docker compose -f deployment/compose.yaml exec stack python scripts/create_operator.py` and the project's existing provisioning workflow. Do not put real device, payment, model or account data in this demo.

```sh
# Acceptance smoke creates a synthetic customer account in the staging database.
docker compose -f deployment/compose.yaml exec stack python -m deployment.health
docker compose -f deployment/compose.yaml exec stack python -m deployment.smoke
docker compose -f deployment/compose.yaml logs --tail 100 stack
docker compose -f deployment/compose.yaml down
```

The private bind mount retains both facilities, gateway users/bookings, Network data, the PAC journal and service logs between restarts. Treat logs as private. Keep these databases together, keep logs bounded using host-side policy, and avoid sharing one runtime mount with the Windows launcher or another application. The staging supervisor detects duplicate instances using its own runtime lock. This is not a multi-replica design.

## Backup and recovery

Cold backup all five databases together after a clean stop. See [Backup and recovery](../docs/BACKUP_AND_RECOVERY.md) for passphrase and scratch-directory requirements. For example:

```sh
docker compose -f deployment/compose.yaml down
install -d -m 700 "$PARKFLOW_HOME/backup-scratch"
python scripts/backup_runtime.py backup --runtime "$PARKFLOW_RUNTIME_DIR" --output "/private/backups/ParkFlow-YYYYMMDD" --scratch-parent "$PARKFLOW_HOME/backup-scratch" --quiesced
python scripts/backup_runtime.py verify --backup "/private/backups/ParkFlow-YYYYMMDD" --scratch-parent "$PARKFLOW_HOME/backup-scratch"
python scripts/backup_runtime.py restore --backup "/private/backups/ParkFlow-YYYYMMDD" --runtime "/private/restore/parkflow-new-runtime"
```

Use a new, absent restore target and leave the original untouched. Once verified, update `PARKFLOW_RUNTIME_DIR` to the new private directory, verify owner/mode and start in isolation. Reconcile pending/uncertain gate and payment records against their authoritative sources before allowing any retry. The backup does not include the staging config. Protect that file and preserve it separately with appropriate encrypted access and rotation procedures.

## Guardrails and scope

- Existing five API services and two portal processes still bind only inside the container. Three narrow HTTP edges forward fixed paths and refuse other hosts/origins, internal PAC bridge paths and API docs. They don't inherit backend keys. Compose only forwards these three application edge ports onto host loopback.
- Non-root UID/GID, dropped capabilities, read-only root filesystem, writable private state and temporary memory only. The Docker daemon and anyone with equivalent host privileges remain trusted administrators. Restrict SSH forwarding and local host access.
- Existing server-side auth, tenant/role checks, CSRF and signed confirmations remain in the application. Readiness probes don't prove availability if the host or Docker restarts. Restart is manual to surface failures.
- Staging fixes runtime settings to the existing simulated, loopback service topology. Only the ten required secrets are read from the mounted file. The development-only identity bridge is not published. There is no live payment, physical barrier or live Gemma operation in this fixture; remote Gemma modes are rejected. Linux container process tests do not establish Docker/Windows/physical readiness.
- Python and dependency versions are pinned. The default Docker tag can still be rebuilt by the publisher; operators requiring identical image bytes should set `PARKFLOW_PYTHON_IMAGE` to the platform-appropriate approved immutable digest and record it with the release. Rebuild and revalidate after security upgrades.
