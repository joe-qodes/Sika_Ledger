"""Reconciliation: our records vs. the provider's settlement reports (Bit 10, ADR-0012).

SettlementReport / ReportLine
    A provider's report, stored exactly as received (plus a SHA-256 of the
    raw file). Reports are evidence, so they are never edited. A corrected
    report for the same day is stored as a new version.

ReconciliationRun / Break
    One run compares ALL our payouts with ALL report lines for a provider,
    matched by reference (our transfer id). Each run keeps its own list of
    breaks (differences), so the history shows when a break appeared and when
    it went away. The open breaks are those of the latest run.
"""

from django.db import models


class SettlementReport(models.Model):
    provider = models.CharField(max_length=50)
    report_date = models.DateField()
    sha256 = models.CharField(max_length=64)
    raw = models.TextField()  # the file exactly as received
    line_count = models.PositiveIntegerField()
    total_amount = models.BigIntegerField()
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # The same file imported twice is one report; a different file is a new version.
            models.UniqueConstraint(
                fields=["provider", "report_date", "sha256"], name="report_once_per_content"
            )
        ]
        ordering = ["provider", "report_date", "id"]

    def __str__(self):
        return f"{self.provider} {self.report_date} ({self.line_count} lines)"


class ReportLine(models.Model):
    report = models.ForeignKey(SettlementReport, on_delete=models.PROTECT, related_name="lines")
    line_number = models.PositiveIntegerField()
    reference = models.CharField(max_length=100)
    provider_reference = models.CharField(max_length=100)
    account_number = models.CharField(max_length=30)
    amount = models.BigIntegerField()
    currency = models.CharField(max_length=3)
    processed_at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=["reference"])]


class ReconciliationRun(models.Model):
    provider = models.CharField(max_length=50)
    ran_at = models.DateTimeField(auto_now_add=True)
    matched = models.PositiveIntegerField(default=0)
    awaiting_report = models.PositiveIntegerField(default=0)  # too recent to expect in a report
    breaks_found = models.PositiveIntegerField(default=0)
    our_total = models.BigIntegerField(default=0)  # sum of our completed payouts
    their_total = models.BigIntegerField(default=0)  # sum of the provider's report lines
    settlement_balance = models.BigIntegerField(default=0)  # what our ledger says we owe them

    def __str__(self):
        return f"{self.provider} run {self.ran_at:%Y-%m-%d %H:%M}: {self.breaks_found} break(s)"


class BreakKind(models.TextChoices):
    # The provider paid, but our ledger refunded the sender: money lost.
    PAID_BUT_REVERSED = "paid_but_reversed", "Provider paid, we reversed"
    # We recorded a payout the provider says it never made: money owed to a customer.
    MISSING_AT_PROVIDER = "missing_at_provider", "We completed, provider has no record"
    # The provider paid something with our reference that we never sent.
    UNKNOWN_TO_US = "unknown_to_us", "Provider paid, we have no such payout"
    AMOUNT_MISMATCH = "amount_mismatch", "Amounts differ"
    CURRENCY_MISMATCH = "currency_mismatch", "Currencies differ"
    DUPLICATE_IN_REPORT = "duplicate_in_report", "Provider reports the same reference twice"
    # Provider paid; our transfer is still undecided. Evidence for the status check.
    PAID_BUT_NOT_COMPLETED = "paid_but_not_completed", "Provider paid, we are still waiting"
    # Our own ledger disagrees with our own payouts: a bug in OUR system.
    LEDGER_INCONSISTENT = "ledger_inconsistent", "Settlement balance != our completed payouts"


# Breaks where money has already gone to the wrong place.
CRITICAL_KINDS = {
    BreakKind.PAID_BUT_REVERSED,
    BreakKind.MISSING_AT_PROVIDER,
    BreakKind.UNKNOWN_TO_US,
    BreakKind.AMOUNT_MISMATCH,
    BreakKind.CURRENCY_MISMATCH,
    BreakKind.DUPLICATE_IN_REPORT,
    BreakKind.LEDGER_INCONSISTENT,
}


class Break(models.Model):
    run = models.ForeignKey(ReconciliationRun, on_delete=models.PROTECT, related_name="breaks")
    kind = models.CharField(max_length=32, choices=BreakKind.choices)
    reference = models.CharField(max_length=100, blank=True)
    our_amount = models.BigIntegerField(null=True)
    their_amount = models.BigIntegerField(null=True)
    details = models.CharField(max_length=300, blank=True)

    @property
    def is_critical(self) -> bool:
        return self.kind in CRITICAL_KINDS

    def __str__(self):
        return f"{self.kind} {self.reference}"
