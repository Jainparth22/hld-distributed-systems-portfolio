# High-Concurrency Ticket Booking

Seat booking that stays correct when many people want the same seat, when requests are retried, and when payment fails or its result is unknown. Built with FastAPI and SQLite.

**The payment gateway is simulated.** No money moves and no payment provider is integrated.

## What it does

- **No double booking.** A hold is a single conditional `UPDATE`; a partial unique index also refuses a second live booking for a seat.
- **Two locking strategies** on the same table: optimistic (version compare-and-swap) and pessimistic (`BEGIN IMMEDIATE`).
- **Expiring holds**, owned by one user. Hold ids are never listed publicly.
- **Idempotent confirm**, keyed by user and idempotency key, stored in the database.
- **Orchestrated saga** with persisted steps: reserve, charge, confirm; compensations release the seat or refund.
- **Recovery** of bookings left half done by a crash or a payment timeout.
- **Signed webhook** (HMAC-SHA256), disabled until `WEBHOOK_SECRET` is set.

## Booking states

```mermaid
stateDiagram-v2
    [*] --> pending_payment: hold confirmed by its owner
    pending_payment --> charged: gateway says succeeded
    pending_payment --> failed: declined or never charged
    pending_payment --> pending_payment: outcome unknown, seat stays reserved
    charged --> confirmed: seat marked booked
    charged --> refunded: seat can no longer be confirmed
    failed --> refunded: money arrived late
```

## Run

```bash
pip install -r requirements.txt
uvicorn main:app --port 8005
```

Dashboard: http://localhost:8005. API docs: http://localhost:8005/docs. Docker: `docker build -t ticket-booking . && docker run -p 8005:8005 ticket-booking`.

Configuration is by environment variable; see [.env.example](.env.example).

## API

| Method | Path | Notes |
|---|---|---|
| GET | `/api/events`, `/api/events/{id}/seats` | Seat `version` is what optimistic holds compare |
| POST | `/api/hold` | `expected_version` required when `locking` is `optimistic`; 409 on conflict |
| POST | `/api/confirm` | 200 confirmed, 402 failed or refunded, 202 outcome unknown, 409 not your hold or in progress, 422 key reused |
| DELETE | `/api/hold/{hold_id}?seat_id=&user_id=` | Owner only |
| GET | `/api/bookings`, `/api/bookings/{id}` | Demo listing |
| POST | `/api/webhooks/payment` | Header `X-Webhook-Signature`: hex HMAC-SHA256 of the raw body |
| GET | `/api/health`, `/api/ready` | Liveness, readiness |

```bash
curl -s localhost:8005/api/hold -H 'Content-Type: application/json' \
  -d '{"seat_id":"evt_001_A1","user_id":"alice","expected_version":0}'
```

## Tests

```bash
pip install -r requirements-dev.txt
pytest -q
```

28 tests, no external services. They include 200 threads and 8 separate processes racing for one seat, concurrent duplicate confirms, declined and unknown payments, simulated crashes between saga steps, late charges, and webhook signature checks. "Crash" tests raise an exception at a chosen step; they do not kill the process.

## Limitations

- SQLite allows one writer at a time, so "pessimistic" locks the whole database, not a row. PostgreSQL would use `SELECT ... FOR UPDATE`.
- Instances can share a database file on one machine only.
- `user_id` is trusted as sent. There is no authentication, and the booking list is open.
- Idempotency keys are kept forever.
- No throughput benchmark has been run.
