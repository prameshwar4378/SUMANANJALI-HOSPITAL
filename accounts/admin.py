from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from .models import DynamicRole, User


@admin.register(DynamicRole)
class DynamicRoleAdmin(admin.ModelAdmin):
    list_display = ("name", "description", "is_active", "updated_at")
    search_fields = ("name", "description")
    filter_horizontal = ("default_units",)


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ("username", "first_name", "last_name", "job_title", "custom_role", "is_developer", "is_active")
    list_filter = ("is_developer", "custom_role", "is_active", "assigned_units")
    fieldsets = BaseUserAdmin.fieldsets + (
        (
            "Dynamic Permissions & Unit Access",
            {
                "fields": (
                    "is_developer",
                    "job_title",
                    "custom_role",
                    "override_role_features",
                    "granted_features",
                    "assigned_units",
                    "qualification",
                    "registration_number",
                    "phone",
                    "consultation_fee",
                    "max_discount_percent",
                )
            },
        ),
    )
    filter_horizontal = ("assigned_units", "groups", "user_permissions")
