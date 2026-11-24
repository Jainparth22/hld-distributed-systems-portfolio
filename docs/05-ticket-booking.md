# Ticket Booking

[Repository](https://github.com/Jainparth22/high-concurrency-ticket-booking) · [Setup and API](../05_ticket_booking/README.md) · [Changes](../05_ticket_booking/CHANGELOG.md) · [Portfolio](../README.md)

## Problem
Never sell a seat twice, or take money without giving a seat.

## Features
- Optimistic and pessimistic holds
- Persisted saga with compensations and recovery
- Idempotent confirmation
- Signed webhook

## Stack
FastAPI, SQLite. The payment gateway is simulated.

## Architecture
```mermaid
stateDiagram-v2
  available --> held
  held --> paying
  paying --> booked
  paying --> available
  held --> available
```

## Engineering concepts
Race conditions, isolation, saga, idempotency, reconciliation

## Design decisions
- No lock is held during the payment call
- An unknown payment result keeps the seat reserved
- A unique index backs up the application logic

## Testing evidence
28 tests: 200 threads and 8 processes racing for one seat, duplicate confirms, declined and unknown payments, injected crashes, late charges.

## Limits
SQLite locks the whole database for writes; users are not authenticated; payments are simulated.
