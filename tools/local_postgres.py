"""Provision a dedicated Appearance Mini database on local PostgreSQL."""
from dataclasses import dataclass
from getpass import getpass
import json
import os
from pathlib import Path
import secrets
import socket

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

HOST = "127.0.0.1"
DATABASE = "appearance_mini"
ROLE = "appearance_mini_app"
SETTINGS_FILE = "local-postgres.json"


@dataclass(frozen=True)
class Settings:
    port: int
    password: str

    def dsn(self):
        return make_conninfo(host=HOST, port=self.port, dbname=DATABASE,
                             user=ROLE, password=self.password, connect_timeout=5)


def read_settings(data: Path):
    path = data / SETTINGS_FILE
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        port, password = value["port"], value["password"]
        if type(port) is not int or not 1 <= port <= 65535 or not isinstance(password, str) or not password:
            raise ValueError
        return Settings(port, password)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"Could not read the local PostgreSQL settings at {path}. Restore the existing settings.") from exc


def create_settings(data: Path, port: int):
    data.mkdir(parents=True, exist_ok=True)
    settings = Settings(port, secrets.token_hex(24))
    # Save before creating the database role so an interrupted setup can retry
    # with the same application password. Administrator credentials are never saved.
    with os.fdopen(os.open(data / SETTINGS_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                   "w", encoding="utf-8") as stream:
        json.dump({"port": settings.port, "password": settings.password}, stream)
        stream.write("\n")
    return settings


def local_port(data: Path, requested: int | None):
    settings = read_settings(data)
    if settings:
        if requested is not None and requested != settings.port:
            raise RuntimeError(f"This data directory uses local PostgreSQL port {settings.port}. "
                               "Use that port or choose another data directory.")
        return settings.port
    try:
        selected = requested if requested is not None else int(os.environ.get("PGPORT", "5432"))
    except ValueError as exc:
        raise RuntimeError("PGPORT must be a valid PostgreSQL port number.") from exc
    if not 1 <= selected <= 65535:
        raise RuntimeError("Choose a PostgreSQL port between 1 and 65535.")
    return selected


def reachable(port: int):
    try:
        with socket.create_connection((HOST, port), timeout=0.5):
            return True
    except OSError:
        return False


def _vector_schema(conn):
    row = conn.execute("""
        SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace
        WHERE e.extname='vector'
    """).fetchone()
    if row and row[0] != "public":
        raise RuntimeError("The dedicated database already has pgvector outside the public schema. "
                           "Use a compatible dedicated Appearance Mini database.")
    return bool(row)


def _check_mini_owner(conn, role=ROLE):
    row = conn.execute("""
        SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname='appearance_mini'
    """).fetchone()
    if row and row[0] != role:
        raise RuntimeError("This database already has an Appearance Mini schema owned by another role. "
                           "Use its existing connection string via APPEARANCE_MINI_DSN; existing data was not changed.")
    return bool(row)


def _ready(settings: Settings):
    try:
        with psycopg.connect(settings.dsn()) as conn:
            _check_mini_owner(conn)
            vector_ready = _vector_schema(conn)
            if not vector_ready:
                return False
            if conn.execute("SELECT to_regtype('public.halfvec') IS NOT NULL").fetchone()[0] is False:
                raise RuntimeError("The installed pgvector extension lacks the required halfvec type. Update pgvector.")
            return conn.execute("""
                SELECT has_database_privilege(current_database(), 'CREATE')
                   AND has_schema_privilege('public', 'USAGE')
            """).fetchone()[0]
    except psycopg.OperationalError:
        return False


def _admin_connect(port: int, user: str | None, *, host=HOST):
    username = user or os.environ.get("PGUSER")
    if not username:
        username = input("PostgreSQL administrator [postgres]: ").strip() or "postgres"
    parameters = dict(host=host, port=port, user=username, dbname="postgres",
                      autocommit=True, connect_timeout=5)
    try:
        return psycopg.connect(**parameters), parameters
    except psycopg.OperationalError:
        # Try the configured libpq environment/password file first.
        parameters["password"] = getpass(f"Password for PostgreSQL user {username}: ")
        try:
            return psycopg.connect(**parameters), parameters
        except psycopg.OperationalError:
            raise RuntimeError(f"Could not authenticate to local PostgreSQL at {host}:{port}. "
                               "Check the server, port, username and password.") from None


def _connect_target(parameters, database=DATABASE):
    try:
        return psycopg.connect(**(parameters | {"dbname": database}))
    except psycopg.OperationalError:
        # A password file can be scoped to the maintenance database.
        target = parameters | {"dbname": database,
                               "password": getpass(f"Password for PostgreSQL user {parameters['user']}: ")}
        return psycopg.connect(**target)


def bootstrap_local_postgres(data: Path, port: int | None = None, admin_user: str | None = None):
    """Provision only the dedicated database, then return its limited-role DSN."""
    selected = local_port(data, port)
    if not reachable(selected):
        raise RuntimeError(f"Local PostgreSQL is not reachable at {HOST}:{selected}. "
                           "Start its service or set --postgres-port to the correct port.")
    settings = read_settings(data)
    if settings and _ready(settings):
        print(f"Connected to existing local Appearance Mini database on port {selected}.", flush=True)
        return settings.dsn()

    print(f"Setting up the dedicated Appearance Mini database on {HOST}:{selected}.", flush=True)
    try:
        admin, parameters = _admin_connect(selected, admin_user)
        with admin:
            # The lock coordinates concurrent first-run setup without locking
            # any existing application tables.
            admin.execute("SELECT pg_advisory_lock(hashtext('appearance-mini-local-bootstrap'), 0)")
            if admin.execute("SELECT 1 FROM pg_available_extensions WHERE name='vector'").fetchone() is None:
                raise RuntimeError("pgvector is not installed on this local PostgreSQL server. "
                                   "Install pgvector for the server version, then run the launcher again.")

            role_exists = bool(admin.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (ROLE,)).fetchone())
            database_exists = bool(admin.execute("SELECT 1 FROM pg_database WHERE datname=%s", (DATABASE,)).fetchone())
            if database_exists:
                with _connect_target(parameters) as target:
                    _check_mini_owner(target)
                    _vector_schema(target)

            # Never reset an existing role's password or take over its data.
            if settings is None:
                settings = read_settings(data)
            if settings is None:
                if role_exists:
                    raise RuntimeError("The dedicated application login already exists, but this folder has no saved "
                                       "settings. Use the original data folder or its APPEARANCE_MINI_DSN.")
                settings = create_settings(data, selected)
            if settings.port != selected:
                raise RuntimeError("The local PostgreSQL settings changed during setup. Rerun the launcher.")

            if not role_exists:
                admin.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}")
                              .format(sql.Identifier(ROLE), sql.Literal(settings.password)))
            if not database_exists:
                admin.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(DATABASE), sql.Identifier(ROLE)))
                print(f"Created database {DATABASE}.", flush=True)
            else:
                # An empty database may already have been created in pgAdmin.
                admin.execute(sql.SQL("GRANT CONNECT, CREATE ON DATABASE {} TO {}")
                              .format(sql.Identifier(DATABASE), sql.Identifier(ROLE)))

            with _connect_target(parameters) as target:
                target.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
                target.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(ROLE)))
                _vector_schema(target)
                if target.execute("SELECT to_regtype('public.halfvec') IS NOT NULL").fetchone()[0] is False:
                    raise RuntimeError("The installed pgvector extension lacks the required halfvec type. Update pgvector.")

        if not _ready(settings):
            raise RuntimeError("The dedicated database login could not connect. Restore the project's saved "
                               "local PostgreSQL settings or use APPEARANCE_MINI_DSN.")
        print("Local PostgreSQL and pgvector are ready. The API will initialize its tables.", flush=True)
        return settings.dsn()
    except psycopg.Error as exc:
        # Never dump a SQL statement or connection string containing credentials.
        detail = exc.diag.message_primary or type(exc).__name__
        raise RuntimeError(f"Local PostgreSQL setup failed: {detail}") from None


def _require_vector_files(conn):
    if conn.execute("SELECT 1 FROM pg_available_extensions WHERE name='vector'").fetchone() is None:
        raise RuntimeError("pgvector is not installed on this local PostgreSQL server. "
                           "Install pgvector for the server version, then run the launcher again.")


def _ensure_vector(conn):
    if not _vector_schema(conn):
        _require_vector_files(conn)
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    if not conn.execute("SELECT to_regtype('public.halfvec') IS NOT NULL").fetchone()[0]:
        raise RuntimeError("The installed pgvector extension lacks the required halfvec type. Update pgvector.")


def _local_dsn_details(dsn):
    """Only auto-provision an explicitly named database at a loopback address."""
    try:
        values = conninfo_to_dict(dsn)
    except psycopg.Error:
        raise RuntimeError("The PostgreSQL connection string is invalid.") from None
    loopbacks = {"127.0.0.1", "localhost", "::1"}
    host = values.get("host")
    if (host not in loopbacks or values.get("hostaddr", host) not in loopbacks
            or values.get("service") or not values.get("dbname") or not values.get("user")):
        return None
    try:
        port = int(values.get("port", os.environ.get("PGPORT", "5432")))
    except ValueError:
        raise RuntimeError("The PostgreSQL connection port is invalid.") from None
    if not 1 <= port <= 65535:
        raise RuntimeError("The PostgreSQL connection port is invalid.")
    return host, port, values["dbname"], values["user"]


def _check_supplied_target(dsn, role):
    with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as conn:
        exists = _check_mini_owner(conn, role)
        _ensure_vector(conn)
        if not conn.execute("SELECT has_schema_privilege('public', 'USAGE')").fetchone()[0]:
            raise psycopg.errors.InsufficientPrivilege("The database login needs access to the public schema.")
        if not exists and not conn.execute("SELECT has_database_privilege(current_database(), 'CREATE')").fetchone()[0]:
            raise psycopg.errors.InsufficientPrivilege("The database login needs permission to create its schema.")


def _create_supplied_database(dsn, database):
    # Connection failures do not expose a reliable SQLSTATE in libpq. Check
    # the database catalog using the same login before attempting creation.
    with psycopg.connect(dsn, dbname="postgres", autocommit=True, connect_timeout=5) as conn:
        conn.execute("SELECT pg_advisory_lock(hashtext('appearance-mini-supplied-bootstrap'), 0)")
        if conn.execute("SELECT 1 FROM pg_database WHERE datname=%s", (database,)).fetchone():
            raise psycopg.errors.InsufficientPrivilege("The supplied login could not open the existing database.")
        _require_vector_files(conn)
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        print(f"Created database {database}.", flush=True)


def _admin_provision_supplied(host, port, database, role, admin_user):
    print("The supplied PostgreSQL login needs a one-time administrator to finish database setup.", flush=True)
    admin, parameters = _admin_connect(port, admin_user, host=host)
    with admin:
        admin.execute("SELECT pg_advisory_lock(hashtext('appearance-mini-supplied-bootstrap'), 0)")
        _require_vector_files(admin)
        if admin.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone() is None:
            raise RuntimeError("The database login in the connection string does not exist.")
        if admin.execute("SELECT 1 FROM pg_database WHERE datname=%s", (database,)).fetchone() is None:
            admin.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(database), sql.Identifier(role)))
            print(f"Created database {database}.", flush=True)
        else:
            with _connect_target(parameters, database) as target:
                _check_mini_owner(target, role)
                _vector_schema(target)
            admin.execute(sql.SQL("GRANT CONNECT, CREATE ON DATABASE {} TO {}").format(
                sql.Identifier(database), sql.Identifier(role)))
        with _connect_target(parameters, database) as target:
            _ensure_vector(target)
            target.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role)))


def prepare_supplied_dsn(dsn, admin_user=None):
    """Use an explicitly supplied local database, creating it if necessary."""
    details = _local_dsn_details(dsn)
    if details is None:
        # Existing remote or service-based connection strings keep their
        # normal behavior. Automatic database provisioning applies locally.
        return dsn

    host, port, database, role = details
    try:
        try:
            try:
                _check_supplied_target(dsn, role)
            except psycopg.OperationalError:
                _create_supplied_database(dsn, database)
                _check_supplied_target(dsn, role)
        except psycopg.errors.InsufficientPrivilege as exc:
            if admin_user is None:
                reason = exc.diag.message_primary or str(exc)
                if 'create extension' in reason.lower() and 'vector' in reason.lower():
                    guidance = (f'Connect as a PostgreSQL administrator to database "{database}" '
                                'and run: CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public; ')
                else:
                    guidance = f'Ask a PostgreSQL administrator to prepare database "{database}" for role "{role}". '
                raise RuntimeError(
                    f"The supplied PostgreSQL login authenticated, but setup was denied: {reason}. "
                    + guidance + "Then rerun with the same connection string. "
                    "To explicitly request administrator-assisted setup, add --postgres-user postgres."
                ) from None
            _admin_provision_supplied(host, port, database, role, admin_user)
            _check_supplied_target(dsn, role)
    except psycopg.OperationalError:
        raise RuntimeError(f"Could not connect to local PostgreSQL at {host}:{port} "
                           f"using the supplied login. Check its credentials and server.") from None
    except psycopg.Error as exc:
        raise RuntimeError(f"Local PostgreSQL setup failed: {exc.diag.message_primary or type(exc).__name__}") from None
    print(f"PostgreSQL database {database} and pgvector are ready. The API will initialize its tables.", flush=True)
    return dsn
