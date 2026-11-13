# Changelog

## 3.0.0

### Fixed
- Redis was never used for limiting; the README said it was.
- "Hot key sharding" gave heavy keys a second quota.
- Sliding window counter carried a stale previous window after idle time.
- The dashboard's bucket picture consumed quota from all five algorithms.

### Added
- Redis Lua implementation of all five algorithms, failure policies, circuit breaker, bounded memory store, `429` dependency and headers, tests, benchmark, compose file, CI.

### Removed (why)
- `POST /api/config`: anyone could switch the service to fail-open. Use `FAILURE_POLICY` and `DEFAULT_ALGO`.
- Hot-key shard renaming: it was incorrect. Detection remains.

### Changed
- `/api/redis-status` no longer returns the Redis URL, which may contain a password.
- Response field `count`/`approx_count`/`tokens`/`level` remain; `remaining`, `retry_after`, `backend` added; `note` removed.
