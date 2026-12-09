"""Check the audit log's hash chain. Exits 1 if anything was changed or removed."""

from django.core.management.base import BaseCommand, CommandError

from security.audit import verify_chain
from security.models import AuditEvent


class Command(BaseCommand):
    help = "Verify the audit log hash chain."

    def handle(self, *args, **opts):
        problems = verify_chain()
        for problem in problems:
            self.stderr.write(problem)
        if problems:
            raise CommandError(f"audit log is NOT intact: {len(problems)} problem(s)")
        last = AuditEvent.objects.order_by("-id").first()
        head = last.hash[:16] if last else "(empty)"
        self.stdout.write(f"Audit log intact: {AuditEvent.objects.count()} events, head {head}")
