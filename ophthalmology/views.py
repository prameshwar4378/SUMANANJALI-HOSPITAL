from datetime import timedelta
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
from billing.models import BillableOrder, ServiceItem
from core.models import BillingUnit
from core.utils import log_audit, paginate_queryset, safe_next_url
from prescriptions.forms import CrossReferralForm, OpticalPrescriptionForm
from prescriptions.models import CrossReferral, MedicinePrescription, MedicinePrescriptionItem, OpticalPrescription
from .forms import (
    EyeClinicalExamForm,
    EyeDiagnosticReportForm,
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
    date_str = request.GET.get("date", today.isoformat())
    q = (request.GET.get("q") or "").strip()

    qs = (
        Appointment.objects.filter(billing_unit__code=BillingUnit.Code.EYE)
        .select_related("patient", "doctor", "patient__medical_profile", "optometry_workup", "eye_exam")
        .prefetch_related("patient__allergies")
    )
    if date_str:
        qs = qs.filter(appointment_date=date_str)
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
@transaction.atomic
def optometry_workup_view(request, appointment_id):
    _require_eye_unit(request.user)
    apt = get_object_or_404(
        Appointment.objects.select_related("patient", "patient__medical_profile", "billing_unit", "doctor"),
        pk=appointment_id,
        billing_unit__code=BillingUnit.Code.EYE,
    )
    patient = apt.patient

    if apt.status in (Appointment.Status.BOOKED, Appointment.Status.CONFIRMED, Appointment.Status.CHECKED_IN):
        apt.status = Appointment.Status.OPTOMETRY
        apt.precheck_started_at = apt.precheck_started_at or timezone.now()
        apt.save(update_fields=["status", "precheck_started_at", "updated_at"])

    workup, _ = OptometryWorkup.objects.get_or_create(
        appointment=apt,
        defaults={"patient": patient, "recorded_by": request.user},
    )

    form = OptometryWorkupForm(instance=workup)
    existing_optical_rx = apt.optical_prescriptions.first()
    optical_form = OpticalPrescriptionForm(instance=existing_optical_rx)
    optical_modal_open = False

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "ready_for_doctor":
            apt.status = Appointment.Status.IN_CONSULT
            apt.consult_started_at = apt.consult_started_at or timezone.now()
            apt.save(update_fields=["status", "consult_started_at", "updated_at"])
            log_audit(request, "OPTOMETRY_FORWARDED", workup, f"Marked {apt.appointment_no} ready for ophthalmologist")
            messages.success(request, f"{patient.full_name} marked Ready for Ophthalmologist.")
            return redirect("ophthalmology:queue")
        if action == "save_optometry":
            form = OptometryWorkupForm(request.POST, instance=workup)
            if form.is_valid():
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

        elif action in ("save_optical_rx", "delete_optical_rx"):
            done, optical_form, existing_optical_rx, optical_modal_open = _handle_optical_rx_action(
                request, apt, action
            )
            if done:
                return redirect("ophthalmology:optometry", appointment_id=apt.pk)

    past_workups = patient.optometry_workups.exclude(pk=workup.pk).order_by("-created_at")[:6]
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
            "past_workups": past_workups,
            "optical_rxs": apt.optical_prescriptions.all(),
        },
    )


@feature_required("eye.exam")
@transaction.atomic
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

    exam, _ = EyeClinicalExam.objects.get_or_create(
        appointment=apt,
        defaults={
            "patient": patient,
            "ophthalmologist": request.user if request.user.is_consulting_doctor else apt.doctor,
            "chief_complaint": apt.chief_reason or "",
            "diagnosis": "",
        },
    )
    workup = OptometryWorkup.objects.filter(appointment=apt).first()

    exam_form = EyeClinicalExamForm(instance=exam)
    existing_optical_rx = apt.optical_prescriptions.first()
    optical_form = OpticalPrescriptionForm(instance=existing_optical_rx)
    optical_modal_open = False
    diag_form = EyeDiagnosticReportForm()
    surgery_form = EyeSurgeryRecordForm()
    followup_form = FollowUpPlanForm()
    referral_form = CrossReferralForm(exclude_unit=apt.billing_unit)

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "complete_visit":
            apt.status = Appointment.Status.COMPLETED
            apt.completed_at = timezone.now()
            apt.save(update_fields=["status", "completed_at", "updated_at"])
            log_audit(request, "EYE_VISIT_COMPLETED", exam, f"Completed eye visit {apt.appointment_no}")
            messages.success(request, f"Completed Eye visit for {patient.full_name} ({apt.token_number or apt.appointment_no}).")
            return redirect("ophthalmology:queue")

        if action == "save_exam":
            exam_form = EyeClinicalExamForm(request.POST, instance=exam)
            if exam_form.is_valid():
                exam_form.save()
                if request.POST.get("mark_completed") == "1":
                    apt.status = Appointment.Status.COMPLETED
                    apt.completed_at = timezone.now()
                    apt.save(update_fields=["status", "completed_at", "updated_at"])
                log_audit(request, "EYE_EXAM_SAVED", exam, f"Saved eye exam for {patient.uhid}")
                messages.success(request, "Ophthalmology clinical exam saved.")
                return redirect("ophthalmology:exam", appointment_id=apt.pk)

        elif action in ("save_optical_rx", "delete_optical_rx"):
            done, optical_form, existing_optical_rx, optical_modal_open = _handle_optical_rx_action(
                request, apt, action
            )
            if done:
                return redirect("ophthalmology:exam", appointment_id=apt.pk)

        elif action == "add_diagnostic":
            diag_form = EyeDiagnosticReportForm(request.POST, request.FILES)
            if diag_form.is_valid():
                dr = diag_form.save(commit=False)
                dr.patient = patient
                dr.eye_exam = exam
                dr.uploaded_by = request.user
                dr.save()
                if diag_form.cleaned_data.get("push_to_billing"):
                    srv = ServiceItem.objects.filter(
                        billing_unit=apt.billing_unit,
                        category=ServiceItem.Category.DIAGNOSTIC,
                        is_active=True,
                    ).first()
                    if srv:
                        BillableOrder.objects.create(
                            patient=patient,
                            appointment=apt,
                            billing_unit=apt.billing_unit,
                            service_item=srv,
                            description=f"{dr.get_test_type_display()} ({dr.eye_side})",
                            quantity=1,
                            unit_price=srv.default_price,
                            tax_percent=srv.tax_percent,
                            ordered_by=request.user,
                        )
                messages.success(request, f"Saved {dr.get_test_type_display()} report.")
                return redirect("ophthalmology:exam", appointment_id=apt.pk)

        elif action == "add_surgery":
            surgery_form = EyeSurgeryRecordForm(request.POST)
            if surgery_form.is_valid():
                sr = surgery_form.save(commit=False)
                sr.patient = patient
                sr.eye_exam = exam
                sr.surgeon = request.user if request.user.is_consulting_doctor else apt.doctor
                if sr.service_item and not sr.procedure_name:
                    sr.procedure_name = sr.service_item.name
                sr.save()

                if surgery_form.cleaned_data.get("push_to_billing") and sr.service_item:
                    BillableOrder.objects.create(
                        patient=patient,
                        appointment=apt,
                        billing_unit=apt.billing_unit,
                        service_item=sr.service_item,
                        description=f"{sr.procedure_name} ({sr.eye_side})",
                        quantity=1,
                        unit_price=sr.service_item.default_price,
                        tax_percent=sr.service_item.tax_percent,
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

        elif action == "add_med_rx":
            names = request.POST.getlist("med_name")
            dosages = request.POST.getlist("med_dosage")
            sides = request.POST.getlist("med_side")
            freqs = request.POST.getlist("med_frequency")
            durs = request.POST.getlist("med_duration")
            valid = [
                (n.strip(), dosages[i].strip(), sides[i].strip(), freqs[i].strip(), durs[i].strip())
                for i, n in enumerate(names)
                if n.strip()
            ]
            if valid:
                rx = MedicinePrescription.objects.create(
                    patient=patient,
                    source_unit=apt.billing_unit,
                    appointment=apt,
                    prescribed_by=request.user,
                    notes=(request.POST.get("rx_notes") or "").strip(),
                )
                for n, d, sd, f, du in valid:
                    MedicinePrescriptionItem.objects.create(
                        prescription=rx,
                        medicine_name=n,
                        dosage=d,
                        site_or_eye=sd or "Both Eyes (OU)",
                        frequency=f or "QID",
                        duration=du or "2 Weeks",
                    )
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
            "past_exams": patient.eye_exams.exclude(pk=exam.pk).order_by("-created_at")[:5],
            "diagnostics": patient.eye_diagnostics.all(),
            "surgeries": patient.eye_surgeries.all(),
            "optical_rxs": apt.optical_prescriptions.all(),
            "med_rxs": apt.medicine_prescriptions.prefetch_related("items").all(),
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
