"""Shared limits across instances.

Redis runs a Lua script to completion without interleaving other commands, so
each read-modify-write is atomic. Scripts read the Redis clock (TIME), so app
servers with different clocks still agree. Every key gets a TTL.

All scripts return {allowed, value, retry_after} with numbers as strings,
because Redis truncates Lua floats to integers.
"""
import math
import uuid

import redis.asyncio as aioredis

from .policies import Decision, Policy

NOW = "local t = redis.call('TIME') local now = t[1] + t[2] / 1000000\n"

SCRIPTS = {
    "fixed_window": NOW + """
local limit, window = tonumber(ARGV[1]), tonumber(ARGV[2])
local index = math.floor(now / window)
local s = redis.call('HMGET', KEYS[1], 'index', 'count')
local count = (tonumber(s[1]) == index) and tonumber(s[2]) or 0
local allowed, retry = 0, 0
if count < limit then count = count + 1 allowed = 1
else retry = (index + 1) * window - now end
redis.call('HSET', KEYS[1], 'index', index, 'count', count)
redis.call('PEXPIRE', KEYS[1], math.ceil(window * 1000))
return {allowed, tostring(count), tostring(retry)}
""",
    "sliding_window_log": NOW + """
local limit, window = tonumber(ARGV[1]), tonumber(ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
local count = redis.call('ZCARD', KEYS[1])
local allowed, retry = 0, 0
if count < limit then
  redis.call('ZADD', KEYS[1], now, ARGV[3])
  count = count + 1 allowed = 1
else
  local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  retry = tonumber(oldest[2]) + window - now
end
redis.call('PEXPIRE', KEYS[1], math.ceil(window * 1000))
return {allowed, tostring(count), tostring(retry)}
""",
    "sliding_window_counter": NOW + """
local limit, window = tonumber(ARGV[1]), tonumber(ARGV[2])
local index = math.floor(now / window)
local s = redis.call('HMGET', KEYS[1], 'index', 'curr', 'prev')
local last = tonumber(s[1]) or index
local curr, prev = tonumber(s[2]) or 0, tonumber(s[3]) or 0
if index ~= last then
  if index == last + 1 then prev = curr else prev = 0 end
  curr = 0
end
local elapsed = now - index * window
local estimate = prev * (1 - elapsed / window) + curr
local allowed, retry = 0, 0
if estimate + 1 <= limit then
  curr = curr + 1 estimate = estimate + 1 allowed = 1
else
  local room = limit - 1 - curr
  if room >= 0 and prev > 0 then retry = math.max(0, window * (1 - room / prev) - elapsed)
  else retry = (window - elapsed) + window * math.max(0, 1 - (limit - 1) / math.max(curr, 1)) end
end
redis.call('HSET', KEYS[1], 'index', index, 'curr', curr, 'prev', prev)
redis.call('PEXPIRE', KEYS[1], math.ceil(window * 2000))
return {allowed, tostring(estimate), tostring(retry)}
""",
    "token_bucket": NOW + """
local cap, rate = tonumber(ARGV[1]), tonumber(ARGV[2])
local s = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens, ts = tonumber(s[1]) or cap, tonumber(s[2]) or now
tokens = math.min(cap, tokens + math.max(0, now - ts) * rate)
local allowed, retry = 0, 0
if tokens >= 1 then tokens = tokens - 1 allowed = 1
else retry = (1 - tokens) / rate end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('PEXPIRE', KEYS[1], math.ceil(cap / rate * 1000) + 1000)
return {allowed, tostring(tokens), tostring(retry)}
""",
    "leaky_bucket": NOW + """
local cap, rate = tonumber(ARGV[1]), tonumber(ARGV[2])
local s = redis.call('HMGET', KEYS[1], 'level', 'ts')
local level, ts = tonumber(s[1]) or 0, tonumber(s[2]) or now
level = math.max(0, level - math.max(0, now - ts) * rate)
local allowed, retry = 0, 0
if level + 1 <= cap then level = level + 1 allowed = 1
else retry = (level + 1 - cap) / rate end
redis.call('HSET', KEYS[1], 'level', tostring(level), 'ts', tostring(now))
redis.call('PEXPIRE', KEYS[1], math.ceil(cap / rate * 1000) + 1000)
return {allowed, tostring(level), tostring(retry)}
""",
}


class RedisStore:
    name = "redis"

    def __init__(self, url: str, timeout: float = 0.25, prefix: str = "rl"):
        # A short timeout: a slow limiter must not become a slow API.
        self.client = aioredis.from_url(url, decode_responses=True, socket_timeout=timeout,
                                        socket_connect_timeout=timeout)
        self.prefix = prefix
        self._scripts = {a: self.client.register_script(s) for a, s in SCRIPTS.items()}

    async def check(self, key: str, p: Policy) -> Decision:
        window_based = p.algo not in ("token_bucket", "leaky_bucket")
        args = [p.limit, p.window if window_based else p.rate]
        if p.algo == "sliding_window_log":
            args.append(uuid.uuid4().hex)  # unique member, even within one microsecond
        allowed, value, retry = await self._scripts[p.algo](
            keys=[f"{self.prefix}:{p.algo}:{key}"], args=args)
        value = float(value)
        if p.algo == "token_bucket":
            remaining, details = value, {"tokens": round(value, 2), "capacity": p.limit}
        elif p.algo == "leaky_bucket":
            remaining, details = p.limit - value, {"level": round(value, 2), "capacity": p.limit}
        else:
            name = "approx_count" if p.algo == "sliding_window_counter" else "count"
            remaining, details = p.limit - value, {name: round(value, 2)}
        return Decision(bool(allowed), p.limit, max(0, math.floor(remaining)), float(retry),
                        p.algo, backend="redis", details=details)

    async def ping(self) -> bool:
        return await self.client.ping()

    async def close(self) -> None:
        await self.client.aclose()
