"""Check the ledger's invariants. Exits 1 if any is broken.

Run it after anything stressful (a load test, a migration, an incident):
fast is worthless if the money is wrong.
"""

from django.core.management.base import BaseCommand, CommandError

from ledger.models import JournalEntry, Posting
from ledger.services import find_balance_mismatches, get_total_of_all_balances
from security.audit import verify_chain
from transfers.models import Transfer
from transfers.services import find_suspense_mismatch


class Command(BaseCommand):
    help = "Verify ledger invariants (INV-1, INV-2, cached balances, INV-7, audit chain)."

    def handle(self, *args, **opts):
        problems = []
        total = get_total_of_all_balances()
        if total != 0:
            problems.append(f"INV-2: all balances sum to {total}, not 0")
        mismatches = find_balance_mismatches()
        if mismatches:
            problems.append(
                f"cached balance differs from postings for {len(mismatches)} account(s)"
            )
        suspense = find_suspense_mismatch()
        if suspense:
            problems.append(f"INV-7: suspense {suspense[0]} != reserved transfers {suspense[1]}")
        if audit_problems := verify_chain():
            problems.append(f"audit chain: {len(audit_problems)} problem(s)")

        self.stdout.write(
            f"{JournalEntry.objects.count()} entries, {Posting.objects.count()} postings, "
            f"{Transfer.objects.count()} transfers checked."
        )
        for problem in problems:
            self.stderr.write(f"BROKEN {problem}")
        if problems:
            raise CommandError(f"{len(problems)} invariant(s) broken")
        self.stdout.write("All invariants hold: balances sum to 0, caches match, suspense matches.")
