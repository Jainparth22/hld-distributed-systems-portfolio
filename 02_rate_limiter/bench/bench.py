"""Decisions per second against one Redis. Numbers describe only the machine it ran on.

    REDIS_URL=redis://127.0.0.1:6379/0 python -m bench.bench
"""
import asyncio
import os
import platform
import time

from app.policies import ALGORITHMS, DEFAULT_POLICIES
from app.redis_store import RedisStore

TOTAL, CONCURRENCY = 5000, 50


async def main():
    store = RedisStore(os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"), timeout=5,
                       prefix="bench")
    print(f"{platform.system()} python={platform.python_version()} "
          f"requests={TOTAL} concurrency={CONCURRENCY}")
    for algo in ALGORITHMS:
        latencies = []

        async def worker(n):
            for i in range(TOTAL // CONCURRENCY):
                start = time.perf_counter()
                await store.check(f"{n}-{i % 20}", DEFAULT_POLICIES[algo])
                latencies.append(time.perf_counter() - start)

        start = time.perf_counter()
        await asyncio.gather(*[worker(n) for n in range(CONCURRENCY)])
        elapsed = time.perf_counter() - start
        latencies.sort()
        print(f"{algo:24} {TOTAL / elapsed:8.0f}/s  p50={latencies[len(latencies) // 2] * 1000:.1f}ms "
              f"p99={latencies[int(len(latencies) * .99)] * 1000:.1f}ms")
    await store.close()


asyncio.run(main())
