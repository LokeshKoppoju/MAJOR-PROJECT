"""Optional Linux integration run against private ephemeral loopback services."""

import os, sys, tempfile, subprocess, time, secrets, socket
from pathlib import Path


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    import pgserver, redislite, redis
    from sqlalchemy import create_engine, text

    with tempfile.TemporaryDirectory(prefix="pf-") as path:
        root = Path(path)
        pgdir = root / "pg"
        secret = secrets.token_hex(32)
        (root / "pass").write_text(secret + "\n")
        pg = Path(pgserver.__file__).parent / "pginstall" / "bin"
        pp = port()
        rp = port()
        subprocess.run(
            [
                pg / "initdb",
                "-D",
                pgdir,
                "--auth=scram-sha-256",
                "-U",
                "parkflow",
                "--pwfile",
                root / "pass",
                "--encoding=UTF8",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        with (pgdir / "postgresql.conf").open("a") as f:
            f.write(
                f"\nlisten_addresses='127.0.0.1'\nunix_socket_directories=''\nport={pp}\n"
            )

        def pgctl(command):
            subprocess.run(
                [pg / "pg_ctl", command, "-D", pgdir, "-l", root / "db.log", "-w"],
                check=True,
                timeout=35,
            )

        pgctl("start")
        binary = Path(redislite.__file__).parent / "bin" / "redis-server"
        (root / "cache.conf").write_text(
            f"port {rp}\nbind 127.0.0.1\nrequirepass {secret}\ndir {path}\n"
        )
        proc = subprocess.Popen(
            [binary, root / "cache.conf"], stdout=subprocess.DEVNULL
        )
        try:
            bus = f"redis://:{secret}@127.0.0.1:{rp}"
            database = f"postgresql+psycopg://parkflow:{secret}@127.0.0.1:{pp}/postgres"
            engine = create_engine(database)
            with engine.connect() as conn:
                print("PostgreSQL", conn.scalar(text("show server_version")))
            engine.dispose()
            print(
                "Redis", redis.Redis.from_url(bus).info()["redis_version"], flush=True
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "tests/test_distributed_gateway_integration.py",
                    "tests/test_real_agent_store.py",
                    "-x",
                    "--tb=short",
                ],
                env={
                    **os.environ,
                    "PF_ISOLATED_POSTGRES": database,
                    "PF_ISOLATED_REDIS": bus,
                },
            )
            if result.returncode:
                return result.returncode
            pgctl("restart")
            with engine.connect() as conn:
                if (
                    conn.scalar(
                        text(
                            "SELECT count(*) FROM agent_tasks_v1 WHERE state='SUCCEEDED'"
                        )
                    )
                    < 9
                ):
                    raise RuntimeError("Missing tasks after restart")
            engine.dispose()
            print("Database restart preserved the completed workflow")
            return 0
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            pgctl("stop")


if __name__ == "__main__":
    from scripts.run_all_tests import ROOT, stop_test_stack
    subprocess.run([sys.executable, str(ROOT/"scripts"/"launch_test_services.py")], cwd=ROOT, check=True, timeout=90)
    try:
        sys.exit(main())
    finally:
        stop_test_stack()
