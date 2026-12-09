"""Ledger invariants enforced by PostgreSQL itself (ADR-0004).

Django's constraints cover single-row rules (amount != 0). These rules span
rows or forbid whole operations, so they are written as PostgreSQL triggers:

1. INV-4 append-only: UPDATE or DELETE of an entry or posting is refused.
2. Account identity: an account's currency and kind can never change,
   because that would silently change the meaning of its history.
3. INV-1 balanced entries: when a transaction COMMITs, every new entry must
   have at least 2 postings, in a single currency, summing to exactly zero.
   This check is DEFERRED to commit time, because while an entry is being
   written its postings are naturally unbalanced (the first one is inserted
   before the second).

Errors use SQLSTATE class 23 (integrity constraint violation), so Django
raises django.db.IntegrityError, like any other constraint failure.
"""

from django.db import migrations

FORWARD_SQL = r"""
-- 1. Append-only entries and postings ------------------------------------
CREATE FUNCTION ledger_forbid_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'ledger is append-only: % on % is not allowed', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'integrity_constraint_violation',
              HINT = 'Correct mistakes with a new reversing entry.';
END;
$$;

CREATE TRIGGER journalentry_append_only
    BEFORE UPDATE OR DELETE ON ledger_journalentry
    FOR EACH ROW EXECUTE FUNCTION ledger_forbid_change();

CREATE TRIGGER posting_append_only
    BEFORE UPDATE OR DELETE ON ledger_posting
    FOR EACH ROW EXECUTE FUNCTION ledger_forbid_change();

-- 2. Account currency and kind are fixed once created ---------------------
CREATE FUNCTION ledger_forbid_account_identity_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.currency IS DISTINCT FROM OLD.currency OR NEW.kind IS DISTINCT FROM OLD.kind THEN
        RAISE EXCEPTION 'account %: currency and kind cannot be changed', OLD.code
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER account_identity_fixed
    BEFORE UPDATE ON ledger_account
    FOR EACH ROW EXECUTE FUNCTION ledger_forbid_account_identity_change();

-- 3. Every entry is balanced at commit time ------------------------------
CREATE FUNCTION ledger_check_entry_balanced() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_entry_id   bigint;
    v_count      integer;
    v_sum        numeric;
    v_currencies integer;
BEGIN
    -- Fired by an INSERT on either table; find which entry to check.
    IF TG_TABLE_NAME = 'ledger_posting' THEN
        v_entry_id := NEW.entry_id;
    ELSE
        v_entry_id := NEW.id;
    END IF;

    SELECT count(*), coalesce(sum(p.amount), 0), count(DISTINCT a.currency)
      INTO v_count, v_sum, v_currencies
      FROM ledger_posting p
      JOIN ledger_account a ON a.id = p.account_id
     WHERE p.entry_id = v_entry_id;

    IF v_count < 2 THEN
        RAISE EXCEPTION 'journal entry % has % posting(s); at least 2 are required',
            v_entry_id, v_count USING ERRCODE = 'check_violation';
    END IF;
    IF v_sum <> 0 THEN
        RAISE EXCEPTION 'journal entry % is unbalanced: postings sum to % pesewas',
            v_entry_id, v_sum USING ERRCODE = 'check_violation';
    END IF;
    IF v_currencies > 1 THEN
        RAISE EXCEPTION 'journal entry % mixes % currencies', v_entry_id, v_currencies
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;  -- the return value of an AFTER trigger is ignored
END;
$$;

-- CONSTRAINT TRIGGER ... DEFERRABLE INITIALLY DEFERRED: queued during the
-- transaction, run just before COMMIT. If it raises, the whole transaction
-- is rolled back: the entry and all its postings disappear together.
CREATE CONSTRAINT TRIGGER posting_entry_balanced
    AFTER INSERT ON ledger_posting
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION ledger_check_entry_balanced();

CREATE CONSTRAINT TRIGGER journalentry_has_postings
    AFTER INSERT ON ledger_journalentry
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION ledger_check_entry_balanced();
"""

REVERSE_SQL = r"""
DROP TRIGGER IF EXISTS journalentry_has_postings ON ledger_journalentry;
DROP TRIGGER IF EXISTS posting_entry_balanced ON ledger_posting;
DROP FUNCTION IF EXISTS ledger_check_entry_balanced();
DROP TRIGGER IF EXISTS account_identity_fixed ON ledger_account;
DROP FUNCTION IF EXISTS ledger_forbid_account_identity_change();
DROP TRIGGER IF EXISTS posting_append_only ON ledger_posting;
DROP TRIGGER IF EXISTS journalentry_append_only ON ledger_journalentry;
DROP FUNCTION IF EXISTS ledger_forbid_change();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(sql=FORWARD_SQL, reverse_sql=REVERSE_SQL),
    ]
