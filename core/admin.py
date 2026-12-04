from django.contrib import admin
from .models import AuditLog, BillingUnit, HospitalSettings


@admin.register(HospitalSettings)
class HospitalSettingsAdmin(admin.ModelAdmin):
    list_display = ("hospital_name", "short_code", "uhid_prefix", "phone", "updated_at")


@admin.register(BillingUnit)
class BillingUnitAdmin(admin.ModelAdmin):
    list_display = (
        "code",
        "name",
        "billing_title",
        "invoice_prefix",
        "next_invoice_seq",
        "is_clinical",
        "is_billing_active",
        "is_active",
    )
    list_filter = ("is_clinical", "is_billing_active", "is_active")
    search_fields = ("name", "billing_title", "code", "invoice_prefix")


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "action", "actor", "model_name", "object_id", "summary")
    list_filter = ("action", "model_name", "created_at")
    search_fields = ("summary", "object_id", "actor__username")
    readonly_fields = ("created_at", "actor", "action", "model_name", "object_id", "summary", "changes", "ip_address")
