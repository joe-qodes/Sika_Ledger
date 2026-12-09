"""The audit log is append-only (Bit 12). Reuses ledger_forbid_change() from ledger 0002.

This stops the application. A database superuser can still disable the
trigger; the hash chain (security/audit.py) is what makes that detectable.
"""

from django.db import migrations

FORWARD_SQL = """
CREATE TRIGGER auditevent_append_only
    BEFORE UPDATE OR DELETE ON security_auditevent
    FOR EACH ROW EXECUTE FUNCTION ledger_forbid_change();
"""
REVERSE_SQL = "DROP TRIGGER IF EXISTS auditevent_append_only ON security_auditevent;"


class Migration(migrations.Migration):
    dependencies = [("security", "0001_initial"), ("ledger", "0002_ledger_database_rules")]

    operations = [migrations.RunSQL(sql=FORWARD_SQL, reverse_sql=REVERSE_SQL)]
