"""Reports and reconciliation results are evidence: never edited, never deleted (Bit 10).

Reuses ledger_forbid_change() from ledger migration 0002.
"""

from django.db import migrations

TABLES = [
    "reconciliation_settlementreport",
    "reconciliation_reportline",
    "reconciliation_reconciliationrun",
    "reconciliation_break",
]

FORWARD_SQL = "\n".join(
    f"""
CREATE TRIGGER {table}_append_only
    BEFORE UPDATE OR DELETE ON {table}
    FOR EACH ROW EXECUTE FUNCTION ledger_forbid_change();"""
    for table in TABLES
)

REVERSE_SQL = "\n".join(f"DROP TRIGGER IF EXISTS {t}_append_only ON {t};" for t in TABLES)


class Migration(migrations.Migration):
    dependencies = [
        ("reconciliation", "0001_initial"),
        ("ledger", "0002_ledger_database_rules"),
    ]

    operations = [migrations.RunSQL(sql=FORWARD_SQL, reverse_sql=REVERSE_SQL)]
