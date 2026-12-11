from django.urls import path
from . import views

app_name = "dental"

urlpatterns = [
    path("queue/", views.dental_queue_view, name="queue"),
    path("consult/<int:appointment_id>/", views.dental_consult_view, name="consult"),
    path("plans/<int:plan_id>/", views.dental_plan_detail_view, name="plan_detail"),
    path("teeth/<int:pk>/edit/", views.dental_tooth_edit_view, name="tooth_edit"),
    path("teeth/<int:pk>/delete/", views.dental_tooth_delete_view, name="tooth_delete"),
    path("sittings/<int:pk>/edit/", views.dental_sitting_edit_view, name="sitting_edit"),
    path("sittings/<int:pk>/delete/", views.dental_sitting_delete_view, name="sitting_delete"),
    path("lab-orders/", views.dental_lab_orders_view, name="lab_orders"),
    path("lab-orders/<int:pk>/status/", views.dental_lab_status_view, name="lab_order_status"),
    path("lab-orders/<int:pk>/edit/", views.dental_lab_edit_view, name="lab_order_edit"),
    path("lab-orders/<int:pk>/delete/", views.dental_lab_delete_view, name="lab_order_delete"),
    path("attachments/<int:pk>/edit/", views.dental_attachment_edit_view, name="attachment_edit"),
    path("attachments/<int:pk>/delete/", views.dental_attachment_delete_view, name="attachment_delete"),
]
