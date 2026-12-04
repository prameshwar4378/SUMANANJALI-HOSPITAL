from django.contrib import messages
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.mixins import feature_required
from core.models import BillingUnit
from core.utils import filter_by_search_tokens, log_audit, paginate_queryset, safe_next_url
from .models import CrossReferral, MedicinePrescription, OpticalPrescription


@feature_required("sharing.medical_rx")
def medical_queue_view(request):
    """Role-scoped Medical / Pharmacy queue showing Medicine Rx shared from Dental & Eye."""
    status = (request.GET.get("status") or "PENDING").strip()
    source = (request.GET.get("source") or "ALL").strip()
    q = (request.GET.get("q") or "").strip()

    qs = (
        MedicinePrescription.objects.select_related("patient", "source_unit", "prescribed_by", "dispensed_by")
        .prefetch_related("items", "patient__allergies")
        .all()
    )
    if status and status != "ALL":
        qs = qs.filter(dispense_status=status)
    if source and source != "ALL":
        qs = qs.filter(source_unit__code=source)
    if q:
        qs = filter_by_search_tokens(
            qs,
            q,
            ("rx_number", "patient__uhid", "patient__full_name", "patient__phone", "patient__alt_phone"),
        )

    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    return render(
        request,
        "prescriptions/medical_queue.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "status_filter": status,
            "source_filter": source,
            "q": q,
            "status_choices": MedicinePrescription.DispenseStatus.choices,
        },
    )


@feature_required("sharing.medical_rx")
@require_POST
def medical_dispense_view(request, pk):
    rx = get_object_or_404(MedicinePrescription, pk=pk)
    new_status = request.POST.get("dispense_status", MedicinePrescription.DispenseStatus.DISPENSED)
    if new_status in dict(MedicinePrescription.DispenseStatus.choices):
        rx.dispense_status = new_status
        rx.dispensed_by = request.user
        rx.dispensed_at = timezone.now()
        rx.dispense_notes = (request.POST.get("dispense_notes") or "").strip()[:255]
        rx.save(update_fields=["dispense_status", "dispensed_by", "dispensed_at", "dispense_notes", "updated_at"])
        log_audit(request, "MEDICAL_RX_DISPENSED", rx, f"{rx.rx_number} -> {rx.dispense_status}")
        messages.success(request, f"Prescription {rx.rx_number} marked {rx.get_dispense_status_display()}.")
    return redirect(safe_next_url(request, reverse("prescriptions:medical_queue")))


@feature_required("sharing.optical_rx")
def optical_queue_view(request):
    """Role-scoped Opticals queue showing spectacle/lens Rx shared from Eye Hospital."""
    status = (request.GET.get("status") or "PENDING").strip()
    q = (request.GET.get("q") or "").strip()

    qs = OpticalPrescription.objects.select_related("patient", "prescribed_by", "handled_by").all()
    if status and status != "ALL":
        qs = qs.filter(order_status=status)
    if q:
        qs = filter_by_search_tokens(
            qs,
            q,
            ("rx_number", "patient__uhid", "patient__full_name", "patient__phone", "patient__alt_phone"),
        )

    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    return render(
        request,
        "prescriptions/optical_queue.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "status_filter": status,
            "q": q,
            "status_choices": OpticalPrescription.OrderStatus.choices,
        },
    )


@feature_required("sharing.optical_rx")
@require_POST
def optical_status_view(request, pk):
    orx = get_object_or_404(OpticalPrescription, pk=pk)
    new_status = request.POST.get("order_status")
    if new_status in dict(OpticalPrescription.OrderStatus.choices):
        orx.order_status = new_status
        orx.handled_by = request.user
        orx.optical_notes = (request.POST.get("optical_notes") or orx.optical_notes).strip()[:255]
        orx.save(update_fields=["order_status", "handled_by", "optical_notes", "updated_at"])
        log_audit(request, "OPTICAL_RX_UPDATED", orx, f"{orx.rx_number} -> {orx.order_status}")
        messages.success(request, f"Optical Rx {orx.rx_number} updated to {orx.get_order_status_display()}.")
    return redirect(safe_next_url(request, reverse("prescriptions:optical_queue")))


@feature_required("sharing.referrals")
def referral_list_view(request):
    status = (request.GET.get("status") or "PENDING").strip()
    accessible_units = request.user.accessible_billing_units()
    qs = CrossReferral.objects.select_related(
        "patient", "from_unit", "to_unit", "referred_by", "booked_appointment"
    ).filter(Q(from_unit__in=accessible_units) | Q(to_unit__in=accessible_units))
    if status and status != "ALL":
        qs = qs.filter(status=status)
    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    return render(
        request,
        "prescriptions/referral_list.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "status_filter": status,
            "status_choices": CrossReferral.Status.choices,
        },
    )


@feature_required("sharing.medical_rx", "dental.clinical", "eye.exam", "patients.view")
def rx_print_view(request, pk):
    rx = get_object_or_404(
        MedicinePrescription.objects.select_related("patient", "source_unit", "prescribed_by")
        .prefetch_related("items", "patient__allergies"),
        pk=pk,
    )
    return render(request, "prescriptions/rx_print.html", {"rx": rx})


@feature_required("sharing.optical_rx", "eye.optometry", "eye.exam", "patients.view")
def optical_rx_print_view(request, pk):
    orx = get_object_or_404(
        OpticalPrescription.objects.select_related("patient", "prescribed_by"),
        pk=pk,
    )
    eye_unit = BillingUnit.objects.filter(code=BillingUnit.Code.EYE).first()
    optical_unit = BillingUnit.objects.filter(code=BillingUnit.Code.OPTICAL).first()
    return render(
        request,
        "prescriptions/optical_rx_print.html",
        {"orx": orx, "eye_unit": eye_unit, "optical_unit": optical_unit},
    )
