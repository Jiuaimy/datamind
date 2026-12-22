"""User-local PostgreSQL on loopback, with a separate read-only demo role."""

import os
from pathlib import Path
import secrets
import subprocess
import time

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / ".local"
PG = Path(
    os.getenv("DATAMIND_PG_BIN", ROOT.parent / ".run/pg-native/package/native/bin")
)
DATA = LOCAL / "pgdata"
PORT = 55439
ADMIN = LOCAL / "admin.txt"
READER = LOCAL / "reader.txt"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def connect(admin=False):
    return psycopg.connect(
        host="127.0.0.1",
        port=PORT,
        dbname="postgres",
        user="dm_owner" if admin else "dm_reader",
        connect_timeout=3,
        password=(ADMIN if admin else READER).read_text().strip(),
    )


def prepare():
    LOCAL.mkdir(exist_ok=True)
    for path in (ADMIN, READER):
        if not path.exists():
            with path.open("x") as output:
                output.write(secrets.token_urlsafe(32))
    if not (DATA / "PG_VERSION").exists():
        subprocess.run(
            [
                PG / "initdb.exe",
                "-D",
                DATA,
                "-U",
                "dm_owner",
                "-E",
                "UTF8",
                "--locale=C",
                "--auth=scram-sha-256",
                f"--pwfile={ADMIN}",
            ],
            check=True,
            creationflags=HIDDEN,
        )
    try:
        db = connect(True)
    except psycopg.OperationalError:
        with (LOCAL / "server.log").open("ab") as log:
            proc = subprocess.Popen(
                [PG / "postgres.exe", "-D", DATA, "-h", "127.0.0.1", "-p", str(PORT)],
                creationflags=HIDDEN,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
            )
        for _ in range(60):
            if proc.poll() is not None:
                raise RuntimeError(
                    "PostgreSQL failed to start. Check .local/server.log"
                )
            try:
                db = connect(True)
                break
            except psycopg.OperationalError:
                time.sleep(0.25)
        else:
            raise TimeoutError("PostgreSQL startup")
    with db:
        if not db.execute(
            "SELECT 1 FROM pg_roles WHERE rolname='dm_reader'"
        ).fetchone():
            db.execute(
                sql.SQL("CREATE ROLE dm_reader LOGIN PASSWORD {}").format(
                    sql.Literal(READER.read_text().strip())
                )
            )
        db.execute((ROOT / "seed.sql").read_text(encoding="utf-8-sig"))
    with connect() as db:
        print(
            "read-only",
            db.execute("SHOW transaction_read_only").fetchone(),
            "paid orders",
            db.execute("SELECT count(*) FROM sales").fetchone(),
        )


if __name__ == "__main__":
    prepare()
