"""Send many credits to a misbehaving simulated provider and compare what we
were told with what really happened.

Usage:  python manage.py chaos_credits --count 300 --seed 1
"""

import time
from collections import Counter

import httpx
from django.core.management.base import BaseCommand

from provider_sim.server import BackgroundProvider
from providers.client import Outcome, ProviderClient


class Command(BaseCommand):
    help = "Chaos run against a simulated provider: our outcome vs. the provider's truth."

    def add_arguments(self, parser):
        parser.add_argument("--count", type=int, default=300)
        parser.add_argument("--seed", type=int, default=1)
        parser.add_argument("--fail-before", type=float, default=0.10)
        parser.add_argument("--fail-after", type=float, default=0.10)
        parser.add_argument("--slow", type=float, default=0.05)
        parser.add_argument("--attempts", type=int, default=3)

    def handle(self, *args, **opts):
        provider = BackgroundProvider().start()
        try:
            self._run(provider, opts)
        finally:
            provider.stop()

    def _run(self, provider, opts):
        base = provider.base_url
        httpx.post(f"{base}/_accounts", json={"number": "0241234567", "name": "Kofi"})
        httpx.put(
            f"{base}/_chaos",
            json={
                "fail_before_rate": opts["fail_before"],
                "fail_after_rate": opts["fail_after"],
                "slow_rate": opts["slow"],
                "slow_ms": 300,
                "seed": opts["seed"],
            },
        )
        client = ProviderClient(
            base, timeout=0.1, max_attempts=opts["attempts"], sleep=lambda s: None
        )

        results = {}
        for i in range(opts["count"]):
            ref = f"chaos-{i}"
            results[ref] = client.send_credit(
                reference=ref, account_number="0241234567", amount=100, currency="GHS"
            )

        time.sleep(0.5)  # let slow requests finish on the provider's side

        credited = {r for r, c in provider.state.credits.items() if c["status_code"] == 201}
        table = Counter(
            (result.outcome.value, "credited" if ref in credited else "not credited")
            for ref, result in results.items()
        )
        attempts = Counter(r.attempts for r in results.values())

        self.stdout.write(
            f"\n{opts['count']} credits, fail_before={opts['fail_before']}, "
            f"fail_after={opts['fail_after']}, slow={opts['slow']}, "
            f"max attempts={opts['attempts']}, seed={opts['seed']}\n"
        )
        self.stdout.write(f"{'we were told':<14}{'credited':>10}{'not credited':>14}{'total':>8}")
        for outcome in (Outcome.ACCEPTED, Outcome.REJECTED, Outcome.UNKNOWN):
            yes = table[(outcome.value, "credited")]
            no = table[(outcome.value, "not credited")]
            self.stdout.write(f"{outcome.value:<14}{yes:>10}{no:>14}{yes + no:>8}")

        balance = provider.state.accounts["0241234567"]["balance"]
        self.stdout.write(
            f"\nAttempts per credit: {dict(sorted(attempts.items()))}"
            f"\nProvider balance: {balance} = {len(credited)} credits x 100"
            f" -> {'no double credits' if balance == 100 * len(credited) else 'DOUBLE CREDIT!'}"
        )
