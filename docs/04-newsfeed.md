# Newsfeed

[Repository](https://github.com/Jainparth22/scalable-newsfeed-system) · [Setup and API](../04_news_feed/README.md) · [Changes](../04_news_feed/CHANGELOG.md) · [Portfolio](../README.md)

## Problem
Build ranked feeds when some authors have far more followers than others.

## Features
- Push, pull and hybrid fan-out
- Transactional outbox with resumable batches
- Follow backfill and removal
- Snapshot-stable keyset pagination

## Stack
FastAPI, SQLite

## Architecture
```mermaid
flowchart LR
  P[post] --> D[(posts + outbox)] --> W[worker] --> F[(feeds)]
  F --> G[read: merge, rank, page]
  D --> G
```

## Engineering concepts
Write amplification, celebrity problem, outbox, eventual consistency, ranked pagination

## Design decisions
- Strategy stored on each post, so crossing the threshold loses nothing
- Cursor freezes the ranking time
- Progress commits with each delivered batch

## Testing evidence
15 tests: threshold transitions, resume after a partial batch, stable pagination while posts and likes arrive. A local benchmark is in the project README.

## Limits
Single node, not distributed; no authentication; ranks at most 500 candidates.
