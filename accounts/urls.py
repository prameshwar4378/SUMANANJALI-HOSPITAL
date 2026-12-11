from django.urls import path
from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("profile/", views.profile_view, name="profile"),
    path("staff/", views.staff_list_view, name="staff_list"),
    path("staff/new/", views.staff_create_view, name="staff_create"),
    path("staff/<int:pk>/detail/", views.staff_detail_view, name="staff_detail"),
    path("staff/<int:pk>/edit/", views.staff_edit_view, name="staff_edit"),
    path("staff/<int:pk>/toggle/", views.staff_toggle_view, name="staff_toggle"),
    path("staff/<int:pk>/delete/", views.staff_delete_view, name="staff_delete"),
    path("roles/", views.role_list_view, name="role_list"),
    path("roles/new/", views.role_create_view, name="role_create"),
    path("roles/<int:pk>/edit/", views.role_edit_view, name="role_edit"),
    path("roles/<int:pk>/delete/", views.role_delete_view, name="role_delete"),
]
