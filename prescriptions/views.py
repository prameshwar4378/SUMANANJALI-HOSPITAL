import json
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.mixins import feature_required
from core.forms import attach_quick_add
from core.models import BillingUnit
from core.utils import (
    filter_by_search_tokens,
    is_modal_request,
    log_audit,
    modal_or_page_render,
    modal_or_redirect,
    paginate_queryset,
    safe_next_url,
)
from .forms import CrossReferralForm, MedicineGroupForm, MedicineItemForm
from .models import (
    CrossReferral,
    MedicineGroup,
    MedicineGroupItem,
    MedicineItem,
    MedicinePrescription,
    MedicinePrescriptionItem,
    OpticalPrescription,
)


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
        if rx.dispense_status == MedicinePrescription.DispenseStatus.DISPENSED:
            from notifications.services import trigger_auto_notification
            trigger_auto_notification("MEDICINE_DISPENSED", obj=rx, user=request.user)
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
        if orx.order_status == OpticalPrescription.OrderStatus.READY:
            from notifications.services import trigger_auto_notification
            trigger_auto_notification("OPTICAL_RX", obj=orx, user=request.user)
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


def _require_med_rx_access(user, rx):
    if user.is_full_developer:
        return
    unit_code = rx.source_unit.code if rx.source_unit_id else ""
    if unit_code == BillingUnit.Code.DENTAL and user.has_feature("dental.clinical") and user.can_access_unit(BillingUnit.Code.DENTAL):
        return
    if unit_code == BillingUnit.Code.EYE and user.has_feature("eye.exam") and user.can_access_unit(BillingUnit.Code.EYE):
        return
    if user.has_feature("sharing.medical_rx"):
        return
    if rx.prescribed_by_id == user.pk and unit_code and user.can_access_unit(unit_code):
        return
    raise PermissionDenied("You do not have permission to modify or delete prescriptions from this clinical unit.")


def _default_med_rx_next(user, rx):
    if user.has_feature("sharing.medical_rx"):
        return reverse("prescriptions:medical_queue")
    return f"{reverse('patients:patient_detail', args=[rx.patient_id])}?tab=tab-rx"


@feature_required("dental.clinical", "eye.exam", "sharing.medical_rx")
@transaction.atomic
def med_rx_edit_view(request, pk):
    rx = get_object_or_404(
        MedicinePrescription.objects.select_related("patient", "source_unit", "prescribed_by").prefetch_related("items"),
        pk=pk,
    )
    _require_med_rx_access(request.user, rx)
    next_url = safe_next_url(request, _default_med_rx_next(request.user, rx))
    default_site = (
        "Oral / Dental"
        if rx.source_unit_id and rx.source_unit.code == BillingUnit.Code.DENTAL
        else "Both Eyes (OU)"
    )

    is_editable = rx.dispense_status == MedicinePrescription.DispenseStatus.PENDING
    item_rows = [
        {
            "medicine_name": it.medicine_name,
            "dosage": it.dosage,
            "site_or_eye": it.site_or_eye,
            "frequency": it.frequency,
            "duration": it.duration,
            "instructions": it.instructions,
        }
        for it in rx.items.all()
    ] or [
        {
            "medicine_name": "",
            "dosage": "",
            "site_or_eye": default_site,
            "frequency": "",
            "duration": "",
            "instructions": "",
        }
    ]
    notes_value = rx.notes or ""
    form_error = ""
    status_code = 200 if is_editable else 422

    if request.method == "POST":
        rx_locked = MedicinePrescription.objects.select_for_update().get(pk=rx.pk)
        if rx_locked.dispense_status != MedicinePrescription.DispenseStatus.PENDING:
            is_editable = False
            status_code = 422
            if not is_modal_request(request):
                messages.error(
                    request,
                    f"Cannot edit {rx_locked.rx_number} because it is already {rx_locked.get_dispense_status_display()}.",
                )
                return redirect(next_url)
        else:
            names = request.POST.getlist("med_name")
            dosages = request.POST.getlist("med_dosage")
            sites = request.POST.getlist("med_site")
            freqs = request.POST.getlist("med_frequency")
            durs = request.POST.getlist("med_duration")
            insts = request.POST.getlist("med_instructions")
            notes_value = (request.POST.get("rx_notes") or "").strip()

            submitted_rows = []
            valid_rows = []
            seen_names = set()
            duplicate_names = []
            for idx, raw_name in enumerate(names):
                row = {
                    "medicine_name": (raw_name or "").strip(),
                    "dosage": (dosages[idx] if idx < len(dosages) else "").strip(),
                    "site_or_eye": (sites[idx] if idx < len(sites) else "").strip() or default_site,
                    "frequency": (freqs[idx] if idx < len(freqs) else "").strip(),
                    "duration": (durs[idx] if idx < len(durs) else "").strip(),
                    "instructions": (insts[idx] if idx < len(insts) else "").strip(),
                }
                if any(row.values()):
                    submitted_rows.append(row)
                if row["medicine_name"]:
                    key = row["medicine_name"].lower()
                    if key in seen_names:
                        duplicate_names.append(row["medicine_name"])
                    else:
                        seen_names.add(key)
                        valid_rows.append(row)

            if duplicate_names:
                item_rows = submitted_rows or item_rows
                form_error = f"Duplicate medicine '{duplicate_names[0]}' is already listed in this prescription. Please keep each medicine only once."
                status_code = 422
            elif not valid_rows:
                item_rows = submitted_rows or item_rows
                form_error = "Please keep at least one medicine / eye drop row with a valid name."
                status_code = 422
            else:
                rx_locked.notes = notes_value
                rx_locked.save(update_fields=["notes", "updated_at"])
                rx_locked.items.all().delete()
                for row in valid_rows:
                    MedicinePrescriptionItem.objects.create(
                        prescription=rx_locked,
                        medicine_name=row["medicine_name"][:180],
                        dosage=row["dosage"][:80],
                        site_or_eye=(row["site_or_eye"] or default_site)[:60],
                        frequency=(row["frequency"] or "1-0-1")[:80],
                        duration=(row["duration"] or "5 Days")[:60],
                        instructions=row["instructions"][:200],
                    )
                log_audit(
                    request,
                    "MEDICINE_RX_UPDATED",
                    rx_locked,
                    f"Updated pending Rx {rx_locked.rx_number} ({len(valid_rows)} item(s)) for {rx.patient.uhid}",
                )
                messages.success(request, f"Updated prescription {rx_locked.rx_number}.")
                return modal_or_redirect(request, next_url)

    rx_meds, rx_groups = get_rx_catalog_payload(rx.source_unit)
    return modal_or_page_render(
        request,
        "prescriptions/_med_rx_edit_modal.html",
        "components/_modal_wrapper.html",
        {
            "rx": rx,
            "is_editable": is_editable,
            "item_rows": item_rows,
            "notes_value": notes_value,
            "default_site": default_site,
            "form_error": form_error,
            "rx_medicines_json": json.dumps(rx_meds),
            "rx_groups": rx_groups,
            "rx_groups_json": json.dumps(rx_groups),
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


@feature_required("dental.clinical", "eye.exam", "sharing.medical_rx")
@transaction.atomic
def med_rx_delete_view(request, pk):
    rx = get_object_or_404(
        MedicinePrescription.objects.select_related("patient", "source_unit", "prescribed_by"),
        pk=pk,
    )
    _require_med_rx_access(request.user, rx)
    next_url = safe_next_url(request, _default_med_rx_next(request.user, rx))
    can_delete = rx.dispense_status == MedicinePrescription.DispenseStatus.PENDING
    block_reason = (
        f"Prescription {rx.rx_number} is already marked {rx.get_dispense_status_display()} and cannot be deleted."
    )

    if request.method == "POST":
        rx_locked = MedicinePrescription.objects.select_for_update().get(pk=rx.pk)
        if rx_locked.dispense_status != MedicinePrescription.DispenseStatus.PENDING:
            if is_modal_request(request):
                return modal_or_page_render(
                    request,
                    "prescriptions/_record_delete_modal.html",
                    "components/_modal_wrapper.html",
                    {
                        "can_delete": False,
                        "blocked_title": "Cannot Delete Medicine Prescription",
                        "item_title": f"{rx_locked.rx_number} ({rx_locked.source_unit.name})",
                        "item_subtitle": f"{rx.patient.full_name} ({rx.patient.uhid}) • {rx_locked.get_dispense_status_display()}",
                        "block_reason": block_reason,
                        "next_url": next_url,
                        "cancel_url": next_url,
                    },
                    status=422,
                )
            messages.error(request, block_reason)
            return redirect(next_url)

        rx_no = rx_locked.rx_number
        uhid = rx.patient.uhid
        rx_locked.delete()
        log_audit(request, "MEDICINE_RX_DELETED", None, f"Deleted pending Medicine Rx {rx_no} for {uhid}")
        messages.success(request, f"Deleted prescription {rx_no}.")
        return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "prescriptions/_record_delete_modal.html",
        "components/_modal_wrapper.html",
        {
            "can_delete": can_delete,
            "modal_title": "Delete Pending Medicine Prescription",
            "blocked_title": "Cannot Delete Medicine Prescription",
            "item_title": f"{rx.rx_number} ({rx.source_unit.name})",
            "item_subtitle": f"{rx.patient.full_name} ({rx.patient.uhid}) • {rx.get_dispense_status_display()}",
            "delete_warning": "This permanently removes the undispensed prescription and all of its line items.",
            "block_reason": block_reason,
            "confirm_label": "Yes, Delete Rx",
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=200 if can_delete else 422,
    )


def _require_referral_access(user, ref):
    if user.is_full_developer:
        return
    has_unit = (
        (ref.from_unit_id and user.can_access_unit(ref.from_unit.code))
        or (ref.to_unit_id and user.can_access_unit(ref.to_unit.code))
    )
    if has_unit and user.has_any_feature("sharing.referrals", "dental.clinical", "eye.exam", "appointments.book"):
        return
    raise PermissionDenied("You do not have permission to manage cross-referrals for this clinical unit.")


def _default_ref_next(user, ref):
    if user.has_feature("sharing.referrals"):
        return reverse("prescriptions:referral_list")
    return f"{reverse('patients:patient_detail', args=[ref.patient_id])}?tab=tab-rx"


@feature_required("sharing.referrals", "dental.clinical", "eye.exam", "appointments.book")
@transaction.atomic
def referral_edit_view(request, pk):
    ref = get_object_or_404(
        CrossReferral.objects.select_related("patient", "from_unit", "to_unit", "booked_appointment"),
        pk=pk,
    )
    _require_referral_access(request.user, ref)
    next_url = safe_next_url(request, _default_ref_next(request.user, ref))
    is_editable = ref.status == CrossReferral.Status.PENDING and ref.booked_appointment_id is None
    form = CrossReferralForm(request.POST or None, instance=ref, exclude_unit=ref.from_unit)
    if request.user.has_feature("admin.billing_units"):
        attach_quick_add(
            form.fields["to_unit"],
            f"{reverse('core:billing_unit_create')}?inline=1&clinical=1",
            "Add New Billing Unit",
            size="lg",
        )
    status_code = 200 if is_editable else 422

    if request.method == "POST":
        ref_locked = CrossReferral.objects.select_for_update().get(pk=ref.pk)
        if ref_locked.status != CrossReferral.Status.PENDING or ref_locked.booked_appointment_id is not None:
            is_editable = False
            status_code = 422
            if not is_modal_request(request):
                messages.error(request, "Booked or completed cross-referrals cannot be modified.")
                return redirect(next_url)
        elif form.is_valid():
            updated = form.save()
            log_audit(
                request,
                "CROSS_REFERRAL_UPDATED",
                updated,
                f"Updated referral {updated.from_unit.code}->{updated.to_unit.code} for {ref.patient.uhid}",
            )
            messages.success(request, f"Updated referral to {updated.to_unit.name}.")
            return modal_or_redirect(request, next_url)
        else:
            status_code = 422

    return modal_or_page_render(
        request,
        "prescriptions/_referral_edit_modal.html",
        "components/_modal_wrapper.html",
        {
            "ref": ref,
            "form": form,
            "is_editable": is_editable,
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


@feature_required("sharing.referrals", "dental.clinical", "eye.exam", "appointments.book")
@transaction.atomic
def referral_delete_view(request, pk):
    ref = get_object_or_404(
        CrossReferral.objects.select_related("patient", "from_unit", "to_unit", "booked_appointment"),
        pk=pk,
    )
    _require_referral_access(request.user, ref)
    next_url = safe_next_url(request, _default_ref_next(request.user, ref))
    can_delete = ref.status == CrossReferral.Status.PENDING and ref.booked_appointment_id is None
    block_reason = "Cross-referrals that already have a booked appointment or completed consultation cannot be deleted."

    if request.method == "POST":
        ref_locked = CrossReferral.objects.select_for_update().get(pk=ref.pk)
        if ref_locked.status != CrossReferral.Status.PENDING or ref_locked.booked_appointment_id is not None:
            if is_modal_request(request):
                return modal_or_page_render(
                    request,
                    "prescriptions/_record_delete_modal.html",
                    "components/_modal_wrapper.html",
                    {
                        "can_delete": False,
                        "blocked_title": "Cannot Delete Cross-Referral",
                        "item_title": f"{ref.from_unit.name} → {ref.to_unit.name}",
                        "item_subtitle": f"{ref.patient.full_name} ({ref.patient.uhid}) • {ref_locked.get_status_display()}",
                        "block_reason": block_reason,
                        "next_url": next_url,
                        "cancel_url": next_url,
                    },
                    status=422,
                )
            messages.error(request, block_reason)
            return redirect(next_url)

        summary = f"{ref.from_unit.name} → {ref.to_unit.name}"
        uhid = ref.patient.uhid
        ref_locked.delete()
        log_audit(request, "CROSS_REFERRAL_DELETED", None, f"Deleted pending referral '{summary}' for {uhid}")
        messages.success(request, f"Deleted cross-referral ({summary}).")
        return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "prescriptions/_record_delete_modal.html",
        "components/_modal_wrapper.html",
        {
            "can_delete": can_delete,
            "modal_title": "Delete Pending Cross-Referral",
            "blocked_title": "Cannot Delete Cross-Referral",
            "item_title": f"{ref.from_unit.name} → {ref.to_unit.name}",
            "item_subtitle": f"{ref.patient.full_name} ({ref.patient.uhid}) • {ref.get_status_display()}",
            "delete_warning": "This permanently removes the pending cross-department referral request.",
            "block_reason": block_reason,
            "confirm_label": "Yes, Delete Referral",
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=200 if can_delete else 422,
    )


def _accessible_rx_catalog_units(user):
    """Clinical departments (Dental, Eye, etc.) whose Rx medicines/groups this user may view or manage."""
    if not user or not user.is_authenticated:
        return BillingUnit.objects.none()
    if user.is_full_developer:
        return BillingUnit.objects.filter(is_active=True, is_clinical=True).order_by("display_order", "name")
    units = user.accessible_billing_units().filter(is_active=True, is_clinical=True).order_by("display_order", "name")
    if units.exists():
        return units
    if user.has_feature("sharing.medical_rx"):
        return BillingUnit.objects.filter(is_active=True, is_clinical=True).order_by("display_order", "name")
    return BillingUnit.objects.none()


def _require_rx_catalog_unit(user, unit):
    if not unit or not _accessible_rx_catalog_units(user).filter(pk=unit.pk).exists():
        raise PermissionDenied("You do not have access to manage medicines for this clinical department.")


def _serialize_medicine_item(med):
    return {
        "id": str(med.pk),
        "unit_id": str(med.billing_unit_id),
        "name": med.name,
        "generic": med.generic_name,
        "type": med.medicine_type,
        "type_label": med.get_medicine_type_display(),
        "dosage": med.default_dosage,
        "site": med.default_site_or_eye,
        "frequency": med.default_frequency,
        "duration": med.default_duration,
        "instructions": med.default_instructions,
        "label": f"{med.name} ({med.default_dosage})" if med.default_dosage else med.name,
    }


def get_rx_catalog_payload(billing_unit):
    """Return (medicines_list, groups_list) for active Dental or Eye Rx dropdowns & package auto-fill."""
    if not billing_unit:
        return [], []
    meds = [
        _serialize_medicine_item(m)
        for m in MedicineItem.objects.filter(billing_unit=billing_unit, is_active=True).order_by("name")
    ]
    groups = []
    for grp in (
        MedicineGroup.objects.filter(billing_unit=billing_unit, is_active=True)
        .prefetch_related("items__medicine_item")
        .order_by("title")
    ):
        groups.append(
            {
                "id": str(grp.pk),
                "title": grp.title,
                "purpose": grp.purpose,
                "default_notes": grp.default_notes,
                "items": [
                    {
                        "medicine_item_id": str(it.medicine_item_id or ""),
                        "medicine_name": it.medicine_name,
                        "dosage": it.dosage,
                        "site_or_eye": it.site_or_eye,
                        "frequency": it.frequency,
                        "duration": it.duration,
                        "instructions": it.instructions,
                    }
                    for it in grp.items.all()
                ],
            }
        )
    return meds, groups


@feature_required(
    "dental.clinical",
    "eye.exam",
    "sharing.medical_rx",
    "prescriptions.medicines",
    "prescriptions.medicine_groups",
)
def medicine_catalog_json(request):
    """JSON list of unit-scoped medicines and protocol groups for Rx modals and group editors."""
    unit_raw = (request.GET.get("unit") or "").strip()
    accessible = _accessible_rx_catalog_units(request.user)
    unit = None
    if unit_raw.isdigit():
        unit = accessible.filter(pk=int(unit_raw)).first()
    elif unit_raw:
        unit = accessible.filter(code__iexact=unit_raw).first()
    if not unit:
        unit = accessible.first()
    if not unit:
        return JsonResponse({"unit_id": "", "medicines": [], "groups": []})
    meds, groups = get_rx_catalog_payload(unit)
    return JsonResponse({"unit_id": str(unit.pk), "medicines": meds, "groups": groups})


def _resolve_unit_filter(request, accessible_units):
    unit_param = (request.GET.get("unit") or "ALL").strip()
    selected_unit = None
    if unit_param and unit_param != "ALL":
        if unit_param.isdigit():
            selected_unit = accessible_units.filter(pk=int(unit_param)).first()
        else:
            selected_unit = accessible_units.filter(code__iexact=unit_param).first()
        if selected_unit is None:
            raise PermissionDenied("You do not have access to this department's medicine catalog.")
    return unit_param, selected_unit


@feature_required("prescriptions.medicines")
def medicine_list_view(request):
    """Master list & CRUD hub for unit-scoped Medicines & Eye Drops."""
    accessible_units = _accessible_rx_catalog_units(request.user)
    unit_param, selected_unit = _resolve_unit_filter(request, accessible_units)
    mtype = (request.GET.get("mtype") or "ALL").strip()
    q = (request.GET.get("q") or "").strip()

    qs = MedicineItem.objects.filter(billing_unit__in=accessible_units).select_related("billing_unit")
    if selected_unit:
        qs = qs.filter(billing_unit=selected_unit)
    if mtype and mtype != "ALL":
        qs = qs.filter(medicine_type=mtype)
    if q:
        qs = filter_by_search_tokens(
            qs,
            q,
            ("name", "generic_name", "default_dosage", "default_instructions"),
        )

    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    return render(
        request,
        "prescriptions/medicine_list.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "accessible_units": accessible_units,
            "selected_unit": selected_unit,
            "unit_filter": selected_unit.code if selected_unit else "ALL",
            "mtype_filter": mtype,
            "type_choices": MedicineItem.MedicineType.choices,
            "q": q,
        },
    )


def _medicine_defaults_for_unit(unit_obj):
    if unit_obj and unit_obj.code == BillingUnit.Code.EYE:
        return {
            "medicine_type": MedicineItem.MedicineType.EYE_DROP,
            "default_dosage": "1 drop",
            "default_site_or_eye": "Both Eyes (OU)",
            "default_frequency": "QID",
            "default_duration": "2 Weeks",
        }
    return {
        "medicine_type": MedicineItem.MedicineType.TABLET,
        "default_dosage": "500 mg",
        "default_site_or_eye": "Oral / Dental",
        "default_frequency": "1-0-1",
        "default_duration": "5 Days",
        "default_instructions": "After food",
    }


@feature_required("prescriptions.medicines")
@transaction.atomic
def medicine_create_view(request):
    """Create a MedicineItem via modal or inline quick-add (`?inline=1`) from Rx dropdowns."""
    accessible_units = _accessible_rx_catalog_units(request.user)
    if not accessible_units.exists():
        raise PermissionDenied("No clinical departments are assigned to add medicines.")

    is_inline = (request.GET.get("inline") == "1") or (request.POST.get("inline") == "1")
    preset_unit_raw = (request.GET.get("unit") or request.POST.get("preset_unit") or "").strip()
    unit_obj = None
    if preset_unit_raw.isdigit():
        unit_obj = accessible_units.filter(pk=int(preset_unit_raw)).first()
    elif preset_unit_raw:
        unit_obj = accessible_units.filter(code__iexact=preset_unit_raw).first()
    if unit_obj is None:
        unit_obj = accessible_units.first()

    initial = {"is_active": True}
    if unit_obj:
        initial["billing_unit"] = unit_obj.pk
        initial.update(_medicine_defaults_for_unit(unit_obj))
    if request.method == "GET" and request.GET.get("name"):
        initial["name"] = request.GET.get("name").strip()[:180]

    form = MedicineItemForm(request.POST or None, units_qs=accessible_units, initial=initial)
    next_url = safe_next_url(
        request,
        f"{reverse('prescriptions:medicine_list')}" + (f"?unit={unit_obj.code}" if unit_obj else ""),
    )
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            _require_rx_catalog_unit(request.user, form.cleaned_data["billing_unit"])
            med = form.save()
            log_audit(
                request,
                "MEDICINE_ITEM_CREATED",
                med,
                f"Added medicine '{med.name}' under {med.billing_unit.name}",
            )
            if is_inline:
                return JsonResponse(
                    {
                        "ok": True,
                        "inline": True,
                        "message": f"Added '{med.name}' to {med.billing_unit.name} medicine catalog.",
                        "record": _serialize_medicine_item(med),
                    }
                )
            messages.success(request, f"Added '{med.name}' to {med.billing_unit.name} medicine catalog.")
            return modal_or_redirect(request, next_url)
        status_code = 422

    return modal_or_page_render(
        request,
        "prescriptions/_medicine_modal.html",
        "components/_modal_wrapper.html",
        {
            "form": form,
            "is_create": True,
            "is_inline": is_inline,
            "preset_unit_id": str(unit_obj.pk) if unit_obj else "",
            "next_url": next_url,
            "cancel_url": next_url,
            "modal_size_class": "max-w-2xl",
        },
        status=status_code,
    )


@feature_required("prescriptions.medicines")
@transaction.atomic
def medicine_edit_view(request, pk):
    accessible_units = _accessible_rx_catalog_units(request.user)
    med = get_object_or_404(MedicineItem.objects.select_related("billing_unit"), pk=pk)
    _require_rx_catalog_unit(request.user, med.billing_unit)
    next_url = safe_next_url(request, f"{reverse('prescriptions:medicine_list')}?unit={med.billing_unit.code}")

    form = MedicineItemForm(request.POST or None, instance=med, units_qs=accessible_units)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            _require_rx_catalog_unit(request.user, form.cleaned_data["billing_unit"])
            updated = form.save()
            log_audit(
                request,
                "MEDICINE_ITEM_UPDATED",
                updated,
                f"Updated medicine '{updated.name}' under {updated.billing_unit.name}",
            )
            messages.success(request, f"Updated medicine '{updated.name}'.")
            return modal_or_redirect(request, next_url)
        status_code = 422

    return modal_or_page_render(
        request,
        "prescriptions/_medicine_modal.html",
        "components/_modal_wrapper.html",
        {
            "form": form,
            "med": med,
            "is_create": False,
            "is_inline": False,
            "preset_unit_id": str(med.billing_unit_id),
            "next_url": next_url,
            "cancel_url": next_url,
            "modal_size_class": "max-w-2xl",
        },
        status=status_code,
    )


@feature_required("prescriptions.medicines")
@require_POST
def medicine_toggle_view(request, pk):
    med = get_object_or_404(MedicineItem.objects.select_related("billing_unit"), pk=pk)
    _require_rx_catalog_unit(request.user, med.billing_unit)
    med.is_active = not med.is_active
    med.save(update_fields=["is_active", "updated_at"])
    state = "activated" if med.is_active else "deactivated"
    log_audit(request, "MEDICINE_ITEM_TOGGLED", med, f"{state.title()} medicine '{med.name}'")
    messages.info(request, f"Medicine '{med.name}' {state}.")
    return redirect(safe_next_url(request, f"{reverse('prescriptions:medicine_list')}?unit={med.billing_unit.code}"))


@feature_required("prescriptions.medicines")
@transaction.atomic
def medicine_delete_view(request, pk):
    med = get_object_or_404(MedicineItem.objects.select_related("billing_unit"), pk=pk)
    _require_rx_catalog_unit(request.user, med.billing_unit)
    next_url = safe_next_url(request, f"{reverse('prescriptions:medicine_list')}?unit={med.billing_unit.code}")
    group_count = med.group_items.count()

    if request.method == "POST":
        name = med.name
        unit_name = med.billing_unit.name
        med.delete()
        log_audit(request, "MEDICINE_ITEM_DELETED", None, f"Deleted medicine '{name}' from {unit_name}")
        messages.success(request, f"Removed medicine '{name}' from {unit_name} catalog.")
        return modal_or_redirect(request, next_url)

    warn = (
        f"This medicine is linked to {group_count} group line(s). Those groups will keep the medicine text safely even after removing this catalog record."
        if group_count
        else "This removes the medicine from future prescription dropdown lists. Existing issued prescriptions remain untouched."
    )
    return modal_or_page_render(
        request,
        "prescriptions/_record_delete_modal.html",
        "components/_modal_wrapper.html",
        {
            "can_delete": True,
            "modal_title": "Delete Medicine from Catalog",
            "blocked_title": "Cannot Delete Medicine",
            "item_title": med.name,
            "item_subtitle": f"{med.billing_unit.name} • {med.get_medicine_type_display()}",
            "delete_warning": warn,
            "confirm_label": "Yes, Delete Medicine",
            "next_url": next_url,
            "cancel_url": next_url,
        },
    )


def _parse_group_rows(request, unit_obj):
    names = request.POST.getlist("med_name")
    item_ids = request.POST.getlist("med_item_id")
    dosages = request.POST.getlist("med_dosage")
    sites = request.POST.getlist("med_site")
    freqs = request.POST.getlist("med_frequency")
    durs = request.POST.getlist("med_duration")
    insts = request.POST.getlist("med_instructions")
    default_site = (
        "Both Eyes (OU)"
        if unit_obj and unit_obj.code == BillingUnit.Code.EYE
        else "Oral / Dental"
    )
    submitted = []
    valid = []
    seen_names = set()
    duplicates = []
    for idx, raw_name in enumerate(names):
        mname = (raw_name or "").strip()[:180]
        raw_mid = (item_ids[idx] if idx < len(item_ids) else "").strip()
        dosage = (dosages[idx] if idx < len(dosages) else "").strip()[:80]
        site = (sites[idx] if idx < len(sites) else "").strip()[:60]
        freq = (freqs[idx] if idx < len(freqs) else "").strip()[:80]
        dur = (durs[idx] if idx < len(durs) else "").strip()[:60]
        inst = (insts[idx] if idx < len(insts) else "").strip()[:200]
        med_obj = None
        if raw_mid.isdigit() and unit_obj:
            med_obj = MedicineItem.objects.filter(pk=int(raw_mid), billing_unit=unit_obj).first()
        elif mname and unit_obj:
            med_obj = MedicineItem.objects.filter(billing_unit=unit_obj, name__iexact=mname).first()
        row = {
            "medicine_item_id": str(med_obj.pk) if med_obj else "",
            "medicine_name": mname,
            "dosage": dosage,
            "site_or_eye": site or default_site,
            "frequency": freq or "1-0-1",
            "duration": dur or "5 Days",
            "instructions": inst,
        }
        if mname or dosage or inst:
            submitted.append(row)
        if mname:
            key = mname.lower()
            if key in seen_names:
                duplicates.append(mname)
            else:
                seen_names.add(key)
                valid.append((med_obj, row))
    return submitted, valid, duplicates


def _unit_catalog_map_json(units_qs):
    return json.dumps({str(u.pk): get_rx_catalog_payload(u)[0] for u in units_qs})


@feature_required("prescriptions.medicine_groups")
def medicine_group_list_view(request):
    """Master list & CRUD hub for unit-scoped Medicine Packages / Protocol Groups."""
    accessible_units = _accessible_rx_catalog_units(request.user)
    unit_param, selected_unit = _resolve_unit_filter(request, accessible_units)
    q = (request.GET.get("q") or "").strip()

    qs = (
        MedicineGroup.objects.filter(billing_unit__in=accessible_units)
        .select_related("billing_unit", "created_by")
        .prefetch_related("items")
    )
    if selected_unit:
        qs = qs.filter(billing_unit=selected_unit)
    if q:
        qs = filter_by_search_tokens(
            qs,
            q,
            ("title", "purpose", "default_notes", "items__medicine_name"),
        ).distinct()

    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    return render(
        request,
        "prescriptions/medicine_group_list.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "accessible_units": accessible_units,
            "selected_unit": selected_unit,
            "unit_filter": selected_unit.code if selected_unit else "ALL",
            "q": q,
        },
    )


@feature_required("prescriptions.medicine_groups")
@transaction.atomic
def medicine_group_create_view(request):
    accessible_units = _accessible_rx_catalog_units(request.user)
    if not accessible_units.exists():
        raise PermissionDenied("No clinical departments are assigned to create medicine groups.")

    preset_unit_raw = (request.GET.get("unit") or request.POST.get("billing_unit") or "").strip()
    unit_obj = None
    if preset_unit_raw.isdigit():
        unit_obj = accessible_units.filter(pk=int(preset_unit_raw)).first()
    elif preset_unit_raw:
        unit_obj = accessible_units.filter(code__iexact=preset_unit_raw).first()
    if unit_obj is None:
        unit_obj = accessible_units.first()

    default_site = "Both Eyes (OU)" if unit_obj and unit_obj.code == BillingUnit.Code.EYE else "Oral / Dental"
    form = MedicineGroupForm(
        request.POST or None,
        units_qs=accessible_units,
        initial={"billing_unit": unit_obj.pk if unit_obj else None, "is_active": True},
    )
    item_rows = [
        {
            "medicine_item_id": "",
            "medicine_name": "",
            "dosage": "",
            "site_or_eye": default_site,
            "frequency": "1-0-1",
            "duration": "5 Days",
            "instructions": "",
        }
    ]
    rows_error = ""
    next_url = safe_next_url(
        request,
        f"{reverse('prescriptions:medicine_group_list')}" + (f"?unit={unit_obj.code}" if unit_obj else ""),
    )
    status_code = 200

    if request.method == "POST":
        form_ok = form.is_valid()
        target_unit = form.cleaned_data.get("billing_unit") if form_ok else unit_obj
        submitted, valid_rows, duplicates = _parse_group_rows(request, target_unit)
        if submitted:
            item_rows = submitted
        if duplicates:
            rows_error = f"Medicine '{duplicates[0]}' is already added in this group. Each medicine can appear only once."
        elif not valid_rows:
            rows_error = "Please add at least one medicine row to this group."
        if form_ok and valid_rows and not duplicates:
            _require_rx_catalog_unit(request.user, target_unit)
            grp = form.save(commit=False)
            grp.created_by = request.user
            grp.save()
            for idx, (med_obj, row) in enumerate(valid_rows, start=1):
                MedicineGroupItem.objects.create(
                    group=grp,
                    medicine_item=med_obj,
                    medicine_name=row["medicine_name"],
                    dosage=row["dosage"],
                    site_or_eye=row["site_or_eye"],
                    frequency=row["frequency"],
                    duration=row["duration"],
                    instructions=row["instructions"],
                    sort_order=idx,
                )
            log_audit(
                request,
                "MEDICINE_GROUP_CREATED",
                grp,
                f"Created group '{grp.title}' ({len(valid_rows)} items) under {grp.billing_unit.name}",
            )
            messages.success(request, f"Created medicine group '{grp.title}' ({len(valid_rows)} items).")
            return modal_or_redirect(request, next_url)
        status_code = 422

    return modal_or_page_render(
        request,
        "prescriptions/_medicine_group_modal.html",
        "components/_modal_wrapper.html",
        {
            "form": form,
            "is_create": True,
            "item_rows": item_rows,
            "rows_error": rows_error,
            "default_site": default_site,
            "unit_catalog_map_json": _unit_catalog_map_json(accessible_units),
            "next_url": next_url,
            "cancel_url": next_url,
            "modal_size_class": "max-w-4xl",
        },
        status=status_code,
    )


@feature_required("prescriptions.medicine_groups")
@transaction.atomic
def medicine_group_edit_view(request, pk):
    accessible_units = _accessible_rx_catalog_units(request.user)
    grp = get_object_or_404(
        MedicineGroup.objects.select_related("billing_unit").prefetch_related("items"),
        pk=pk,
    )
    _require_rx_catalog_unit(request.user, grp.billing_unit)
    next_url = safe_next_url(
        request, f"{reverse('prescriptions:medicine_group_list')}?unit={grp.billing_unit.code}"
    )
    default_site = "Both Eyes (OU)" if grp.billing_unit.code == BillingUnit.Code.EYE else "Oral / Dental"

    form = MedicineGroupForm(request.POST or None, instance=grp, units_qs=accessible_units)
    item_rows = [
        {
            "medicine_item_id": str(it.medicine_item_id or ""),
            "medicine_name": it.medicine_name,
            "dosage": it.dosage,
            "site_or_eye": it.site_or_eye,
            "frequency": it.frequency,
            "duration": it.duration,
            "instructions": it.instructions,
        }
        for it in grp.items.all()
    ] or [
        {
            "medicine_item_id": "",
            "medicine_name": "",
            "dosage": "",
            "site_or_eye": default_site,
            "frequency": "1-0-1",
            "duration": "5 Days",
            "instructions": "",
        }
    ]
    rows_error = ""
    status_code = 200

    if request.method == "POST":
        form_ok = form.is_valid()
        target_unit = form.cleaned_data.get("billing_unit") if form_ok else grp.billing_unit
        submitted, valid_rows, duplicates = _parse_group_rows(request, target_unit)
        if submitted:
            item_rows = submitted
        if duplicates:
            rows_error = f"Medicine '{duplicates[0]}' is already added in this group. Each medicine can appear only once."
        elif not valid_rows:
            rows_error = "Please keep at least one medicine row in this group."
        if form_ok and valid_rows and not duplicates:
            _require_rx_catalog_unit(request.user, target_unit)
            updated = form.save()
            updated.items.all().delete()
            for idx, (med_obj, row) in enumerate(valid_rows, start=1):
                MedicineGroupItem.objects.create(
                    group=updated,
                    medicine_item=med_obj,
                    medicine_name=row["medicine_name"],
                    dosage=row["dosage"],
                    site_or_eye=row["site_or_eye"],
                    frequency=row["frequency"],
                    duration=row["duration"],
                    instructions=row["instructions"],
                    sort_order=idx,
                )
            log_audit(
                request,
                "MEDICINE_GROUP_UPDATED",
                updated,
                f"Updated group '{updated.title}' ({len(valid_rows)} items) under {updated.billing_unit.name}",
            )
            messages.success(request, f"Updated medicine group '{updated.title}'.")
            return modal_or_redirect(request, next_url)
        status_code = 422

    return modal_or_page_render(
        request,
        "prescriptions/_medicine_group_modal.html",
        "components/_modal_wrapper.html",
        {
            "form": form,
            "grp": grp,
            "is_create": False,
            "item_rows": item_rows,
            "rows_error": rows_error,
            "default_site": default_site,
            "unit_catalog_map_json": _unit_catalog_map_json(accessible_units),
            "next_url": next_url,
            "cancel_url": next_url,
            "modal_size_class": "max-w-4xl",
        },
        status=status_code,
    )


@feature_required("prescriptions.medicine_groups")
@require_POST
def medicine_group_toggle_view(request, pk):
    grp = get_object_or_404(MedicineGroup.objects.select_related("billing_unit"), pk=pk)
    _require_rx_catalog_unit(request.user, grp.billing_unit)
    grp.is_active = not grp.is_active
    grp.save(update_fields=["is_active", "updated_at"])
    state = "activated" if grp.is_active else "deactivated"
    log_audit(request, "MEDICINE_GROUP_TOGGLED", grp, f"{state.title()} medicine group '{grp.title}'")
    messages.info(request, f"Medicine group '{grp.title}' {state}.")
    return redirect(
        safe_next_url(request, f"{reverse('prescriptions:medicine_group_list')}?unit={grp.billing_unit.code}")
    )


@feature_required("prescriptions.medicine_groups")
@transaction.atomic
def medicine_group_delete_view(request, pk):
    grp = get_object_or_404(MedicineGroup.objects.select_related("billing_unit"), pk=pk)
    _require_rx_catalog_unit(request.user, grp.billing_unit)
    next_url = safe_next_url(
        request, f"{reverse('prescriptions:medicine_group_list')}?unit={grp.billing_unit.code}"
    )

    if request.method == "POST":
        title = grp.title
        unit_name = grp.billing_unit.name
        grp.delete()
        log_audit(request, "MEDICINE_GROUP_DELETED", None, f"Deleted medicine group '{title}' from {unit_name}")
        messages.success(request, f"Removed medicine group '{title}'.")
        return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "prescriptions/_record_delete_modal.html",
        "components/_modal_wrapper.html",
        {
            "can_delete": True,
            "modal_title": "Delete Medicine Group",
            "blocked_title": "Cannot Delete Medicine Group",
            "item_title": grp.title,
            "item_subtitle": f"{grp.billing_unit.name} • {grp.items.count()} medicine(s)",
            "delete_warning": "This removes the quick-fill medicine package template. Existing issued prescriptions remain unaffected.",
            "confirm_label": "Yes, Delete Group",
            "next_url": next_url,
            "cancel_url": next_url,
        },
    )
