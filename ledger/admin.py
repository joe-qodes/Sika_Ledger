"""Read-only admin pages for inspecting the ledger.

The ledger is append-only, so the admin never offers edit or delete buttons
for entries and postings. Money is moved only through the posting service
(Bit 3), never by hand-editing rows.
"""

from django.contrib import admin

from .models import Account, JournalEntry, Posting


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class PostingInline(admin.TabularInline):
    model = Posting
    fields = ("account", "amount")
    readonly_fields = fields
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "kind", "currency", "created_at")
    list_filter = ("kind", "currency")
    search_fields = ("code", "name")

    def get_readonly_fields(self, request, obj=None):
        # Currency and kind are fixed once an account exists (also enforced in the database).
        return ("kind", "currency") if obj else ()


@admin.register(JournalEntry)
class JournalEntryAdmin(ReadOnlyAdmin):
    list_display = ("id", "description", "created_at")
    inlines = [PostingInline]


@admin.register(Posting)
class PostingAdmin(ReadOnlyAdmin):
    list_display = ("id", "entry", "account", "amount")
    list_filter = ("account__kind",)
