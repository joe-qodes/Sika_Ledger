from django.contrib import admin

from .models import Transfer, TransferEvent


class TransferEventInline(admin.TabularInline):
    model = TransferEvent
    fields = ("created_at", "from_state", "to_state", "reason")
    readonly_fields = fields
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Transfer)
class TransferAdmin(admin.ModelAdmin):
    """Read-only: transfers change state only through transfers.services."""

    list_display = ("id", "source", "destination", "amount", "state", "created_at")
    list_filter = ("state",)
    search_fields = ("id", "source__code", "destination__code")
    inlines = [TransferEventInline]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
