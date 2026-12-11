import json
from datetime import timedelta
from decimal import Decimal
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.mixins import feature_required
from appointments.forms import FollowUpPlanForm
from appointments.models import Appointment, FollowUpPlan
from appointments.queue_utils import apply_opd_queue_status_tabs
from billing.models import BillableOrder, ServiceItem, get_visit_billing_context
from core.forms import attach_quick_add
from core.models import BillingUnit
from core.utils import (
    is_modal_request,
    log_audit,
    modal_or_page_render,
    modal_or_redirect,
    paginate_queryset,
    parse_iso_date,
    safe_next_url,
)
from prescriptions.forms import CrossReferralForm, OpticalPrescriptionForm
from prescriptions.models import CrossReferral, MedicinePrescription, MedicinePrescriptionItem, OpticalPrescription
from prescriptions.views import get_rx_catalog_payload
from .forms import (
    EyeClinicalExamForm,
    EyeDiagnosticReportEditForm,
    EyeDiagnosticReportForm,
    EyeSurgeryEditForm,
    EyeSurgeryRecordForm,
    OptometryWorkupForm,
)
from .models import EyeClinicalExam, EyeDiagnosticReport, EyeSurgeryRecord, OptometryWorkup


def _require_eye_unit(user):
    if not user.can_access_unit(BillingUnit.Code.EYE):
        raise PermissionDenied("You do not have access to the Eye Hospital unit.")


def _handle_optical_rx_action(request, apt, action):
    """Create, update, or delete the appointment's shared OpticalPrescription cleanly."""
    rx_id = (request.POST.get("optical_rx_id") or "").strip()
    target_rx = (
        apt.optical_prescriptions.filter(pk=rx_id).first()
        if rx_id
        else apt.optical_prescriptions.first()
    )

    if action == "delete_optical_rx":
        if not target_rx:
            messages.warning(request, "Optical prescription record was not found.")
            return True, OpticalPrescriptionForm(), None, False
        if target_rx.order_status == OpticalPrescription.OrderStatus.DELIVERED:
            messages.error(
                request,
                f"Cannot delete {target_rx.rx_number} because it has already been Delivered by Opticals.",
            )
            return True, OpticalPrescriptionForm(instance=target_rx), target_rx, False
        rx_no = target_rx.rx_number
        target_rx.delete()
        log_audit(request, "OPTICAL_RX_DELETED", apt, f"Deleted Optical Rx {rx_no} on {apt.appointment_no}")
        messages.success(request, f"Deleted Optical Rx {rx_no}.")
        return True, OpticalPrescriptionForm(), None, False

    optical_form = OpticalPrescriptionForm(request.POST, instance=target_rx)
    if optical_form.is_valid():
        is_update = target_rx is not None
        with transaction.atomic():
            orx = optical_form.save(commit=False)
            orx.patient = apt.patient
            orx.appointment = apt
            if not orx.prescribed_by_id:
                orx.prescribed_by = request.user
            orx.save()
            log_audit(
                request,
                "OPTICAL_RX_UPDATED" if is_update else "OPTICAL_RX_ISSUED",
                orx,
                f"{'Updated' if is_update else 'Issued'} {orx.rx_number} for {apt.patient.uhid}",
            )
        from notifications.services import trigger_auto_notification
        trigger_auto_notification("OPTICAL_RX", obj=orx, user=request.user)
        messages.success(
            request,
            f"Optical Rx {orx.rx_number} {'updated' if is_update else 'issued'} and shared with Opticals.",
        )
        return True, optical_form, orx, False

    return False, optical_form, target_rx, True


@feature_required("eye.queue", "eye.optometry", "eye.exam")
def eye_queue_view(request):
    _require_eye_unit(request.user)
    today = timezone.localdate()
    if "date" in request.GET:
        raw_date = (request.GET.get("date") or "").strip()
        date_obj = parse_iso_date(raw_date)
        date_str = date_obj.isoformat() if date_obj else ""
    else:
        date_obj = today
        date_str = today.isoformat()
    q = (request.GET.get("q") or "").strip()

    qs = (
        Appointment.objects.filter(billing_unit__code=BillingUnit.Code.EYE)
        .select_related("patient", "doctor", "patient__medical_profile", "optometry_workup", "eye_exam")
        .prefetch_related("patient__allergies")
    )
    if date_obj:
        qs = qs.filter(appointment_date=date_obj)
    if q:
        qs = qs.filter(
            Q(token_number__icontains=q)
            | Q(patient__uhid__icontains=q)
            | Q(patient__full_name__icontains=q)
            | Q(patient__phone__icontains=q)
        )
    qs, tab_ctx = apply_opd_queue_status_tabs(request, qs)
    qs = qs.order_by("slot_time", "token_number", "created_at")
    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    return render(
        request,
        "ophthalmology/eye_queue.html",
        {"page_obj": page_obj, "page_size": page_size, "date_filter": date_str, "q": q, **tab_ctx},
    )


@feature_required("eye.optometry", "eye.exam")
def optometry_workup_view(request, appointment_id):
    _require_eye_unit(request.user)
    apt = get_object_or_404(
        Appointment.objects.select_related("patient", "patient__medical_profile", "billing_unit", "doctor"),
        pk=appointment_id,
        billing_unit__code=BillingUnit.Code.EYE,
    )
    patient = apt.patient

    if apt.status in (
        Appointment.Status.BOOKED,
        Appointment.Status.CONFIRMED,
        Appointment.Status.CHECKED_IN,
        Appointment.Status.CALLED,
    ):
        apt.status = Appointment.Status.OPTOMETRY
        apt.precheck_started_at = apt.precheck_started_at or timezone.now()
        apt.save(update_fields=["status", "precheck_started_at", "updated_at"])

    workup = OptometryWorkup.objects.filter(appointment=apt).first()
    if workup is None:
        workup = OptometryWorkup(appointment=apt, patient=patient, recorded_by=request.user)

    form = OptometryWorkupForm(instance=workup)
    existing_optical_rx = apt.optical_prescriptions.first()
    optical_form = OpticalPrescriptionForm(instance=existing_optical_rx)
    optical_modal_open = False
    error_modal = ""

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "ready_for_doctor":
            with transaction.atomic():
                apt.status = Appointment.Status.IN_CONSULT
                apt.consult_started_at = apt.consult_started_at or timezone.now()
                apt.save(update_fields=["status", "consult_started_at", "updated_at"])
                log_audit(request, "OPTOMETRY_FORWARDED", workup if workup.pk else apt, f"Marked {apt.appointment_no} ready for ophthalmologist")
            messages.success(request, f"{patient.full_name} marked Ready for Ophthalmologist.")
            return redirect("ophthalmology:queue")
        if action == "save_optometry":
            form = OptometryWorkupForm(request.POST, instance=workup)
            if form.is_valid():
                with transaction.atomic():
                    obj = form.save(commit=False)
                    obj.recorded_by = request.user
                    obj.save()
                    if request.POST.get("forward_doctor") == "1":
                        apt.status = Appointment.Status.IN_CONSULT
                        apt.consult_started_at = apt.consult_started_at or timezone.now()
                        apt.save(update_fields=["status", "consult_started_at", "updated_at"])
                    log_audit(request, "OPTOMETRY_SAVED", obj, f"Saved optometry workup for {patient.uhid}")
                messages.success(request, "Optometry workup saved.")
                return redirect("ophthalmology:optometry", appointment_id=apt.pk)
            error_modal = "optometryEditModal"

        elif action in ("save_optical_rx", "delete_optical_rx"):
            done, optical_form, existing_optical_rx, optical_modal_open = _handle_optical_rx_action(
                request, apt, action
            )
            if done:
                return redirect("ophthalmology:optometry", appointment_id=apt.pk)

    past_workups = patient.optometry_workups.exclude(appointment=apt).order_by("-created_at")[:6]
    return render(
        request,
        "ophthalmology/optometry_form.html",
        {
            "apt": apt,
            "patient": patient,
            "form": form,
            "optical_form": optical_form,
            "existing_optical_rx": existing_optical_rx,
            "optical_modal_open": optical_modal_open,
            "error_modal": error_modal,
            "past_workups": past_workups,
            "optical_rxs": apt.optical_prescriptions.all(),
        },
    )


@feature_required("eye.exam")
def eye_exam_view(request, appointment_id):
    _require_eye_unit(request.user)
    apt = get_object_or_404(
        Appointment.objects.select_related("patient", "patient__medical_profile", "billing_unit", "doctor"),
        pk=appointment_id,
        billing_unit__code=BillingUnit.Code.EYE,
    )
    patient = apt.patient

    if apt.status in (
        Appointment.Status.BOOKED,
        Appointment.Status.CONFIRMED,
        Appointment.Status.CHECKED_IN,
        Appointment.Status.OPTOMETRY,
        Appointment.Status.CALLED,
    ):
        apt.status = Appointment.Status.IN_CONSULT
        apt.consult_started_at = apt.consult_started_at or timezone.now()
        apt.save(update_fields=["status", "consult_started_at", "updated_at"])

    exam = EyeClinicalExam.objects.filter(appointment=apt).first()
    if exam is None:
        exam = EyeClinicalExam(
            appointment=apt,
            patient=patient,
            ophthalmologist=request.user if request.user.is_consulting_doctor else apt.doctor,
            chief_complaint=apt.chief_reason or "",
            diagnosis="",
        )

    def _ensure_saved_exam():
        if not exam.pk:
            exam.save()
        return exam

    workup = OptometryWorkup.objects.filter(appointment=apt).first()

    exam_form = EyeClinicalExamForm(instance=exam)
    existing_optical_rx = apt.optical_prescriptions.first()
    optical_form = OpticalPrescriptionForm(instance=existing_optical_rx)
    optical_modal_open = False
    diag_form = EyeDiagnosticReportForm()
    surgery_form = EyeSurgeryRecordForm()
    followup_form = FollowUpPlanForm()
    referral_form = CrossReferralForm(exclude_unit=apt.billing_unit)
    error_modal = ""

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "complete_visit":
            with transaction.atomic():
                apt.status = Appointment.Status.COMPLETED
                apt.completed_at = timezone.now()
                apt.save(update_fields=["status", "completed_at", "updated_at"])
                log_audit(request, "EYE_VISIT_COMPLETED", exam if exam.pk else apt, f"Completed eye visit {apt.appointment_no}")
            from notifications.services import trigger_auto_notification
            trigger_auto_notification("APPOINTMENT_COMPLETED", obj=apt, user=request.user)
            messages.success(request, f"Completed Eye visit for {patient.full_name} ({apt.token_number or apt.appointment_no}).")
            return redirect("ophthalmology:queue")

        if action == "save_exam":
            exam_form = EyeClinicalExamForm(request.POST, instance=exam)
            if exam_form.is_valid():
                marked_complete = request.POST.get("mark_completed") == "1"
                with transaction.atomic():
                    exam = exam_form.save()
                    if marked_complete:
                        apt.status = Appointment.Status.COMPLETED
                        apt.completed_at = timezone.now()
                        apt.save(update_fields=["status", "completed_at", "updated_at"])
                    log_audit(request, "EYE_EXAM_SAVED", exam, f"Saved eye exam for {patient.uhid}")
                if marked_complete:
                    from notifications.services import trigger_auto_notification
                    trigger_auto_notification("APPOINTMENT_COMPLETED", obj=apt, user=request.user)
                messages.success(request, "Ophthalmology clinical exam saved.")
                return redirect("ophthalmology:exam", appointment_id=apt.pk)
            error_modal = "eyeExamModal"

        elif action in ("save_optical_rx", "delete_optical_rx"):
            done, optical_form, existing_optical_rx, optical_modal_open = _handle_optical_rx_action(
                request, apt, action
            )
            if done:
                return redirect("ophthalmology:exam", appointment_id=apt.pk)

        elif action == "add_diagnostic":
            diag_form = EyeDiagnosticReportForm(request.POST, request.FILES)
            if diag_form.is_valid():
                with transaction.atomic():
                    saved_exam = _ensure_saved_exam()
                    dr = diag_form.save(commit=False)
                    dr.patient = patient
                    dr.eye_exam = saved_exam
                    dr.uploaded_by = request.user
                    dr.save()
                    if diag_form.cleaned_data.get("push_to_billing"):
                        srv = diag_form.cleaned_data.get("diagnostic_service") or ServiceItem.objects.filter(
                            billing_unit=apt.billing_unit,
                            category=ServiceItem.Category.DIAGNOSTIC,
                            is_active=True,
                        ).first()
                        custom_fee = diag_form.cleaned_data.get("billing_fee")
                        fee = (
                            custom_fee
                            if custom_fee is not None
                            else (srv.default_price if srv else Decimal("0.00"))
                        )
                        if srv is not None or fee > Decimal("0.00"):
                            BillableOrder.objects.create(
                                patient=patient,
                                appointment=apt,
                                billing_unit=apt.billing_unit,
                                service_item=srv,
                                description=f"{dr.get_test_type_display()} ({dr.eye_side})",
                                quantity=1,
                                unit_price=fee,
                                tax_percent=srv.tax_percent if srv else Decimal("0.00"),
                                ordered_by=request.user,
                            )
                messages.success(request, f"Saved {dr.get_test_type_display()} report.")
                return redirect("ophthalmology:exam", appointment_id=apt.pk)
            error_modal = "eyeDiagModal"

        elif action == "add_surgery":
            surgery_form = EyeSurgeryRecordForm(request.POST)
            if surgery_form.is_valid():
                with transaction.atomic():
                    saved_exam = _ensure_saved_exam()
                    sr = surgery_form.save(commit=False)
                    sr.patient = patient
                    sr.eye_exam = saved_exam
                    sr.surgeon = request.user if request.user.is_consulting_doctor else apt.doctor
                    if sr.service_item and not sr.procedure_name:
                        sr.procedure_name = sr.service_item.name
                    sr.save()

                    custom_fee = surgery_form.cleaned_data.get("billing_fee")
                    fee = (
                        custom_fee
                        if custom_fee is not None
                        else (sr.service_item.default_price if sr.service_item else Decimal("0.00"))
                    )
                    if surgery_form.cleaned_data.get("push_to_billing") and (sr.service_item is not None or fee > Decimal("0.00")):
                        BillableOrder.objects.create(
                            patient=patient,
                            appointment=apt,
                            billing_unit=apt.billing_unit,
                            service_item=sr.service_item,
                            description=f"{sr.procedure_name} ({sr.eye_side})",
                            quantity=1,
                            unit_price=fee,
                            tax_percent=sr.service_item.tax_percent if sr.service_item else Decimal("0.00"),
                            ordered_by=request.user,
                        )

                    if surgery_form.cleaned_data.get("auto_schedule_postop") and sr.status == EyeSurgeryRecord.Status.COMPLETED:
                        base_date = sr.surgery_date or timezone.localdate()
                        for days, label in [(1, "Post-Op Day 1"), (7, "Post-Op Week 1"), (30, "Post-Op Month 1")]:
                            FollowUpPlan.objects.create(
                                patient=patient,
                                billing_unit=apt.billing_unit,
                                doctor=sr.surgeon,
                                source_appointment=apt,
                                recommended_date=base_date + timedelta(days=days),
                                purpose=f"{label} — {sr.procedure_name} ({sr.eye_side})",
                                status=FollowUpPlan.Status.PENDING,
                            )

                messages.success(request, f"Eye surgery/OT record '{sr.procedure_name}' saved.")
                return redirect("ophthalmology:exam", appointment_id=apt.pk)
            error_modal = "eyeSurgeryModal"

        elif action == "add_med_rx":
            names = request.POST.getlist("med_name")
            dosages = request.POST.getlist("med_dosage")
            sides = request.POST.getlist("med_side")
            freqs = request.POST.getlist("med_frequency")
            durs = request.POST.getlist("med_duration")
            insts = request.POST.getlist("med_instructions")
            valid = []
            seen_names = set()
            skipped_dups = 0
            for i, raw_n in enumerate(names):
                clean_n = (raw_n or "").strip()
                if not clean_n:
                    continue
                key = clean_n.lower()
                if key in seen_names:
                    skipped_dups += 1
                    continue
                seen_names.add(key)
                valid.append(
                    (
                        clean_n,
                        dosages[i].strip() if i < len(dosages) else "",
                        sides[i].strip() if i < len(sides) else "",
                        freqs[i].strip() if i < len(freqs) else "",
                        durs[i].strip() if i < len(durs) else "",
                        insts[i].strip() if i < len(insts) else "",
                    )
                )
            if valid:
                with transaction.atomic():
                    rx = MedicinePrescription.objects.create(
                        patient=patient,
                        source_unit=apt.billing_unit,
                        appointment=apt,
                        prescribed_by=request.user,
                        notes=(request.POST.get("rx_notes") or "").strip(),
                    )
                    for n, d, sd, f, du, ins in valid:
                        MedicinePrescriptionItem.objects.create(
                            prescription=rx,
                            medicine_name=n[:180],
                            dosage=d[:80],
                            site_or_eye=(sd or "Both Eyes (OU)")[:60],
                            frequency=(f or "QID")[:80],
                            duration=(du or "2 Weeks")[:60],
                            instructions=ins[:200],
                        )
                from notifications.services import trigger_auto_notification
                trigger_auto_notification("MEDICINE_RX", obj=rx, user=request.user)
                if skipped_dups:
                    messages.warning(request, f"Eye Medicine Rx {rx.rx_number} issued ({skipped_dups} duplicate row skipped).")
                else:
                    messages.success(request, f"Eye Medicine Rx {rx.rx_number} issued and shared with Medical.")
            else:
                messages.error(request, "Add at least one eye drop or medicine.")
            return redirect("ophthalmology:exam", appointment_id=apt.pk)

        elif action == "add_followup":
            followup_form = FollowUpPlanForm(request.POST)
            if followup_form.is_valid():
                fu = followup_form.save(commit=False)
                fu.patient = patient
                fu.billing_unit = apt.billing_unit
                fu.doctor = request.user if request.user.is_consulting_doctor else apt.doctor
                fu.source_appointment = apt
                fu.save()
                messages.success(request, f"Follow-up recall queued for {fu.recommended_date}.")
                return redirect("ophthalmology:exam", appointment_id=apt.pk)
            error_modal = "eyeFollowupModal"

        elif action == "add_referral":
            referral_form = CrossReferralForm(request.POST, exclude_unit=apt.billing_unit)
            if referral_form.is_valid():
                ref = referral_form.save(commit=False)
                ref.patient = patient
                ref.from_unit = apt.billing_unit
                ref.source_appointment = apt
                ref.referred_by = request.user
                ref.save()
                messages.success(request, f"Referred patient to {ref.to_unit.name}.")
                return redirect("ophthalmology:exam", appointment_id=apt.pk)
            error_modal = "eyeReferralModal"

    if request.user.has_feature("billing.services"):
        attach_quick_add(
            surgery_form.fields["service_item"],
            f"{reverse('billing:service_create')}?inline=1&unit={apt.billing_unit_id}",
            "Add New Eye Service / Package",
            size="md",
        )
    if request.user.has_feature("admin.billing_units"):
        attach_quick_add(
            referral_form.fields["to_unit"],
            f"{reverse('core:billing_unit_create')}?inline=1&clinical=1",
            "Add New Billing Unit",
            size="lg",
        )

    eye_services_json = json.dumps(
        {
            str(s.pk): {"name": s.name, "price": str(s.default_price)}
            for s in ServiceItem.objects.filter(is_active=True, billing_unit=apt.billing_unit)
        }
    )
    visit_billing_ctx = get_visit_billing_context(patient, apt.billing_unit, request.user)
    rx_meds, rx_groups = get_rx_catalog_payload(apt.billing_unit)

    return render(
        request,
        "ophthalmology/eye_exam.html",
        {
            "apt": apt,
            "patient": patient,
            "exam": exam,
            "workup": workup,
            "exam_form": exam_form,
            "optical_form": optical_form,
            "existing_optical_rx": existing_optical_rx,
            "optical_modal_open": optical_modal_open,
            "diag_form": diag_form,
            "surgery_form": surgery_form,
            "followup_form": followup_form,
            "referral_form": referral_form,
            "past_workups": patient.optometry_workups.order_by("-created_at")[:6],
            "past_exams": patient.eye_exams.exclude(appointment=apt).order_by("-created_at")[:5],
            "error_modal": error_modal,
            "diagnostics": patient.eye_diagnostics.all(),
            "surgeries": patient.eye_surgeries.all(),
            "optical_rxs": apt.optical_prescriptions.all(),
            "med_rxs": apt.medicine_prescriptions.prefetch_related("items").all(),
            "eye_services_json": eye_services_json,
            "rx_medicines_json": json.dumps(rx_meds),
            "rx_groups": rx_groups,
            "rx_groups_json": json.dumps(rx_groups),
            **visit_billing_ctx,
        },
    )


@feature_required("eye.surgery", "eye.exam", "eye.optometry")
def eye_surgeries_view(request):
    _require_eye_unit(request.user)
    status = (request.GET.get("status") or "ALL").strip()
    q = (request.GET.get("q") or "").strip()
    qs = EyeSurgeryRecord.objects.select_related("patient", "surgeon").all()
    if status and status != "ALL":
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(
            Q(patient__uhid__icontains=q)
            | Q(patient__full_name__icontains=q)
            | Q(procedure_name__icontains=q)
            | Q(iol_brand_model__icontains=q)
        )
    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    return render(
        request,
        "ophthalmology/surgeries.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "status_filter": status,
            "q": q,
            "status_choices": EyeSurgeryRecord.Status.choices,
        },
    )


@feature_required("eye.surgery", "eye.exam")
@require_POST
def eye_surgery_update_view(request, pk):
    _require_eye_unit(request.user)
    sr = get_object_or_404(EyeSurgeryRecord, pk=pk)
    new_status = request.POST.get("status")
    if new_status in dict(EyeSurgeryRecord.Status.choices):
        sr.status = new_status
        if new_status == EyeSurgeryRecord.Status.COMPLETED and not sr.surgery_date:
            sr.surgery_date = timezone.localdate()
        sr.save(update_fields=["status", "surgery_date", "updated_at"])
        messages.success(request, f"Updated surgery status to {sr.get_status_display()}.")
    return redirect(safe_next_url(request, reverse("ophthalmology:surgeries")))


def _default_eye_next(patient, eye_exam=None):
    if eye_exam and eye_exam.appointment_id:
        return reverse("ophthalmology:exam", args=[eye_exam.appointment_id])
    return f"{reverse('patients:patient_detail', args=[patient.pk])}?tab=tab-eye"


@feature_required("eye.exam", "eye.optometry")
@transaction.atomic
def eye_diagnostic_edit_view(request, pk):
    _require_eye_unit(request.user)
    dr = get_object_or_404(
        EyeDiagnosticReport.objects.select_related("patient", "eye_exam", "eye_exam__appointment"),
        pk=pk,
    )
    next_url = safe_next_url(request, _default_eye_next(dr.patient, dr.eye_exam))
    old_name = dr.file.name if dr.file else ""
    old_storage = dr.file.storage if dr.file else None
    form = EyeDiagnosticReportEditForm(request.POST or None, request.FILES or None, instance=dr)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            replaced_file = bool(old_name and request.FILES.get("file"))
            updated = form.save()
            cleared_file = bool(old_name and not updated.file)
            if old_storage and old_name and (cleared_file or (replaced_file and updated.file.name != old_name)):
                transaction.on_commit(lambda s=old_storage, fn=old_name: s.delete(fn))
            log_audit(
                request,
                "EYE_DIAGNOSTIC_UPDATED",
                updated,
                f"Updated {updated.get_test_type_display()} ({updated.eye_side}) for {dr.patient.uhid}",
            )
            messages.success(request, f"Updated {updated.get_test_type_display()} report.")
            return modal_or_redirect(request, next_url)
        status_code = 422
    return modal_or_page_render(
        request,
        "ophthalmology/_child_edit_modal.html",
        "components/_modal_wrapper.html",
        {
            "form": form,
            "has_files": True,
            "modal_title": f"Edit Eye Diagnostic — {dr.get_test_type_display()}",
            "modal_subtitle": f"{dr.patient.full_name} ({dr.patient.uhid}) • {dr.get_eye_side_display()}",
            "submit_label": "Save Diagnostic Report",
            "grid_cols": 2,
            "full_width_fields": ("summary", "file"),
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


@feature_required("eye.exam", "eye.optometry")
@transaction.atomic
def eye_diagnostic_delete_view(request, pk):
    _require_eye_unit(request.user)
    dr = get_object_or_404(
        EyeDiagnosticReport.objects.select_related("patient", "eye_exam", "eye_exam__appointment"),
        pk=pk,
    )
    next_url = safe_next_url(request, _default_eye_next(dr.patient, dr.eye_exam))
    if request.method == "POST":
        label = f"{dr.get_test_type_display()} ({dr.eye_side})"
        uhid = dr.patient.uhid
        stored_name = dr.file.name if dr.file else ""
        storage = dr.file.storage if dr.file else None
        dr.delete()
        if storage and stored_name:
            transaction.on_commit(lambda s=storage, fn=stored_name: s.delete(fn))
        log_audit(request, "EYE_DIAGNOSTIC_DELETED", None, f"Deleted diagnostic {label} for {uhid}")
        messages.success(request, f"Deleted {label} report.")
        return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "ophthalmology/_child_delete_modal.html",
        "components/_modal_wrapper.html",
        {
            "can_delete": True,
            "modal_title": "Delete Eye Diagnostic Report",
            "item_title": f"{dr.get_test_type_display()} ({dr.get_eye_side_display()})",
            "item_subtitle": f"{dr.patient.full_name} ({dr.patient.uhid})",
            "delete_warning": "This permanently removes the diagnostic report and any attached scan file.",
            "confirm_label": "Yes, Delete Report",
            "next_url": next_url,
            "cancel_url": next_url,
        },
    )


@feature_required("eye.surgery", "eye.exam")
@transaction.atomic
def eye_surgery_edit_view(request, pk):
    _require_eye_unit(request.user)
    sr = get_object_or_404(
        EyeSurgeryRecord.objects.select_related("patient", "surgeon", "eye_exam", "eye_exam__appointment"),
        pk=pk,
    )
    next_url = safe_next_url(request, reverse("ophthalmology:surgeries"))
    form = EyeSurgeryEditForm(request.POST or None, instance=sr)
    eye_unit = BillingUnit.objects.filter(code=BillingUnit.Code.EYE).first()
    if eye_unit and request.user.has_feature("billing.services"):
        attach_quick_add(
            form.fields["service_item"],
            f"{reverse('billing:service_create')}?inline=1&unit={eye_unit.pk}",
            "Add New Eye Service / Package",
            size="md",
        )
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save(commit=False)
            if updated.status == EyeSurgeryRecord.Status.COMPLETED and not updated.surgery_date:
                updated.surgery_date = timezone.localdate()
            if updated.service_item and not updated.procedure_name:
                updated.procedure_name = updated.service_item.name
            updated.save()
            log_audit(
                request,
                "EYE_SURGERY_UPDATED",
                updated,
                f"Updated Eye Surgery '{updated.procedure_name}' ({updated.eye_side}) for {sr.patient.uhid}",
            )
            messages.success(request, f"Updated surgery record '{updated.procedure_name}'.")
            return modal_or_redirect(request, next_url)
        status_code = 422
    return modal_or_page_render(
        request,
        "ophthalmology/_child_edit_modal.html",
        "components/_modal_wrapper.html",
        {
            "form": form,
            "has_files": False,
            "modal_title": f"Edit Eye Surgery — {sr.procedure_name}",
            "modal_subtitle": f"{sr.patient.full_name} ({sr.patient.uhid}) • {sr.get_eye_side_display()}",
            "submit_label": "Save Surgery Record",
            "grid_cols": 2,
            "full_width_fields": ("surgery_notes",),
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


@feature_required("eye.surgery", "eye.exam")
@transaction.atomic
def eye_surgery_delete_view(request, pk):
    _require_eye_unit(request.user)
    sr = get_object_or_404(
        EyeSurgeryRecord.objects.select_related("patient", "surgeon", "eye_exam", "eye_exam__appointment"),
        pk=pk,
    )
    next_url = safe_next_url(request, reverse("ophthalmology:surgeries"))
    can_delete = sr.status in (EyeSurgeryRecord.Status.PLANNED, EyeSurgeryRecord.Status.CANCELLED)
    if sr.status == EyeSurgeryRecord.Status.COMPLETED:
        block_reason = (
            "Completed surgical & IOL records cannot be deleted to preserve permanent clinical and OT history."
        )
    else:
        block_reason = (
            "OT-Scheduled surgeries cannot be deleted directly. Mark the surgery as Cancelled first if it will not take place."
        )

    if request.method == "POST":
        if not can_delete:
            if is_modal_request(request):
                return modal_or_page_render(
                    request,
                    "ophthalmology/_child_delete_modal.html",
                    "components/_modal_wrapper.html",
                    {
                        "can_delete": False,
                        "blocked_title": "Cannot Delete Surgery Record",
                        "item_title": f"{sr.procedure_name} ({sr.get_eye_side_display()})",
                        "item_subtitle": f"{sr.patient.full_name} ({sr.patient.uhid}) • {sr.get_status_display()}",
                        "block_reason": block_reason,
                        "next_url": next_url,
                        "cancel_url": next_url,
                    },
                    status=422,
                )
            messages.error(request, block_reason)
            return redirect(next_url)

        label = f"{sr.procedure_name} ({sr.eye_side})"
        uhid = sr.patient.uhid
        sr.delete()
        log_audit(request, "EYE_SURGERY_DELETED", None, f"Deleted Eye Surgery '{label}' for {uhid}")
        messages.success(request, f"Deleted eye surgery record '{label}'.")
        return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "ophthalmology/_child_delete_modal.html",
        "components/_modal_wrapper.html",
        {
            "can_delete": can_delete,
            "modal_title": "Delete Eye Surgery Record",
            "blocked_title": "Cannot Delete Surgery Record",
            "item_title": f"{sr.procedure_name} ({sr.get_eye_side_display()})",
            "item_subtitle": f"{sr.patient.full_name} ({sr.patient.uhid}) • Surgeon: {sr.surgeon.display_name} • {sr.get_status_display()}",
            "delete_warning": "This permanently removes the planned or cancelled eye surgery entry.",
            "block_reason": block_reason,
            "confirm_label": "Yes, Delete Surgery",
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=200 if can_delete else 422,
    )
