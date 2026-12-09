from django.contrib import admin

from .models import Break, ReconciliationRun, SettlementReport


class ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SettlementReport)
class SettlementReportAdmin(ReadOnly):
    list_display = ("provider", "report_date", "line_count", "total_amount", "received_at")
    exclude = ("raw",)


class BreakInline(admin.TabularInline):
    model = Break
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(ReconciliationRun)
class ReconciliationRunAdmin(ReadOnly):
    list_display = (
        "ran_at",
        "provider",
        "matched",
        "awaiting_report",
        "breaks_found",
        "our_total",
        "their_total",
        "settlement_balance",
    )
    inlines = [BreakInline]
