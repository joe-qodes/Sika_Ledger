"""Encrypt webhook secrets at rest (Bit 12, ADR-0014).

1. The column becomes TEXT (ciphertext is longer than the 100-character secret).
2. Every existing plaintext secret is encrypted in place.

Raw SQL, not the model: during a migration, the ORM's view of the column and
its actual contents (still plaintext) disagree.
"""

from django.db import migrations

import security.fields


def encrypt_existing(apps, schema_editor):
    from security.crypto import PREFIX, encrypt

    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT id, secret FROM webhooks_webhookendpoint")
        for pk, secret in cursor.fetchall():
            if not secret.startswith(PREFIX):
                cursor.execute(
                    "UPDATE webhooks_webhookendpoint SET secret = %s WHERE id = %s",
                    [encrypt(secret), pk],
                )


def decrypt_existing(apps, schema_editor):
    from security.crypto import PREFIX, decrypt

    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT id, secret FROM webhooks_webhookendpoint")
        for pk, secret in cursor.fetchall():
            if secret.startswith(PREFIX):
                cursor.execute(
                    "UPDATE webhooks_webhookendpoint SET secret = %s WHERE id = %s",
                    [decrypt(secret), pk],
                )


class Migration(migrations.Migration):
    dependencies = [("webhooks", "0001_initial")]

    operations = [
        migrations.AlterField(
            model_name="webhookendpoint",
            name="secret",
            field=security.fields.EncryptedTextField(editable=False),
        ),
        migrations.RunPython(encrypt_existing, decrypt_existing),
    ]
