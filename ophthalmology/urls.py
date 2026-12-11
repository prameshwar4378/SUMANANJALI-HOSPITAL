from django.urls import path
from . import views

app_name = "ophthalmology"

urlpatterns = [
    path("queue/", views.eye_queue_view, name="queue"),
    path("optometry/<int:appointment_id>/", views.optometry_workup_view, name="optometry"),
    path("exam/<int:appointment_id>/", views.eye_exam_view, name="exam"),
    path("diagnostics/<int:pk>/edit/", views.eye_diagnostic_edit_view, name="diagnostic_edit"),
    path("diagnostics/<int:pk>/delete/", views.eye_diagnostic_delete_view, name="diagnostic_delete"),
    path("surgeries/", views.eye_surgeries_view, name="surgeries"),
    path("surgeries/<int:pk>/status/", views.eye_surgery_update_view, name="surgery_update"),
    path("surgeries/<int:pk>/edit/", views.eye_surgery_edit_view, name="surgery_edit"),
    path("surgeries/<int:pk>/delete/", views.eye_surgery_delete_view, name="surgery_delete"),
]
