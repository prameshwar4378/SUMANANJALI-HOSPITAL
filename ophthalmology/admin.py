from django.contrib import admin
from .models import EyeClinicalExam, EyeDiagnosticReport, EyeSurgeryRecord, OptometryWorkup

admin.site.register(OptometryWorkup)
admin.site.register(EyeClinicalExam)
admin.site.register(EyeDiagnosticReport)
admin.site.register(EyeSurgeryRecord)
