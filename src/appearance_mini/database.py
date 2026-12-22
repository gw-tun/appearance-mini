"""Mini persistence, isolated from the main application's tables."""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from ..core.db import Connector

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Migration:
    name: str
    script: str

    @property
    def digest(self):
        # Text-mode reads normalize Windows CRLF and Unix LF before hashing.
        return sha256(self.script.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class MigrationPlan:
    pending: tuple[Migration, ...]
    applied: tuple[str, ...]
    changed: tuple[str, ...]


def migrations():
    base = Path(__file__).with_name("schema.sql")
    files = [("00-appearance-mini-schema.sql", base)]
    files.extend((path.name, path) for path in sorted((ROOT / "docker" / "initdb").glob("*.sql")))
    return tuple(Migration(name, path.read_text(encoding="utf-8")) for name, path in files)


class Database:
    def __init__(self, dsn: str, schema: str = "appearance_mini"):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
            raise ValueError("Invalid Appearance Mini schema name.")
        self.schema = schema
        self.dsn = make_conninfo(dsn, options=f"-c search_path={schema},public")
        # The shared photo store expects the existing tuple-row connection.
        self.connector = Connector(self.dsn)

    def connect(self):
        return psycopg.connect(self.dsn, connect_timeout=5, autocommit=True, row_factory=dict_row)

    @property
    def migration_table(self):
        return sql.Identifier(self.schema, "schema_migrations")

    def plan(self, conn) -> MigrationPlan:
        ledger = conn.execute("SELECT to_regclass(%s) AS relation",
                              (f"{self.schema}.schema_migrations",)).fetchone()
        applied = {}
        if ledger["relation"] is not None:
            rows = conn.execute(sql.SQL("SELECT name, sha256 FROM {}").format(self.migration_table)).fetchall()
            applied = {row["name"]: row["sha256"] for row in rows}

        files = migrations()
        return MigrationPlan(
            pending=tuple(item for item in files if item.name not in applied),
            applied=tuple(item.name for item in files if applied.get(item.name) == item.digest),
            changed=tuple(item.name for item in files if item.name in applied and applied[item.name] != item.digest),
        )

    def migration_status(self):
        """Read the plan without creating tables, schemas or extensions."""
        with self.connect() as conn:
            return self.plan(conn)

    def _apply(self, conn):
        with conn.transaction():
            conn.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
            conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema)))
            conn.execute(sql.SQL("""
                CREATE TABLE IF NOT EXISTS {} (
                    name TEXT PRIMARY KEY,
                    sha256 TEXT NOT NULL,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """).format(self.migration_table))
            plan = self.plan(conn)
            if plan.changed:
                raise RuntimeError("Previously applied migrations have changed: " + ", ".join(plan.changed)
                                   + ". Restore their original contents and add a new numbered SQL migration.")
            for item in plan.pending:
                conn.execute(item.script)
                conn.execute(sql.SQL("INSERT INTO {} (name, sha256) VALUES (%s, %s)")
                             .format(self.migration_table), (item.name, item.digest))
        return plan

    @contextmanager
    def own_instance(self):
        with self.connect() as conn:
            lock = conn.execute("SELECT pg_try_advisory_lock(hashtext(%s)) AS acquired", (self.schema,)).fetchone()
            if not lock["acquired"]:
                raise RuntimeError("Another Appearance Mini service owns this database. Stop it before migrating.")
            yield self._apply(conn)
