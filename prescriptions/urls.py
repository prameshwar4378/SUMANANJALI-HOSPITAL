from django.urls import path
from . import views

app_name = "prescriptions"

urlpatterns = [
    path("medical/", views.medical_queue_view, name="medical_queue"),
    path("medical/<int:pk>/dispense/", views.medical_dispense_view, name="medical_dispense"),
    path("opticals/", views.optical_queue_view, name="optical_queue"),
    path("opticals/<int:pk>/status/", views.optical_status_view, name="optical_status"),
    path("referrals/", views.referral_list_view, name="referral_list"),
    path("medicine/<int:pk>/print/", views.rx_print_view, name="rx_print"),
    path("optical/<int:pk>/print/", views.optical_rx_print_view, name="optical_rx_print"),
]
