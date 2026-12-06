"""Local operational and opt-in evaluation storage for the academic demo."""
import logging
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from time import time

from logger import log_event

DB_PATH = Path(__file__).resolve().parent / "private-data" / "demo.sqlite3"
VISIT_TTL = 30 * 60
EVALUATION_TTL = 30 * 24 * 3600
NOTICE_VERSION = "3"


@contextmanager
def transaction():
    with closing(sqlite3.connect(DB_PATH, timeout=15)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
        except sqlite3.Error as exc:
            log_event("db.transaction_error", "SQLite transaction failed", level=logging.ERROR, error_type=type(exc).__name__)
            raise


def initialize():
    DB_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(DB_PATH, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    migrations = []
    with transaction() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS visits (
            id TEXT PRIMARY KEY, cookie_hash TEXT NOT NULL, started REAL NOT NULL,
            result TEXT, answer TEXT, challenge_expires REAL NOT NULL DEFAULT 0,
            evaluation_id TEXT UNIQUE
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS evaluation_records (
            id TEXT PRIMARY KEY, consented_at REAL NOT NULL, notice_version TEXT NOT NULL,
            measurements TEXT NOT NULL, model_version TEXT, score REAL, threshold REAL,
            decision TEXT NOT NULL, verification_outcome TEXT NOT NULL,
            independent_label INTEGER CHECK(independent_label IN (0, 1))
        )""")

        # Older local databases already contain visits and consent records.
        if "action" not in {r["name"] for r in conn.execute("PRAGMA table_info(visits)")}:
            conn.execute("ALTER TABLE visits ADD COLUMN action TEXT NOT NULL DEFAULT 'enquiry'")
            migrations.append("visits.action")
        conn.execute("""CREATE TABLE IF NOT EXISTS bookings (
            visit_id TEXT PRIMARY KEY REFERENCES visits(id) ON DELETE CASCADE,
            slot TEXT NOT NULL, confirmation TEXT NOT NULL UNIQUE
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS rate_limits (
            key TEXT NOT NULL, window INTEGER NOT NULL, count INTEGER NOT NULL,
            PRIMARY KEY (key, window)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS verified_tokens (
            token_hash TEXT PRIMARY KEY, used_at REAL NOT NULL
        )""")
        if "lookup_count" not in {r["name"] for r in conn.execute("PRAGMA table_info(visits)")}:
            conn.execute("ALTER TABLE visits ADD COLUMN lookup_count INTEGER NOT NULL DEFAULT 0")
            migrations.append("visits.lookup_count")
        visit_columns = {r["name"] for r in conn.execute("PRAGMA table_info(visits)")}
        for name, definition in (
            ("moves_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("last_event_time", "REAL"),
            ("first_event_time", "REAL"),
            ("click_count", "INTEGER NOT NULL DEFAULT 0"),
            ("left_clicks", "INTEGER NOT NULL DEFAULT 0"),
            ("right_clicks", "INTEGER NOT NULL DEFAULT 0"),
            ("middle_clicks", "INTEGER NOT NULL DEFAULT 0"),
            ("requests_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("touch_seen", "INTEGER NOT NULL DEFAULT 0"),
            ("keydown_seen", "INTEGER NOT NULL DEFAULT 0"),
            ("scroll_count", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in visit_columns:
                conn.execute(f"ALTER TABLE visits ADD COLUMN {name} {definition}")
                migrations.append(f"visits.{name}")
        conn.execute("""CREATE TABLE IF NOT EXISTS trace_hashes (
            trace_hash TEXT PRIMARY KEY, created_at REAL NOT NULL
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS trace_hashes_created_at ON trace_hashes(created_at)")
        conn.execute("""CREATE TABLE IF NOT EXISTS rate_events (
            id INTEGER PRIMARY KEY, key TEXT NOT NULL, ts REAL NOT NULL
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS rate_events_key_ts ON rate_events(key, ts)")
        conn.execute("CREATE INDEX IF NOT EXISTS rate_events_ts ON rate_events(ts)")
        if "verification_seconds" not in {r["name"] for r in conn.execute("PRAGMA table_info(evaluation_records)")}:
            conn.execute("ALTER TABLE evaluation_records ADD COLUMN verification_seconds REAL")
            migrations.append("evaluation_records.verification_seconds")
    log_event("db.initialized", "Database initialized", db_name=DB_PATH.name, migrations=migrations)


def record_visit_request(visit_id: str, entry: tuple) -> None:
    """Append a completed visit-owned request without overwriting telemetry state."""
    with transaction() as conn:
        row = conn.execute("SELECT requests_json FROM visits WHERE id=?", (visit_id,)).fetchone()
        if row is not None:
            requests = json.loads(row["requests_json"])
            requests.append(entry)
            conn.execute("UPDATE visits SET requests_json=? WHERE id=?",
                         (json.dumps(requests, separators=(",", ":")), visit_id))


def purge():
    now = time()
    with transaction() as conn:
        visits_deleted = conn.execute("DELETE FROM visits WHERE started <= ?", (now - VISIT_TTL,)).rowcount
        evaluations_deleted = conn.execute(
            "DELETE FROM evaluation_records WHERE consented_at <= ?", (now - EVALUATION_TTL,)
        ).rowcount
        conn.execute("DELETE FROM rate_limits WHERE window < ?", (int(now - VISIT_TTL),))
        conn.execute("DELETE FROM rate_events WHERE ts <= ?", (now - VISIT_TTL,))
        conn.execute("DELETE FROM trace_hashes WHERE created_at <= ?", (now - VISIT_TTL,))
        conn.execute("DELETE FROM verified_tokens WHERE used_at < ?", (now - 600,))
    if visits_deleted or evaluations_deleted:
        log_event(
            "db.purge",
            "Purged expired database records",
            visits_deleted=visits_deleted,
            evaluations_deleted=evaluations_deleted,
        )


def consume_limit(key: str, maximum: int, now: float, period: int = 60) -> bool:
    """Atomically enforce a sliding window shared by all workers."""
    with transaction() as conn:
        count = conn.execute("SELECT COUNT(*) FROM rate_events WHERE key=? AND ts>?",
                             (key, now - period)).fetchone()[0]
        if count >= maximum:
            return False
        conn.execute("INSERT INTO rate_events(key, ts) VALUES (?, ?)", (key, now))
    return True


def use_verified_token(token_hash: str, now: float) -> bool:
    """Reject a token already used for another visit, including concurrent reuse."""
    with transaction() as conn:
        inserted = conn.execute("""INSERT INTO verified_tokens(token_hash, used_at) VALUES (?, ?)
            ON CONFLICT(token_hash) DO NOTHING""", (token_hash, now))
    return inserted.rowcount == 1
