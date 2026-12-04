import json
from django.contrib import messages
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core.models import BillingUnit
from core.utils import log_audit, modal_or_page_render, modal_or_redirect, paginate_queryset
from .forms import (
    DynamicRoleForm,
    HospitalLoginForm,
    HospitalPasswordChangeForm,
    StaffCreateForm,
    StaffUpdateForm,
)
from .mixins import feature_required
from .models import DynamicRole, User
from .permissions import FEATURE_GROUPS, FEATURE_LABELS


def _role_presets_json():
    presets = {}
    for r in DynamicRole.objects.filter(is_active=True).prefetch_related("default_units"):
        presets[str(r.pk)] = {
            "features": list(r.features or []),
            "unit_ids": [str(u.pk) for u in r.default_units.all()],
        }
    return json.dumps(presets)


def login_view(request):
    if request.user.is_authenticated:
        return redirect("core:dashboard")
    form = HospitalLoginForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.get_user()
        login(request, user)
        log_audit(request, "USER_LOGIN", user, f"{user.display_name} logged in ({user.get_role_display()})")
        next_url = request.GET.get("next") or "core:dashboard"
        return redirect(next_url)
    return render(request, "accounts/login.html", {"form": form})


@login_required
def logout_view(request):
    if request.method == "POST":
        log_audit(request, "USER_LOGOUT", request.user, f"{request.user.display_name} logged out")
        logout(request)
        messages.info(request, "You have been logged out safely.")
    return redirect("accounts:login")


@login_required
def profile_view(request):
    pw_form = HospitalPasswordChangeForm(request.user, data=request.POST or None)
    if request.method == "POST" and pw_form.is_valid():
        user = pw_form.save()
        update_session_auth_hash(request, user)
        log_audit(request, "PASSWORD_CHANGED", user, f"{user.display_name} changed password")
        messages.success(request, "Password updated successfully.")
        return redirect("accounts:profile")
    active_feature_labels = [
        FEATURE_LABELS[k] for k in sorted(request.user.active_feature_set()) if k in FEATURE_LABELS
    ]
    return render(
        request,
        "accounts/profile.html",
        {"pw_form": pw_form, "active_feature_labels": active_feature_labels},
    )


@feature_required("admin.staff")
def staff_list_view(request):
    qs = User.objects.select_related("custom_role").prefetch_related("assigned_units").all()
    if not request.user.is_full_developer:
        allowed_units = request.user.accessible_billing_units()
        qs = qs.filter(is_developer=False, is_superuser=False, assigned_units__in=allowed_units).distinct()

    q = (request.GET.get("q") or "").strip()
    role_id = (request.GET.get("role") or "ALL").strip()
    unit_code = (request.GET.get("unit") or "ALL").strip()
    status = (request.GET.get("status") or "ALL").strip()

    if q:
        qs = qs.filter(
            Q(username__icontains=q)
            | Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
            | Q(job_title__icontains=q)
            | Q(phone__icontains=q)
            | Q(registration_number__icontains=q)
        )
    if role_id and role_id != "ALL":
        qs = qs.filter(custom_role_id=role_id)
    if unit_code and unit_code != "ALL":
        qs = qs.filter(assigned_units__code=unit_code)
    if status == "ACTIVE":
        qs = qs.filter(is_active=True)
    elif status == "INACTIVE":
        qs = qs.filter(is_active=False)

    allowed_sorts = {"username", "-username", "first_name", "-first_name", "job_title", "-job_title"}
    sort = request.GET.get("sort", "first_name")
    qs = qs.order_by(sort if sort in allowed_sorts else "first_name")

    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    return render(
        request,
        "accounts/staff_list.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "q": q,
            "role_filter": role_id,
            "unit_filter": unit_code,
            "status_filter": status,
            "dynamic_roles": DynamicRole.objects.filter(is_active=True),
            "units": request.user.accessible_billing_units(),
            "current_sort": sort,
        },
    )


@feature_required("admin.staff")
def staff_create_view(request):
    form = StaffCreateForm(request.POST or None, acting_user=request.user)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            staff = form.save()
            log_audit(
                request,
                "STAFF_CREATED",
                staff,
                f"Created user {staff.display_name} ({staff.get_role_display()}, {len(staff.active_feature_set())} features)",
            )
            messages.success(request, f"User account '{staff.display_name}' created with custom access.")
            return modal_or_redirect(request, reverse("accounts:staff_list"))
        status_code = 422
    return modal_or_page_render(
        request,
        "accounts/_staff_modal.html",
        "accounts/staff_form.html",
        {
            "form": form,
            "is_create": True,
            "feature_groups": FEATURE_GROUPS,
            "selected_features": form.selected_features,
            "role_presets_json": _role_presets_json(),
            "cancel_url": reverse("accounts:staff_list"),
        },
        status=status_code,
    )


@feature_required("admin.staff")
def staff_edit_view(request, pk):
    staff = get_object_or_404(User, pk=pk)
    if not request.user.is_full_developer and staff.is_full_developer:
        messages.error(request, "Only Developer accounts can edit another Developer account.")
        return modal_or_redirect(request, reverse("accounts:staff_list"))

    form = StaffUpdateForm(request.POST or None, instance=staff, acting_user=request.user)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save()
            log_audit(
                request,
                "STAFF_UPDATED",
                updated,
                f"Updated access for {updated.display_name} ({len(updated.active_feature_set())} features)",
            )
            messages.success(request, f"Updated access & details for '{updated.display_name}'.")
            return modal_or_redirect(request, reverse("accounts:staff_list"))
        status_code = 422
    return modal_or_page_render(
        request,
        "accounts/_staff_modal.html",
        "accounts/staff_form.html",
        {
            "form": form,
            "staff_obj": staff,
            "is_create": False,
            "feature_groups": FEATURE_GROUPS,
            "selected_features": form.selected_features,
            "role_presets_json": _role_presets_json(),
            "cancel_url": reverse("accounts:staff_list"),
        },
        status=status_code,
    )


@feature_required("admin.roles")
def role_list_view(request):
    qs = DynamicRole.objects.prefetch_related("default_units", "users").all()
    q = (request.GET.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(description__icontains=q))
    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    return render(
        request,
        "accounts/role_list.html",
        {"page_obj": page_obj, "page_size": page_size, "q": q},
    )


@feature_required("admin.roles")
def role_create_view(request):
    form = DynamicRoleForm(request.POST or None)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            role_obj = form.save()
            log_audit(
                request,
                "DYNAMIC_ROLE_CREATED",
                role_obj,
                f"Created dynamic role '{role_obj.name}' ({len(role_obj.features)} features)",
            )
            messages.success(request, f"Dynamic role '{role_obj.name}' created.")
            return modal_or_redirect(request, reverse("accounts:role_list"))
        status_code = 422
    return modal_or_page_render(
        request,
        "accounts/_role_modal.html",
        "accounts/role_form.html",
        {
            "form": form,
            "is_create": True,
            "feature_groups": FEATURE_GROUPS,
            "selected_features": form.selected_features,
            "cancel_url": reverse("accounts:role_list"),
        },
        status=status_code,
    )


@feature_required("admin.roles")
def role_edit_view(request, pk):
    role_obj = get_object_or_404(DynamicRole, pk=pk)
    form = DynamicRoleForm(request.POST or None, instance=role_obj)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save()
            log_audit(
                request,
                "DYNAMIC_ROLE_UPDATED",
                updated,
                f"Updated dynamic role '{updated.name}' ({len(updated.features)} features)",
            )
            messages.success(request, f"Updated dynamic role '{updated.name}'.")
            return modal_or_redirect(request, reverse("accounts:role_list"))
        status_code = 422
    return modal_or_page_render(
        request,
        "accounts/_role_modal.html",
        "accounts/role_form.html",
        {
            "form": form,
            "role_obj": role_obj,
            "is_create": False,
            "feature_groups": FEATURE_GROUPS,
            "selected_features": form.selected_features,
            "cancel_url": reverse("accounts:role_list"),
        },
        status=status_code,
    )


@feature_required("admin.roles")
@require_POST
def role_delete_view(request, pk):
    role_obj = get_object_or_404(DynamicRole, pk=pk)
    name = role_obj.name
    role_obj.delete()
    log_audit(request, "DYNAMIC_ROLE_DELETED", summary=f"Deleted dynamic role '{name}'")
    messages.info(request, f"Deleted role template '{name}'.")
    return redirect("accounts:role_list")
