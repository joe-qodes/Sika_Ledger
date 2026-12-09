from django.db import models

from .crypto import decrypt, encrypt


class EncryptedTextField(models.TextField):
    """Stores text encrypted; Python code sees the plaintext.

    Encryption is randomised (the same secret encrypts differently each time),
    so these columns can't be searched or indexed. That's fine for secrets.
    """

    def from_db_value(self, value, expression, connection):
        return None if value is None else decrypt(value)

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        return None if value is None else encrypt(value)
