# Changelog

## 3.0.0

### Fixed
- Confirmed bookings were never written to the database.
- Seats were marked booked before payment was attempted.
- Optimistic and pessimistic paths used different locks.
- Anyone holding a `hold_id` could confirm it, and seat listings exposed it.
- The webhook accepted unsigned requests and reported success for bookings that did not exist.

### Changed (why)
- Seat state moved from memory to SQLite, so one place decides ownership and survives restarts.
- `expected_version` is now required for optimistic holds; the server reading it itself defeated the check.
- `DELETE /api/hold/{id}` now needs `user_id`.
- `durable_bookings` in `GET /api/bookings` replaced by `all`.
- Single file split into `app/` modules.

### Added
- Persisted saga and idempotency, recovery job, refunds, HMAC webhook, readiness check, tests, CI.

### Removed
- "Stripe/Razorpay compatible" wording: the signature scheme and payload are this project's own.
