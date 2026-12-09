"""Database rules for payouts (Bit 9).

1. A decided payout (accepted or rejected) never changes status. Flipping
   "accepted" to "rejected" would reverse a transfer the receiver was already
   paid for: the most expensive bug a payout system can have.
2. Who is paid (transfer, provider, account number) never changes.
3. Payouts are never deleted (reuses the ledger's ledger_forbid_change()).
"""

from django.db import migrations

FORWARD_SQL = """
CREATE FUNCTION providers_protect_payout() RETURNS trigger AS $$
BEGIN
    IF OLD.status IN ('accepted', 'rejected') AND NEW.status IS DISTINCT FROM OLD.status THEN
        RAISE EXCEPTION 'payout %: status % is final and cannot become %',
            OLD.transfer_id, OLD.status, NEW.status
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.transfer_id IS DISTINCT FROM OLD.transfer_id
       OR NEW.provider IS DISTINCT FROM OLD.provider
       OR NEW.account_number IS DISTINCT FROM OLD.account_number THEN
        RAISE EXCEPTION 'payout %: transfer, provider and account number cannot change',
            OLD.transfer_id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER payout_protected
    BEFORE UPDATE ON providers_payout
    FOR EACH ROW EXECUTE FUNCTION providers_protect_payout();

CREATE TRIGGER payout_no_delete
    BEFORE DELETE ON providers_payout
    FOR EACH ROW EXECUTE FUNCTION ledger_forbid_change();
"""

REVERSE_SQL = """
DROP TRIGGER IF EXISTS payout_no_delete ON providers_payout;
DROP TRIGGER IF EXISTS payout_protected ON providers_payout;
DROP FUNCTION IF EXISTS providers_protect_payout();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("providers", "0001_payout"),
        ("ledger", "0002_ledger_database_rules"),  # for ledger_forbid_change()
    ]

    operations = [migrations.RunSQL(sql=FORWARD_SQL, reverse_sql=REVERSE_SQL)]
