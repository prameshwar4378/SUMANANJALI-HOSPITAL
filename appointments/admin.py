from django.contrib import admin
from .models import (
    Appointment,
    AppointmentReminderLog,
    DoctorBlockout,
    DoctorSchedule,
    FollowUpPlan,
)


@admin.register(Appointment)
class AppointmentAdmin(admin.ModelAdmin):
    list_display = (
        "appointment_no",
        "patient",
        "billing_unit",
        "doctor",
        "appointment_date",
        "slot_time",
        "token_number",
        "status",
    )
    list_filter = ("billing_unit", "status", "appointment_type", "appointment_date")
    search_fields = ("appointment_no", "patient__uhid", "patient__full_name", "patient__phone", "token_number")


admin.site.register(DoctorSchedule)
admin.site.register(DoctorBlockout)
admin.site.register(FollowUpPlan)
admin.site.register(AppointmentReminderLog)
