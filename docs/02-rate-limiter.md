# Rate Limiter

[Repository](https://github.com/Jainparth22/distributed-rate-limiter) · [Setup and API](../02_rate_limiter/README.md) · [Changes](../02_rate_limiter/CHANGELOG.md) · [Portfolio](../README.md)

## Problem
Enforce one limit per client across several API instances.

## Features
- Fixed window, sliding log, sliding counter, token bucket, leaky bucket (meter)
- Redis Lua and in-memory backends
- Fail open, closed or local, with a circuit breaker
- 429 dependency with rate-limit headers

## Stack
FastAPI, Redis, Lua

## Architecture
```mermaid
flowchart LR
  A[instance A] --> R[(Redis: Lua per algorithm)]
  B[instance B] --> R
  A -.on failure.-> M[policy: open, closed, local]
```

## Engineering concepts
Atomicity, shared state, clock choice, failure policy

## Design decisions
- Lua so read-decide-write cannot interleave
- Redis TIME so instance clocks do not matter
- Unknown API keys are ignored, so they cannot reset a quota

## Testing evidence
33 tests: each algorithm under a controlled clock, 300 concurrent requests over 3 clients admitting exactly the limit, two server processes sharing a limit, failure policies. A local benchmark is in the project README.

## Limits
One Redis; no Cluster or failover testing; hot keys are only detected.
