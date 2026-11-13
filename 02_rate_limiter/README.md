# Distributed Rate Limiter

Five rate-limiting algorithms with two backends: Redis (one limit shared by all instances) and memory (one limit per process). FastAPI, Redis, Lua.

## Algorithms

| Algorithm | Default | State per key | Behaviour |
|---|---|---|---|
| `fixed_window` | 5 / 10 s | counter | Simple; allows up to 2x the limit around a window boundary |
| `sliding_window_log` | 5 / 10 s | one entry per allowed request | Exact; memory grows with the limit |
| `sliding_window_counter` | 5 / 10 s | two counters | Estimate that assumes the previous window was evenly spread |
| `token_bucket` | 5, refill 0.5/s | tokens, timestamp | Allows bursts up to capacity |
| `leaky_bucket` | 10, leak 1/s | level, timestamp | Used as a meter: rejects overflow, does not queue |

## How it works

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API instance (any)
    participant R as Redis
    C->>A: request
    A->>R: run Lua script (one key)
    Note over R: read, decide, write, set TTL with no interleaving, Redis clock
    R-->>A: allowed, value, retry_after
    A-->>C: 200 or 429 with rate-limit headers
```

When Redis fails, `FAILURE_POLICY` decides: `local` (default, per-instance limits), `open` (allow) or `closed` (reject with 503). After 3 consecutive errors a circuit breaker skips Redis for 2 s. The `X-RateLimit-Backend` header shows which path answered.

## Run

```bash
pip install -r requirements.txt
uvicorn main:app --port 8002                                  # memory mode
REDIS_URL=redis://127.0.0.1:6379/0 uvicorn main:app --port 8002   # shared mode
docker compose up --build                                     # two instances + Redis
```

Dashboard: http://localhost:8002. Settings: [.env.example](.env.example).

## API

| Method | Path | Notes |
|---|---|---|
| GET | `/api/protected` | Real enforcement: 429 with `Retry-After` |
| POST | `/api/check` | Playground decision for a key you name (separate `demo:` namespace) |
| POST | `/api/compare` | Same key through all five |
| GET | `/api/config`, `/api/algorithms`, `/api/hot-keys`, `/api/redis-status` | Read-only |
| GET | `/api/health`, `/api/ready` | Liveness, readiness |

Protect your own route:

```python
@app.get("/items", dependencies=[Depends(rate_limit("token_bucket"))])
```

Callers are identified by a listed API key (`X-API-Key`), otherwise by peer address. `X-Forwarded-For` is not trusted.

## Tests

```bash
pip install -r requirements-dev.txt
TEST_REDIS_URL=redis://127.0.0.1:6379/15 pytest -q -rs
```

33 tests with Redis; without it the 11 Redis tests are skipped. They cover each algorithm with a controlled clock, 300 concurrent requests across 3 Redis clients admitting exactly the limit, two real server processes sharing one limit, the three failure policies and the circuit breaker.

## Local measurement

`python -m bench.bench`, 2026-11-27, Windows 11, Python 3.14, Redis in Docker Desktop on the same machine, one client process, 5000 requests, concurrency 50:

| Algorithm | Decisions/s | p50 | p99 |
|---|---|---|---|
| fixed window | 5414 | 8.1 ms | 54.7 ms |
| sliding window log | 5535 | 8.6 ms | 23.1 ms |
| sliding window counter | 5865 | 8.1 ms | 12.9 ms |
| token bucket | 4400 | 11.3 ms | 13.1 ms |
| leaky bucket | 4224 | 11.6 ms | 20.1 ms |

This is a single run that mostly measures one Python client and Docker networking. It is not a Redis or production capacity figure.

## Limitations

- A single Redis instance: no Cluster or Sentinel configuration or testing.
- Policies are fixed in code; there are no per-client tiers.
- Hot keys are detected per instance and reported, not sharded.
- During `local` fallback, N instances can admit up to N times the limit.
