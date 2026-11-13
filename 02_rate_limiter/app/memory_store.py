"""Single-process implementations. Limits apply to THIS instance only."""
import math
import threading
import time
from collections import OrderedDict, deque

from .policies import Decision, Policy


class MemoryStore:
    name = "memory"

    def __init__(self, clock=time.time, max_keys: int = 10_000):
        self.clock = clock
        self.max_keys = max_keys
        self._state: OrderedDict = OrderedDict()  # least recently used first
        self._lock = threading.Lock()

    def check(self, key: str, policy: Policy) -> Decision:
        with self._lock:  # makes each read-modify-write atomic within the process
            state_key = (policy.algo, key)
            state = self._state.pop(state_key, None)
            state, decision = getattr(self, f"_{policy.algo}")(state, policy, self.clock())
            self._state[state_key] = state
            while len(self._state) > self.max_keys:  # bounded memory
                self._state.popitem(last=False)
            return decision

    def _fixed_window(self, state, p: Policy, now):
        index = math.floor(now / p.window)
        count = state[1] if state and state[0] == index else 0
        allowed = count < p.limit
        count += allowed
        retry = 0 if allowed else (index + 1) * p.window - now
        return (index, count), Decision(allowed, p.limit, p.limit - count, retry, p.algo,
                                        details={"count": count})

    def _sliding_window_log(self, state, p: Policy, now):
        log = state if state is not None else deque()
        while log and log[0] <= now - p.window:
            log.popleft()
        allowed = len(log) < p.limit
        if allowed:
            log.append(now)
        retry = 0 if allowed else log[0] + p.window - now
        return log, Decision(allowed, p.limit, p.limit - len(log), retry, p.algo,
                             details={"count": len(log)})

    def _sliding_window_counter(self, state, p: Policy, now):
        index = math.floor(now / p.window)
        last, curr, prev = state if state else (index, 0, 0)
        if index != last:
            # The previous window only counts if it is the one immediately before.
            prev = curr if index == last + 1 else 0
            curr = 0
        elapsed = now - index * p.window
        estimate = prev * (1 - elapsed / p.window) + curr
        allowed = estimate + 1 <= p.limit
        if allowed:
            curr += 1
            estimate += 1
        retry = 0 if allowed else counter_retry(prev, curr, elapsed, p)
        return (index, curr, prev), Decision(
            allowed, p.limit, max(0, math.floor(p.limit - estimate)), retry, p.algo,
            details={"approx_count": round(estimate, 2)})

    def _token_bucket(self, state, p: Policy, now):
        tokens, ts = state if state else (float(p.limit), now)
        tokens = min(p.limit, tokens + max(0.0, now - ts) * p.rate)
        allowed = tokens >= 1
        tokens -= allowed
        retry = 0 if allowed else (1 - tokens) / p.rate
        return (tokens, now), Decision(allowed, p.limit, math.floor(tokens), retry, p.algo,
                                       details={"tokens": round(tokens, 2), "capacity": p.limit})

    def _leaky_bucket(self, state, p: Policy, now):
        """Leaky bucket as a meter: it rejects overflow, it does not queue requests."""
        level, ts = state if state else (0.0, now)
        level = max(0.0, level - max(0.0, now - ts) * p.rate)
        allowed = level + 1 <= p.limit
        level += allowed
        retry = 0 if allowed else (level + 1 - p.limit) / p.rate
        return (level, now), Decision(allowed, p.limit, math.floor(p.limit - level), retry,
                                      p.algo, details={"level": round(level, 2),
                                                       "capacity": p.limit})


def counter_retry(prev, curr, elapsed, p: Policy) -> float:
    """Time until the weighted estimate leaves room for one more request."""
    room = p.limit - 1 - curr
    if room >= 0 and prev:
        return max(0.0, p.window * (1 - room / prev) - elapsed)
    # The current window alone is full: wait for it to become the previous one
    # and then decay far enough.
    return (p.window - elapsed) + p.window * max(0.0, 1 - (p.limit - 1) / max(curr, 1))
