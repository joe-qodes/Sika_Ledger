from django.contrib import admin

from .models import Customer, CustomerRequest


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ["user", "wallet", "created_at"]
    search_fields = ["user__username", "user__first_name", "user__last_name"]
    readonly_fields = ["user", "wallet", "created_at"]


@admin.register(CustomerRequest)
class CustomerRequestAdmin(admin.ModelAdmin):
    list_display = ["customer", "token", "transfer", "created_at"]
    readonly_fields = ["customer", "token", "transfer", "created_at"]
