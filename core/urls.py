from django.urls import path
from . import views

app_name = "core"

urlpatterns = [
    path("", views.dashboard_view, name="dashboard"),
    path("favicon.ico", views.favicon_view, name="favicon"),
    path("settings/hospital/", views.hospital_settings_view, name="hospital_settings"),
    path("settings/billing-units/", views.billing_unit_list_view, name="billing_unit_list"),
    path("settings/billing-units/<int:pk>/edit/", views.billing_unit_edit_view, name="billing_unit_edit"),
    path("settings/audit-logs/", views.audit_log_list_view, name="audit_log_list"),
]
