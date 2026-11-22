"""HTTP layer. Endpoints are plain `def`, so FastAPI runs them in a thread pool."""
import asyncio
import hashlib
import hmac
import json
import logging
import sqlite3
import time
from contextlib import asynccontextmanager
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import Settings
from .db import Database
from .inventory import HoldRejected, Inventory
from .payment import SimulatedGateway
from .saga import BookingError, BookingSaga

log = logging.getLogger("booking.api")


class HoldReq(BaseModel):
    seat_id: str
    user_id: str = Field(min_length=1, max_length=64)
    ttl_seconds: int = Field(300, ge=1, le=900)
    locking: Literal["optimistic", "pessimistic"] = "optimistic"
    expected_version: Optional[int] = None


class ConfirmReq(BaseModel):
    hold_id: str
    seat_id: str
    user_id: str = Field(min_length=1, max_length=64)
    idempotency_key: str = Field(min_length=8, max_length=128)


class WebhookPayload(BaseModel):
    event_type: Literal["payment.succeeded", "payment.failed"]
    payment_id: str
    booking_id: str
    amount: int


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    db = Database(settings.db_path)
    inventory = Inventory(db)
    gateway = SimulatedGateway(db, settings.payment_failure_rate)
    saga = BookingSaga(db, gateway)

    async def sweep():
        while True:
            try:
                await asyncio.to_thread(inventory.expire_holds)
                await asyncio.to_thread(saga.recover, settings.recovery_after_seconds)
            except Exception:
                log.exception("background sweep failed")
            await asyncio.sleep(settings.sweep_interval_seconds)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        db.init()
        task = asyncio.create_task(sweep())
        yield
        task.cancel()

    app = FastAPI(title="Ticket Booking System", version="3.0.0", lifespan=lifespan)
    app.state.db, app.state.inventory = db, inventory
    app.state.gateway, app.state.saga = gateway, saga

    @app.exception_handler(BookingError)
    def booking_error(_: Request, exc: BookingError):
        body = {"status": "failed", "reason": exc.reason}
        return JSONResponse({**body, "detail": body}, status_code=exc.status_code)

    @app.exception_handler(sqlite3.OperationalError)
    def database_busy(_: Request, exc: sqlite3.OperationalError):
        log.error("database error: %s", exc)
        return JSONResponse({"detail": "database unavailable, retry"}, status_code=503)

    @app.get("/api/events")
    def list_events():
        result = []
        for event in db.query("SELECT * FROM events ORDER BY event_id"):
            statuses = [s["status"] for s in inventory.seats(event["event_id"])]
            result.append({**event, "total": len(statuses),
                           **{k: statuses.count(k) for k in ("available", "held", "booked")}})
        return result

    @app.get("/api/events/{event_id}/seats")
    def get_seats(event_id: str):
        seats = inventory.seats(event_id)
        if not seats:
            raise HTTPException(404, "Event not found")
        return seats

    @app.post("/api/hold")
    def hold_seat(req: HoldReq):
        if req.locking == "optimistic" and req.expected_version is None:
            raise HTTPException(422, "expected_version is required for optimistic locking")
        try:
            held = inventory.hold(req.seat_id, req.user_id, req.ttl_seconds,
                                  req.locking, req.expected_version)
        except HoldRejected as exc:
            code = {"seat_not_found": 404, "lock_timeout": 503}.get(exc.detail["reason"], 409)
            raise HTTPException(code, detail=exc.detail)
        return {"hold_id": held["hold_id"], "seat_id": req.seat_id, "user_id": req.user_id,
                "expires_in": req.ttl_seconds, "locking": req.locking,
                "occ_version": held["version"],
                "next_step": "POST /api/confirm with this hold_id and an idempotency_key"}

    @app.post("/api/confirm")
    def confirm_booking(req: ConfirmReq):
        result = saga.execute(req.user_id, req.seat_id, req.hold_id, req.idempotency_key)
        if result["status"] == "confirmed":
            return result
        if result["status"] in ("failed", "refunded"):
            raise HTTPException(402, detail={
                "status": "failed", "reason": result["failure_reason"],
                "saga_log": result["saga_log"]})
        return JSONResponse(result, status_code=202)  # outcome not known yet

    @app.delete("/api/hold/{hold_id}")
    def cancel_hold(hold_id: str, seat_id: str, user_id: str):
        if not inventory.release(seat_id, hold_id, user_id):
            raise HTTPException(404, "Hold not found, expired or not yours")
        return {"released": True, "seat_id": seat_id}

    @app.get("/api/bookings/{booking_id}")
    def get_booking(booking_id: str):
        booking = saga.get(booking_id)
        if not booking:
            raise HTTPException(404, "Booking not found")
        return booking

    @app.get("/api/bookings")
    def list_bookings():
        # Demo listing. A real system would show a user only their own bookings.
        rows = db.query("SELECT booking_id, user_id, seat_id, amount, status, charge_id, "
                        "locking_used FROM bookings ORDER BY created_at DESC LIMIT 50")
        charged = db.query("SELECT COALESCE(SUM(amount), 0) AS total FROM gateway_charges "
                           "WHERE status='succeeded'")[0]["total"]
        attempts = db.query("SELECT COUNT(*) AS n FROM gateway_charges")[0]["n"]
        return {"bookings": [r for r in rows if r["status"] == "confirmed"], "all": rows,
                "occ_conflicts": inventory.occ_conflicts,
                "payment_stats": {"total_charged": charged, "total_attempts": attempts,
                                  "failure_rate": gateway.failure_rate, "simulated": True}}

    @app.post("/api/webhooks/payment")
    async def payment_webhook(request: Request):
        if not settings.webhook_secret:
            raise HTTPException(503, "Webhook disabled: WEBHOOK_SECRET is not set")
        raw = await request.body()
        expected = hmac.new(settings.webhook_secret.encode(), raw, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected.encode(),
                                   request.headers.get("x-webhook-signature", "").encode()):
            raise HTTPException(401, "Invalid signature")
        try:
            payload = WebhookPayload.model_validate_json(raw)
        except ValueError:
            raise HTTPException(422, "Invalid payload")
        return await asyncio.to_thread(handle_webhook, payload, raw.decode())

    def handle_webhook(payload: WebhookPayload, raw: str) -> dict:
        booking = saga.get(payload.booking_id)
        if not booking:
            raise HTTPException(404, "Booking not found")
        if payload.amount != booking["amount"]:
            raise HTTPException(400, "Amount does not match the booking")
        # The handlers below are idempotent, so the event is recorded AFTER they
        # succeed. A crash in between means the provider's retry is processed again.
        event_key = f"{payload.event_type}:{payload.payment_id}"
        if db.query("SELECT 1 FROM webhook_events WHERE event_key=?", (event_key,)):
            return {"received": True, "action": "duplicate_ignored"}
        if payload.event_type == "payment.succeeded":
            saga.apply_charge(payload.booking_id,
                              {"status": "succeeded", "charge_id": payload.payment_id})
        else:
            saga.fail(payload.booking_id, "payment_failed")
        with db.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO webhook_events VALUES (?, ?, ?)",
                         (event_key, time.time(), raw))
        return {"received": True, "action": "processed", "booking_id": payload.booking_id,
                "status": saga.get(payload.booking_id)["status"]}

    @app.get("/api/health")
    def health():
        return {"status": "ok", "project": "Ticket Booking"}

    @app.get("/api/ready")
    def ready():
        try:
            db.query("SELECT 1 FROM seats LIMIT 1")
        except Exception:
            raise HTTPException(503, "database unavailable")
        return {"status": "ready"}

    app.mount("/", StaticFiles(directory="static", html=True), name="static")
    return app
