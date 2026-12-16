import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterator, Optional

PENDING = "pending"
PROCESSING = "processing"
DONE = "done"
FAILED = "failed"

STATUSES = (PENDING, PROCESSING, DONE, FAILED)

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id  TEXT    NOT NULL,
    amount       INTEGER NOT NULL,
    currency     TEXT    NOT NULL DEFAULT 'usd',
    description  TEXT,
    status       TEXT    NOT NULL DEFAULT 'pending',
    attempts     INTEGER NOT NULL DEFAULT 0,
    charge_id    TEXT,
    last_error   TEXT,
    declined     INTEGER,
    created_at   TEXT    NOT NULL,
    updated_at   TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status, id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class Job:
    id: int
    customer_id: str
    amount: int
    currency: str
    description: Optional[str]
    status: str
    attempts: int
    charge_id: Optional[str]
    last_error: Optional[str]
    declined: Optional[bool]  # was the last failure a decline? None if unknown or done
    created_at: str
    updated_at: str


class JobQueue:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._conn = sqlite3.connect(path, isolation_level=None, timeout=10)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self._add_declined_column()

    def close(self) -> None:
        self._conn.close()

    def _add_declined_column(self) -> None:
        """Upgrade a database created before the declined column existed."""
        with self._tx() as conn:
            columns = [row["name"] for row in conn.execute("PRAGMA table_info(jobs)")]
            if "declined" not in columns:
                conn.execute("ALTER TABLE jobs ADD COLUMN declined INTEGER")

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
        except Exception:
            self._conn.execute("ROLLBACK")
            raise
        else:
            self._conn.execute("COMMIT")

    def enqueue(self, customer_id: str, amount: int, currency: str = "usd",
                description: Optional[str] = None) -> int:
        now = _now()
        cur = self._conn.execute(
            "INSERT INTO jobs (customer_id, amount, currency, description, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (customer_id, amount, currency, description, PENDING, now, now),
        )
        return cur.lastrowid

    def claim_next(self) -> Optional[Job]:
        """Pick the oldest pending job and mark it as processing."""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT id FROM jobs WHERE status = ? ORDER BY id LIMIT 1", (PENDING,)
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE jobs SET status = ?, attempts = attempts + 1, updated_at = ? WHERE id = ?",
                (PROCESSING, _now(), row["id"]),
            )
        return self.get(row["id"])

    def mark_done(self, job_id: int, charge_id: str) -> None:
        self._conn.execute(
            "UPDATE jobs SET status = ?, charge_id = ?, last_error = NULL, declined = NULL, updated_at = ? WHERE id = ?",
            (DONE, charge_id, _now(), job_id),
        )

    def mark_failed(self, job_id: int, error: str, declined: Optional[bool] = None) -> None:
        self._conn.execute(
            "UPDATE jobs SET status = ?, last_error = ?, declined = ?, updated_at = ? WHERE id = ?",
            (FAILED, error[:500], declined, _now(), job_id),
        )

    def requeue_failed(self, job_id: Optional[int] = None) -> int:
        """Move failed jobs back to pending and return how many moved.

        Skips declined jobs, and jobs where it is unknown if the card was declined.
        """
        sql = "UPDATE jobs SET status = ?, updated_at = ? WHERE status = ? AND declined = 0"
        params = [PENDING, _now(), FAILED]
        if job_id is not None:
            sql += " AND id = ?"
            params.append(job_id)
        return self._conn.execute(sql, params).rowcount

    def count_skipped(self) -> tuple[int, int]:
        """Failed jobs that cannot be requeued, as (declined, unknown)."""
        row = self._conn.execute(
            "SELECT COUNT(CASE WHEN declined = 1 THEN 1 END) AS declined, "
            "COUNT(CASE WHEN declined IS NULL THEN 1 END) AS unknown "
            "FROM jobs WHERE status = ?", (FAILED,)
        ).fetchone()
        return row["declined"], row["unknown"]

    def get(self, job_id: int) -> Optional[Job]:
        row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        job = Job(**dict(row))
        job.declined = None if job.declined is None else bool(job.declined)
        return job

    def count_by_status(self) -> dict:
        counts = {s: 0 for s in STATUSES}
        for row in self._conn.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"):
            counts[row["status"]] = row["n"]
        return counts

    def clear(self) -> None:
        self._conn.execute("DELETE FROM jobs")
        self._conn.execute("DELETE FROM sqlite_sequence WHERE name = 'jobs'")
