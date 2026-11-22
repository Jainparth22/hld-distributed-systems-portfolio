"""Seat holds, with optimistic and pessimistic strategies over the same rows."""
import sqlite3
import threading
import time
import uuid

from .db import Database

# A seat can be taken if it is free, or its hold has lapsed but not been swept yet.
CLAIMABLE = "(status = 'available' OR (status = 'held' AND hold_expires <= ?))"


class HoldRejected(Exception):
    def __init__(self, reason: str, **extra):
        super().__init__(reason)
        self.detail = {"success": False, "reason": reason, **extra}


class Inventory:
    def __init__(self, db: Database):
        self.db = db
        self.occ_conflicts = 0  # per-process counter, for the dashboard only
        self._counter_lock = threading.Lock()

    def hold(self, seat_id: str, user_id: str, ttl: int, locking: str,
             expected_version: int | None) -> dict:
        hold_id = uuid.uuid4().hex
        try:
            if locking == "optimistic":
                version = self._hold_optimistic(seat_id, user_id, hold_id, ttl, expected_version)
            else:
                version = self._hold_pessimistic(seat_id, user_id, hold_id, ttl)
        except sqlite3.OperationalError as exc:
            # Another writer held the database past the busy timeout (either mode).
            if "locked" in str(exc):
                raise HoldRejected("lock_timeout") from exc
            raise
        return {"hold_id": hold_id, "version": version}

    def _hold_optimistic(self, seat_id, user_id, hold_id, ttl, expected_version) -> int:
        """Compare-and-swap: one UPDATE that only matches the version the client saw."""
        now = time.time()
        with self.db.transaction() as conn:
            changed = conn.execute(
                "UPDATE seats SET status='held', version=version+1, hold_id=?, hold_user=?, "
                "hold_expires=?, hold_mode='optimistic' "
                f"WHERE seat_id=? AND version=? AND {CLAIMABLE}",
                (hold_id, user_id, now + ttl, seat_id, expected_version, now)).rowcount
            if changed:
                return expected_version + 1
            seat = self._seat(conn, seat_id)
        if seat["version"] != expected_version:
            with self._counter_lock:
                self.occ_conflicts += 1
            raise HoldRejected("version_conflict", current_version=seat["version"],
                               expected_version=expected_version)
        raise HoldRejected(f"seat_{seat['status']}")

    def _hold_pessimistic(self, seat_id, user_id, hold_id, ttl) -> int:
        """Lock first, then read, then write.

        SQLite has no row locks, so BEGIN IMMEDIATE locks all writes. PostgreSQL
        would use SELECT ... FOR UPDATE on the single row.
        """
        with self.db.transaction() as conn:
            seat = self._seat(conn, seat_id)
            now = time.time()
            lapsed = seat["status"] == "held" and seat["hold_expires"] <= now
            if seat["status"] != "available" and not lapsed:
                raise HoldRejected(f"seat_{seat['status']}")
            conn.execute(
                "UPDATE seats SET status='held', version=version+1, hold_id=?, hold_user=?, "
                "hold_expires=?, hold_mode='pessimistic' WHERE seat_id=?",
                (hold_id, user_id, now + ttl, seat_id))
            return seat["version"] + 1

    @staticmethod
    def _seat(conn, seat_id: str):
        seat = conn.execute("SELECT * FROM seats WHERE seat_id=?", (seat_id,)).fetchone()
        if seat is None:
            raise HoldRejected("seat_not_found")
        return seat

    def release(self, seat_id: str, hold_id: str, user_id: str) -> bool:
        with self.db.transaction() as conn:
            return conn.execute(
                "UPDATE seats SET status='available', version=version+1, hold_id=NULL, "
                "hold_user=NULL, hold_expires=NULL "
                "WHERE seat_id=? AND hold_id=? AND hold_user=? AND status='held'",
                (seat_id, hold_id, user_id)).rowcount == 1

    def expire_holds(self) -> int:
        with self.db.transaction() as conn:
            return conn.execute(
                "UPDATE seats SET status='available', version=version+1, hold_id=NULL, "
                "hold_user=NULL, hold_expires=NULL "
                "WHERE status='held' AND hold_expires <= ?", (time.time(),)).rowcount

    def seats(self, event_id: str) -> list[dict]:
        now = time.time()
        result = []
        for s in self.db.query(
                "SELECT * FROM seats WHERE event_id=? ORDER BY row_label, num", (event_id,)):
            status, expires = s["status"], s["hold_expires"]
            if status == "held" and expires <= now:
                status, expires = "available", None
            # hold_id is a secret of the holder, so it is never listed here.
            result.append({
                "seat_id": s["seat_id"], "event_id": s["event_id"], "row": s["row_label"],
                "num": s["num"], "price": s["price"],
                "status": "held" if status == "paying" else status,
                "version": s["version"],
                "hold_expires_in": round(expires - now, 1) if status == "held" else None,
            })
        return result
