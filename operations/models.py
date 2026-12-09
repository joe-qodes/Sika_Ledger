"""Permissions for the operations dashboard (Bit 16, ADR-0019).

No table: this model only exists to own a permission. Staff can LOOK at the
dashboard; only staff with `operations.act` can take actions (least privilege).
"""

from django.db import models


class Operations(models.Model):
    class Meta:
        managed = False  # no database table
        default_permissions = ()
        permissions = [("act", "Can take actions in the operations dashboard")]
