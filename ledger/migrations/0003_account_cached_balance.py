"""Cached account balances, maintained by PostgreSQL (Bit 4, ADR-0006).

Steps, in this order:
1. Add Account.balance (0 for every existing account).
2. Backfill it from existing postings, so cached = sum of postings.
3. Add the CHECK constraint "a customer wallet is never negative" (INV-3).
4. A statement-level trigger adds each INSERT's postings to their accounts'
   balances. It works per statement, not per row, so an entry that moves
   -500 and +500 through the same wallet is applied as a net 0. Checking row
   by row would briefly see -500 and wrongly reject it.
5. A trigger that refuses any other change to a balance, and any new account
   that doesn't start at 0. pg_trigger_depth() tells the two cases apart:
   1 = a statement sent by application code; 2 = an UPDATE issued from
   inside the posting trigger in step 4.
"""

from django.db import migrations, models

BACKFILL_SQL = """
UPDATE ledger_account a
   SET balance = coalesce((SELECT sum(p.amount) FROM ledger_posting p WHERE p.account_id = a.id), 0);
"""

TRIGGERS_SQL = r"""
CREATE FUNCTION ledger_apply_postings_to_balances() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE ledger_account a
       SET balance = a.balance + changes.net
      FROM (SELECT account_id, sum(amount) AS net
              FROM new_postings
             GROUP BY account_id) AS changes
     WHERE a.id = changes.account_id;
    RETURN NULL;
END;
$$;

-- REFERENCING NEW TABLE: inside the function, "new_postings" is a temporary
-- table holding every row inserted by the statement that fired the trigger.
CREATE TRIGGER posting_updates_balances
    AFTER INSERT ON ledger_posting
    REFERENCING NEW TABLE AS new_postings
    FOR EACH STATEMENT EXECUTE FUNCTION ledger_apply_postings_to_balances();

CREATE FUNCTION ledger_protect_cached_balance() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.balance <> 0 THEN
            RAISE EXCEPTION 'new account % must start with balance 0', NEW.code
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
    ELSIF NEW.balance IS DISTINCT FROM OLD.balance AND pg_trigger_depth() < 2 THEN
        RAISE EXCEPTION 'account %: balance can only change through postings', OLD.code
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER account_balance_protected
    BEFORE INSERT OR UPDATE ON ledger_account
    FOR EACH ROW EXECUTE FUNCTION ledger_protect_cached_balance();
"""

REVERSE_TRIGGERS_SQL = """
DROP TRIGGER IF EXISTS account_balance_protected ON ledger_account;
DROP FUNCTION IF EXISTS ledger_protect_cached_balance();
DROP TRIGGER IF EXISTS posting_updates_balances ON ledger_posting;
DROP FUNCTION IF EXISTS ledger_apply_postings_to_balances();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0002_ledger_database_rules"),
    ]

    operations = [
        migrations.AddField(
            model_name="account",
            name="balance",
            field=models.BigIntegerField(default=0, editable=False),
        ),
        migrations.RunSQL(sql=BACKFILL_SQL, reverse_sql=migrations.RunSQL.noop),
        migrations.AddConstraint(
            model_name="account",
            constraint=models.CheckConstraint(
                condition=~models.Q(kind="customer_wallet") | models.Q(balance__gte=0),
                name="wallet_balance_non_negative",
            ),
        ),
        migrations.RunSQL(sql=TRIGGERS_SQL, reverse_sql=REVERSE_TRIGGERS_SQL),
    ]
