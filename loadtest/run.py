"""A small load generator for POST /v1/transfers (Bit 13).

    python loadtest/run.py --key sk_... --concurrency 1 5 10 20 40 --seconds 20

For each concurrency level, that many threads send transfers back to back
(a "closed" workload: each waits for its answer before sending again) between
random pairs of the 200 load-test wallets. Reports throughput and latency
percentiles, and samples what PostgreSQL sessions are waiting on.
"""

import argparse
import random
import statistics
import threading
import time
import uuid
from collections import Counter

import httpx
import psycopg

WAITS_SQL = """
    SELECT coalesce(wait_event_type || ':' || wait_event, 'running') AS waiting_on, count(*)
    FROM pg_stat_activity
    WHERE datname = 'sika' AND state = 'active' AND pid <> pg_backend_pid()
    GROUP BY 1
"""


def worker(base_url, key, stop_at, results, lock):
    rng = random.Random()  # noqa: S311  (picking wallets, not security)
    with httpx.Client(base_url=base_url, timeout=30) as http:
        while time.perf_counter() < stop_at:
            source, destination = rng.sample(range(200), 2)
            body = {
                "source": f"wallet:load-{source:03d}",
                "destination": f"wallet:load-{destination:03d}",
                "amount": 100,
                "currency": "GHS",
            }
            started = time.perf_counter()
            try:
                status = http.post(
                    "/v1/transfers",
                    json=body,
                    headers={"Authorization": f"Bearer {key}", "Idempotency-Key": uuid.uuid4().hex},
                ).status_code
            except httpx.HTTPError as error:
                status = type(error).__name__
            with lock:
                results.append((status, time.perf_counter() - started))


def sample_waits(dsn, stop_at, waits):
    with psycopg.connect(dsn, autocommit=True) as conn:
        while time.perf_counter() < stop_at:
            for waiting_on, count in conn.execute(WAITS_SQL):
                waits[waiting_on] += count
            time.sleep(0.05)


def percentile(sorted_values, p):
    return sorted_values[min(len(sorted_values) - 1, int(p / 100 * len(sorted_values)))]


def run_level(args, concurrency):
    results, lock, waits = [], threading.Lock(), Counter()
    stop_at = time.perf_counter() + args.seconds
    threads = [
        threading.Thread(target=worker, args=(args.url, args.key, stop_at, results, lock))
        for _ in range(concurrency)
    ]
    threads.append(threading.Thread(target=sample_waits, args=(args.dsn, stop_at, waits)))
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    ok = sorted(d for s, d in results if s == 201)
    statuses = Counter(s for s, _ in results)
    total_waits = sum(waits.values()) or 1
    top_waits = ", ".join(f"{w} {100 * n // total_waits}%" for w, n in waits.most_common(3))
    if not ok:
        return f"{concurrency:>4} | no successes: {dict(statuses)}"
    ms = lambda v: f"{v * 1000:7.1f}"  # noqa: E731
    return (
        f"{concurrency:>4} | {len(ok) / args.seconds:7.1f} | {ms(statistics.median(ok))} | "
        f"{ms(percentile(ok, 95))} | {ms(percentile(ok, 99))} | {dict(statuses)} | {top_waits}"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--key", required=True)
    parser.add_argument(
        "--dsn", default="postgresql://sika:sika-stack-password@localhost:5434/sika"
    )
    parser.add_argument("--concurrency", type=int, nargs="+", default=[1, 5, 10, 20, 40])
    parser.add_argument("--seconds", type=float, default=20)
    args = parser.parse_args()

    print("conc | tx/s    | p50 ms  | p95 ms  | p99 ms  | statuses | database sessions waiting on")
    for level in args.concurrency:
        print(run_level(args, level), flush=True)


if __name__ == "__main__":
    main()
