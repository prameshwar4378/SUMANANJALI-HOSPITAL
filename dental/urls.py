from django.urls import path
from . import views

app_name = "dental"

urlpatterns = [
    path("queue/", views.dental_queue_view, name="queue"),
    path("consult/<int:appointment_id>/", views.dental_consult_view, name="consult"),
    path("plans/<int:plan_id>/", views.dental_plan_detail_view, name="plan_detail"),
    path("lab-orders/", views.dental_lab_orders_view, name="lab_orders"),
    path("lab-orders/<int:pk>/status/", views.dental_lab_status_view, name="lab_order_status"),
]
