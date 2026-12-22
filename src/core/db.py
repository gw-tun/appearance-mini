"""Per-thread PostgreSQL connections for the photo reference store."""
from __future__ import annotations

import logging
import os
import threading
import time

import psycopg
from pgvector.psycopg import register_vector

log = logging.getLogger(__name__)
BACKOFF_MIN = 1.0
BACKOFF_MAX = 30.0


def connect(dsn: str, *, ef_search: int | None = None,
            iterative_scan: str | None = None,
            max_scan_tuples: int | None = None,
            timeout: float = 5.0) -> psycopg.Connection:
    """One autocommit connection with the vector type registered.

    `register_vector` is per-connection: without it a `vector` column comes
    back as a string and every distance computed client-side would be wrong in
    a way that still looks like a number.
    """
    conn = psycopg.connect(dsn, autocommit=True, connect_timeout=int(timeout))
    register_vector(conn)
    if ef_search is not None:
        # SET takes no bound parameters -- "SET x = $1" is a syntax error, and
        # it only shows up the first time someone configures ef_search. int()
        # is the whole sanitisation this needs, and it must not be skipped.
        conn.execute(f"SET hnsw.ef_search = {int(ef_search)}")

    # An HNSW scan returns a near-top-k and the filter applies AFTERWARDS. A
    # selective predicate -- `person_count >= 3` over mostly-empty footage --
    # therefore leaves two rows out of a requested twenty, and the API reports
    # them as a top-20. Iterative scan makes the index keep going until enough
    # rows survive the filter.
    #
    # Same landmine as ef_search above, and it is worth saying twice: SET takes
    # no bound parameters. The whitelist is the sanitisation.
    if iterative_scan:
        if iterative_scan not in ("off", "relaxed_order", "strict_order"):
            raise ValueError(f"unknown hnsw.iterative_scan {iterative_scan!r}")
        conn.execute(f"SET hnsw.iterative_scan = {iterative_scan}")
    if max_scan_tuples is not None:
        conn.execute(f"SET hnsw.max_scan_tuples = {int(max_scan_tuples)}")
    return conn


class Connector:
    """Lazily opened connections, one per thread up to a cap, with backoff.

    `get()` returns None while the database is unreachable rather than
    raising, so a caller on the pipeline thread can shrug and carry on. Callers
    that must report the failure to a user -- search -- check `last_error`.

    Per thread, and the reason is measured. One connection for the whole
    process made every search queue behind whichever was running: a scope
    listing that takes 20 ms alone took 7.1 s while a `dwell()` search ran
    beside it (2026-10-06). A psycopg connection runs one statement at a time,
    so a connection per request thread lets searches run side by side.

    Bounded, and the reason is measured too. The first per-thread version kept
    every connection in a registry forever, and the registry outlived the
    threads: thumbnail, snippet and other short-lived workers each opened one
    and exited, and within hours one backend held all 100 of Postgres's
    connections and every search failed with "too many clients already"
    (2026-10-06). So:

    - a connection whose owning thread has exited is CLOSED the next time
      anyone asks for one;
    - at most `max_connections` are open per connector (env
      `APPEARANCE_MINI_DB_MAX_CONNECTIONS`, default 16). A thread that arrives
      past the cap shares the least-used open connection. psycopg connections
      are thread-safe -- a shared one serialises its users -- so that is slower
      under load, never wrong.

    Per-connection settings applied by `connect` (HNSW `ef_search` and
    friends) are the same on every connection. A caller that SETs something
    for one search must RESET it (as `search` does for `enable_indexscan`),
    because the connection may be shared.
    """

    def __init__(self, dsn: str, *, ef_search: int | None = None,
                 iterative_scan: str | None = None,
                 max_scan_tuples: int | None = None,
                 max_connections: int | None = None) -> None:
        self.dsn = dsn
        self.ef_search = ef_search
        self.iterative_scan = iterative_scan
        self.max_scan_tuples = max_scan_tuples
        self.max_connections = max(1, int(
            max_connections or os.environ.get("APPEARANCE_MINI_DB_MAX_CONNECTIONS", 16)))
        self._local = threading.local()
        # Guards the backoff window and the registry below, which `close()`
        # and the pruning need: a thread-local is invisible to other threads.
        self._lock = threading.Lock()
        # Every open connection this connector made, with the thread it was
        # made for and how many threads currently use it.
        self._owned: dict[psycopg.Connection, threading.Thread] = {}
        self._users: dict[psycopg.Connection, int] = {}
        self._next_attempt = 0.0
        self._backoff = BACKOFF_MIN
        self.last_error: str | None = None

    def _mine(self) -> psycopg.Connection | None:
        conn = getattr(self._local, "conn", None)
        return conn if conn is not None and not conn.closed else None

    def _prune(self) -> None:
        """Close connections whose owner thread has gone, or that are closed.
        Call under `_lock`."""
        for conn, owner in list(self._owned.items()):
            if conn.closed or not owner.is_alive():
                self._owned.pop(conn, None)
                self._users.pop(conn, None)
                if not conn.closed:
                    try:
                        conn.close()
                    except Exception:                      # noqa: BLE001
                        pass

    @property
    def open_connections(self) -> int:
        with self._lock:
            self._prune()
            return len(self._owned)

    @property
    def connected(self) -> bool:
        """Whether THIS thread holds an open connection, or failing that
        whether any thread does -- the question a status readout asks."""
        if self._mine() is not None:
            return True
        with self._lock:
            return any(not c.closed for c in self._owned)

    def get(self, *, force: bool = False) -> psycopg.Connection | None:
        """This thread's open connection, or None if one cannot be had now.

        `force` ignores the backoff window -- for an interactive query, where
        waiting out a 30 s backoff to report "database down" is worse than
        trying and failing immediately.
        """
        conn = self._mine()
        if conn is not None:
            return conn
        now = time.monotonic()
        with self._lock:
            self._prune()
            if len(self._owned) >= self.max_connections:
                # At the cap: share the least-used connection.
                shared = min(self._owned, key=lambda c: self._users.get(c, 0))
                self._users[shared] = self._users.get(shared, 0) + 1
                self._local.conn = shared
                return shared
            if not force and now < self._next_attempt:
                return None
        try:
            conn = connect(self.dsn, ef_search=self.ef_search,
                           iterative_scan=self.iterative_scan,
                           max_scan_tuples=self.max_scan_tuples)
        except Exception as exc:                           # noqa: BLE001
            with self._lock:
                self.last_error = f"{type(exc).__name__}: {exc}".strip()
                self._next_attempt = now + self._backoff
                log.warning("index database unreachable (%s); retrying in %.0fs",
                            self.last_error, self._backoff)
                self._backoff = min(self._backoff * 2, BACKOFF_MAX)
            return None
        self._local.conn = conn
        with self._lock:
            first = not self._owned
            self._owned[conn] = threading.current_thread()
            self._users[conn] = 1
            self._backoff = BACKOFF_MIN
            self.last_error = None
        if first:
            log.info("Appearance database connected")
        return conn

    def invalidate(self) -> None:
        """Drop THIS thread's connection after an error on it, so its next
        `get()` opens a fresh one. A connection other threads share is closed
        too -- an error on it means it is broken for them as well -- and they
        reconnect on their next `get()`."""
        conn = getattr(self._local, "conn", None)
        self._local.conn = None
        if conn is None:
            return
        with self._lock:
            self._owned.pop(conn, None)
            self._users.pop(conn, None)
        try:
            conn.close()
        except Exception:                                  # noqa: BLE001
            pass

    def close(self) -> None:
        """Close every connection. For shutdown."""
        self._local.conn = None
        with self._lock:
            conns = list(self._owned)
            self._owned.clear()
            self._users.clear()
        for conn in conns:
            try:
                conn.close()
            except Exception:                              # noqa: BLE001
                pass
