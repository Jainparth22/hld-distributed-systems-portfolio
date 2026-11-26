# Deployment

**Nothing here is currently deployed, and no hosted deployment has been tested.** The Docker images build and run locally.

Each folder is an independent web service with its own `Dockerfile`. `render.yaml` is a starting point for Render.

| Project | Set before exposing it |
|---|---|
| URL shortener | `SECRET_KEY`, persistent `DB_PATH`, optional `REDIS_URL` |
| Rate limiter | `REDIS_URL`, `FAILURE_POLICY`, `API_KEYS` |
| Chat | `SECRET_KEY` (same on every node), `REDIS_URL` |
| Newsfeed | persistent `DB_PATH`, `SEED_DEMO=false` |
| Ticket booking | persistent `DB_PATH`, `WEBHOOK_SECRET` |

These are learning projects. The newsfeed and ticket booking APIs trust the `user_id` they are given, so do not expose them as real services. Terminate TLS in front of anything public.
