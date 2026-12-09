"""The transfer state machine, enforced by PostgreSQL (ADR-0008).

A CHECK constraint sees only one version of a row, so it can say "a RESERVED
transfer has a reserve entry" (migration 0001), but not "RESERVED may only
become COMPLETED or REVERSED". A transition involves the OLD and NEW row,
which only a trigger can compare.

Rules:
1. Only these state changes are allowed:
       initiated -> reserved | failed
       reserved  -> completed | reversed
   Completed, reversed and failed are final.
2. What was agreed can't change: source, destination, amount, currency,
   creator and creation time are fixed. A ledger entry, once linked, stays.
3. Transfers are never deleted; transfer events are append-only.
"""

from django.db import migrations

FORWARD_SQL = r"""
CREATE FUNCTION transfers_enforce_state_machine() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.state IS DISTINCT FROM OLD.state AND NOT (
           (OLD.state = 'initiated' AND NEW.state IN ('reserved', 'failed'))
        OR (OLD.state = 'reserved'  AND NEW.state IN ('completed', 'reversed'))
    ) THEN
        RAISE EXCEPTION 'transfer %: transition % -> % is not allowed', OLD.id, OLD.state, NEW.state
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;

    IF NEW.source_id      IS DISTINCT FROM OLD.source_id
    OR NEW.destination_id IS DISTINCT FROM OLD.destination_id
    OR NEW.amount         IS DISTINCT FROM OLD.amount
    OR NEW.currency       IS DISTINCT FROM OLD.currency
    OR NEW.created_by_id  IS DISTINCT FROM OLD.created_by_id
    OR NEW.created_at     IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'transfer %: source, destination, amount, currency and creator cannot change', OLD.id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;

    IF (OLD.reserve_entry_id IS NOT NULL AND NEW.reserve_entry_id IS DISTINCT FROM OLD.reserve_entry_id)
    OR (OLD.settle_entry_id  IS NOT NULL AND NEW.settle_entry_id  IS DISTINCT FROM OLD.settle_entry_id)
    OR (OLD.reverse_entry_id IS NOT NULL AND NEW.reverse_entry_id IS DISTINCT FROM OLD.reverse_entry_id) THEN
        RAISE EXCEPTION 'transfer %: a linked ledger entry cannot be replaced', OLD.id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER transfer_state_machine
    BEFORE UPDATE ON transfers_transfer
    FOR EACH ROW EXECUTE FUNCTION transfers_enforce_state_machine();

-- ledger_forbid_change() comes from ledger migration 0002: it refuses the operation.
CREATE TRIGGER transfer_no_delete
    BEFORE DELETE ON transfers_transfer
    FOR EACH ROW EXECUTE FUNCTION ledger_forbid_change();

CREATE TRIGGER transferevent_append_only
    BEFORE UPDATE OR DELETE ON transfers_transferevent
    FOR EACH ROW EXECUTE FUNCTION ledger_forbid_change();
"""

REVERSE_SQL = r"""
DROP TRIGGER IF EXISTS transferevent_append_only ON transfers_transferevent;
DROP TRIGGER IF EXISTS transfer_no_delete ON transfers_transfer;
DROP TRIGGER IF EXISTS transfer_state_machine ON transfers_transfer;
DROP FUNCTION IF EXISTS transfers_enforce_state_machine();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("transfers", "0001_initial"),
        ("ledger", "0002_ledger_database_rules"),
    ]

    operations = [
        migrations.RunSQL(sql=FORWARD_SQL, reverse_sql=REVERSE_SQL),
    ]
