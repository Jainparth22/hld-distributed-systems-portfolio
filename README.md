# Distributed Systems and System Design Portfolio

Five separate backend projects, each built around one hard problem: shared limits, caching, concurrent booking, real-time delivery and feed fan-out. They share a style, not a deployment.

They are learning projects that run locally. They are not deployed products and have not been load tested.

```mermaid
flowchart TB
    P[Portfolio: five independent services]
    P --> RL[Rate Limiter<br/>atomicity, failure policy]
    P --> US[URL Shortener<br/>caching, uniqueness]
    P --> TB[Ticket Booking<br/>concurrency, saga, idempotency]
    P --> CH[Real-Time Chat<br/>ordering, replay, backpressure]
    P --> NF[Newsfeed<br/>fan-out, outbox, pagination]
```

## Projects

| Project | Primary concept | Technologies | Key challenge | Runs as several instances? | Tests |
|---|---|---|---|---|---|
| [Rate Limiter](docs/02-rate-limiter.md) | Shared rate limiting | FastAPI, Redis, Lua | Atomic decisions on shared state | Yes, with Redis (tested with 2) | 33 |
| [URL Shortener](docs/01-url-shortener.md) | Read-heavy caching | FastAPI, SQLite, Redis | Cache correctness and code uniqueness | Shared cache; one database file | 30 |
| [Ticket Booking](docs/05-ticket-booking.md) | Concurrency control | FastAPI, SQLite | Double booking and partial failure | Processes on one machine | 28 |
| [Real-Time Chat](docs/03-realtime-chat.md) | Cross-node messaging | FastAPI, WebSockets, Redis | Order and replay despite lost signals | Yes, with Redis (tested with 2) | 16 |
| [Newsfeed](docs/04-newsfeed.md) | Feed fan-out | FastAPI, SQLite | Write amplification and stable paging | No: single node | 15 |

Individual repositories: [rate limiter](https://github.com/Jainparth22/distributed-rate-limiter) · [URL shortener](https://github.com/Jainparth22/distributed-url-shortener) · [ticket booking](https://github.com/Jainparth22/high-concurrency-ticket-booking) · [chat](https://github.com/Jainparth22/scalable-realtime-chat) · [newsfeed](https://github.com/Jainparth22/scalable-newsfeed-system)

## Run

Python 3.12 or newer. Docker is optional.

```bash
pip install -r requirements.txt
python start_all.py          # five services on ports 8001-8005, single-node modes
```

```bash
SECRET_KEY=<long random value> docker compose up --build   # with Redis and two chat nodes
```

| Port | Service |
|---|---|
| 8001 | URL shortener |
| 8002 | Rate limiter |
| 8003, 8006 | Chat (8006 with Docker Compose) |
| 8004 | Newsfeed |
| 8005 | Ticket booking |

## Test

```bash
pip install -r requirements-dev.txt
python test_all.py
```

122 tests across the five projects. Redis tests need `TEST_REDIS_URL` (default `redis://127.0.0.1:6379/15`) and are skipped without it. Last verified 2026-11-27 on Windows with Python 3.14 and in `python:3.12-slim` containers.

## What these demonstrate

- Putting the concurrency guard where the shared data is: a Lua script, a conditional update, a constraint.
- Treating a timeout as "unknown", and making retries safe.
- Choosing what to do when a dependency fails, and making that visible.
- Saying precisely what is guaranteed.

## Maintenance

The five folders are copies of the individual repositories. With all repositories cloned side by side, `python sync_projects.py` refreshes them and `--check` reports drift.
