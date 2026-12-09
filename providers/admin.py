from django.contrib import admin

from .models import Payout


@admin.register(Payout)
class PayoutAdmin(admin.ModelAdmin):
    list_display = (
        "transfer",
        "provider",
        "account_number",
        "status",
        "sends",
        "checks",
        "last_reason",
        "next_action_at",
    )
    list_filter = ("provider", "status")
    search_fields = ("transfer__id", "account_number", "provider_reference")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
