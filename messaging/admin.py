from django.contrib import admin

from .models import InboxMessage, OutboxMessage


class ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(OutboxMessage)
class OutboxMessageAdmin(ReadOnly):
    list_display = ("id", "event_type", "key", "created_at", "published_at")
    list_filter = ("event_type", ("published_at", admin.EmptyFieldListFilter))


@admin.register(InboxMessage)
class InboxMessageAdmin(ReadOnly):
    list_display = ("consumer", "event_id", "processed_at")
    list_filter = ("consumer",)
