from django.urls import path
from . import views

app_name = "prescriptions"

urlpatterns = [
    path("medical/", views.medical_queue_view, name="medical_queue"),
    path("medical/<int:pk>/dispense/", views.medical_dispense_view, name="medical_dispense"),
    path("medicines/", views.medicine_list_view, name="medicine_list"),
    path("medicines/new/", views.medicine_create_view, name="medicine_create"),
    path("medicines/<int:pk>/edit/", views.medicine_edit_view, name="medicine_edit"),
    path("medicines/<int:pk>/delete/", views.medicine_delete_view, name="medicine_delete"),
    path("medicines/<int:pk>/toggle/", views.medicine_toggle_view, name="medicine_toggle"),
    path("medicine-groups/", views.medicine_group_list_view, name="medicine_group_list"),
    path("medicine-groups/new/", views.medicine_group_create_view, name="medicine_group_create"),
    path("medicine-groups/<int:pk>/edit/", views.medicine_group_edit_view, name="medicine_group_edit"),
    path("medicine-groups/<int:pk>/delete/", views.medicine_group_delete_view, name="medicine_group_delete"),
    path("medicine-groups/<int:pk>/toggle/", views.medicine_group_toggle_view, name="medicine_group_toggle"),
    path("api/medicines/", views.medicine_catalog_json, name="medicine_catalog_json"),
    path("medicine/<int:pk>/edit/", views.med_rx_edit_view, name="med_rx_edit"),
    path("medicine/<int:pk>/delete/", views.med_rx_delete_view, name="med_rx_delete"),
    path("opticals/", views.optical_queue_view, name="optical_queue"),
    path("opticals/<int:pk>/status/", views.optical_status_view, name="optical_status"),
    path("referrals/", views.referral_list_view, name="referral_list"),
    path("referrals/<int:pk>/edit/", views.referral_edit_view, name="referral_edit"),
    path("referrals/<int:pk>/delete/", views.referral_delete_view, name="referral_delete"),
    path("medicine/<int:pk>/print/", views.rx_print_view, name="rx_print"),
    path("optical/<int:pk>/print/", views.optical_rx_print_view, name="optical_rx_print"),
]
