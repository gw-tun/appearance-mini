"""Mini persistence, isolated from the main application's tables."""
from contextlib import contextmanager
from pathlib import Path
import re

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from ..core.db import Connector

CACHE_SQL = ("21-appearance-query-cache.sql", "22-appearance-cache-duration.sql",
             "23-appearance-cache-reupload-renewal.sql")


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

    @contextmanager
    def own_instance(self):
        with self.connect() as conn:
            lock = conn.execute("SELECT pg_try_advisory_lock(hashtext(%s)) AS acquired", (self.schema,)).fetchone()
            if not lock["acquired"]:
                raise RuntimeError("Another Appearance Mini service owns this database.")
            with conn.transaction():
                conn.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
                conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema)))
                conn.execute(Path(__file__).with_name("schema.sql").read_text())
                migrations = Path(__file__).resolve().parents[2] / "docker" / "initdb"
                for name in CACHE_SQL:
                    conn.execute((migrations / name).read_text())
                conn.execute("""
                    DO $$ BEGIN
                        ALTER TABLE appearance_queries ADD CONSTRAINT mini_reference_dimension
                            CHECK (cardinality(embedding) = 1152);
                    EXCEPTION WHEN duplicate_object THEN NULL; END $$
                """)
            yield
