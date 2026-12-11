from django.urls import path
from . import views

app_name = "core"

urlpatterns = [
    path("", views.dashboard_view, name="dashboard"),
    path("favicon.ico", views.favicon_view, name="favicon"),
    path("settings/", views.settings_hub_view, name="settings"),
    path("settings/hospital/", views.hospital_settings_view, name="hospital_settings"),
    path("settings/setup-standard/", views.setup_standard_catalog_view, name="setup_standard_catalog"),
    path("settings/billing-units/", views.billing_unit_list_view, name="billing_unit_list"),
    path("settings/billing-units/create/", views.billing_unit_create_view, name="billing_unit_create"),
    path("settings/billing-units/<int:pk>/", views.billing_unit_detail_view, name="billing_unit_detail"),
    path("settings/billing-units/<int:pk>/edit/", views.billing_unit_edit_view, name="billing_unit_edit"),
    path("settings/billing-units/<int:pk>/delete/", views.billing_unit_delete_view, name="billing_unit_delete"),
    path("settings/audit-logs/", views.audit_log_list_view, name="audit_log_list"),
]
