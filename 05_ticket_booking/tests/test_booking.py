import hashlib
import hmac
import json
import multiprocessing
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.db import Database
from app.inventory import HoldRejected, Inventory
from app.payment import GatewayUnavailable

SEAT = "evt_001_A1"
SECRET = "test-webhook-secret"


@pytest.fixture
def app(tmp_path):
    return create_app(Settings(db_path=str(tmp_path / "t.db"), webhook_secret=SECRET,
                               payment_failure_rate=0.0, recovery_after_seconds=60,
                               sweep_interval_seconds=60))


@pytest.fixture
def client(app):
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def seat(client, seat_id=SEAT):
    return next(s for s in client.get("/api/events/evt_001/seats").json()
                if s["seat_id"] == seat_id)


def hold(client, user="alice", seat_id=SEAT, **kw):
    kw.setdefault("expected_version", seat(client, seat_id)["version"])
    return client.post("/api/hold", json={"seat_id": seat_id, "user_id": user, **kw})


def confirm(client, hold_id, user="alice", key="key-00000001", seat_id=SEAT):
    return client.post("/api/confirm", json={"hold_id": hold_id, "seat_id": seat_id,
                                             "user_id": user, "idempotency_key": key})


# ---- happy path and persistence ---------------------------------------------
def test_booking_is_confirmed_and_persisted(app, client):
    res = confirm(client, hold(client).json()["hold_id"])
    assert res.status_code == 200
    assert [s["step"] for s in res.json()["saga_log"]["steps"]] == [
        "reserve_seat", "charge_payment", "confirm_booking"]
    assert seat(client)["status"] == "booked"
    stored = Database(app.state.db.path).query("SELECT status FROM bookings")
    assert stored == [{"status": "confirmed"}]


def test_state_survives_restart(app, client):
    confirm(client, hold(client).json()["hold_id"])
    again = create_app(Settings(db_path=app.state.db.path))
    with TestClient(again) as c:
        assert seat(c)["status"] == "booked"
        assert len(c.get("/api/bookings").json()["bookings"]) == 1


def test_seat_is_not_booked_while_payment_is_running(app, client):
    seen = []
    real = app.state.gateway.charge

    def spy(*args):
        seen.append(app.state.db.query("SELECT status FROM seats WHERE seat_id=?", (SEAT,)))
        return real(*args)

    app.state.gateway.charge = spy
    confirm(client, hold(client).json()["hold_id"])
    assert seen == [[{"status": "paying"}]]


# ---- holds ----------------------------------------------------------------
def test_stale_version_is_rejected(client):
    version = seat(client)["version"]
    assert hold(client, expected_version=version).status_code == 200
    res = hold(client, user="bob", expected_version=version)
    assert res.status_code == 409 and res.json()["detail"]["reason"] == "version_conflict"


def test_optimistic_requires_version(client):
    res = client.post("/api/hold", json={"seat_id": SEAT, "user_id": "a"})
    assert res.status_code == 422


def test_seat_listing_never_leaks_hold_id(client):
    hold(client)
    assert "hold_id" not in seat(client)


def test_only_the_holder_can_confirm_or_cancel(client):
    hold_id = hold(client).json()["hold_id"]
    assert confirm(client, hold_id, user="mallory").status_code == 409
    assert client.delete(f"/api/hold/{hold_id}",
                         params={"seat_id": SEAT, "user_id": "mallory"}).status_code == 404
    assert confirm(client, hold_id).status_code == 200


def test_expired_hold_cannot_be_confirmed_and_can_be_taken(client):
    hold_id = hold(client, ttl_seconds=1).json()["hold_id"]
    time.sleep(1.1)
    assert confirm(client, hold_id).status_code == 409
    assert hold(client, user="bob").status_code == 200


def test_expiry_sweep_releases_seat(app, client):
    hold(client, ttl_seconds=1)
    time.sleep(1.1)
    assert app.state.inventory.expire_holds() == 1
    assert seat(client)["status"] == "available"


# ---- concurrency ------------------------------------------------------------
@pytest.mark.parametrize("locking", ["optimistic", "pessimistic", "mixed"])
def test_many_threads_one_winner(app, client, locking):
    inventory = app.state.inventory

    def attempt(i):
        mode = locking if locking != "mixed" else ("optimistic", "pessimistic")[i % 2]
        try:
            inventory.hold(SEAT, f"user{i}", 60, mode, 0)
            return 1
        except HoldRejected:
            return 0

    with ThreadPoolExecutor(50) as pool:
        assert sum(pool.map(attempt, range(200))) == 1


def _race_in_process(path, i, queue):
    try:
        Inventory(Database(path)).hold(SEAT, f"proc{i}", 60, "optimistic", 0)
        queue.put("won")
    except HoldRejected:
        queue.put("lost")
    except Exception as exc:  # report it, or the parent waits for nothing
        queue.put(f"error: {exc!r}")


def test_separate_processes_one_winner(app, client):
    queue = multiprocessing.Queue()
    workers = [multiprocessing.Process(target=_race_in_process,
                                       args=(app.state.db.path, i, queue)) for i in range(8)]
    for w in workers:
        w.start()
    results = [queue.get(timeout=90) for _ in workers]
    for w in workers:
        w.join()
    assert sorted(results) == ["lost"] * 7 + ["won"]


def test_concurrent_duplicate_confirms_charge_once(app, client):
    hold_id = hold(client).json()["hold_id"]
    with ThreadPoolExecutor(10) as pool:
        codes = [r.status_code for r in
                 pool.map(lambda _: confirm(client, hold_id), range(10))]
    assert set(codes) <= {200, 409} and 200 in codes
    assert app.state.db.query("SELECT COUNT(*) AS n FROM gateway_charges")[0]["n"] == 1


def test_database_refuses_second_live_booking(app, client):
    confirm(client, hold(client).json()["hold_id"])
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        with app.state.db.transaction() as conn:
            conn.execute("INSERT INTO bookings (booking_id, user_id, idempotency_key, seat_id,"
                         " hold_id, amount, status, created_at, updated_at) VALUES "
                         "('x','u','k',?, 'h', 1, 'confirmed', 0, 0)", (SEAT,))


# ---- idempotency --------------------------------------------------------------
def test_retry_returns_same_booking(client):
    hold_id = hold(client).json()["hold_id"]
    first, second = confirm(client, hold_id).json(), confirm(client, hold_id).json()
    assert first["booking_id"] == second["booking_id"] and second["_idempotent"]


def test_key_reuse_for_other_request_is_rejected(client):
    confirm(client, hold(client).json()["hold_id"])
    other = hold(client, seat_id="evt_001_A2").json()["hold_id"]
    assert confirm(client, other, seat_id="evt_001_A2").status_code == 422


# ---- failures and recovery -----------------------------------------------------
def test_declined_payment_releases_seat(app, client):
    app.state.gateway.failure_rate = 1.0
    hold_id = hold(client).json()["hold_id"]
    res = confirm(client, hold_id)
    assert res.status_code == 402
    assert res.json()["detail"]["saga_log"]["compensations"] == ["seat_released"]
    assert seat(client)["status"] == "available"
    assert confirm(client, hold_id).status_code == 402  # same key, same answer


def test_unknown_payment_result_keeps_seat_then_recovers(app, client):
    real = app.state.gateway.charge

    def times_out_after_charging(*args):
        real(*args)
        raise GatewayUnavailable()

    app.state.gateway.charge = times_out_after_charging
    res = confirm(client, hold(client).json()["hold_id"])
    assert res.status_code == 202 and res.json()["status"] == "pending_payment"
    assert seat(client)["status"] == "held"
    assert app.state.saga.recover(older_than=0) == 1
    assert app.state.saga.get(res.json()["booking_id"])["status"] == "confirmed"


def test_crash_before_charge_is_recovered_as_failed(app, client):
    def crash(*args):
        raise RuntimeError("process died")

    app.state.gateway.charge = crash
    assert confirm(client, hold(client).json()["hold_id"]).status_code == 500
    app.state.saga.recover(older_than=0)
    assert seat(client)["status"] == "available"


def test_crash_after_charge_recorded_is_confirmed_by_recovery(app, client):
    real = app.state.saga.confirm

    def crash(_):
        raise RuntimeError("process died")

    app.state.saga.confirm = crash
    assert confirm(client, hold(client).json()["hold_id"]).status_code == 500
    app.state.saga.confirm = real
    app.state.saga.recover(older_than=0)
    assert seat(client)["status"] == "booked"


def test_cannot_confirm_after_charge_means_refund(app, client):
    real = app.state.gateway.charge

    def charge_then_lose_reservation(*args):
        result = real(*args)
        with app.state.db.transaction() as conn:
            conn.execute("UPDATE seats SET hold_id='someone-else' WHERE seat_id=?", (SEAT,))
        return result

    app.state.gateway.charge = charge_then_lose_reservation
    res = confirm(client, hold(client).json()["hold_id"])
    assert res.status_code == 402
    assert app.state.db.query("SELECT status FROM gateway_charges")[0]["status"] == "refunded"


def test_charge_arriving_after_failure_is_refunded(app, client):
    real = app.state.gateway.charge

    def slow_charge(reference, amount):
        app.state.saga.fail(reference, "abandoned_before_charge")  # recovery wins the race
        return real(reference, amount)

    app.state.gateway.charge = slow_charge
    assert confirm(client, hold(client).json()["hold_id"]).status_code == 402
    assert app.state.db.query("SELECT status FROM gateway_charges")[0]["status"] == "refunded"
    assert seat(client)["status"] == "available"


# ---- webhook ------------------------------------------------------------------
def signed(client, body, secret=SECRET):
    raw = json.dumps(body).encode()
    sig = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return client.post("/api/webhooks/payment", content=raw,
                       headers={"X-Webhook-Signature": sig})


def pending_booking(app, client):
    def unknown(*args):
        raise GatewayUnavailable()

    app.state.gateway.charge = unknown
    return confirm(client, hold(client).json()["hold_id"]).json()


def test_webhook_rejects_bad_signature_and_wrong_amount(app, client):
    booking = pending_booking(app, client)
    body = {"event_type": "payment.succeeded", "payment_id": "p1",
            "booking_id": booking["booking_id"], "amount": booking["amount"]}
    assert signed(client, body, secret="wrong").status_code == 401
    assert signed(client, {**body, "amount": 1}).status_code == 400


def test_webhook_confirms_once(app, client):
    booking = pending_booking(app, client)
    body = {"event_type": "payment.succeeded", "payment_id": "p1",
            "booking_id": booking["booking_id"], "amount": booking["amount"]}
    assert signed(client, body).json()["status"] == "confirmed"
    assert signed(client, body).json()["action"] == "duplicate_ignored"


def test_webhook_for_missing_booking(client):
    body = {"event_type": "payment.succeeded", "payment_id": "p", "booking_id": "no", "amount": 1}
    assert signed(client, body).status_code == 404


def test_locked_database_is_reported_not_crashed(app, client):
    with app.state.db.transaction():  # hold the write lock past the busy timeout
        for mode in ("optimistic", "pessimistic"):
            with pytest.raises(HoldRejected, match="lock_timeout"):
                app.state.inventory.hold(SEAT, "u", 60, mode, 0)


def test_health_and_ready(client):
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/ready").status_code == 200
