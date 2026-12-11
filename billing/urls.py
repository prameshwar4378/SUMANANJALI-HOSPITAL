from django.urls import path
from . import views

app_name = "billing"

urlpatterns = [
    path("", views.invoice_list_view, name="invoice_list"),
    path("pending-orders/", views.pending_orders_view, name="pending_orders"),
    path("pending-orders/<int:pk>/edit/", views.pending_order_edit_view, name="order_edit"),
    path("pending-orders/<int:pk>/delete/", views.pending_order_delete_view, name="order_delete"),
    path("new/", views.invoice_create_view, name="invoice_create"),
    path("<int:pk>/", views.invoice_detail_view, name="invoice_detail"),
    path("<int:pk>/edit/", views.invoice_edit_view, name="invoice_edit"),
    path("<int:pk>/payments/<int:tx_id>/delete/", views.transaction_delete_view, name="transaction_delete"),
    path("<int:pk>/print/", views.invoice_print_view, name="invoice_print"),
    path("<int:pk>/cancel/", views.invoice_cancel_view, name="invoice_cancel"),
    path("services/", views.service_list_view, name="service_list"),
    path("services/new/", views.service_create_view, name="service_create"),
    path("services/<int:pk>/edit/", views.service_edit_view, name="service_edit"),
    path("services/<int:pk>/delete/", views.service_delete_view, name="service_delete"),
    path("api/services/", views.service_search_json, name="service_search_json"),
    path("api/pending-orders/", views.pending_orders_json, name="pending_orders_json"),
]
