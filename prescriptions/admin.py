from django.contrib import admin
from .models import (
    CrossReferral,
    MedicinePrescription,
    MedicinePrescriptionItem,
    OpticalPrescription,
)


class MedicineItemInline(admin.TabularInline):
    model = MedicinePrescriptionItem
    extra = 1


@admin.register(MedicinePrescription)
class MedicinePrescriptionAdmin(admin.ModelAdmin):
    list_display = ("rx_number", "patient", "source_unit", "prescribed_by", "dispense_status", "created_at")
    list_filter = ("source_unit", "dispense_status")
    inlines = [MedicineItemInline]


@admin.register(OpticalPrescription)
class OpticalPrescriptionAdmin(admin.ModelAdmin):
    list_display = ("rx_number", "patient", "prescribed_by", "lens_type", "order_status", "created_at")
    list_filter = ("lens_type", "order_status")


admin.site.register(CrossReferral)
