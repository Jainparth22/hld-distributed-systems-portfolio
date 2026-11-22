"""SIMULATED payment gateway. No money moves and no real provider is contacted.

It behaves like a provider in the ways the saga depends on: charges are
idempotent by reference, can be declined, can be looked up, and can be refunded.
"""
import random
import uuid

from .db import Database


class GatewayUnavailable(Exception):
    """The outcome of the call is unknown: the charge may or may not exist."""


class SimulatedGateway:
    def __init__(self, db: Database, failure_rate: float):
        self.db = db
        self.failure_rate = failure_rate

    def charge(self, reference: str, amount: int) -> dict:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM gateway_charges WHERE reference=?", (reference,)).fetchone()
            if row:
                return dict(row)
            status = "declined" if random.random() < self.failure_rate else "succeeded"
            charge = {"reference": reference, "charge_id": f"ch_{uuid.uuid4().hex[:12]}",
                      "amount": amount, "status": status}
            conn.execute("INSERT INTO gateway_charges VALUES (:reference, :charge_id, "
                         ":amount, :status)", charge)
            return charge

    def lookup(self, reference: str) -> dict | None:
        rows = self.db.query("SELECT * FROM gateway_charges WHERE reference=?", (reference,))
        return rows[0] if rows else None

    def refund(self, reference: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("UPDATE gateway_charges SET status='refunded' "
                         "WHERE reference=? AND status='succeeded'", (reference,))
