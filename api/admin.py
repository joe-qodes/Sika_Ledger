from django.contrib import admin

from .models import ApiClient, IdempotencyRecord


@admin.register(ApiClient)
class ApiClientAdmin(admin.ModelAdmin):
    list_display = ("name", "is_active", "created_at")
    # Keys are created with `manage.py create_api_client`; the admin never sees them.
    exclude = ("key_hash",)

    def has_add_permission(self, request):
        return False


@admin.register(IdempotencyRecord)
class IdempotencyRecordAdmin(admin.ModelAdmin):
    list_display = ("client", "key", "response_status", "transfer", "created_at")
    list_filter = ("response_status",)
    search_fields = ("key",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
