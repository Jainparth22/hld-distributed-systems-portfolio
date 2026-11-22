"""Orchestrated booking saga.

    held -> [reserve] -> pending_payment -> [charge] -> charged -> [confirm] -> confirmed
                               |                          |
                           declined -> failed         cannot confirm -> refunded

Each arrow is its own short transaction, so no database lock is held during the
payment call. Every state change names the state it expects, which makes it safe
for the request, the webhook and the recovery job to race each other.
"""
import logging
import time
import uuid

from .db import Database
from .payment import GatewayUnavailable, SimulatedGateway

log = logging.getLogger("booking.saga")
TERMINAL = ("confirmed", "failed", "refunded")


class BookingError(Exception):
    def __init__(self, status_code: int, reason: str):
        super().__init__(reason)
        self.status_code, self.reason = status_code, reason


class BookingSaga:
    def __init__(self, db: Database, gateway: SimulatedGateway):
        self.db, self.gateway = db, gateway

    # ---- entry point -------------------------------------------------------
    def execute(self, user_id: str, seat_id: str, hold_id: str, key: str) -> dict:
        booking, replay = self._reserve(user_id, seat_id, hold_id, key)
        if replay:
            return {**self.get(booking), "_idempotent": True}
        try:
            charge = self.gateway.charge(booking, self.get(booking)["amount"])
        except GatewayUnavailable:
            # Do NOT release the seat: the customer may have been charged.
            log.warning("payment outcome unknown booking=%s", booking)
            return self.get(booking)
        self.apply_charge(booking, charge)
        return self.get(booking)

    # ---- step 1 -----------------------------------------------------------
    def _reserve(self, user_id, seat_id, hold_id, key) -> tuple[str, bool]:
        now = time.time()
        with self.db.transaction() as conn:
            old = conn.execute(
                "SELECT * FROM bookings WHERE user_id=? AND idempotency_key=?",
                (user_id, key)).fetchone()
            if old:
                if (old["seat_id"], old["hold_id"]) != (seat_id, hold_id):
                    raise BookingError(422, "idempotency_key_reused_for_different_request")
                if old["status"] not in TERMINAL:
                    raise BookingError(409, "request_already_in_progress")
                return old["booking_id"], True
            moved = conn.execute(
                "UPDATE seats SET status='paying', version=version+1 WHERE seat_id=? AND "
                "hold_id=? AND hold_user=? AND status='held' AND hold_expires > ?",
                (seat_id, hold_id, user_id, now)).rowcount
            if not moved:
                raise BookingError(409, "hold_missing_expired_or_not_yours")
            seat = conn.execute("SELECT * FROM seats WHERE seat_id=?", (seat_id,)).fetchone()
            booking_id = f"bk_{uuid.uuid4().hex[:12]}"
            conn.execute(
                "INSERT INTO bookings (booking_id, user_id, idempotency_key, seat_id, hold_id,"
                " amount, status, locking_used, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'pending_payment', ?, ?, ?)",
                (booking_id, user_id, key, seat_id, hold_id, seat["price"],
                 seat["hold_mode"], now, now))
            self._step(conn, booking_id, "reserve_seat", True)
        return booking_id, False

    # ---- steps 2 and 3 ------------------------------------------------------
    def apply_charge(self, booking_id: str, charge: dict) -> None:
        if charge["status"] != "succeeded":
            self.fail(booking_id, "payment_failed")
            return
        with self.db.transaction() as conn:
            moved = conn.execute(
                "UPDATE bookings SET status='charged', charge_id=?, updated_at=? "
                "WHERE booking_id=? AND status='pending_payment'",
                (charge["charge_id"], time.time(), booking_id)).rowcount
            if moved:
                self._step(conn, booking_id, "charge_payment", True, charge["charge_id"])
        current = self.get(booking_id)
        if current["status"] == "charged":
            self.confirm(booking_id)
        elif current["status"] == "failed":
            # Money arrived after we had already given up: give it back.
            self.refund(booking_id, "charged_after_failure")

    def confirm(self, booking_id: str) -> None:
        try:
            with self.db.transaction() as conn:
                row = conn.execute("SELECT * FROM bookings WHERE booking_id=? AND "
                                   "status='charged'", (booking_id,)).fetchone()
                if not row:
                    return
                seated = conn.execute(
                    "UPDATE seats SET status='booked', version=version+1, hold_expires=NULL "
                    "WHERE seat_id=? AND hold_id=? AND status='paying'",
                    (row["seat_id"], row["hold_id"])).rowcount
                if not seated:
                    raise BookingError(409, "seat_no_longer_reserved")
                conn.execute("UPDATE bookings SET status='confirmed', updated_at=? "
                             "WHERE booking_id=?", (time.time(), booking_id))
                self._step(conn, booking_id, "confirm_booking", True)
        except BookingError as exc:
            self.refund(booking_id, exc.reason)

    # ---- compensations ------------------------------------------------------
    def fail(self, booking_id: str, reason: str) -> None:
        with self.db.transaction() as conn:
            moved = conn.execute(
                "UPDATE bookings SET status='failed', failure_reason=?, updated_at=? "
                "WHERE booking_id=? AND status='pending_payment'",
                (reason, time.time(), booking_id)).rowcount
            if moved:
                self._step(conn, booking_id, "charge_payment", False, reason)
                self._release_seat(conn, booking_id)

    def refund(self, booking_id: str, reason: str) -> None:
        self.gateway.refund(booking_id)  # idempotent, so safe to repeat after a crash
        with self.db.transaction() as conn:
            moved = conn.execute(
                "UPDATE bookings SET status='refunded', failure_reason=?, updated_at=? "
                "WHERE booking_id=? AND status IN ('charged', 'failed')",
                (reason, time.time(), booking_id)).rowcount
            if moved:
                self._step(conn, booking_id, "refund_payment", True, reason)
                self._release_seat(conn, booking_id)

    def _release_seat(self, conn, booking_id: str) -> None:
        row = conn.execute("SELECT seat_id, hold_id FROM bookings WHERE booking_id=?",
                           (booking_id,)).fetchone()
        released = conn.execute(
            "UPDATE seats SET status='available', version=version+1, hold_id=NULL, "
            "hold_user=NULL, hold_expires=NULL WHERE seat_id=? AND hold_id=? AND status='paying'",
            (row["seat_id"], row["hold_id"])).rowcount
        if released:
            self._step(conn, booking_id, "release_seat", True)

    # ---- recovery -----------------------------------------------------------
    def recover(self, older_than: float) -> int:
        """Finish bookings left half done by a crash or an unknown payment result."""
        stuck = self.db.query(
            "SELECT booking_id, status FROM bookings WHERE status IN "
            "('pending_payment', 'charged') AND updated_at <= ?", (time.time() - older_than,))
        for row in stuck:
            booking_id = row["booking_id"]
            if row["status"] == "charged":
                self.confirm(booking_id)
            else:
                charge = self.gateway.lookup(booking_id)
                if charge is None:
                    self.fail(booking_id, "abandoned_before_charge")
                else:
                    self.apply_charge(booking_id, charge)
            log.info("recovered booking=%s now=%s", booking_id, self.get(booking_id)["status"])
        return len(stuck)

    # ---- reads ----------------------------------------------------------------
    @staticmethod
    def _step(conn, booking_id, step, success, detail=None) -> None:
        conn.execute("INSERT INTO saga_steps (booking_id, step, success, detail, created_at) "
                     "VALUES (?, ?, ?, ?, ?)", (booking_id, step, int(success), detail, time.time()))

    def get(self, booking_id: str) -> dict | None:
        rows = self.db.query("SELECT * FROM bookings WHERE booking_id=?", (booking_id,))
        if not rows:
            return None
        booking = rows[0]
        del booking["hold_id"]
        steps = self.db.query("SELECT step, success, detail FROM saga_steps "
                              "WHERE booking_id=? ORDER BY id", (booking_id,))
        for s in steps:
            s["success"] = bool(s["success"])
            s["reason"] = s.pop("detail")
        compensations = [{"release_seat": "seat_released", "refund_payment": "payment_refunded"}
                         [s["step"]] for s in steps
                         if s["step"] in ("release_seat", "refund_payment")]
        booking["saga_log"] = {"booking_id": booking_id, "status": booking["status"],
                               "steps": steps, "compensations": compensations}
        return booking
