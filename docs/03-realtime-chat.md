# Real-Time Chat

[Repository](https://github.com/Jainparth22/scalable-realtime-chat) · [Setup and API](../03_chat_app/README.md) · [Changes](../03_chat_app/CHANGELOG.md) · [Portfolio](../README.md)

## Problem
Deliver messages in order to users on different servers and replay what they missed.

## Features
- Multi-node WebSocket delivery
- Per-room sequence numbers and sender deduplication
- Resume from the last acknowledged message
- Bounded send queues for slow clients

## Stack
FastAPI, WebSockets, Redis (Lua, sorted sets, Pub/Sub)

## Architecture
```mermaid
flowchart LR
  A((client)) <--> N1[node 1] <--> R[(Redis)]
  B((client)) <--> N2[node 2] <--> R
```

## Engineering concepts
Pub/Sub limits, ordering, at-least-once replay, backpressure, presence

## Design decisions
- Pub/Sub only signals; history is the record
- One script assigns, stores and publishes
- Refuse sends when Redis is down instead of splitting history

## Testing evidence
16 tests: ordering across nodes, recovery after Pub/Sub connections are killed, slow-consumer disconnect, two server processes exchanging messages.

## Limits
Replay covers the last 500 messages per room; one Redis; no private rooms; no load test.
