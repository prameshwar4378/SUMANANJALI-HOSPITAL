from django.contrib import admin
from .models import (
    DentalAttachment,
    DentalConsultation,
    DentalLabOrder,
    DentalTreatmentPlan,
    DentalTreatmentSitting,
    ToothChartEntry,
)

admin.site.register(DentalConsultation)
admin.site.register(ToothChartEntry)
admin.site.register(DentalTreatmentPlan)
admin.site.register(DentalTreatmentSitting)
admin.site.register(DentalLabOrder)
admin.site.register(DentalAttachment)
