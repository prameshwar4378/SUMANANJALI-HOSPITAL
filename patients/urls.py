from django.urls import path
from . import views

app_name = "patients"

urlpatterns = [
    path("", views.patient_list_view, name="patient_list"),
    path("new/", views.patient_create_view, name="patient_create"),
    path("<int:pk>/", views.patient_detail_view, name="patient_detail"),
    path("<int:pk>/details/", views.patient_info_view, name="patient_info"),
    path("<int:pk>/edit/", views.patient_edit_view, name="patient_edit"),
    path("<int:pk>/delete/", views.patient_delete_view, name="patient_delete"),
    path("<int:pk>/medical-profile/", views.medical_profile_edit_view, name="medical_profile_edit"),
    path("<int:pk>/allergies/add/", views.allergy_add_view, name="allergy_add"),
    path("<int:pk>/allergies/<int:allergy_id>/edit/", views.allergy_edit_view, name="allergy_edit"),
    path("<int:pk>/allergies/<int:allergy_id>/delete/", views.allergy_delete_view, name="allergy_delete"),
    path("<int:pk>/allergies/<int:allergy_id>/toggle/", views.allergy_toggle_view, name="allergy_toggle"),
    path("<int:pk>/dental-plans/<int:plan_id>/sitting/", views.dental_sitting_add_view, name="dental_sitting_add"),
    path("<int:pk>/dental-plans/<int:plan_id>/status/", views.dental_plan_status_view, name="dental_plan_status"),
    path("api/search/", views.patient_search_json, name="patient_search_json"),
]
