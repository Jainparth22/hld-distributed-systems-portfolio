# URL Shortener

[Repository](https://github.com/Jainparth22/distributed-url-shortener) · [Setup and API](../01_url_shortener/README.md) · [Changes](../01_url_shortener/CHANGELOG.md) · [Portfolio](../README.md)

## Problem
Serve many redirects cheaply without serving deleted or expired links.

## Features
- Random Base62 codes, custom aliases, expiry, owner deletion
- Cache-aside with SingleFlight and negative caching
- Batched asynchronous click analytics
- scrypt passwords and JWT

## Stack
FastAPI, SQLite, Redis (optional), PyJWT

## Architecture
```mermaid
flowchart LR
  C[Client] --> A[API] --> K{cache}
  K -->|miss| S[SingleFlight] --> D[(SQLite)]
  A -.clicks.-> Q[queue] -.batch.-> D
```

## Engineering concepts
Cache-aside, invalidation races, stampede control, uniqueness by constraint, at-most-once analytics

## Design decisions
- 302 rather than 301, so clicks and deletion keep working
- Cache fills never overwrite; deletes write a tombstone
- The database constraint, not a prior read, decides code uniqueness

## Testing evidence
30 tests: collisions, concurrent identical creates, delete/fill race, 100 concurrent misses causing one read, Redis outage, two instances sharing a cache.

## Limits
Single SQLite writer; analytics can be lost on a crash; SingleFlight and rate limits are per process.
