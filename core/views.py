import mimetypes
import os
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from accounts.mixins import feature_required
from .models import AuditLog, BillingUnit, HospitalSettings
from .unit_forms import BillingUnitForm, HospitalSettingsForm
from .utils import log_audit, modal_or_page_render, modal_or_redirect, paginate_queryset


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


@feature_required("admin.hospital_branding")
def hospital_settings_view(request):
    """SaaS white-label tenant settings configuration."""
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
            return modal_or_redirect(request, reverse("core:billing_unit_list"))
        status_code = 422
    return modal_or_page_render(
        request,
        "core/_hospital_settings_modal.html",
        "core/hospital_settings.html",
        {"form": form, "hospital_obj": hs, "cancel_url": reverse("core:dashboard")},
        status=status_code,
    )


@feature_required("admin.billing_units")
def billing_unit_list_view(request):
    units = request.user.accessible_billing_units().order_by("display_order", "name")
    return render(request, "core/billing_unit_list.html", {"units": units})


@feature_required("admin.billing_units")
def billing_unit_edit_view(request, pk):
    unit = get_object_or_404(BillingUnit, pk=pk)
    if not request.user.can_access_unit(unit):
        messages.error(request, "You do not have access to this unit.")
        return modal_or_redirect(request, reverse("core:billing_unit_list"))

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
            return modal_or_redirect(request, reverse("core:billing_unit_list"))
        status_code = 422
    return modal_or_page_render(
        request,
        "core/_billing_unit_modal.html",
        "core/billing_unit_form.html",
        {"form": form, "unit": unit, "cancel_url": reverse("core:billing_unit_list")},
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

