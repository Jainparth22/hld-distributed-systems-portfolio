"""HTTP API, plus a reusable dependency that protects any route."""
import hashlib
import math
import os
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from typing import Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .limiter import HotKeyDetector, Limiter
from .policies import ALGORITHMS, DEFAULT_POLICIES, Decision
from .redis_store import RedisStore

AlgoType = Literal["fixed_window", "sliding_window_log", "sliding_window_counter",
                   "token_bucket", "leaky_bucket"]


@dataclass
class Settings:
    redis_url: str = field(default_factory=lambda: os.getenv("REDIS_URL", ""))
    on_failure: str = field(default_factory=lambda: os.getenv("FAILURE_POLICY", "local"))
    default_algo: str = field(default_factory=lambda: os.getenv("DEFAULT_ALGO", "token_bucket"))
    # Only listed API keys get their own quota; see client_identity.
    api_keys: frozenset = field(default_factory=lambda: frozenset(
        k for k in os.getenv("API_KEYS", "").split(",") if k))
    redis_timeout: float = field(
        default_factory=lambda: float(os.getenv("REDIS_TIMEOUT_MS", "250")) / 1000)
    key_prefix: str = field(default_factory=lambda: os.getenv("KEY_PREFIX", "rl"))


class CheckReq(BaseModel):
    key: str = Field(min_length=1, max_length=128)
    algo: Optional[AlgoType] = None


def client_identity(request: Request, api_keys: frozenset) -> str:
    """A known API key, otherwise the peer address.

    Unknown keys are ignored: honouring them would let a caller get a fresh quota
    by inventing a new key. X-Forwarded-For is not read here for the same reason;
    behind a proxy, run uvicorn with --proxy-headers and --forwarded-allow-ips.
    """
    key = request.headers.get("x-api-key")
    if key and key in api_keys:
        return "key:" + hashlib.sha256(key.encode()).hexdigest()[:16]
    return "ip:" + (request.client.host if request.client else "unknown")


def rate_headers(d: Decision) -> dict:
    # The backend header makes degradation visible ("local-fallback", "fail-open").
    headers = {"X-RateLimit-Limit": str(d.limit), "X-RateLimit-Remaining": str(d.remaining),
               "X-RateLimit-Backend": d.backend}
    if not d.allowed:
        headers["Retry-After"] = str(max(1, math.ceil(d.retry_after)))
    return headers


def rate_limit(algo: str):
    """Usage: @app.get("/x", dependencies=[Depends(rate_limit("token_bucket"))])"""
    async def dependency(request: Request, response: Response):
        identity = client_identity(request, request.app.state.settings.api_keys)
        decision = await request.app.state.limiter.check(identity, DEFAULT_POLICIES[algo])
        if not decision.allowed:
            code = 503 if decision.backend == "fail-closed" else 429
            raise HTTPException(code, "Rate limit exceeded" if code == 429
                                else "Rate limiter unavailable", headers=rate_headers(decision))
        response.headers.update(rate_headers(decision))
    return dependency


def payload(d: Decision, key: str) -> dict:
    body = asdict(d)
    body.update(body.pop("details"))
    body["retry_after"] = round(d.retry_after, 3)
    return {**body, "key": key}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    if settings.default_algo not in ALGORITHMS:
        raise ValueError(f"DEFAULT_ALGO must be one of {ALGORITHMS}")
    store = RedisStore(settings.redis_url, settings.redis_timeout, settings.key_prefix) \
        if settings.redis_url else None
    limiter = Limiter(store, settings.on_failure)
    hot_keys = HotKeyDetector()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        if store:
            await store.close()

    app = FastAPI(title="Rate Limiter", version="3.0.0", lifespan=lifespan)
    app.state.settings, app.state.limiter = settings, limiter

    # The playground endpoints use a "demo:" namespace, so naming someone else's
    # identity here cannot consume their real quota.
    @app.post("/api/check")
    async def check(req: CheckReq, response: Response):
        algo = req.algo or settings.default_algo
        is_hot = hot_keys.record(req.key)
        decision = await limiter.check("demo:" + req.key, DEFAULT_POLICIES[algo])
        response.headers.update(rate_headers(decision))
        return {**payload(decision, req.key), "hot_key": is_hot}

    @app.post("/api/compare")
    async def compare(req: CheckReq):
        results = {algo: payload(await limiter.check("demo:" + req.key, p), req.key)
                   for algo, p in DEFAULT_POLICIES.items()}
        return {"key": req.key, "results": results}

    @app.get("/api/protected", dependencies=[Depends(rate_limit(settings.default_algo))])
    async def protected():
        return {"message": "request accepted"}

    @app.get("/api/config")
    async def config():
        return {"default_algo": settings.default_algo, "failure_policy": settings.on_failure,
                "redis_configured": bool(store)}

    @app.get("/api/hot-keys")
    async def get_hot_keys():
        return {"top_keys": hot_keys.top(), "threshold": hot_keys.threshold,
                "scope": "last 1000 requests on this instance"}

    @app.get("/api/algorithms")
    async def algorithms():
        return {"algorithms": {a: asdict(p) for a, p in DEFAULT_POLICIES.items()},
                "active": settings.default_algo}

    async def redis_ok() -> bool:
        try:
            return bool(store) and await store.ping()
        except Exception:
            return False

    @app.get("/api/redis-status")
    async def redis_status():
        # The URL is not returned: it can contain a password.
        ok = await redis_ok()
        return {"configured": bool(store), "connected": ok,
                "circuit_open": limiter.circuit_open,
                "mode": "redis" if ok else "degraded" if store else "memory"}

    @app.get("/api/health")
    async def health():
        return {"status": "ok", "project": "Rate Limiter"}

    @app.get("/api/ready")
    async def ready():
        # With "closed", an instance without Redis can only reject, so it is not ready.
        if store and settings.on_failure == "closed" and not await redis_ok():
            raise HTTPException(503, "redis unavailable")
        return {"status": "ready"}

    app.mount("/", StaticFiles(directory="static", html=True), name="static")
    return app
