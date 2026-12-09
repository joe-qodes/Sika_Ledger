"""Chaos experiment for NFR-5 (Bit 14): kill services mid-transfer, then check nothing broke.

    python loadtest/chaos.py --key sk_...

While internal transfers and payouts are flowing, it SIGKILLs (no clean shutdown)
the api, the payout consumer, the relay and the database, one after another, and
starts each again as an orchestrator would. Then it waits for the recovery job
and checks the claims of NFR-5, NFR-2 and the ledger invariants.
"""

import argparse
import random
import subprocess
import threading
import time
import uuid

import httpx
import psycopg

DSN = "postgresql://sika:sika-stack-password@localhost:5434/sika"
PAYEE = "0244999000"
KILLS = [  # (seconds after start, service, seconds down)
    (6, "api", 3),
    (12, "payouts", 4),
    (18, "relay", 3),
    (24, "stack-db", 4),
]


def compose(*args):
    # Fixed arguments from this script, as a list (no shell); docker is found on PATH.
    return subprocess.run(  # noqa: S603
        ["docker", "compose", "--profile", "app", *args],  # noqa: S607
        capture_output=True,
        text=True,
    )


def post(http, key, idempotency_key, body):
    """Like a real client app: on failure, retry with the SAME idempotency key."""
    for _ in range(60):
        try:
            response = http.post(
                "/v1/transfers",
                json=body,
                headers={"Authorization": f"Bearer {key}", "Idempotency-Key": idempotency_key},
            )
            if response.status_code < 500:
                return response
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise RuntimeError(f"gave up on {idempotency_key}")


def internal_load(url, key, stop_at, acknowledged, lock):
    rng = random.Random()  # noqa: S311  (picking wallets, not security)
    with httpx.Client(base_url=url, timeout=10) as http:
        while time.time() < stop_at:
            a, b = rng.sample(range(200), 2)
            body = {
                "source": f"wallet:load-{a:03d}",
                "destination": f"wallet:load-{b:03d}",
                "amount": 100,
                "currency": "GHS",
            }
            response = post(http, key, uuid.uuid4().hex, body)
            with lock:
                acknowledged.append((response.json()["id"], response.json()["status"]))


def payout_load(url, key, count, acknowledged, lock):
    with httpx.Client(base_url=url, timeout=10) as http:
        for i in range(count):
            body = {
                "source": f"wallet:load-{i % 200:03d}",
                "amount": 1_000,
                "currency": "GHS",
                "payout": {"provider": "volta-wallet", "account_number": PAYEE},
            }
            response = post(http, key, f"chaos-payout-{uuid.uuid4().hex}", body)
            with lock:
                acknowledged.append((response.json()["id"], response.json()["status"]))
            time.sleep(0.5)


def chaos(started):
    for at, service, down in KILLS:
        time.sleep(max(0, started + at - time.time()))
        compose("kill", "-s", "SIGKILL", service)
        print(f"  t={at:>2}s  killed {service}", flush=True)
        time.sleep(down)
        compose("start", service)
        print(f"  t={at + down:>2}s  restarted {service}", flush=True)


def unfinished(conn):
    return conn.execute(
        "SELECT count(*) FROM transfers_transfer WHERE state IN ('initiated', 'reserved')"
    ).fetchone()[0]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--key", required=True)
    parser.add_argument("--payouts", type=int, default=40)
    args = parser.parse_args()

    compose("exec", "-T", "volta", "python", "-c",
            "import httpx; httpx.post('http://127.0.0.1:9001/_accounts', "
            f"json={{'number': '{PAYEE}', 'name': 'Chaos Payee'}})")  # fmt: skip
    with psycopg.connect(DSN) as conn:
        start_id = conn.execute("SELECT count(*) FROM transfers_transfer").fetchone()[0]

    internal_acks, payout_acks, lock = [], [], threading.Lock()
    started = time.time()
    threads = [
        threading.Thread(
            target=internal_load, args=(args.url, args.key, started + 30, internal_acks, lock)
        )
        for _ in range(8)
    ] + [  # fmt: skip
        threading.Thread(
            target=payout_load, args=(args.url, args.key, args.payouts, payout_acks, lock)
        ),
        threading.Thread(target=chaos, args=(started,)),
    ]
    print("Load running; killing services:")
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print(
        f"Load finished: {len(internal_acks)} internal + {len(payout_acks)} payouts acknowledged."
    )

    print("Waiting for the recovery job to finish everything...")
    deadline = time.time() + 240
    while True:
        try:
            with psycopg.connect(DSN, autocommit=True) as conn:
                left = unfinished(conn)
        except psycopg.OperationalError:
            left = -1
        if left == 0 or time.time() > deadline:
            break
        time.sleep(5)
    print(f"  unfinished after {time.time() - started:.0f}s: {left}")

    results = check(internal_acks, payout_acks, start_id)
    for ok, claim in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {claim}")
    raise SystemExit(0 if all(ok for ok, _ in results) else 1)


def check(internal_acks, payout_acks, start_id):
    results = []
    with psycopg.connect(DSN, autocommit=True) as conn:
        results.append((unfinished(conn) == 0, "NFR-5: every transfer reached a final state"))

        states = dict(conn.execute("SELECT id::text, state FROM transfers_transfer").fetchall())
        acked = internal_acks + payout_acks
        missing = [i for i, _ in acked if i not in states]
        results.append((not missing, f"every acknowledged transfer exists ({len(acked)} checked)"))
        regressed = [i for i, s in acked if s == "completed" and states.get(i) != "completed"]
        results.append((not regressed, "no transfer acknowledged as completed was lost"))

        accepted = conn.execute(
            """SELECT count(*), coalesce(sum(t.amount), 0) FROM providers_payout p
               JOIN transfers_transfer t ON t.id = p.transfer_id
               WHERE p.account_number = %s AND p.status = 'accepted'""",
            [PAYEE],
        ).fetchone()
        created = conn.execute(
            "SELECT count(*) FROM providers_payout WHERE account_number = %s", [PAYEE]
        ).fetchone()[0]
        results.append(
            (
                created == len(payout_acks),
                f"NFR-2: {created} payouts for {len(payout_acks)} requests",
            )
        )

    at_provider = compose(
        "exec", "-T", "volta", "python", "-c",
        f"import httpx; print(httpx.get('http://127.0.0.1:9001/_accounts/{PAYEE}').json()['balance'])",
    ).stdout.strip()  # fmt: skip
    results.append(
        (
            at_provider == str(accepted[1]),
            f"provider received {at_provider} = our {accepted[0]} accepted payouts ({accepted[1]})",
        )
    )
    verify = compose("exec", "-T", "api", "python", "manage.py", "verify_ledger")
    results.append((verify.returncode == 0, "verify_ledger: all invariants hold"))
    reconcile = compose(
        "exec", "-T", "api", "python", "manage.py", "reconcile", "--provider", "volta-wallet"
    )
    results.append(
        (reconcile.returncode == 0, "reconciliation with the provider: no critical breaks")
    )
    return results


if __name__ == "__main__":
    main()
