from django.contrib import admin
from .models import Patient, PatientAllergy, PatientMedicalHistoryLog, PatientMedicalProfile


class AllergyInline(admin.TabularInline):
    model = PatientAllergy
    extra = 0


@admin.register(Patient)
class PatientAdmin(admin.ModelAdmin):
    list_display = ("uhid", "full_name", "phone", "gender", "display_age", "city", "created_at")
    search_fields = ("uhid", "full_name", "phone", "alt_phone")
    list_filter = ("gender", "blood_group")
    inlines = [AllergyInline]


admin.site.register(PatientMedicalProfile)
admin.site.register(PatientMedicalHistoryLog)
