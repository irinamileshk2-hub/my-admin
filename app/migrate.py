"""Idempotent offline SQLite -> PostgreSQL import. Never overwrite existing PG data."""
import os
import sqlite3
from pathlib import Path
from .store import Store

TABLES=("tenants","services","appointments","blocks","pending","history","handoff","inbox","outbox","metrics")
IDENTITY=("tenants","services","appointments","blocks","history","inbox","outbox","metrics")

def migrate(db,source):
    source=Path(source)
    if not source.exists():
        print("LEGACY_DATABASE_NOT_FOUND");return
    if not db.pg:raise RuntimeError("PostgreSQL target required")
    with sqlite3.connect(f"file:{source}?mode=ro",uri=True) as old:
        old.row_factory=sqlite3.Row
        with db.tx(True) as c:
            if c.execute("SELECT 1 FROM tenants LIMIT 1").fetchone():
                print("POSTGRES_DATA_ALREADY_PRESENT");return
            counts={}
            for table in TABLES:
                original=list(old.execute(f"SELECT * FROM {table}"))
                for row in original:
                    cols=[chr(34)+column+chr(34) for column in row.keys()]
                    c.execute(f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",tuple(row))
                counts[table]=len(original)
                if table in IDENTITY and original:
                    c.execute(f"SELECT setval(pg_get_serial_sequence(?, 'id')::regclass, (SELECT max(id) FROM {table}), true)",(table,))
            for table,count in counts.items():
                if c.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]!=count:
                    raise RuntimeError("Migration verification failed")
            print("POSTGRES_IMPORT_OK",counts)

if __name__=="__main__":
    migrate(Store.runtime(),os.getenv("LEGACY_DB_PATH","/data/my-admin.sqlite"))
