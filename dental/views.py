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
from billing.models import BillableOrder
from core.models import BillingUnit
from core.utils import log_audit, modal_or_page_render, modal_or_redirect, paginate_queryset, safe_next_url
from prescriptions.forms import CrossReferralForm
from prescriptions.models import CrossReferral, MedicinePrescription, MedicinePrescriptionItem
from .forms import (
    DentalAttachmentForm,
    DentalConsultationForm,
    DentalLabOrderForm,
    DentalTreatmentPlanForm,
    DentalTreatmentPlanUpdateForm,
    DentalTreatmentSittingForm,
    ToothChartEntryForm,
)
from .models import (
    ADULT_LOWER_LEFT,
    ADULT_LOWER_RIGHT,
    ADULT_UPPER_LEFT,
    ADULT_UPPER_RIGHT,
    PEDIATRIC_LOWER_LEFT,
    PEDIATRIC_LOWER_RIGHT,
    PEDIATRIC_UPPER_LEFT,
    PEDIATRIC_UPPER_RIGHT,
    DentalConsultation,
    DentalLabOrder,
    DentalTreatmentPlan,
    ToothChartEntry,
)


def _require_dental_unit(user):
    if not user.can_access_unit(BillingUnit.Code.DENTAL):
        raise PermissionDenied("You do not have access to the Dental Hospital unit.")


@feature_required("dental.queue", "dental.clinical")
def dental_queue_view(request):
    _require_dental_unit(request.user)
    today = timezone.localdate()
    date_str = request.GET.get("date", today.isoformat())
    q = (request.GET.get("q") or "").strip()

    qs = Appointment.objects.filter(
        billing_unit__code=BillingUnit.Code.DENTAL,
    ).select_related("patient", "doctor", "patient__medical_profile").prefetch_related("patient__allergies")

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
        "dental/dental_queue.html",
        {"page_obj": page_obj, "page_size": page_size, "date_filter": date_str, "q": q, **tab_ctx},
    )


@feature_required("dental.clinical")
@transaction.atomic
def dental_consult_view(request, appointment_id):
    _require_dental_unit(request.user)
    apt = get_object_or_404(
        Appointment.objects.select_related("patient", "patient__medical_profile", "billing_unit", "doctor"),
        pk=appointment_id,
        billing_unit__code=BillingUnit.Code.DENTAL,
    )
    patient = apt.patient

    # Transition appointment to IN_CONSULT when dentist opens EMR
    if apt.status in (
        Appointment.Status.BOOKED,
        Appointment.Status.CONFIRMED,
        Appointment.Status.CHECKED_IN,
        Appointment.Status.CALLED,
    ):
        apt.status = Appointment.Status.IN_CONSULT
        apt.consult_started_at = apt.consult_started_at or timezone.now()
        apt.save(update_fields=["status", "consult_started_at", "updated_at"])

    consultation, _ = DentalConsultation.objects.get_or_create(
        appointment=apt,
        defaults={
            "patient": patient,
            "dentist": request.user if request.user.is_consulting_doctor else apt.doctor,
            "chief_complaint": apt.chief_reason or "",
            "diagnosis": "",
        },
    )

    consult_form = DentalConsultationForm(instance=consultation)
    tooth_form = ToothChartEntryForm()
    plan_form = DentalTreatmentPlanForm()
    sitting_form = DentalTreatmentSittingForm()
    lab_form = DentalLabOrderForm()
    attach_form = DentalAttachmentForm()
    followup_form = FollowUpPlanForm()
    referral_form = CrossReferralForm(exclude_unit=apt.billing_unit)

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "complete_visit":
            apt.status = Appointment.Status.COMPLETED
            apt.completed_at = timezone.now()
            apt.save(update_fields=["status", "completed_at", "updated_at"])
            log_audit(request, "DENTAL_VISIT_COMPLETED", consultation, f"Completed dental visit {apt.appointment_no}")
            messages.success(request, f"Completed Dental visit for {patient.full_name} ({apt.token_number or apt.appointment_no}).")
            return redirect("dental:queue")

        if action == "save_consult":
            consult_form = DentalConsultationForm(request.POST, instance=consultation)
            if consult_form.is_valid():
                consult_form.save()
                if request.POST.get("mark_completed") == "1":
                    apt.status = Appointment.Status.COMPLETED
                    apt.completed_at = timezone.now()
                    apt.save(update_fields=["status", "completed_at", "updated_at"])
                log_audit(request, "DENTAL_CONSULT_SAVED", consultation, f"Saved dental EMR for {patient.uhid}")
                messages.success(request, "Dental consultation saved.")
                return redirect("dental:consult", appointment_id=apt.pk)

        elif action == "save_tooth":
            tooth_form = ToothChartEntryForm(request.POST)
            if tooth_form.is_valid():
                tooth_no = tooth_form.cleaned_data["tooth_number"].strip()
                te, _ = ToothChartEntry.objects.update_or_create(
                    patient=patient,
                    consultation=consultation,
                    tooth_number=tooth_no,
                    defaults={
                        "surface": tooth_form.cleaned_data.get("surface") or "",
                        "condition": tooth_form.cleaned_data["condition"],
                        "notes": tooth_form.cleaned_data.get("notes") or "",
                        "updated_by": request.user,
                    },
                )
                messages.success(request, f"Tooth #{te.tooth_number} saved ({te.get_condition_display()}).")
                return redirect("dental:consult", appointment_id=apt.pk)

        elif action == "add_plan":
            plan_form = DentalTreatmentPlanForm(request.POST)
            if plan_form.is_valid():
                tp = plan_form.save(commit=False)
                tp.patient = patient
                tp.consultation = consultation
                if tp.service_item and not tp.estimated_cost:
                    tp.estimated_cost = tp.service_item.default_price
                if tp.service_item and not tp.procedure_name:
                    tp.procedure_name = tp.service_item.name
                tp.save()

                if plan_form.cleaned_data.get("push_to_billing") and tp.service_item:
                    desc = tp.procedure_name
                    if tp.tooth_numbers:
                        desc += f" (Teeth: {tp.tooth_numbers})"
                    BillableOrder.objects.create(
                        patient=patient,
                        appointment=apt,
                        billing_unit=apt.billing_unit,
                        service_item=tp.service_item,
                        description=desc[:220],
                        quantity=1,
                        unit_price=tp.estimated_cost or tp.service_item.default_price,
                        tax_percent=tp.service_item.tax_percent,
                        ordered_by=request.user,
                    )
                    messages.success(request, f"Treatment '{tp.procedure_name}' added & sent to Dental Billing.")
                else:
                    messages.success(request, f"Treatment plan '{tp.procedure_name}' added.")
                return redirect("dental:consult", appointment_id=apt.pk)

        elif action == "add_sitting":
            plan_obj = get_object_or_404(DentalTreatmentPlan, pk=request.POST.get("plan_id"), patient=patient)
            sitting_form = DentalTreatmentSittingForm(request.POST)
            if sitting_form.is_valid():
                sit = sitting_form.save(commit=False)
                sit.treatment_plan = plan_obj
                sit.performed_by = request.user
                sit.save()
                messages.success(request, f"Sitting #{sit.sitting_number} logged for {plan_obj.procedure_name}.")
                return redirect("dental:consult", appointment_id=apt.pk)

        elif action == "add_lab":
            lab_form = DentalLabOrderForm(request.POST)
            if lab_form.is_valid():
                lo = lab_form.save(commit=False)
                lo.patient = patient
                lo.consultation = consultation
                lo.save()
                messages.success(request, f"Dental lab order ({lo.prosthesis_type}) created.")
                return redirect("dental:consult", appointment_id=apt.pk)

        elif action == "add_attachment":
            attach_form = DentalAttachmentForm(request.POST, request.FILES)
            if attach_form.is_valid():
                att = attach_form.save(commit=False)
                att.patient = patient
                att.consultation = consultation
                att.uploaded_by = request.user
                att.save()
                messages.success(request, f"Uploaded '{att.title}'.")
                return redirect("dental:consult", appointment_id=apt.pk)

        elif action == "add_med_rx":
            names = request.POST.getlist("med_name")
            dosages = request.POST.getlist("med_dosage")
            freqs = request.POST.getlist("med_frequency")
            durs = request.POST.getlist("med_duration")
            insts = request.POST.getlist("med_instructions")
            valid = [
                (n.strip(), dosages[i].strip(), freqs[i].strip(), durs[i].strip(), insts[i].strip())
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
                for n, d, f, du, ins in valid:
                    MedicinePrescriptionItem.objects.create(
                        prescription=rx,
                        medicine_name=n,
                        dosage=d,
                        site_or_eye="Oral / Dental",
                        frequency=f or "1-0-1",
                        duration=du or "5 Days",
                        instructions=ins,
                    )
                messages.success(request, f"Prescription {rx.rx_number} issued and shared with Medical staff.")
            else:
                messages.error(request, "Add at least one medicine name.")
            return redirect("dental:consult", appointment_id=apt.pk)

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
                return redirect("dental:consult", appointment_id=apt.pk)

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
                return redirect("dental:consult", appointment_id=apt.pk)

    # Latest condition per tooth for visual odontogram coloring & quick prefill
    tooth_status_map = {}
    for entry in patient.tooth_entries.select_related("updated_by", "consultation").order_by("-updated_at", "-id"):
        if entry.tooth_number not in tooth_status_map:
            tooth_status_map[entry.tooth_number] = entry
    tooth_entries_list = list(tooth_status_map.values())

    previous_consults = (
        patient.dental_consultations.exclude(pk=consultation.pk)
        .select_related("dentist", "appointment")
        .order_by("-created_at")[:5]
    )

    return render(
        request,
        "dental/dental_consult.html",
        {
            "apt": apt,
            "patient": patient,
            "consultation": consultation,
            "consult_form": consult_form,
            "tooth_form": tooth_form,
            "plan_form": plan_form,
            "sitting_form": sitting_form,
            "lab_form": lab_form,
            "attach_form": attach_form,
            "followup_form": followup_form,
            "referral_form": referral_form,
            "tooth_status_map": tooth_status_map,
            "tooth_entries_list": tooth_entries_list,
            "adult_rows": {
                "upper_right": ADULT_UPPER_RIGHT,
                "upper_left": ADULT_UPPER_LEFT,
                "lower_right": ADULT_LOWER_RIGHT,
                "lower_left": ADULT_LOWER_LEFT,
            },
            "pediatric_rows": {
                "upper_right": PEDIATRIC_UPPER_RIGHT,
                "upper_left": PEDIATRIC_UPPER_LEFT,
                "lower_right": PEDIATRIC_LOWER_RIGHT,
                "lower_left": PEDIATRIC_LOWER_LEFT,
            },
            "previous_consults": previous_consults,
            "treatment_plans": patient.dental_treatment_plans.select_related(
                "service_item", "consultation__dentist", "consultation__appointment"
            ).prefetch_related("sittings__performed_by").all(),
            "lab_orders": patient.dental_lab_orders.all(),
            "attachments": patient.dental_attachments.all(),
            "med_rxs": apt.medicine_prescriptions.prefetch_related("items").all(),
        },
    )


@feature_required("dental.clinical")
@transaction.atomic
def dental_plan_detail_view(request, plan_id):
    """Display complete treatment plan details, sittings log, and edit/delete actions."""
    _require_dental_unit(request.user)
    plan = get_object_or_404(
        DentalTreatmentPlan.objects.select_related(
            "patient",
            "service_item",
            "consultation",
            "consultation__dentist",
            "consultation__appointment",
        ).prefetch_related("sittings__performed_by"),
        pk=plan_id,
    )
    apt = plan.consultation.appointment
    default_next = reverse("dental:consult", args=[apt.pk])
    next_url = safe_next_url(request, default_next)

    form = DentalTreatmentPlanUpdateForm(request.POST or None, instance=plan)
    status_code = 200
    if request.method == "POST":
        action = (request.POST.get("action") or "update_plan").strip()
        if action == "delete_plan":
            plan_name = plan.procedure_name
            uhid = plan.patient.uhid
            plan.delete()
            log_audit(request, "DENTAL_PLAN_DELETED", None, f"Deleted treatment plan '{plan_name}' for {uhid}")
            messages.success(request, f"Deleted treatment plan '{plan_name}'.")
            return modal_or_redirect(request, next_url)

        if form.is_valid():
            updated_plan = form.save()
            log_audit(
                request,
                "DENTAL_PLAN_UPDATED",
                updated_plan,
                f"Updated plan '{updated_plan.procedure_name}' ({updated_plan.get_status_display()}) for {updated_plan.patient.uhid}",
            )
            messages.success(request, f"Updated treatment plan '{updated_plan.procedure_name}'.")
            return modal_or_redirect(request, next_url)
        status_code = 422

    related_orders = list(
        BillableOrder.objects.filter(
            appointment=apt,
            patient=plan.patient,
            billing_unit__code=BillingUnit.Code.DENTAL,
        )
        .filter(
            Q(service_item=plan.service_item) if plan.service_item_id else Q(description__icontains=plan.procedure_name)
        )
        .select_related("invoice", "service_item")
    )
    total_sit = plan.total_sittings or 0
    progress_pct = min(100, int((plan.completed_sittings * 100) / total_sit)) if total_sit > 0 else 0

    return modal_or_page_render(
        request,
        "dental/_treatment_plan_detail_modal.html",
        "dental/plan_detail_page.html",
        {
            "plan": plan,
            "patient": plan.patient,
            "apt": apt,
            "form": form,
            "sittings": plan.sittings.all(),
            "related_orders": related_orders,
            "progress_pct": progress_pct,
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


@feature_required("dental.lab_orders", "dental.clinical")
def dental_lab_orders_view(request):
    _require_dental_unit(request.user)
    status = (request.GET.get("status") or "ALL").strip()
    q = (request.GET.get("q") or "").strip()
    qs = DentalLabOrder.objects.select_related("patient", "consultation").all()
    if status and status != "ALL":
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(
            Q(patient__uhid__icontains=q)
            | Q(patient__full_name__icontains=q)
            | Q(lab_name__icontains=q)
            | Q(prosthesis_type__icontains=q)
        )
    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    return render(
        request,
        "dental/lab_orders.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "status_filter": status,
            "q": q,
            "status_choices": DentalLabOrder.Status.choices,
        },
    )


@feature_required("dental.lab_orders", "dental.clinical")
@require_POST
def dental_lab_status_view(request, pk):
    _require_dental_unit(request.user)
    order = get_object_or_404(DentalLabOrder, pk=pk)
    new_status = request.POST.get("status")
    if new_status in dict(DentalLabOrder.Status.choices):
        order.status = new_status
        order.save(update_fields=["status", "updated_at"])
        messages.success(request, f"Lab order updated to {order.get_status_display()}.")
    return redirect(safe_next_url(request, reverse("dental:lab_orders")))
