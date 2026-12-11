from django.contrib import admin
from .models import BillableOrder, Invoice, InvoiceItem, PaymentTransaction, ServiceItem


class InvoiceItemInline(admin.TabularInline):
    model = InvoiceItem
    extra = 0


class PaymentInline(admin.TabularInline):
    model = PaymentTransaction
    extra = 0


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = (
        "invoice_number",
        "billing_unit",
        "patient",
        "invoice_date",
        "net_total",
        "paid_amount",
        "due_amount",
        "status",
    )
    list_filter = ("billing_unit", "status", "invoice_date")
    search_fields = ("invoice_number", "patient__uhid", "patient__full_name")
    inlines = [InvoiceItemInline, PaymentInline]

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        if form.instance and form.instance.pk:
            form.instance.recalculate_totals()


@admin.register(ServiceItem)
class ServiceItemAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "billing_unit", "category", "default_price", "tax_percent", "is_active")
    list_filter = ("billing_unit", "category", "is_active")
    search_fields = ("code", "name")


admin.site.register(BillableOrder)
