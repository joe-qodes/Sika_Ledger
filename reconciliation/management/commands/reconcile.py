"""Fetch a provider's settlement report, import it, and reconcile.

    python manage.py reconcile --provider volta-wallet                 # today's report (UTC)
    python manage.py reconcile --provider volta-wallet --date 2026-12-08
    python manage.py reconcile --provider volta-wallet --file report.csv --date 2026-12-08

Exits with status 1 if there are critical breaks, so a scheduler can raise an alert.
"""

from datetime import UTC, date, datetime
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from reconciliation.models import CRITICAL_KINDS
from reconciliation.services import ReportFormatError, fetch_report, import_report, reconcile


def money(amount):
    if amount is None:
        return "-"
    sign = "-" if amount < 0 else ""
    cedis, pesewas = divmod(abs(amount), 100)
    return f"{sign}{cedis:,}.{pesewas:02d}"


class Command(BaseCommand):
    help = "Import a provider settlement report and reconcile it against our payouts."

    def add_arguments(self, parser):
        parser.add_argument("--provider", required=True)
        parser.add_argument("--date", type=date.fromisoformat, default=None)
        parser.add_argument("--file", type=Path, default=None, help="import a local CSV instead")

    def handle(self, *args, **opts):
        provider = opts["provider"]
        report_date = opts["date"] or datetime.now(UTC).date()
        raw = (
            opts["file"].read_text(encoding="utf-8")
            if opts["file"]
            else fetch_report(provider, report_date)
        )
        try:
            report = import_report(provider, report_date, raw)
        except ReportFormatError as error:
            raise CommandError(f"report rejected, nothing imported: {error}") from error
        self.stdout.write(
            f"Report {provider} {report_date}: {report.line_count} lines, "
            f"GHS {money(report.total_amount)}"
        )

        run = reconcile(provider)
        self.stdout.write(
            f"Matched {run.matched}, awaiting report {run.awaiting_report}, "
            f"breaks {run.breaks_found}\n"
            f"Our completed payouts GHS {money(run.our_total)} | "
            f"provider reports GHS {money(run.their_total)} | "
            f"settlement account GHS {money(run.settlement_balance)}"
        )
        critical = 0
        for b in run.breaks.order_by("kind", "reference"):
            flag = "CRITICAL" if b.kind in CRITICAL_KINDS else "warning "
            critical += b.kind in CRITICAL_KINDS
            self.stdout.write(
                f"  {flag} {b.kind:<24} {b.reference[:8] or '-':<8} "
                f"ours {money(b.our_amount):>8}  theirs {money(b.their_amount):>8}  {b.details}"
            )
        if critical:
            raise CommandError(f"{critical} critical break(s): investigate before settling")
