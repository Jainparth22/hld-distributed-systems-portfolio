"""SQLite is the only source of truth for seats, bookings and payments."""
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    event_id   TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    date       TEXT NOT NULL,
    base_price INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS seats (
    seat_id      TEXT PRIMARY KEY,
    event_id     TEXT NOT NULL REFERENCES events(event_id),
    row_label    TEXT NOT NULL,
    num          INTEGER NOT NULL,
    price        INTEGER NOT NULL,
    status       TEXT NOT NULL DEFAULT 'available'
                 CHECK (status IN ('available', 'held', 'paying', 'booked')),
    version      INTEGER NOT NULL DEFAULT 0,
    hold_id      TEXT,
    hold_user    TEXT,
    hold_expires REAL,
    hold_mode    TEXT
);
CREATE INDEX IF NOT EXISTS idx_seats_event ON seats(event_id);
CREATE INDEX IF NOT EXISTS idx_seats_expiry ON seats(status, hold_expires);
CREATE TABLE IF NOT EXISTS bookings (
    booking_id      TEXT PRIMARY KEY,
    user_id         TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    seat_id         TEXT NOT NULL REFERENCES seats(seat_id),
    hold_id         TEXT NOT NULL,
    amount          INTEGER NOT NULL,
    status          TEXT NOT NULL
                    CHECK (status IN ('pending_payment', 'charged', 'confirmed',
                                      'failed', 'refunded')),
    charge_id       TEXT,
    failure_reason  TEXT,
    locking_used    TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    UNIQUE (user_id, idempotency_key)
);
-- Last line of defence: the database refuses a second live booking for a seat.
CREATE UNIQUE INDEX IF NOT EXISTS one_live_booking_per_seat ON bookings(seat_id)
    WHERE status IN ('pending_payment', 'charged', 'confirmed');
CREATE TABLE IF NOT EXISTS saga_steps (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id TEXT NOT NULL REFERENCES bookings(booking_id),
    step       TEXT NOT NULL,
    success    INTEGER NOT NULL,
    detail     TEXT,
    created_at REAL NOT NULL
);
-- Stands in for the payment provider's own records.
CREATE TABLE IF NOT EXISTS gateway_charges (
    reference TEXT PRIMARY KEY,
    charge_id TEXT NOT NULL,
    amount    INTEGER NOT NULL,
    status    TEXT NOT NULL CHECK (status IN ('succeeded', 'declined', 'refunded'))
);
CREATE TABLE IF NOT EXISTS webhook_events (
    event_key   TEXT PRIMARY KEY,
    received_at REAL NOT NULL,
    raw_payload TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: str):
        self.path = path

    def connect(self) -> sqlite3.Connection:
        # isolation_level=None: transactions are started explicitly below.
        conn = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def transaction(self):
        """BEGIN IMMEDIATE takes SQLite's single write lock before any read."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        conn = self.connect()
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def init(self) -> None:
        conn = self.connect()
        try:
            conn.execute("PRAGMA journal_mode = WAL")  # readers do not block the writer
            conn.executescript(SCHEMA)
        finally:
            conn.close()
        self._seed()

    def _seed(self) -> None:
        demo = [("evt_001", "System Design Summit 2027", "2027-12-15", 1500),
                ("evt_002", "Backend Engineering Conf", "2027-11-20", 999)]
        with self.transaction() as conn:
            for event_id, name, date, price in demo:
                conn.execute("INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?)",
                             (event_id, name, date, price))
                for offset, row in enumerate("ABC"):
                    for num in range(1, 6):
                        conn.execute(
                            "INSERT OR IGNORE INTO seats "
                            "(seat_id, event_id, row_label, num, price) VALUES (?, ?, ?, ?, ?)",
                            (f"{event_id}_{row}{num}", event_id, row, num, price + offset * 50))
