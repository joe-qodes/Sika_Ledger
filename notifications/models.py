from django.db import models


class Notification(models.Model):
    """A message to a customer, e.g. the SMS confirming a transfer (Bit 8).

    Nothing is actually sent: in production this is where an SMS gateway
    would be called. Here we only record what would be sent.
    """

    account_code = models.CharField(max_length=64)
    transfer_id = models.UUIDField()
    text = models.CharField(max_length=320)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["account_code", "created_at"])]

    def __str__(self):
        return f"to {self.account_code}: {self.text}"
