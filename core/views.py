import json
import mimetypes
import os
import re
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, ProtectedError, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.mixins import feature_required
from .models import AuditLog, BillingUnit, HospitalSettings
from .standard_catalog import ensure_standard_units_catalog_and_roles
from .unit_forms import BillingUnitForm, HospitalSettingsForm
from .utils import is_modal_request, log_audit, modal_or_page_render, modal_or_redirect, paginate_queryset, safe_next_url


@login_required
def dashboard_view(request):
    """Feature-and-unit-scoped hospital dashboard."""
    from appointments.models import Appointment, FollowUpPlan
    from billing.models import BillableOrder, Invoice
    from patients.models import Patient
    from prescriptions.models import MedicinePrescription, OpticalPrescription

    today = timezone.localdate()
    user = request.user
    accessible_units = user.accessible_billing_units()

    today_appointments = Appointment.objects.filter(
        appointment_date=today,
        billing_unit__in=accessible_units,
    ).select_related("patient", "billing_unit", "doctor")

    dental_queue_count = (
        Appointment.objects.filter(
            appointment_date=today,
            billing_unit__code=BillingUnit.Code.DENTAL,
        )
        .exclude(status__in=["CANCELLED", "NO_SHOW"])
        .count()
        if user.can_access_unit(BillingUnit.Code.DENTAL)
        else 0
    )

    eye_queue_count = (
        Appointment.objects.filter(
            appointment_date=today,
            billing_unit__code=BillingUnit.Code.EYE,
        )
        .exclude(status__in=["CANCELLED", "NO_SHOW"])
        .count()
        if user.can_access_unit(BillingUnit.Code.EYE)
        else 0
    )

    due_followups = FollowUpPlan.objects.filter(
        status=FollowUpPlan.Status.PENDING,
        recommended_date__lte=today,
        billing_unit__in=accessible_units,
    ).select_related("patient", "billing_unit", "doctor")[:8]

    pending_orders_count = (
        BillableOrder.objects.filter(
            status=BillableOrder.Status.PENDING,
            billing_unit__in=accessible_units,
        ).count()
        if user.has_any_feature("billing.orders", "billing.create_invoice")
        else 0
    )

    pending_med_rx_count = (
        MedicinePrescription.objects.filter(dispense_status=MedicinePrescription.DispenseStatus.PENDING).count()
        if user.has_feature("sharing.medical_rx")
        else 0
    )
    pending_optical_rx_count = (
        OpticalPrescription.objects.filter(order_status=OpticalPrescription.OrderStatus.PENDING).count()
        if user.has_feature("sharing.optical_rx")
        else 0
    )

    unit_collections = []
    if user.has_any_feature("billing.invoices", "billing.create_invoice", "reports.view"):
        from billing.models import PaymentTransaction

        tz = timezone.get_current_timezone()
        day_start = timezone.make_aware(datetime.combine(today, time.min), tz)
        day_end = day_start + timedelta(days=1)

        for unit in accessible_units.filter(is_billing_active=True):
            inv_today_qs = Invoice.objects.filter(
                billing_unit=unit,
                invoice_date=today,
            ).exclude(status=Invoice.Status.CANCELLED)
            billed_today = inv_today_qs.aggregate(billed=Sum("net_total"))["billed"] or Decimal("0.00")

            tx_today_qs = PaymentTransaction.objects.filter(
                invoice__billing_unit=unit,
                paid_at__gte=day_start,
                paid_at__lt=day_end,
            ).exclude(invoice__status=Invoice.Status.CANCELLED)
            paid_today = (
                tx_today_qs.filter(
                    transaction_type__in=[
                        PaymentTransaction.TransactionType.PAYMENT,
                        PaymentTransaction.TransactionType.ADVANCE,
                    ]
                ).aggregate(total=Sum("amount"))["total"]
                or Decimal("0.00")
            )
            refunded_today = (
                tx_today_qs.filter(
                    transaction_type=PaymentTransaction.TransactionType.REFUND,
                ).aggregate(total=Sum("amount"))["total"]
                or Decimal("0.00")
            )
            collected_today = max(Decimal("0.00"), paid_today - refunded_today)

            due_qs = (
                Invoice.objects.filter(billing_unit=unit, due_amount__gt=0)
                .exclude(status=Invoice.Status.CANCELLED)
            )
            unpaid_due_qs = due_qs.exclude(status=Invoice.Status.PARTIAL)
            partial_due_qs = due_qs.filter(status=Invoice.Status.PARTIAL)

            unpaid_invoice_due = (
                unpaid_due_qs.aggregate(due=Sum("due_amount"))["due"] or Decimal("0.00")
            ).quantize(Decimal("0.01"))
            unpaid_invoice_count = unpaid_due_qs.count()

            partial_due = (
                partial_due_qs.aggregate(due=Sum("due_amount"))["due"] or Decimal("0.00")
            ).quantize(Decimal("0.01"))
            partial_count = partial_due_qs.count()

            total_due = (unpaid_invoice_due + partial_due).quantize(Decimal("0.01"))

            pending_orders = list(
                BillableOrder.objects.filter(
                    billing_unit=unit,
                    status=BillableOrder.Status.PENDING,
                ).only("unit_price", "quantity", "tax_percent")
            )
            unbilled_count = len(pending_orders)
            unbilled_total = sum((o.estimated_total for o in pending_orders), Decimal("0.00")).quantize(Decimal("0.01"))

            actual_pending = (unbilled_total + unpaid_invoice_due).quantize(Decimal("0.01"))
            total_pending = (actual_pending + partial_due).quantize(Decimal("0.01"))

            unit_collections.append(
                {
                    "unit": unit,
                    "count": inv_today_qs.count(),
                    "billed": billed_today,
                    "collected": collected_today,
                    "due": total_due,
                    "unpaid_count": due_qs.count(),
                    "unpaid_invoice_due": unpaid_invoice_due,
                    "unpaid_invoice_count": unpaid_invoice_count,
                    "unbilled_total": unbilled_total,
                    "unbilled_count": unbilled_count,
                    "actual_pending": actual_pending,
                    "partial_due": partial_due,
                    "partial_count": partial_count,
                    "total_pending": total_pending,
                }
            )

    context = {
        "today": today,
        "total_patients": Patient.objects.count() if user.has_feature("patients.view") else 0,
        "dental_queue_count": dental_queue_count,
        "eye_queue_count": eye_queue_count,
        "today_appointments": (
            today_appointments.order_by("slot_time", "token_number")[:12]
            if user.has_feature("appointments.view")
            else []
        ),
        "due_followups": due_followups if user.has_feature("appointments.view") else [],
        "pending_orders_count": pending_orders_count,
        "pending_med_rx_count": pending_med_rx_count,
        "pending_optical_rx_count": pending_optical_rx_count,
        "unit_collections": unit_collections,
    }
    return render(request, "core/dashboard.html", context)


def _get_settings_tabs_for_user(user):
    tabs = []
    settings_url = reverse("core:settings")
    if user.has_feature("admin.hospital_branding"):
        tabs.append({"key": "general", "label": "General & Branding", "url": f"{settings_url}?tab=general"})
    if user.has_feature("admin.billing_units"):
        tabs.append({"key": "units", "label": "Billing Units & Titles", "url": f"{settings_url}?tab=units"})
    if user.has_any_feature("admin.whatsapp", "admin.hospital_branding"):
        tabs.append({"key": "whatsapp", "label": "WhatsApp & SMS", "url": f"{settings_url}?tab=whatsapp"})
    return tabs


def _can_manage_billing_unit(user, unit) -> bool:
    if user.is_full_developer:
        return True
    return user.assigned_units.filter(pk=unit.pk).exists()


def _manageable_billing_units_queryset(user):
    qs = BillingUnit.objects.all() if user.is_full_developer else user.assigned_units.all()
    return qs.annotate(
        service_count=Count("service_items", distinct=True),
        invoice_count=Count("invoices", distinct=True),
    ).order_by("display_order", "name")


def _billing_unit_linked_refs(unit):
    """Inspect all protected FKs referencing a BillingUnit cleanly before deletion."""
    from appointments.models import Appointment, DoctorSchedule, FollowUpPlan
    from billing.models import BillableOrder, Invoice, ServiceItem
    from prescriptions.models import CrossReferral, MedicineGroup, MedicineItem, MedicinePrescription

    stats = {
        "services": ServiceItem.objects.filter(billing_unit=unit).count(),
        "invoices": Invoice.objects.filter(billing_unit=unit).count(),
        "orders": BillableOrder.objects.filter(billing_unit=unit).count(),
        "appointments": Appointment.objects.filter(billing_unit=unit).count(),
        "followups": FollowUpPlan.objects.filter(billing_unit=unit).count(),
        "schedules": DoctorSchedule.objects.filter(billing_unit=unit).count(),
        "prescriptions": MedicinePrescription.objects.filter(source_unit=unit).count(),
        "medicines": MedicineItem.objects.filter(billing_unit=unit).count(),
        "medicine_groups": MedicineGroup.objects.filter(billing_unit=unit).count(),
        "referrals": CrossReferral.objects.filter(Q(from_unit=unit) | Q(to_unit=unit)).count(),
        "staff": unit.staff_members.count(),
    }

    labels = [
        ("services", "service tariff item(s)"),
        ("invoices", "invoice(s)"),
        ("orders", "billable order(s)"),
        ("appointments", "OPD appointment(s)"),
        ("followups", "follow-up recall(s)"),
        ("schedules", "doctor schedule(s)"),
        ("prescriptions", "medicine prescription(s)"),
        ("medicines", "catalog medicine(s)"),
        ("medicine_groups", "medicine group(s)"),
        ("referrals", "cross-department referral(s)"),
    ]
    refs = [f"{stats[k]} {lbl}" for k, lbl in labels if stats[k] > 0]
    return refs, stats


def _missing_billing_unit_presets(hs):
    """Build quick-fill preset definitions for standard hospital units not yet created."""
    existing_codes = {c.upper() for c in BillingUnit.objects.values_list("code", flat=True)}
    stem = hs.brand_stem().upper()
    campus_addr = hs.address or "Main Hospital Campus"
    footer = hs.default_print_footer or "Thank you for visiting. Get well soon!"
    catalog = [
        {
            "code": BillingUnit.Code.DENTAL,
            "name": "Dental Hospital",
            "billing_title": f"{stem} DENTAL HOSPITAL",
            "subtitle": "Comprehensive Dental Care, Endodontics & Implant Centre",
            "invoice_prefix": "DEN",
            "token_prefix": "D",
            "accent_color": "#28375C",
            "address": campus_addr,
            "phone": hs.phone or "",
            "footer_notes": footer,
            "is_clinical": True,
            "is_billing_active": True,
            "display_order": 1,
        },
        {
            "code": BillingUnit.Code.EYE,
            "name": "Eye Hospital",
            "billing_title": f"{stem} EYE HOSPITAL",
            "subtitle": "Ophthalmology, Cataract Microsurgery & Vision Care",
            "invoice_prefix": "EYE",
            "token_prefix": "E",
            "accent_color": "#1E3A5F",
            "address": campus_addr,
            "phone": hs.phone or "",
            "footer_notes": footer,
            "is_clinical": True,
            "is_billing_active": True,
            "display_order": 2,
        },
        {
            "code": BillingUnit.Code.MEDICAL,
            "name": "Medical / Pharmacy",
            "billing_title": f"{stem} MEDICALS",
            "subtitle": "Hospital Pharmacy & Dispensary",
            "invoice_prefix": "MED",
            "token_prefix": "M",
            "accent_color": "#0F766E",
            "address": campus_addr,
            "phone": hs.phone or "",
            "footer_notes": footer,
            "is_clinical": False,
            "is_billing_active": False,
            "display_order": 3,
        },
        {
            "code": BillingUnit.Code.OPTICAL,
            "name": "Opticals",
            "billing_title": f"{stem} OPTICALS",
            "subtitle": "Prescription Eyewear & Contact Lens Studio",
            "invoice_prefix": "OPT",
            "token_prefix": "O",
            "accent_color": "#1D4ED8",
            "address": campus_addr,
            "phone": hs.phone or "",
            "footer_notes": footer,
            "is_clinical": False,
            "is_billing_active": False,
            "display_order": 4,
        },
    ]
    return [item for item in catalog if item["code"] not in existing_codes]


@login_required
def settings_hub_view(request, forced_tab=None):
    """Unified tabbed Hospital Settings & Configuration workspace."""
    settings_tabs = _get_settings_tabs_for_user(request.user)
    if not settings_tabs:
        raise PermissionDenied("You do not have permission to access hospital settings.")

    permitted_keys = [t["key"] for t in settings_tabs]
    requested_tab = forced_tab or (request.GET.get("tab") or request.POST.get("settings_tab") or "").strip().lower()

    if requested_tab:
        if requested_tab not in ("general", "units", "whatsapp"):
            requested_tab = permitted_keys[0]
        elif requested_tab not in permitted_keys:
            raise PermissionDenied("You do not have permission to access this settings tab.")
        active_tab = requested_tab
    else:
        active_tab = permitted_keys[0]

    context = {
        "settings_tabs": settings_tabs,
        "active_tab": active_tab,
    }

    if active_tab == "general":
        hs = HospitalSettings.get_solo()
        form = HospitalSettingsForm(request.POST or None, request.FILES or None, instance=hs)
        if request.method == "POST":
            if form.is_valid():
                updated = form.save()
                if form.cleaned_data.get("sync_unit_titles"):
                    updated.sync_billing_units(force=True)
                log_audit(request, "HOSPITAL_SETTINGS_UPDATED", updated, f"Updated tenant branding '{updated.hospital_name}'")
                messages.success(request, f"Updated hospital settings for '{updated.hospital_name}'.")
                return redirect(f"{reverse('core:settings')}?tab=general")
            messages.error(request, "Please correct the highlighted hospital branding fields.")
        context.update({
            "hs_form": form,
            "hospital_obj": hs,
        })
    elif active_tab == "units":
        all_units_qs = _manageable_billing_units_queryset(request.user)
        q_units = (request.GET.get("q") or "").strip()
        unit_status = (request.GET.get("status") or "ALL").strip().upper()
        units_qs = all_units_qs
        if q_units:
            units_qs = units_qs.filter(
                Q(name__icontains=q_units)
                | Q(code__icontains=q_units)
                | Q(billing_title__icontains=q_units)
                | Q(invoice_prefix__icontains=q_units)
            )
        if unit_status == "ACTIVE":
            units_qs = units_qs.filter(is_active=True)
        elif unit_status == "INACTIVE":
            units_qs = units_qs.filter(is_active=False)

        hs = HospitalSettings.get_solo()
        can_setup_standard = request.user.is_full_developer or (
            request.user.has_feature("admin.billing_units")
            and request.user.has_feature("billing.services")
            and request.user.has_feature("admin.roles")
        )
        context.update({
            "units": list(units_qs),
            "q_units": q_units,
            "unit_status": unit_status,
            "total_units_count": all_units_qs.count(),
            "active_units_count": all_units_qs.filter(is_active=True).count(),
            "missing_presets": _missing_billing_unit_presets(hs) if request.user.is_full_developer else [],
            "can_setup_standard": can_setup_standard,
        })
    elif active_tab == "whatsapp":
        from notifications.views import handle_whatsapp_settings_tab
        redir, wa_ctx = handle_whatsapp_settings_tab(request, redirect_url_name="core:settings")
        if redir is not None:
            return redir
        context.update(wa_ctx)

    return render(request, "core/settings_hub.html", context)


@feature_required("admin.hospital_branding")
def hospital_settings_view(request):
    """SaaS white-label tenant settings (modal endpoint or General tab inside Settings Hub)."""
    if not is_modal_request(request):
        return settings_hub_view(request, forced_tab="general")

    hs = HospitalSettings.get_solo()
    form = HospitalSettingsForm(request.POST or None, request.FILES or None, instance=hs)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save()
            if form.cleaned_data.get("sync_unit_titles"):
                updated.sync_billing_units(force=True)
            log_audit(request, "HOSPITAL_SETTINGS_UPDATED", updated, f"Updated tenant branding '{updated.hospital_name}'")
            messages.success(request, f"Updated hospital settings for '{updated.hospital_name}'.")
            return modal_or_redirect(request, f"{reverse('core:settings')}?tab=units")
        status_code = 422
    return modal_or_page_render(
        request,
        "core/_hospital_settings_modal.html",
        "core/hospital_settings.html",
        {"form": form, "hospital_obj": hs, "cancel_url": f"{reverse('core:settings')}?tab=general"},
        status=status_code,
    )


@feature_required("admin.billing_units")
def billing_unit_list_view(request):
    return settings_hub_view(request, forced_tab="units")


@feature_required("admin.billing_units")
@require_POST
def setup_standard_catalog_view(request):
    """Non-destructively add any missing default Billing Units, Service Tariffs, and Dynamic Roles."""
    if not (
        request.user.is_full_developer
        or (request.user.has_feature("billing.services") and request.user.has_feature("admin.roles"))
    ):
        raise PermissionDenied("Requires Billing Unit, Service Catalog, and Role management permissions.")

    res = ensure_standard_units_catalog_and_roles(sync_role_units=False)
    created_u = res["created_units"]
    created_s = res["created_services"]
    created_r = res["created_roles"]
    created_m = res.get("created_medicines", 0)
    created_mg = res.get("created_med_groups", 0)
    log_audit(
        request,
        "STANDARD_CATALOG_INITIALIZED",
        None,
        f"Synced standard setup: +{created_u} units, +{created_s} services, +{created_r} roles, +{created_m} medicines, +{created_mg} groups",
    )
    if created_u or created_s or created_r or created_m or created_mg:
        messages.success(
            request,
            f"Standard hospital catalog synced: added {created_u} unit(s), {created_s} tariff item(s), {created_r} role(s), {created_m} medicine(s), and {created_mg} medicine group(s).",
        )
    else:
        messages.info(request, "All standard billing units, tariff items, role templates, and medicines are already in place.")
    return redirect(f"{reverse('core:settings')}?tab=units")


@feature_required("admin.billing_units")
def billing_unit_create_view(request):
    """Create a new Billing Unit (department/billing title) from Settings Hub or inline quick-add."""
    hs = HospitalSettings.get_solo()
    is_inline = (request.GET.get("inline") == "1") or (request.POST.get("inline") == "1")
    clinical_preset = (request.GET.get("clinical") == "1") or (request.POST.get("clinical_preset") == "1")
    billing_preset = (request.GET.get("billing") == "1") or (request.POST.get("billing_preset") == "1")
    presets = _missing_billing_unit_presets(hs)
    preset_key = (request.GET.get("preset") or "").strip().upper()
    next_url = safe_next_url(request, f"{reverse('core:settings')}?tab=units")

    initial = {
        "next_invoice_seq": 1,
        "display_order": BillingUnit.objects.count() + 1,
        "accent_color": "#28375C",
        "address": hs.address or "",
        "phone": hs.phone or "",
        "footer_notes": hs.default_print_footer or "Thank you for visiting. Get well soon!",
        "is_clinical": True,
        "is_billing_active": True,
        "is_active": True,
    }
    if preset_key:
        matched = next((p for p in presets if p["code"] == preset_key), None)
        if matched:
            initial.update(matched)
    elif request.method == "GET" and request.GET.get("name"):
        raw_name = request.GET.get("name").strip()[:80]
        if raw_name:
            initial["name"] = raw_name
            initial["billing_title"] = f"{hs.hospital_name} — {raw_name}".strip(" —")[:160] if hs.hospital_name else raw_name
            slug_code = re.sub(r"[^A-Z0-9]+", "_", raw_name.upper()).strip("_")[:16]
            if slug_code and not BillingUnit.objects.filter(code=slug_code).exists():
                initial["code"] = slug_code
                prefix_base = re.sub(r"[^A-Z0-9]+", "", raw_name.upper())
                if prefix_base:
                    initial["invoice_prefix"] = prefix_base[:3]
                    initial["token_prefix"] = prefix_base[:1]

    form = BillingUnitForm(request.POST or None, request.FILES or None, initial=initial)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            if is_inline and not form.cleaned_data.get("is_active"):
                form.add_error("is_active", "New unit must be active to be selected right away.")
            elif is_inline and clinical_preset and not form.cleaned_data.get("is_clinical"):
                form.add_error("is_clinical", "Keep 'Is clinical' enabled so this unit appears in clinical dropdowns.")
            elif is_inline and billing_preset and not form.cleaned_data.get("is_billing_active"):
                form.add_error("is_billing_active", "Keep 'Is billing active' enabled so invoices can be billed under it.")

            if not form.errors:
                created = form.save()
                if not request.user.is_full_developer:
                    request.user.assigned_units.add(created)
                log_audit(
                    request,
                    "BILLING_UNIT_CREATED",
                    created,
                    f"Created billing unit '{created.billing_title}' ({created.code})",
                )
                if is_inline:
                    logo_url = created.logo.url if created.logo else (hs.logo.url if hs.logo else "")
                    return JsonResponse(
                        {
                            "ok": True,
                            "inline": True,
                            "record": {
                                "id": str(created.pk),
                                "code": created.code,
                                "name": created.name,
                                "label": created.name,
                                "invoice_label": f"{created.billing_title} ({created.invoice_prefix}-)",
                                "billing_title": created.billing_title,
                                "invoice_prefix": created.invoice_prefix,
                                "logo_url": logo_url,
                                "is_clinical": created.is_clinical,
                                "is_billing_active": created.is_billing_active,
                            },
                        }
                    )
                messages.success(request, f"Created billing unit '{created.name}' ({created.code}).")
                return modal_or_redirect(request, next_url)
        status_code = 422

    return modal_or_page_render(
        request,
        "core/_billing_unit_modal.html",
        "core/billing_unit_form.html",
        {
            "form": form,
            "is_create": True,
            "is_inline": is_inline,
            "clinical_preset": clinical_preset,
            "billing_preset": billing_preset,
            "presets": presets,
            "presets_json": json.dumps(presets),
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


@feature_required("admin.billing_units")
def billing_unit_detail_view(request, pk):
    """Display full Billing Unit details, configuration flags, and usage metrics."""
    unit = get_object_or_404(BillingUnit, pk=pk)
    if not _can_manage_billing_unit(request.user, unit):
        raise PermissionDenied("You do not have access to this unit.")

    linked_refs, stats = _billing_unit_linked_refs(unit)
    back_url = safe_next_url(request, f"{reverse('core:settings')}?tab=units")
    return modal_or_page_render(
        request,
        "core/_billing_unit_detail_modal.html",
        "core/billing_unit_detail_page.html",
        {
            "unit": unit,
            "stats": stats,
            "linked_refs": linked_refs,
            "can_delete": not bool(linked_refs),
            "next_url": back_url,
            "cancel_url": back_url,
        },
    )


@feature_required("admin.billing_units")
def billing_unit_edit_view(request, pk):
    unit = get_object_or_404(BillingUnit, pk=pk)
    if not _can_manage_billing_unit(request.user, unit):
        raise PermissionDenied("You do not have access to this unit.")

    next_url = safe_next_url(request, f"{reverse('core:settings')}?tab=units")
    form = BillingUnitForm(request.POST or None, request.FILES or None, instance=unit)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save()
            log_audit(
                request,
                "BILLING_UNIT_UPDATED",
                updated,
                f"Updated billing title '{updated.billing_title}' ({updated.code})",
            )
            messages.success(request, f"Updated billing profile for '{updated.name}'.")
            return modal_or_redirect(request, next_url)
        status_code = 422
    return modal_or_page_render(
        request,
        "core/_billing_unit_modal.html",
        "core/billing_unit_form.html",
        {
            "form": form,
            "unit": unit,
            "is_create": False,
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


@feature_required("admin.billing_units")
def billing_unit_delete_view(request, pk):
    """Show delete confirmation/dependency warning popup on GET; safely delete unused unit on POST."""
    unit = get_object_or_404(BillingUnit, pk=pk)
    if not _can_manage_billing_unit(request.user, unit):
        raise PermissionDenied("You do not have access to this unit.")

    next_url = safe_next_url(request, f"{reverse('core:settings')}?tab=units")
    linked_refs, stats = _billing_unit_linked_refs(unit)
    can_delete = not bool(linked_refs)
    status_code = 200

    if request.method == "POST":
        if can_delete:
            code = unit.code
            name = unit.name
            title = unit.billing_title
            try:
                unit.delete()
                log_audit(request, "BILLING_UNIT_DELETED", None, f"Deleted billing unit '{name}' ({code})")
                messages.success(request, f"Deleted billing unit '{name}' ({code}).")
                return modal_or_redirect(request, next_url)
            except ProtectedError:
                linked_refs, stats = _billing_unit_linked_refs(unit)
                if not linked_refs:
                    linked_refs = ["other protected hospital records"]
                can_delete = False
                messages.error(request, f"Cannot delete '{title}' while protected records exist.")
                status_code = 422
        else:
            messages.error(request, f"Cannot delete '{unit.billing_title}' because linked hospital records exist.")
            status_code = 422

    return modal_or_page_render(
        request,
        "core/_billing_unit_delete_modal.html",
        "core/billing_unit_delete_page.html",
        {
            "unit": unit,
            "linked_refs": linked_refs,
            "stats": stats,
            "can_delete": can_delete,
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


@feature_required("admin.audit_logs")
def audit_log_list_view(request):
    qs = AuditLog.objects.select_related("actor").all()
    q = (request.GET.get("q") or "").strip()
    action = (request.GET.get("action") or "ALL").strip()
    if q:
        qs = qs.filter(
            Q(summary__icontains=q)
            | Q(actor__username__icontains=q)
            | Q(model_name__icontains=q)
            | Q(object_id__icontains=q)
        )
    if action and action != "ALL":
        qs = qs.filter(action=action)

    actions = AuditLog.objects.values_list("action", flat=True).distinct().order_by("action")
    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    return render(
        request,
        "core/audit_log_list.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "q": q,
            "action_filter": action,
            "action_choices": actions,
        },
    )


def favicon_view(request):
    """Serve uploaded HospitalSettings software logo at /favicon.ico with SVG fallback."""
    hs = HospitalSettings.get_solo()
    if hs.logo:
        try:
            logo_path = hs.logo.path
            if logo_path and os.path.exists(logo_path):
                mime_type, _ = mimetypes.guess_type(logo_path)
                with open(logo_path, "rb") as fh:
                    resp = HttpResponse(fh.read(), content_type=mime_type or "image/png")
                resp["Cache-Control"] = "public, max-age=3600"
                return resp
        except Exception:
            pass

    fallback_path = Path(settings.BASE_DIR) / "static" / "img" / "favicon.svg"
    if fallback_path.exists():
        resp = HttpResponse(fallback_path.read_bytes(), content_type="image/svg+xml")
        resp["Cache-Control"] = "public, max-age=3600"
        return resp
    return HttpResponse(status=204)

