"""Redis tests need a real server: TEST_REDIS_URL (default redis://127.0.0.1:6379/15).
They are skipped, visibly, when none is reachable.
"""
import asyncio
import os
import socket
import subprocess
import sys
import time
import uuid

import httpx
import pytest
import redis
from fastapi.testclient import TestClient

from app.api import Settings, create_app
from app.limiter import HotKeyDetector, Limiter
from app.memory_store import MemoryStore
from app.policies import ALGORITHMS, Policy
from app.redis_store import RedisStore

REDIS_URL = os.getenv("TEST_REDIS_URL", "redis://127.0.0.1:6379/15")
DEAD_URL = "redis://127.0.0.1:1/0"


def redis_available() -> bool:
    try:
        return redis.from_url(REDIS_URL, socket_connect_timeout=0.5).ping()
    except Exception:
        return False


needs_redis = pytest.mark.skipif(not redis_available(), reason="no Redis at " + REDIS_URL)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def allowed(store, key, policy, n):
    return sum(store.check(key, policy).allowed for _ in range(n))


# ---- algorithm behaviour (deterministic clock) -------------------------------
def test_fixed_window_allows_boundary_burst():
    clock, p = Clock(), Policy("fixed_window", 5, window=10)
    store = MemoryStore(clock)
    clock.now = 1009.9
    assert allowed(store, "k", p, 10) == 5
    clock.now = 1010.0
    assert allowed(store, "k", p, 10) == 5  # the known weakness


def test_sliding_log_has_no_boundary_burst():
    clock, p = Clock(), Policy("sliding_window_log", 5, window=10)
    store = MemoryStore(clock)
    clock.now = 1009.9
    assert allowed(store, "k", p, 10) == 5
    clock.now = 1010.0
    assert allowed(store, "k", p, 10) == 0
    clock.now = 1019.9
    assert allowed(store, "k", p, 10) == 5


def test_sliding_counter_weights_previous_window():
    clock, p = Clock(), Policy("sliding_window_counter", 10, window=10)
    store = MemoryStore(clock)
    assert allowed(store, "k", p, 20) == 10
    clock.now = 1015.0  # half of the previous window still counts: 5
    assert allowed(store, "k", p, 20) == 5


def test_sliding_counter_forgets_after_idle_window():
    clock, p = Clock(), Policy("sliding_window_counter", 5, window=10)
    store = MemoryStore(clock)
    allowed(store, "k", p, 5)
    clock.now += 25
    assert store.check("k", p).details["approx_count"] == 1


def test_token_bucket_burst_then_refill():
    clock, p = Clock(), Policy("token_bucket", 5, rate=1)
    store = MemoryStore(clock)
    assert allowed(store, "k", p, 8) == 5
    clock.now += 2
    assert allowed(store, "k", p, 8) == 2
    clock.now += 1000
    assert allowed(store, "k", p, 8) == 5  # capped at capacity


def test_leaky_bucket_never_exceeds_capacity():
    clock, p = Clock(), Policy("leaky_bucket", 3, rate=1)
    store = MemoryStore(clock)
    assert allowed(store, "k", p, 10) == 3
    clock.now += 1
    assert allowed(store, "k", p, 10) == 1


@pytest.mark.parametrize("algo", ALGORITHMS)
def test_retry_after_is_sufficient(algo):
    clock, p = Clock(), Policy(algo, 3, window=10, rate=0.5)
    clock.now = 1003.0
    store = MemoryStore(clock)
    allowed(store, "k", p, 3)
    denied = store.check("k", p)
    assert not denied.allowed and denied.retry_after > 0
    clock.now += denied.retry_after + 0.001
    assert store.check("k", p).allowed


def test_keys_are_independent_and_memory_is_bounded():
    store = MemoryStore(max_keys=10)
    p = Policy("fixed_window", 1, window=60)
    for i in range(100):
        assert store.check(f"k{i}", p).allowed
    assert len(store._state) == 10


def test_hot_key_detector_forgets_old_traffic():
    detector = HotKeyDetector(sample=10, threshold=5)
    assert [detector.record("a") for _ in range(5)][-1]
    for i in range(10):
        detector.record(f"other{i}")
    assert not detector.record("a")


# ---- Redis --------------------------------------------------------------------
def run(coro_fn, instances=1):
    async def main():
        prefix = "test-" + uuid.uuid4().hex
        stores = [RedisStore(REDIS_URL, timeout=5, prefix=prefix) for _ in range(instances)]
        try:
            return await coro_fn(*stores)
        finally:
            for s in stores:
                await s.close()
    return asyncio.run(main())


@needs_redis
@pytest.mark.parametrize("algo", ALGORITHMS)
def test_redis_limit_is_atomic_across_instances(algo):
    policy = Policy(algo, 20, window=3600, rate=0.001)

    async def scenario(a, b, c):
        results = await asyncio.gather(*[
            (a, b, c)[i % 3].check("shared", policy) for i in range(300)])
        return sum(r.allowed for r in results)

    # A fixed window may roll over mid-test; 3600 s makes that very unlikely.
    assert run(scenario, instances=3) == 20


@needs_redis
@pytest.mark.parametrize("algo", ALGORITHMS)
def test_redis_sets_ttl_and_retry_after_works(algo):
    policy = Policy(algo, 2, window=1, rate=2)

    async def scenario(store):
        await asyncio.sleep(1 - time.time() % 1)  # start of a window
        for _ in range(2):
            assert (await store.check("k", policy)).allowed
        denied = await store.check("k", policy)
        assert not denied.allowed and denied.retry_after > 0
        assert await store.client.pttl(f"{store.prefix}:{algo}:k") > 0
        await asyncio.sleep(denied.retry_after + 0.1)
        assert (await store.check("k", policy)).allowed

    run(scenario)


# ---- Redis failure ------------------------------------------------------------
def dead_limiter(mode, **kw):
    return Limiter(RedisStore(DEAD_URL, timeout=0.1), mode, **kw)


@pytest.mark.parametrize("mode,expected", [("open", 8), ("closed", 0), ("local", 5)])
def test_failure_policies(mode, expected):
    limiter = dead_limiter(mode)
    policy = Policy("fixed_window", 5, window=3600)

    async def scenario():
        results = [await limiter.check("k", policy) for _ in range(8)]
        await limiter.redis.close()
        return sum(r.allowed for r in results)

    assert asyncio.run(scenario()) == expected


def test_circuit_breaker_stops_calling_then_retries():
    clock = Clock()
    limiter = dead_limiter("open", threshold=2, cooldown=5, clock=clock)
    calls = []

    async def failing(*_):
        calls.append(1)
        raise OSError("down")

    limiter.redis.check = failing

    async def scenario():
        policy = Policy("fixed_window", 5)
        for _ in range(10):
            await limiter.check("k", policy)
        assert len(calls) == 2 and limiter.circuit_open
        clock.now += 6
        await limiter.check("k", policy)
        assert len(calls) == 3
        await limiter.redis.close()

    asyncio.run(scenario())


# ---- HTTP ---------------------------------------------------------------------
def client_for(**kw):
    kw.setdefault("redis_url", "")
    return TestClient(create_app(Settings(**kw)))


def test_protected_route_returns_429_with_headers():
    with client_for(default_algo="fixed_window", api_keys=frozenset()) as c:
        codes = [c.get("/api/protected") for _ in range(7)]
    assert [r.status_code for r in codes].count(429) >= 1
    denied = codes[-1]
    assert int(denied.headers["retry-after"]) >= 1
    assert denied.headers["x-ratelimit-remaining"] == "0"


def test_invented_api_key_does_not_reset_quota_but_known_key_does():
    with client_for(api_keys=frozenset({"good"})) as c:
        for _ in range(5):
            c.get("/api/protected")
        assert c.get("/api/protected", headers={"X-API-Key": "made-up"}).status_code == 429
        assert c.get("/api/protected", headers={"X-API-Key": "good"}).status_code == 200


def test_fail_closed_is_503_and_not_ready():
    with client_for(redis_url=DEAD_URL, on_failure="closed") as c:
        assert c.get("/api/protected").status_code == 503
        assert c.get("/api/ready").status_code == 503
        assert c.get("/api/health").status_code == 200


def test_check_and_compare_shapes():
    with client_for() as c:
        body = c.post("/api/check", json={"key": "u"}).json()
        assert body["allowed"] and body["tokens"] == 4 and body["backend"] == "memory"
        assert set(c.post("/api/compare", json={"key": "u"}).json()["results"]) == set(ALGORITHMS)
        assert c.post("/api/check", json={"key": ""}).status_code == 422


def test_invalid_configuration_fails_fast():
    with pytest.raises(ValueError):
        create_app(Settings(redis_url="", on_failure="maybe"))


# ---- two real server processes sharing Redis ----------------------------------
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@needs_redis
def test_two_server_processes_share_one_limit():
    env = {**os.environ, "REDIS_URL": REDIS_URL, "KEY_PREFIX": "e2e-" + uuid.uuid4().hex,
           "DEFAULT_ALGO": "sliding_window_log", "REDIS_TIMEOUT_MS": "2000"}
    ports = [free_port(), free_port()]
    servers = [subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--port", str(p),
                                 "--log-level", "error"], env=env) for p in ports]
    try:
        urls = [f"http://127.0.0.1:{p}" for p in ports]
        for url in urls:
            for _ in range(150):
                try:
                    httpx.get(url + "/api/health", timeout=1)
                    break
                except httpx.HTTPError:
                    time.sleep(0.2)
        responses = [httpx.get(urls[i % 2] + "/api/protected", timeout=5) for i in range(12)]
        assert {r.headers["x-ratelimit-backend"] for r in responses} == {"redis"}
        codes = [r.status_code for r in responses]
        assert codes.count(200) == 5 and codes.count(429) == 7
    finally:
        for server in servers:
            server.terminate()
            server.wait(timeout=10)
