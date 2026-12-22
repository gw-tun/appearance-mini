"""Regression checks for the direct Mini migration commands."""
import os
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from src.appearance_mini.database import Database, migrations
from tools import migrate


@pytest.fixture
def isolated_database():
    dsn = os.environ.get("APPEARANCE_MINI_TEST_DSN")
    if not dsn:
        pytest.skip("Provide a disposable pgvector database for migration tests.")
    schema = f"mini_migrate_{uuid4().hex}"
    database = Database(dsn, schema=schema)
    try:
        yield database
    finally:
        database.connector.close()
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))


def test_migration_plan_is_ordered_and_hashes_are_stable():
    files = migrations()
    names = [item.name for item in files]
    assert names == sorted(names)
    assert names[0] == "00-appearance-mini-schema.sql"
    assert "24-appearance-mini-reference-dimension.sql" in names
    assert len(set(names)) == len(names)
    assert all(len(item.digest) == 64 for item in files)


def test_dry_run_applies_nothing_then_migration_is_idempotent(isolated_database):
    db = isolated_database
    plan = db.migration_status()
    assert len(plan.pending) == len(migrations())
    assert not plan.applied
    with db.connect() as conn:
        assert conn.execute("SELECT to_regnamespace(%s) AS namespace", (db.schema,)).fetchone()["namespace"] is None

    recording = uuid4()
    with db.own_instance() as applied:
        assert len(applied.pending) == len(migrations())
        with db.connect() as conn:
            conn.execute("""
                INSERT INTO recording (id,camera_key,name,media_path,duration_seconds)
                VALUES (%s,'camera','clip.mp4','clip.mp4',20)
            """, (recording,))
            first = conn.execute("SELECT name,applied_at FROM schema_migrations ORDER BY name").fetchall()
    with db.own_instance() as second:
        assert not second.pending
        assert len(second.applied) == len(migrations())
        with db.connect() as conn:
            assert conn.execute("SELECT name,applied_at FROM schema_migrations ORDER BY name").fetchall() == first
            assert conn.execute("SELECT name FROM recording WHERE id=%s", (recording,)).fetchone()["name"] == "clip.mp4"


def test_changed_existing_migration_is_reported(isolated_database):
    db = isolated_database
    with db.own_instance():
        pass
    name = migrations()[0].name
    with db.connect() as conn:
        conn.execute("UPDATE schema_migrations SET sha256=%s WHERE name=%s", ("0" * 64, name))
    assert db.migration_status().changed == (name,)
    with pytest.raises(RuntimeError, match="Previously applied migrations have changed"):
        with db.own_instance():
            pytest.fail("Modified historical migration must not be replayed")


def test_existing_mini_schema_is_adopted_without_losing_recordings(isolated_database):
    db = isolated_database
    recording = uuid4()
    # Simulate the old startup behavior, before the ledger existed.
    with db.connect() as conn, conn.transaction():
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(db.schema)))
        for item in migrations():
            conn.execute(item.script)
        conn.execute("""
            INSERT INTO recording(id,camera_key,name,media_path,duration_seconds)
            VALUES (%s, 'old camera', 'old.mp4', 'old.mp4', 20)
        """, (recording,))
    with db.own_instance():
        with db.connect() as conn:
            assert conn.execute("SELECT count(*) AS n FROM schema_migrations").fetchone()["n"] == len(migrations())
            assert conn.execute("SELECT name FROM recording WHERE id=%s", (recording,)).fetchone()["name"] == "old.mp4"


def test_direct_migration_command_dry_run_and_success(capsys):
    dsn = os.environ.get("APPEARANCE_MINI_MIGRATION_TEST_DSN")
    if not dsn:
        pytest.skip("Provide a fresh disposable database to test the default CLI schema.")
    # The test only creates the explicitly requested application schema in
    # a disposable database supplied by its runner.
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT to_regnamespace('appearance_mini')").fetchone()[0] is None

    assert migrate.main(["--dsn", dsn, "--dry-run"]) == 0
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT to_regnamespace('appearance_mini')").fetchone()[0] is None
    assert migrate.main(["--dsn", dsn]) == 0
    assert "migration(s) applied" in capsys.readouterr().out
    assert migrate.main(["--dsn", dsn]) == 0
    assert "0 migration(s) applied" in capsys.readouterr().out
