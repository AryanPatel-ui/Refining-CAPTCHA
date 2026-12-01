"""Local operational and opt-in evaluation storage for the academic demo."""
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from time import time

DB_PATH = Path(__file__).resolve().parent / "private-data" / "demo.sqlite3"
VISIT_TTL = 30 * 60
EVALUATION_TTL = 30 * 24 * 3600
NOTICE_VERSION = "2"


@contextmanager
def transaction():
    with closing(sqlite3.connect(DB_PATH, timeout=15)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("PRAGMA foreign_keys=ON")
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn


def initialize():
    DB_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(DB_PATH, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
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
        conn.execute("""CREATE TABLE IF NOT EXISTS bookings (
            visit_id TEXT PRIMARY KEY REFERENCES visits(id) ON DELETE CASCADE,
            slot TEXT NOT NULL, confirmation TEXT NOT NULL UNIQUE
        )""")
        if "lookup_count" not in {r["name"] for r in conn.execute("PRAGMA table_info(visits)")}:
            conn.execute("ALTER TABLE visits ADD COLUMN lookup_count INTEGER NOT NULL DEFAULT 0")
        if "verification_seconds" not in {r["name"] for r in conn.execute("PRAGMA table_info(evaluation_records)")}:
            conn.execute("ALTER TABLE evaluation_records ADD COLUMN verification_seconds REAL")


def purge():
    now = time()
    with transaction() as conn:
        conn.execute("DELETE FROM visits WHERE started <= ?", (now - VISIT_TTL,))
        conn.execute("DELETE FROM evaluation_records WHERE consented_at <= ?", (now - EVALUATION_TTL,))
