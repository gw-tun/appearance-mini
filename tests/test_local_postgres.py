"""Test local database provisioning without touching an existing application database."""
import json
import os
import secrets
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from src.appearance_mini.database import Database
from tools import local_postgres, run_cuda


def test_local_database_selection_and_explicit_overrides(tmp_path, monkeypatch):
    monkeypatch.delenv("PGPORT", raising=False)
    monkeypatch.setattr(local_postgres, "reachable", lambda port: port == 5432)
    assert run_cuda.database_mode("auto", {}, tmp_path, None) == "local"
    assert run_cuda.database_mode("auto", {"APPEARANCE_MINI_DSN": "provided"}, tmp_path, None) == "external"
    assert run_cuda.database_mode("local", {"APPEARANCE_MINI_DSN": "provided"}, tmp_path, None) == "local"
    assert run_cuda.database_mode("docker", {}, tmp_path, None) == "docker"
    assert run_cuda.database_mode("url", {}, tmp_path, None) == "url"
    monkeypatch.setattr(local_postgres, "reachable", lambda port: False)
    monkeypatch.setattr(run_cuda.shutil, "which", lambda _: "docker")
    assert run_cuda.database_mode("auto", {}, tmp_path, None) == "docker"
    assert run_cuda.database_mode("auto", {}, tmp_path, 5433) == "local"
    local_postgres.create_settings(tmp_path, 5433)
    assert run_cuda.database_mode("auto", {}, tmp_path, None) == "local"
    monkeypatch.setattr(run_cuda.shutil, "which", lambda _: None)
    assert run_cuda.database_mode("auto", {}, tmp_path, None) == "local"


def test_saved_local_login_is_reused_without_overwriting(tmp_path):
    settings = local_postgres.create_settings(tmp_path, 5433)
    assert local_postgres.read_settings(tmp_path) == settings
    assert local_postgres.local_port(tmp_path, None) == 5433
    assert len(settings.password) == 48
    with pytest.raises(RuntimeError, match="uses local PostgreSQL port 5433"):
        local_postgres.local_port(tmp_path, 5432)
    with pytest.raises(FileExistsError):
        local_postgres.create_settings(tmp_path, 5433)
    assert local_postgres.read_settings(tmp_path) == settings


def test_bootstrap_creates_database_extension_login_and_tables(tmp_path, monkeypatch):
    port = os.environ.get("APPEARANCE_MINI_BOOTSTRAP_TEST_PORT")
    password = os.environ.get("APPEARANCE_MINI_BOOTSTRAP_TEST_PASSWORD")
    if not port or not password:
        pytest.skip("Use a freshly created disposable PostgreSQL/pgvector server on loopback.")
    port = int(port)
    admin = dict(host="127.0.0.1", port=port, user="postgres", password=password, dbname="postgres", autocommit=True)
    with psycopg.connect(**admin) as conn:
        assert not conn.execute("SELECT 1 FROM pg_database WHERE datname='appearance_mini'").fetchone()
        assert not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='appearance_mini_app'").fetchone()
        if os.environ.get("APPEARANCE_MINI_BOOTSTRAP_TEST_PRECREATE") == "1":
            conn.execute("CREATE DATABASE appearance_mini")

    monkeypatch.setenv("PGPASSWORD", password)
    dsn = local_postgres.bootstrap_local_postgres(tmp_path, port, "postgres")
    saved = json.loads((tmp_path / local_postgres.SETTINGS_FILE).read_text())
    assert set(saved) == {"port", "password"} and saved["password"] != password
    with psycopg.connect(**admin) as conn:
        owner = conn.execute("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname='appearance_mini'").fetchone()[0]
        assert owner == ("postgres" if os.environ.get("APPEARANCE_MINI_BOOTSTRAP_TEST_PRECREATE") == "1" else "appearance_mini_app")
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT current_database(), current_user").fetchone() == ("appearance_mini", "appearance_mini_app")
        assert conn.execute("SELECT rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname=current_user").fetchone() == (False, False, False)
        assert conn.execute("SELECT extname FROM pg_extension WHERE extname='vector'").fetchone() == ("vector",)

    database = Database(dsn)
    recording = uuid4()
    with database.own_instance():
        with database.connect() as conn:
            tables = {row["table_name"] for row in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema='appearance_mini'"
            ).fetchall()}
            assert {"recording", "clip", "track_appearance", "appearance_queries", "on_demand_jobs"} <= tables
            conn.execute("""
                INSERT INTO recording(id, camera_key, name, media_path, duration_seconds)
                VALUES (%s, 'fixture', 'fixture.mp4', 'fixture.mp4', 10)
            """, (recording,))
    database.connector.close()

    # A restart should not require the PostgreSQL administrator or recreate data.
    monkeypatch.delenv("PGPASSWORD", raising=False)
    def unexpected_admin(*_args, **_kwargs):
        pytest.fail("Reusing the saved application login should not need an administrator")
    monkeypatch.setattr(local_postgres, "_admin_connect", unexpected_admin)
    assert local_postgres.bootstrap_local_postgres(tmp_path) == dsn
    database = Database(dsn)
    with database.own_instance():
        with database.connect() as conn:
            assert conn.execute("SELECT 1 FROM recording WHERE id=%s", (recording,)).fetchone()
    database.connector.close()


def test_missing_pgvector_stops_before_provisioning(tmp_path, monkeypatch):
    class MissingExtension:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def execute(self, query, *_args):
            assert "pg_advisory_lock" in query or "pg_available_extensions" in query
            return self

        def fetchone(self):
            return None

    monkeypatch.setattr(local_postgres, "reachable", lambda _: True)
    monkeypatch.setattr(local_postgres, "_admin_connect", lambda *_args: (MissingExtension(), {}))
    with pytest.raises(RuntimeError, match="pgvector is not installed"):
        local_postgres.bootstrap_local_postgres(tmp_path, 5432, "postgres")
    assert not (tmp_path / local_postgres.SETTINGS_FILE).exists()


def test_provided_remote_dsn_is_not_auto_provisioned(monkeypatch):
    def unexpected_connect(*_args, **_kwargs):
        pytest.fail("Auto-provisioning must be limited to an explicitly named local database")

    monkeypatch.setattr(local_postgres.psycopg, "connect", unexpected_connect)
    dsn = "postgresql://app@example.invalid:5432/appearance-mini"
    assert local_postgres.prepare_supplied_dsn(dsn) == dsn
    assert local_postgres._local_dsn_details("postgresql://app@127.0.0.1:5432/appearance-mini") == (
        "127.0.0.1", 5432, "appearance-mini", "app")


@pytest.mark.parametrize("limited", [True, False])
def test_supplied_url_creates_exact_database_and_tables(monkeypatch, limited):
    port = os.environ.get("APPEARANCE_MINI_BOOTSTRAP_TEST_PORT")
    password = os.environ.get("APPEARANCE_MINI_BOOTSTRAP_TEST_PASSWORD")
    if not port or not password:
        pytest.skip("Use a disposable PostgreSQL/pgvector server on loopback.")
    port = int(port)
    database_name = "appearance-mini" if limited else "appearance-mini-direct"
    role = "mini_supplied_fixture" if limited else "postgres"
    role_password = secrets.token_hex(24) if limited else password
    admin = make_conninfo(host="127.0.0.1", port=port, user="postgres",
                          password=password, dbname="postgres")
    with psycopg.connect(admin, autocommit=True) as conn:
        assert conn.execute("SELECT 1 FROM pg_database WHERE datname=%s", (database_name,)).fetchone() is None
        if limited:
            assert conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone() is None
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOCREATEDB NOCREATEROLE NOSUPERUSER PASSWORD {}")
                         .format(sql.Identifier(role), sql.Literal(role_password)))

    monkeypatch.setenv("PGPASSWORD", password)
    # Test a synthetic URL with a hyphenated database name, not a user credential.
    dsn = f"postgresql://{role}:{role_password}@127.0.0.1:{port}/{database_name}"
    assert local_postgres.prepare_supplied_dsn(dsn, "postgres") == dsn
    with psycopg.connect(admin) as conn:
        assert conn.execute("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=%s",
                            (database_name,)).fetchone()[0] == role

    database = Database(dsn)
    with database.own_instance():
        with database.connect() as conn:
            assert conn.execute("SELECT to_regclass('appearance_mini.track_appearance') IS NOT NULL AS initialized").fetchone()["initialized"]
    database.connector.close()

    def unexpected_admin(*_args, **_kwargs):
        pytest.fail("An initialized supplied database should not prompt for administrator credentials")
    monkeypatch.setattr(local_postgres, "_admin_connect", unexpected_admin)
    assert local_postgres.prepare_supplied_dsn(dsn) == dsn


def test_supplied_login_never_prompts_without_explicit_admin(monkeypatch, capsys):
    from tools import migrate

    port = os.environ.get("APPEARANCE_MINI_BOOTSTRAP_TEST_PORT")
    password = os.environ.get("APPEARANCE_MINI_BOOTSTRAP_TEST_PASSWORD")
    if not port or not password:
        pytest.skip("Use a disposable PostgreSQL/pgvector server on loopback.")
    port = int(port)
    dbname = "mini-permission-fixture"
    role = "mini_permission_fixture"
    role_password = secrets.token_hex(24)
    admin = make_conninfo(host="127.0.0.1", port=port, user="postgres", password=password, dbname="postgres")
    with psycopg.connect(admin, autocommit=True) as conn:
        assert conn.execute("SELECT 1 FROM pg_database WHERE datname=%s", (dbname,)).fetchone() is None
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}")
                     .format(sql.Identifier(role), sql.Literal(role_password)))
        conn.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(dbname), sql.Identifier(role)))

    def unexpected_admin(*_args, **_kwargs):
        pytest.fail("A direct migration must use only the supplied login")

    monkeypatch.setattr(local_postgres, "_admin_connect", unexpected_admin)
    dsn = f"postgresql://{role}:{role_password}@127.0.0.1:{port}/{dbname}"
    assert migrate.main(["--dsn", dsn]) == 1
    error = capsys.readouterr().err
    assert "login authenticated" in error
    assert "CREATE EXTENSION IF NOT EXISTS vector" in error
    assert dbname in error
    assert role_password not in error

    # Simulate the one-time action in pgAdmin.
    with psycopg.connect(admin, dbname=dbname, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    assert migrate.main(["--dsn", dsn]) == 0
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT to_regclass('appearance_mini.track_appearance') IS NOT NULL").fetchone()[0]
