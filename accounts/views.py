import json
from decimal import Decimal
from django.contrib import messages
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core.forms import attach_quick_add
from core.models import BillingUnit
from core.utils import log_audit, modal_or_page_render, modal_or_redirect, paginate_queryset, safe_next_url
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
    if role_id and role_id != "ALL" and role_id.isdigit():
        qs = qs.filter(custom_role_id=int(role_id))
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
    is_inline = (request.GET.get("inline") == "1") or (request.POST.get("inline") == "1")
    is_doctor_preset = (request.GET.get("doctor") == "1") or (request.POST.get("doctor_preset") == "1")
    preset_unit_id = (request.GET.get("unit") or request.POST.get("preset_unit") or "").strip()

    initial = {}
    initial_features = set()
    if is_doctor_preset:
        initial_features.add("appointments.is_doctor")
        initial.setdefault("job_title", "Consulting Doctor")
        initial.setdefault("override_role_features", True)
        initial.setdefault("max_discount_percent", Decimal("100.00"))
        actor_allowed = request.user.active_feature_set()
        for bkey in ("billing.orders", "billing.invoices", "billing.create_invoice"):
            if request.user.is_full_developer or bkey in actor_allowed:
                initial_features.add(bkey)

    if preset_unit_id and preset_unit_id.isdigit():
        unit_obj = request.user.accessible_billing_units().filter(pk=int(preset_unit_id)).first()
        if unit_obj:
            initial["assigned_units"] = [unit_obj.pk]
            if is_doctor_preset:
                for pkey in ("patients.view", "appointments.view"):
                    if request.user.is_full_developer or pkey in request.user.active_feature_set():
                        initial_features.add(pkey)
                if unit_obj.code == BillingUnit.Code.DENTAL:
                    for dkey in ("dental.queue", "dental.clinical"):
                        if request.user.is_full_developer or dkey in request.user.active_feature_set():
                            initial_features.add(dkey)
                elif unit_obj.code == BillingUnit.Code.EYE:
                    for ekey in ("eye.queue", "eye.exam"):
                        if request.user.is_full_developer or ekey in request.user.active_feature_set():
                            initial_features.add(ekey)

    raw_name = (request.GET.get("name") or "").strip()
    if raw_name:
        parts = raw_name.split(None, 1)
        initial["first_name"] = parts[0][:150]
        if len(parts) > 1:
            initial["last_name"] = parts[1][:150]

    form = StaffCreateForm(
        request.POST or None,
        acting_user=request.user,
        initial=initial,
        initial_features=initial_features,
    )
    if not is_inline and request.user.has_feature("admin.roles"):
        attach_quick_add(
            form.fields["custom_role"],
            f"{reverse('accounts:role_create')}?inline=1",
            "Add New Role Template",
            size="lg",
        )
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            if is_inline and is_doctor_preset and not form.cleaned_data.get("is_developer"):
                posted_feats = set(form._get_posted_features())
                if "appointments.is_doctor" not in posted_feats:
                    form.add_error(
                        None,
                        "Please keep 'Consulting Doctor / Appear in OPD Doctor List' enabled in the Feature Matrix.",
                    )
                elif not form.cleaned_data["assigned_units"].filter(is_clinical=True).exists():
                    form.add_error(
                        "assigned_units",
                        "Select at least one Clinical Billing Unit for this Consulting Doctor.",
                    )

            if not form.errors:
                staff = form.save()
                log_audit(
                    request,
                    "STAFF_CREATED",
                    staff,
                    f"Created user {staff.display_name} ({staff.get_role_display()}, {len(staff.active_feature_set())} features)",
                )
                if is_inline:
                    return JsonResponse(
                        {
                            "ok": True,
                            "inline": True,
                            "doctor": {
                                "id": str(staff.pk),
                                "name": staff.display_name,
                                "label": f"{staff.display_name} ({staff.get_role_display()})",
                                "unit_ids": [str(u.pk) for u in staff.accessible_billing_units()],
                                "is_consulting_doctor": staff.is_consulting_doctor,
                                "consultation_fee": str(staff.consultation_fee or Decimal("0.00")),
                            },
                        }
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
            "is_inline": is_inline,
            "is_doctor_preset": is_doctor_preset,
            "preset_unit_id": preset_unit_id,
            "feature_groups": FEATURE_GROUPS,
            "selected_features": form.selected_features,
            "role_presets_json": _role_presets_json(),
            "cancel_url": reverse("accounts:staff_list"),
        },
        status=status_code,
    )


def _get_manageable_staff(request, pk):
    staff = get_object_or_404(
        User.objects.select_related("custom_role").prefetch_related("assigned_units"),
        pk=pk,
    )
    if not request.user.is_full_admin:
        if staff.is_full_admin:
            raise PermissionDenied("Only Master Admin accounts can manage Master Admin accounts.")
        allowed_units = request.user.accessible_billing_units()
        if staff.assigned_units.exists() and not staff.assigned_units.filter(pk__in=allowed_units).exists():
            if staff.pk != request.user.pk:
                raise PermissionDenied("You cannot manage staff outside your assigned hospital units.")
    return staff


def _staff_linked_refs(staff):
    refs = []
    skip_models = {"AuditLog", "LogEntry"}
    seen_labels = {}
    for rel in User._meta.related_objects:
        if rel.many_to_many or rel.related_model.__name__ in skip_models:
            continue
        model = rel.related_model
        field_name = rel.field.name
        cnt = model.objects.filter(**{field_name: staff}).count()
        if cnt:
            verbose = str(model._meta.verbose_name_plural).capitalize()
            seen_labels[verbose] = seen_labels.get(verbose, 0) + cnt
    for label, cnt in seen_labels.items():
        refs.append(f"{cnt} {label}")
    return refs


def _staff_delete_blockers(request, staff):
    blockers = []
    if staff.pk == request.user.pk:
        blockers.append("Cannot delete your own currently logged-in account.")
    if staff.is_full_admin:
        blockers.append("Master Admin accounts cannot be deleted directly.")
    blockers.extend(_staff_linked_refs(staff))
    return blockers


@feature_required("admin.staff")
def staff_detail_view(request, pk):
    staff = _get_manageable_staff(request, pk)
    next_url = safe_next_url(request, reverse("accounts:staff_list"))
    active_keys = staff.active_feature_set()
    grouped_features = []
    for grp in FEATURE_GROUPS:
        items = [(code, label) for code, label in grp["features"] if code in active_keys]
        if items:
            grouped_features.append((grp["label"], items))
    blockers = _staff_delete_blockers(request, staff)
    return modal_or_page_render(
        request,
        "accounts/_staff_detail_modal.html",
        "accounts/staff_form.html",
        {
            "staff_obj": staff,
            "grouped_features": grouped_features,
            "active_feature_count": len(active_keys),
            "can_delete": len(blockers) == 0,
            "next_url": next_url,
            "cancel_url": next_url,
            "modal_size_class": "max-w-2xl",
        },
    )


@feature_required("admin.staff")
def staff_edit_view(request, pk):
    staff = get_object_or_404(User, pk=pk)
    if not request.user.is_full_admin and staff.is_full_admin:
        messages.error(request, "Only Master Admin accounts can edit another Master Admin account.")
        return modal_or_redirect(request, reverse("accounts:staff_list"))
    if not request.user.is_full_developer:
        allowed_units = request.user.accessible_billing_units()
        if staff.assigned_units.exists() and not staff.assigned_units.filter(pk__in=allowed_units).exists():
            if staff.pk != request.user.pk:
                raise PermissionDenied("You cannot edit staff outside your assigned hospital units.")

    next_url = safe_next_url(request, reverse("accounts:staff_list"))
    form = StaffUpdateForm(request.POST or None, instance=staff, acting_user=request.user)
    if request.user.has_feature("admin.roles"):
        attach_quick_add(
            form.fields["custom_role"],
            f"{reverse('accounts:role_create')}?inline=1",
            "Add New Role Template",
            size="lg",
        )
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
            return modal_or_redirect(request, next_url)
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
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


@feature_required("admin.staff")
@require_POST
def staff_toggle_view(request, pk):
    staff = _get_manageable_staff(request, pk)
    next_url = safe_next_url(request, reverse("accounts:staff_list"))
    if staff.pk == request.user.pk and staff.is_active:
        messages.error(request, "You cannot deactivate your own logged-in account.")
        return modal_or_redirect(request, next_url)
    if (
        staff.is_full_developer
        and staff.is_active
        and User.objects.filter(is_active=True).filter(Q(is_developer=True) | Q(is_superuser=True)).count() <= 1
    ):
        messages.error(request, "Cannot deactivate the last active Master Admin account.")
        return modal_or_redirect(request, next_url)

    staff.is_active = not staff.is_active
    staff.save(update_fields=["is_active"])
    state_label = "activated" if staff.is_active else "deactivated"
    log_audit(
        request,
        "STAFF_STATUS_TOGGLED",
        staff,
        f"{state_label.capitalize()} user account {staff.display_name} ({staff.username})",
    )
    messages.success(request, f"Account '{staff.display_name}' {state_label}.")
    return modal_or_redirect(request, next_url)


@feature_required("admin.staff")
def staff_delete_view(request, pk):
    staff = _get_manageable_staff(request, pk)
    next_url = safe_next_url(request, reverse("accounts:staff_list"))
    blockers = _staff_delete_blockers(request, staff)
    can_delete = len(blockers) == 0
    status_code = 200

    if request.method == "POST":
        if not can_delete:
            status_code = 422
            if not request.headers.get("X-Modal-Form"):
                messages.error(request, blockers[0])
                return redirect(next_url)
        else:
            name = staff.display_name
            uname = staff.username
            staff.delete()
            log_audit(request, "STAFF_DELETED", None, f"Deleted unused user account {name} ({uname})")
            messages.success(request, f"Deleted user account '{name}' ({uname}).")
            return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "accounts/_staff_delete_modal.html",
        "accounts/staff_form.html",
        {
            "staff_obj": staff,
            "can_delete": can_delete,
            "linked_refs": blockers,
            "can_deactivate": staff.is_active and staff.pk != request.user.pk and not staff.is_full_developer,
            "next_url": next_url,
            "cancel_url": next_url,
            "modal_size_class": "max-w-lg",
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
    is_inline = (request.GET.get("inline") == "1") or (request.POST.get("inline") == "1")
    initial = {}
    initial_features = None
    clone_id = (request.GET.get("clone") or "").strip()
    if request.method == "GET" and clone_id.isdigit():
        src_role = DynamicRole.objects.prefetch_related("default_units").filter(pk=int(clone_id)).first()
        if src_role:
            initial["name"] = f"{src_role.name} (Copy)"[:120]
            initial["description"] = src_role.description
            initial["default_units"] = list(src_role.default_units.values_list("pk", flat=True))
            initial["is_active"] = src_role.is_active
            initial_features = list(src_role.features or [])
    if request.method == "GET" and request.GET.get("name"):
        initial["name"] = request.GET.get("name").strip()[:80]
    form = DynamicRoleForm(request.POST or None, initial=initial, initial_features=initial_features)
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
            if is_inline:
                return JsonResponse(
                    {
                        "ok": True,
                        "inline": True,
                        "record": {
                            "id": str(role_obj.pk),
                            "name": role_obj.name,
                            "label": role_obj.name,
                            "features": list(role_obj.features or []),
                            "unit_ids": [str(u.pk) for u in role_obj.default_units.all()],
                        },
                    }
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
            "is_inline": is_inline,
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
