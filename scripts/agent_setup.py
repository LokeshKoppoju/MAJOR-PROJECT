"""Create private, local-only Compose credentials once. Never rewrite an existing profile."""

import argparse
import os
import re
import secrets
import subprocess
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "runtime_data" / "agents.env"


def initialize(profile=PROFILE):
    profile.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(profile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return
    with os.fdopen(fd, "w", encoding="ascii", newline="\n") as f:
        for service in ("POSTGRES", "REDIS"):
            f.write(f"AGENT_{service}_PASSWORD={secrets.token_hex(40)}\n")


def connections(profile=PROFILE, *, container=False):
    values = dotenv_values(profile, interpolate=False)
    pg = values.get("AGENT_POSTGRES_PASSWORD") or ""
    cache = values.get("AGENT_REDIS_PASSWORD") or ""
    if pg == cache or any(
        not re.fullmatch("[a-f0-9]{80}", value) for value in [pg, cache]
    ):
        raise ValueError(
            "Missing or invalid private agent profile. Run python -m scripts.agent_setup"
        )
    dbhost, broker = (
        ("postgres:5432", "redis:6379")
        if container
        else ("127.0.0.1:55432", "127.0.0.1:56379")
    )
    return dict(
        AGENT_PLATFORM_ENABLED="true",
        AGENT_DATABASE_URL=f"postgresql+psycopg://parkflow:{pg}@{dbhost}/parkflow_agents",
        AGENT_REDIS_URL=f"redis://:{cache}@{broker}",
    )


def check_postgres(profile=PROFILE):
    """Exercise the same authenticated TCP path as migration."""
    from sqlalchemy import create_engine
    from sqlalchemy.exc import OperationalError

    engine = create_engine(connections(profile)['AGENT_DATABASE_URL'],
                           connect_args={'connect_timeout': 5})
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql('SELECT 1')
    except OperationalError as error:
        if getattr(error.orig, 'sqlstate', None) == '28P01':
            raise SystemExit(
                'ParkFlow PostgreSQL refused the password in runtime_data/agents.env. '
                'Restore the profile used with the existing Docker volume. '
                'The volume was kept and no database data was deleted.'
            ) from None
        raise SystemExit('Could not authenticate to the local ParkFlow PostgreSQL service. '
                         'Check Docker Desktop and the published port 55432.') from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--up",
        action="store_true",
        help="Start the local PostgreSQL and Redis services",
    )
    args = parser.parse_args()
    initialize()
    connections()
    if args.up:
        # Shell variables take precedence over --env-file. Avoid mismatched credentials.
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("AGENT_POSTGRES_PASSWORD", "AGENT_REDIS_PASSWORD")
        }
        subprocess.run(
            [
                "docker",
                "compose",
                "--env-file",
                str(PROFILE),
                "-f",
                "deployment/compose.agents.yaml",
                "up",
                "-d",
                "--wait",
            ],
            env=env,
            cwd=ROOT,
            check=True,
            timeout=300,
        )
        check_postgres()
    print(
        "Local agent profile ready. Keep runtime_data/agents.env private and backed up."
    )
