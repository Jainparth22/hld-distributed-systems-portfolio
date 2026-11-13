"""Chooses a backend, and decides what happens when Redis is unavailable."""
import logging
import time
from collections import Counter, deque

from redis.exceptions import RedisError

from .memory_store import MemoryStore
from .policies import Decision, Policy
from .redis_store import RedisStore

log = logging.getLogger("ratelimiter")
FAILURE_POLICIES = ("open", "closed", "local")


class Limiter:
    """With no Redis configured, limits are per process (backend "memory").

    When Redis is configured but failing, `on_failure` applies:
      open   allow everything (availability over protection)
      closed reject everything (protection over availability)
      local  limit per instance in memory (N instances allow up to N x the limit)
    A circuit breaker stops calling Redis for `cooldown` seconds after
    `threshold` consecutive errors, so an outage does not add a timeout to every
    request.
    """

    def __init__(self, redis_store: RedisStore | None = None, on_failure: str = "local",
                 threshold: int = 3, cooldown: float = 2.0, clock=time.monotonic):
        if on_failure not in FAILURE_POLICIES:
            raise ValueError(f"on_failure must be one of {FAILURE_POLICIES}")
        self.redis, self.on_failure = redis_store, on_failure
        self.threshold, self.cooldown, self.clock = threshold, cooldown, clock
        self.memory = MemoryStore()
        self.failures = 0
        self.open_until = 0.0

    @property
    def circuit_open(self) -> bool:
        return self.clock() < self.open_until

    async def check(self, key: str, policy: Policy) -> Decision:
        if self.redis is None:
            return self.memory.check(key, policy)
        if not self.circuit_open:
            try:
                decision = await self.redis.check(key, policy)
                self.failures = 0
                return decision
            except (RedisError, OSError) as exc:
                self.failures += 1
                log.warning("redis error failures=%d error=%s", self.failures, exc)
                if self.failures >= self.threshold:
                    self.open_until = self.clock() + self.cooldown
        return self._degraded(key, policy)

    def _degraded(self, key: str, p: Policy) -> Decision:
        if self.on_failure == "local":
            decision = self.memory.check(key, p)
            decision.backend = "local-fallback"
            return decision
        allowed = self.on_failure == "open"
        return Decision(allowed, p.limit, p.limit if allowed else 0,
                        0 if allowed else self.cooldown, p.algo,
                        backend=f"fail-{self.on_failure}")


class HotKeyDetector:
    """Counts the most recent requests seen by this instance. Detection only."""

    def __init__(self, sample: int = 1000, threshold: int = 100):
        self.threshold = threshold
        self._recent: deque = deque()
        self._counts: Counter = Counter()
        self._sample = sample

    def record(self, key: str) -> bool:
        self._recent.append(key)
        self._counts[key] += 1
        if len(self._recent) > self._sample:
            old = self._recent.popleft()
            self._counts[old] -= 1
            if not self._counts[old]:
                del self._counts[old]
        return self._counts[key] >= self.threshold

    def top(self, n: int = 10) -> list:
        return self._counts.most_common(n)
