"""Importing settlement reports and reconciling them (Bit 10, ADR-0012).

Reconciliation asks one question about every payout, from both sides:

    Did the money really go where our ledger says it went?

It does NOT trust our own code to have got it right. That's the point:
it's an independent check that catches what everything else missed,
including our own bugs, a provider's bugs, and fraud.
"""

import csv
import hashlib
import io
from collections import defaultdict
from datetime import date, datetime, timedelta

import httpx
from django.conf import settings
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from ledger.models import Account
from providers.models import Payout
from providers.payouts import settlement_code
from transfers.models import TransferState

from .models import Break, BreakKind, ReconciliationRun, ReportLine, SettlementReport

REPORT_COLUMNS = [
    "reference",
    "provider_reference",
    "account_number",
    "amount",
    "currency",
    "status",
    "processed_at",
]
# A completed payout missing from every report is only a break after this long:
# the provider may simply not have sent the report that contains it yet.
REPORT_GRACE = timedelta(hours=48)


class ReportFormatError(Exception):
    """The file can't be trusted. Nothing from it is stored."""


# --- Getting and storing reports -------------------------------------------------------


def fetch_report(provider: str, report_date: date) -> str:
    """Download a provider's settlement report (real providers often use SFTP instead)."""
    base_url = settings.PROVIDERS[provider]["base_url"]
    response = httpx.get(
        f"{base_url}/reports/settlement", params={"date": report_date.isoformat()}, timeout=30
    )
    response.raise_for_status()
    return response.text


def parse_report(raw: str) -> list[dict]:
    """Parse strictly. One bad line rejects the WHOLE file.

    A half-imported report is worse than none: it would make every payout
    in the missing half look like a break.
    """
    reader = csv.DictReader(io.StringIO(raw))
    if reader.fieldnames != REPORT_COLUMNS:
        raise ReportFormatError(f"unexpected columns: {reader.fieldnames}")
    lines = []
    for line_number, row in enumerate(reader, start=2):  # line 1 is the header
        try:
            if row["status"] != "credited":
                raise ValueError(f"unknown status {row['status']!r}")
            if not row["amount"].isdigit():  # integers only: "30.00" is refused
                raise ValueError(f"amount must be whole pesewas, got {row['amount']!r}")
            lines.append(
                {
                    "line_number": line_number,
                    "reference": _required(row, "reference"),
                    "provider_reference": _required(row, "provider_reference"),
                    "account_number": _required(row, "account_number"),
                    "amount": int(row["amount"]),
                    "currency": _required(row, "currency"),
                    "processed_at": datetime.fromisoformat(row["processed_at"]),
                }
            )
        except (ValueError, TypeError) as error:
            raise ReportFormatError(f"line {line_number}: {error}") from error
    return lines


def import_report(provider: str, report_date: date, raw: str) -> SettlementReport:
    """Store a report and its lines. Importing the same file twice is a no-op."""
    lines = parse_report(raw)  # before touching the database
    digest = hashlib.sha256(raw.encode()).hexdigest()
    with transaction.atomic():
        report, created = SettlementReport.objects.get_or_create(
            provider=provider,
            report_date=report_date,
            sha256=digest,
            defaults={
                "raw": raw,
                "line_count": len(lines),
                "total_amount": sum(line["amount"] for line in lines),
            },
        )
        if created:
            ReportLine.objects.bulk_create(ReportLine(report=report, **line) for line in lines)
    return report


def latest_report_lines(provider: str):
    """Lines of the newest version of each day's report."""
    newest = (
        SettlementReport.objects.filter(provider=provider)
        .values("report_date")
        .annotate(newest_id=Max("id"))
        .values("newest_id")
    )
    return ReportLine.objects.filter(report_id__in=newest)


# --- Matching -------------------------------------------------------------------------------


def reconcile(provider: str, *, now=None) -> ReconciliationRun:
    """Compare all our payouts to this provider with all its report lines."""
    now = now or timezone.now()
    theirs = defaultdict(list)
    for line in latest_report_lines(provider):
        theirs[line.reference].append(line)
    ours = {
        str(p.transfer_id): p
        for p in Payout.objects.filter(provider=provider).select_related("transfer")
    }

    run = ReconciliationRun(provider=provider)
    breaks = []

    def found(kind, reference="", ours_=None, theirs_=None, details=""):
        breaks.append(
            Break(
                kind=kind,
                reference=reference,
                our_amount=ours_,
                their_amount=theirs_,
                details=details[:300],
            )
        )

    # 1. Everything the provider says it paid.
    for reference, lines in theirs.items():
        line = lines[0]
        if len(lines) > 1:
            found(
                BreakKind.DUPLICATE_IN_REPORT,
                reference,
                None,
                sum(x.amount for x in lines),
                f"{len(lines)} lines: " + ", ".join(x.provider_reference for x in lines),
            )
            continue
        payout = ours.get(reference)
        if payout is None:
            found(
                BreakKind.UNKNOWN_TO_US,
                reference,
                None,
                line.amount,
                f"provider paid {line.account_number}; we never sent this",
            )
            continue
        transfer = payout.transfer
        if line.amount != transfer.amount:
            found(BreakKind.AMOUNT_MISMATCH, reference, transfer.amount, line.amount)
        elif line.currency != transfer.currency:
            found(
                BreakKind.CURRENCY_MISMATCH,
                reference,
                transfer.amount,
                line.amount,
                f"ours {transfer.currency}, theirs {line.currency}",
            )
        elif transfer.state == TransferState.REVERSED:
            found(
                BreakKind.PAID_BUT_REVERSED,
                reference,
                transfer.amount,
                line.amount,
                "we refunded the sender, but the provider paid the receiver",
            )
        elif transfer.state == TransferState.RESERVED:
            found(
                BreakKind.PAID_BUT_NOT_COMPLETED,
                reference,
                transfer.amount,
                line.amount,
                f"our payout is {payout.status}; this report is evidence it was paid",
            )
        elif transfer.state == TransferState.COMPLETED:
            run.matched += 1

    # 2. Everything WE say was paid, but the provider doesn't mention.
    for reference, payout in ours.items():
        transfer = payout.transfer
        if transfer.state != TransferState.COMPLETED or reference in theirs:
            continue
        if transfer.updated_at > now - REPORT_GRACE:
            run.awaiting_report += 1  # probably in a report we haven't received yet
        else:
            found(
                BreakKind.MISSING_AT_PROVIDER,
                reference,
                transfer.amount,
                None,
                f"completed {transfer.updated_at:%Y-%m-%d %H:%M}; in no report",
            )

    # 3. Totals: our own ledger must agree with our own payouts.
    run.our_total = sum(
        p.transfer.amount for p in ours.values() if p.transfer.state == TransferState.COMPLETED
    )
    run.their_total = sum(line.amount for lines in theirs.values() for line in lines)
    account = Account.objects.filter(code=settlement_code(provider)).first()
    run.settlement_balance = account.balance if account else 0
    if run.settlement_balance != run.our_total:
        found(
            BreakKind.LEDGER_INCONSISTENT,
            "",
            run.our_total,
            run.settlement_balance,
            "settlement account balance differs from our completed payouts",
        )

    with transaction.atomic():
        run.breaks_found = len(breaks)
        run.save()
        for b in breaks:
            b.run = run
        Break.objects.bulk_create(breaks)
    return run


def _required(row: dict, column: str) -> str:
    value = (row.get(column) or "").strip()
    if not value:
        raise ValueError(f"{column} is empty")
    return value
