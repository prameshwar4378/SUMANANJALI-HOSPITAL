from django.urls import path
from . import views

app_name = "appointments"

urlpatterns = [
    path("", views.appointment_list_view, name="appointment_list"),
    path("token-queue/", views.token_queue_view, name="token_queue"),
    path("token-queue/<int:unit_id>/call-next/", views.call_next_token_view, name="call_next_token"),
    path("consultations/", views.consultation_list_view, name="consultation_list"),
    path("quick-token/", views.quick_walkin_view, name="quick_walkin"),
    path("book/", views.appointment_book_view, name="appointment_book"),
    path("<int:pk>/detail/", views.appointment_detail_view, name="appointment_detail"),
    path("<int:pk>/edit/", views.appointment_edit_view, name="appointment_edit"),
    path("<int:pk>/delete/", views.appointment_delete_view, name="appointment_delete"),
    path("<int:pk>/reminders/<int:reminder_id>/delete/", views.reminder_delete_view, name="reminder_delete"),
    path("<int:pk>/reschedule/", views.appointment_reschedule_view, name="appointment_reschedule"),
    path("<int:pk>/status/", views.appointment_status_view, name="appointment_status"),
    path("followups/", views.followup_list_view, name="followup_list"),
    path("followups/<int:pk>/edit/", views.followup_edit_view, name="followup_edit"),
    path("followups/<int:pk>/status/", views.followup_status_view, name="followup_status"),
    path("followups/<int:pk>/delete/", views.followup_delete_view, name="followup_delete"),
    path("schedules/", views.schedule_list_view, name="schedule_list"),
    path("schedules/<int:pk>/edit/", views.schedule_edit_view, name="schedule_edit"),
    path("schedules/<int:pk>/toggle/", views.schedule_toggle_view, name="schedule_toggle"),
    path("schedules/<int:pk>/delete/", views.schedule_delete_view, name="schedule_delete"),
    path("blockouts/<int:pk>/delete/", views.blockout_delete_view, name="blockout_delete"),
    path("api/slots/", views.slots_json_view, name="slots_json"),
]
