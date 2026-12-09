"""Re-encrypt every stored secret with the newest key (Bit 12).

Key rotation, in three steps:
  1. Put a NEW key first in FIELD_ENCRYPTION_KEYS, keep the old one after it.
     (Everything still decrypts; new values use the new key.)
  2. Run this command: existing values are re-encrypted with the new key.
  3. Remove the old key.
"""

from django.core.management.base import BaseCommand
from django.db import connection, transaction

from security.audit import record
from security.crypto import ENCRYPTED_COLUMNS, rotate


class Command(BaseCommand):
    help = "Re-encrypt stored secrets with the first key in FIELD_ENCRYPTION_KEYS."

    def handle(self, *args, **opts):
        total = 0
        with transaction.atomic():
            for table, column in ENCRYPTED_COLUMNS:
                with connection.cursor() as cursor:
                    # Table and column names come from our own constant, never from input.
                    cursor.execute(f"SELECT id, {column} FROM {table} FOR UPDATE")  # noqa: S608
                    rows = cursor.fetchall()
                    for pk, value in rows:
                        cursor.execute(
                            f"UPDATE {table} SET {column} = %s WHERE id = %s",  # noqa: S608
                            [rotate(value), pk],
                        )
                total += len(rows)
            record("crypto.keys_rotated", actor="cli", details={"values": total})
        self.stdout.write(f"Re-encrypted {total} value(s) with the newest key.")
