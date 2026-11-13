"""The five algorithms' parameters, and the shape of a decision."""
from dataclasses import dataclass, field

ALGORITHMS = ("fixed_window", "sliding_window_log", "sliding_window_counter",
              "token_bucket", "leaky_bucket")


@dataclass(frozen=True)
class Policy:
    algo: str
    limit: int            # window algorithms: requests per window; buckets: capacity
    window: float = 10.0  # window algorithms only, seconds
    rate: float = 0.5     # buckets only: tokens refilled (or units leaked) per second


DEFAULT_POLICIES = {
    "fixed_window": Policy("fixed_window", 5, window=10),
    "sliding_window_log": Policy("sliding_window_log", 5, window=10),
    "sliding_window_counter": Policy("sliding_window_counter", 5, window=10),
    "token_bucket": Policy("token_bucket", 5, rate=0.5),
    "leaky_bucket": Policy("leaky_bucket", 10, rate=1.0),
}


@dataclass
class Decision:
    allowed: bool
    limit: int
    remaining: int
    retry_after: float      # seconds until a retry can succeed; 0 if allowed
    algo: str
    backend: str = "memory"
    details: dict = field(default_factory=dict)  # count / tokens / level, per algorithm
