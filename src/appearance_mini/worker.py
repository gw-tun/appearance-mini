"""One resident worker, with durable admission and cooperative cancellation."""
import logging
import threading

from ..core.errors import CoreError, IngestionCancelled

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, database, library, on_demand):
        self.db = database
        self.library = library
        self.on_demand = on_demand
        self._closing = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._active = None
        self._thread = threading.Thread(target=self._run, name="appearance-mini-worker", daemon=True)

    def start(self):
        with self.db.connect() as conn, conn.transaction():
            conn.execute("""
                UPDATE import_job SET
                    state=CASE WHEN stop_requested THEN 'stopped'
                               WHEN index_finished_at IS NOT NULL THEN 'queued' ELSE 'interrupted' END,
                    updated_at=now()
                WHERE state IN ('indexing','appearance')
            """)
            conn.execute("""
                UPDATE on_demand_jobs SET state=CASE WHEN stop_requested THEN 'stopped' ELSE 'interrupted' END,
                    error='Recording analysis was interrupted. Partial matches are retained.',updated_at=now(),
                    revision=revision+1 WHERE state IN ('processing','draining')
            """)
            conn.execute("""
                UPDATE on_demand_observations a SET state='cancelled' FROM on_demand_jobs j
                WHERE a.job_id=j.id AND a.state='pending' AND j.state IN ('interrupted','stopped')
            """)
        self._thread.start()

    def wake(self):
        self._wake.set()

    def cancel(self, key):
        with self._lock:
            if self._active and self._active[0] == key:
                self._active[1].set()
        self.wake()

    def close(self):
        self._closing.set()
        with self._lock:
            if self._active:
                self._active[1].set()
        self.wake()
        self._thread.join()

    def _claim(self):
        with self.db.connect() as conn, conn.transaction():
            item = conn.execute("""
                SELECT id,kind FROM (
                    SELECT run_id AS id,'import' AS kind,created_at FROM import_job
                        WHERE state='queued' OR retry_crops
                    UNION ALL
                    SELECT id,'search',created_at FROM on_demand_jobs WHERE state='queued'
                ) next_job ORDER BY created_at,id LIMIT 1
            """).fetchone()
            if item is None:
                return None
            if item["kind"] == "search":
                job = conn.execute("""
                    UPDATE on_demand_jobs SET state='processing',updated_at=now(),revision=revision+1
                    WHERE id=%s AND state='queued' RETURNING *
                """, (item["id"],)).fetchone()
            else:
                job = conn.execute("""
                    UPDATE import_job SET
                        state=CASE WHEN retry_crops THEN state WHEN index_finished_at IS NULL
                                   THEN 'indexing' ELSE 'appearance' END,updated_at=now()
                    WHERE run_id=%s AND (state='queued' OR retry_crops) RETURNING *
                """, (item["id"],)).fetchone()
            return (item, job) if job else None

    def _run(self):
        while not self._closing.is_set():
            try:
                with self._lock:
                    if self._closing.is_set():
                        return
                    claimed = self._claim()
                    if claimed:
                        item, job = claimed
                        stop = threading.Event()
                        if job["stop_requested"]:
                            stop.set()
                        self._active = item["id"], stop
                if not claimed:
                    self._wake.wait(0.5)
                    self._wake.clear()
                    continue
                self._perform(item, job, stop)
            except Exception:
                log.exception("Appearance Mini worker operation failed")
                self._closing.wait(0.5)
            finally:
                with self._lock:
                    self._active = None

    def _perform(self, item, job, stop):
        try:
            if item["kind"] == "search":
                self.on_demand.process(job, stop)
            else:
                self.library.process(job, stop)
        except IngestionCancelled:
            self._write_outcome(item, job, "interrupted" if self._closing.is_set() else "stopped", None)
        except Exception as exc:
            log.exception("Appearance Mini job %s failed", item["id"])
            public = str(exc) if isinstance(exc, CoreError) else "Appearance processing failed. Check backend logs."
            self._write_outcome(item, job, "failed", public)

    def _write_outcome(self, item, job, outcome, error):
        with self.db.connect() as conn, conn.transaction():
            if item["kind"] == "search":
                conn.execute("""
                    UPDATE on_demand_jobs SET state=%s,error=%s,updated_at=now(),revision=revision+1 WHERE id=%s
                """, (outcome, error, item["id"]))
                conn.execute("""
                    UPDATE on_demand_observations SET state=%s,error=%s WHERE job_id=%s AND state='pending'
                """, ("failed" if outcome == "failed" else "cancelled", error, item["id"]))
            elif not job["retry_crops"]:
                conn.execute("""
                    UPDATE import_job SET state=%s,error=%s,updated_at=now() WHERE run_id=%s
                """, (outcome, error, item["id"]))
