import json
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
from prescriptions.forms import CrossReferralForm
from prescriptions.models import CrossReferral, MedicinePrescription, MedicinePrescriptionItem
from prescriptions.views import get_rx_catalog_payload
from .forms import (
    DentalAttachmentEditForm,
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
    DentalAttachment,
    DentalConsultation,
    DentalLabOrder,
    DentalTreatmentPlan,
    DentalTreatmentSitting,
    ToothChartEntry,
)


def _require_dental_unit(user):
    if not user.can_access_unit(BillingUnit.Code.DENTAL):
        raise PermissionDenied("You do not have access to the Dental Hospital unit.")


@feature_required("dental.queue", "dental.clinical")
def dental_queue_view(request):
    _require_dental_unit(request.user)
    today = timezone.localdate()
    if "date" in request.GET:
        raw_date = (request.GET.get("date") or "").strip()
        date_obj = parse_iso_date(raw_date)
        date_str = date_obj.isoformat() if date_obj else ""
    else:
        date_obj = today
        date_str = today.isoformat()
    q = (request.GET.get("q") or "").strip()

    qs = Appointment.objects.filter(
        billing_unit__code=BillingUnit.Code.DENTAL,
    ).select_related("patient", "doctor", "patient__medical_profile").prefetch_related("patient__allergies")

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
        "dental/dental_queue.html",
        {"page_obj": page_obj, "page_size": page_size, "date_filter": date_str, "q": q, **tab_ctx},
    )


@feature_required("dental.clinical")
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

    consultation = DentalConsultation.objects.filter(appointment=apt).first()
    if consultation is None:
        consultation = DentalConsultation(
            appointment=apt,
            patient=patient,
            dentist=request.user if request.user.is_consulting_doctor else apt.doctor,
            chief_complaint=apt.chief_reason or "",
            diagnosis="",
        )

    def _ensure_saved_consultation():
        if not consultation.pk:
            consultation.save()
        return consultation

    consult_form = DentalConsultationForm(instance=consultation)
    tooth_form = ToothChartEntryForm()
    plan_form = DentalTreatmentPlanForm()
    sitting_form = DentalTreatmentSittingForm()
    lab_form = DentalLabOrderForm()
    attach_form = DentalAttachmentForm()
    followup_form = FollowUpPlanForm()
    referral_form = CrossReferralForm(exclude_unit=apt.billing_unit)
    error_modal = ""
    sitting_plan_id = ""

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "complete_visit":
            with transaction.atomic():
                apt.status = Appointment.Status.COMPLETED
                apt.completed_at = timezone.now()
                apt.save(update_fields=["status", "completed_at", "updated_at"])
                log_audit(request, "DENTAL_VISIT_COMPLETED", consultation if consultation.pk else apt, f"Completed dental visit {apt.appointment_no}")
            from notifications.services import trigger_auto_notification
            trigger_auto_notification("APPOINTMENT_COMPLETED", obj=apt, user=request.user)
            messages.success(request, f"Completed Dental visit for {patient.full_name} ({apt.token_number or apt.appointment_no}).")
            return redirect("dental:queue")

        if action == "save_consult":
            consult_form = DentalConsultationForm(request.POST, instance=consultation)
            if consult_form.is_valid():
                marked_complete = request.POST.get("mark_completed") == "1"
                with transaction.atomic():
                    consultation = consult_form.save()
                    if marked_complete:
                        apt.status = Appointment.Status.COMPLETED
                        apt.completed_at = timezone.now()
                        apt.save(update_fields=["status", "completed_at", "updated_at"])
                    log_audit(request, "DENTAL_CONSULT_SAVED", consultation, f"Saved dental EMR for {patient.uhid}")
                if marked_complete:
                    from notifications.services import trigger_auto_notification
                    trigger_auto_notification("APPOINTMENT_COMPLETED", obj=apt, user=request.user)
                messages.success(request, "Dental consultation saved.")
                return redirect("dental:consult", appointment_id=apt.pk)
            error_modal = "dentalConsultModal"

        elif action == "save_tooth":
            tooth_form = ToothChartEntryForm(request.POST)
            if tooth_form.is_valid():
                tooth_no = tooth_form.cleaned_data["tooth_number"].strip()
                with transaction.atomic():
                    saved_consult = _ensure_saved_consultation()
                    te, _ = ToothChartEntry.objects.update_or_create(
                        patient=patient,
                        consultation=saved_consult,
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
            error_modal = "toothEntryModal"

        elif action == "add_plan":
            plan_form = DentalTreatmentPlanForm(request.POST)
            if plan_form.is_valid():
                with transaction.atomic():
                    saved_consult = _ensure_saved_consultation()
                    tp = plan_form.save(commit=False)
                    tp.patient = patient
                    tp.consultation = saved_consult
                    if tp.service_item and tp.estimated_cost is None:
                        tp.estimated_cost = tp.service_item.default_price
                    if tp.service_item and not tp.procedure_name:
                        tp.procedure_name = tp.service_item.name
                    tp.save()

                    est_fee = tp.estimated_cost if (tp.estimated_cost is not None and tp.estimated_cost > Decimal("0.00")) else (
                        tp.service_item.default_price if (tp.service_item and tp.estimated_cost is None) else Decimal("0.00")
                    )
                    if plan_form.cleaned_data.get("push_to_billing") and (tp.service_item or est_fee > Decimal("0.00")):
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
                            unit_price=est_fee,
                            tax_percent=tp.service_item.tax_percent if tp.service_item else Decimal("0.00"),
                            ordered_by=request.user,
                        )
                        messages.success(request, f"Treatment '{tp.procedure_name}' (₹{est_fee}) added & sent to Dental Billing.")
                    else:
                        messages.success(request, f"Treatment plan '{tp.procedure_name}' added.")
                return redirect("dental:consult", appointment_id=apt.pk)
            error_modal = "dentalPlanModal"

        elif action == "add_sitting":
            sitting_plan_id = (request.POST.get("plan_id") or "").strip()
            plan_obj = get_object_or_404(DentalTreatmentPlan, pk=sitting_plan_id, patient=patient)
            sitting_form = DentalTreatmentSittingForm(request.POST)
            if sitting_form.is_valid():
                with transaction.atomic():
                    sit = sitting_form.save(commit=False)
                    sit.treatment_plan = plan_obj
                    sit.performed_by = request.user
                    sit.save()
                messages.success(request, f"Sitting #{sit.sitting_number} logged for {plan_obj.procedure_name}.")
                return redirect("dental:consult", appointment_id=apt.pk)
            error_modal = "dentalSittingModal"

        elif action == "add_lab":
            lab_form = DentalLabOrderForm(request.POST)
            if lab_form.is_valid():
                with transaction.atomic():
                    saved_consult = _ensure_saved_consultation()
                    lo = lab_form.save(commit=False)
                    lo.patient = patient
                    lo.consultation = saved_consult
                    lo.save()
                messages.success(request, f"Dental lab order ({lo.prosthesis_type}) created.")
                return redirect("dental:consult", appointment_id=apt.pk)
            error_modal = "dentalLabModal"

        elif action == "add_attachment":
            attach_form = DentalAttachmentForm(request.POST, request.FILES)
            if attach_form.is_valid():
                with transaction.atomic():
                    saved_consult = _ensure_saved_consultation()
                    att = attach_form.save(commit=False)
                    att.patient = patient
                    att.consultation = saved_consult
                    att.uploaded_by = request.user
                    att.save()
                messages.success(request, f"Uploaded '{att.title}'.")
                return redirect("dental:consult", appointment_id=apt.pk)
            error_modal = "dentalScanModal"

        elif action == "add_med_rx":
            names = request.POST.getlist("med_name")
            dosages = request.POST.getlist("med_dosage")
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
                    for n, d, f, du, ins in valid:
                        MedicinePrescriptionItem.objects.create(
                            prescription=rx,
                            medicine_name=n[:180],
                            dosage=d[:80],
                            site_or_eye="Oral / Dental",
                            frequency=(f or "1-0-1")[:80],
                            duration=(du or "5 Days")[:60],
                            instructions=ins[:200],
                        )
                from notifications.services import trigger_auto_notification
                trigger_auto_notification("MEDICINE_RX", obj=rx, user=request.user)
                if skipped_dups:
                    messages.warning(request, f"Prescription {rx.rx_number} issued ({skipped_dups} duplicate medicine row skipped).")
                else:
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
            error_modal = "dentalFollowupModal"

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
            error_modal = "dentalReferralModal"

    # Latest condition per tooth for visual odontogram coloring & quick prefill
    tooth_status_map = {}
    for entry in patient.tooth_entries.select_related("updated_by", "consultation").order_by("-updated_at", "-id"):
        if entry.tooth_number not in tooth_status_map:
            tooth_status_map[entry.tooth_number] = entry
    tooth_entries_list = list(tooth_status_map.values())

    previous_consults = (
        patient.dental_consultations.exclude(appointment=apt)
        .select_related("dentist", "appointment")
        .order_by("-created_at")[:5]
    )

    if request.user.has_feature("billing.services"):
        attach_quick_add(
            plan_form.fields["service_item"],
            f"{reverse('billing:service_create')}?inline=1&unit={apt.billing_unit_id}",
            "Add New Dental Service",
            size="md",
        )
    if request.user.has_feature("admin.billing_units"):
        attach_quick_add(
            referral_form.fields["to_unit"],
            f"{reverse('core:billing_unit_create')}?inline=1&clinical=1",
            "Add New Billing Unit",
            size="lg",
        )

    dental_services_json = json.dumps(
        {
            str(s.pk): {"name": s.name, "price": str(s.default_price)}
            for s in ServiceItem.objects.filter(is_active=True, billing_unit=apt.billing_unit)
        }
    )
    visit_billing_ctx = get_visit_billing_context(patient, apt.billing_unit, request.user)
    rx_meds, rx_groups = get_rx_catalog_payload(apt.billing_unit)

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
            "dental_services_json": dental_services_json,
            "rx_medicines_json": json.dumps(rx_meds),
            "rx_groups": rx_groups,
            "rx_groups_json": json.dumps(rx_groups),
            "error_modal": error_modal,
            "sitting_plan_id": sitting_plan_id,
            **visit_billing_ctx,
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
    if request.user.has_feature("billing.services"):
        attach_quick_add(
            form.fields["service_item"],
            f"{reverse('billing:service_create')}?inline=1&unit={apt.billing_unit_id}",
            "Add New Dental Service",
            size="md",
        )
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
            updated_plan.sync_sitting_progress(allow_rollback=True)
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


def _default_dental_next(patient, consultation=None):
    if consultation and consultation.appointment_id:
        return reverse("dental:consult", args=[consultation.appointment_id])
    return f"{reverse('patients:patient_detail', args=[patient.pk])}?tab=tab-dental"


@feature_required("dental.clinical")
@transaction.atomic
def dental_tooth_edit_view(request, pk):
    _require_dental_unit(request.user)
    entry = get_object_or_404(
        ToothChartEntry.objects.select_related("patient", "consultation", "consultation__appointment"),
        pk=pk,
    )
    next_url = safe_next_url(request, _default_dental_next(entry.patient, entry.consultation))
    form = ToothChartEntryForm(request.POST or None, instance=entry)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save(commit=False)
            updated.tooth_number = (updated.tooth_number or "").strip()
            updated.updated_by = request.user
            updated.save()
            log_audit(
                request,
                "TOOTH_ENTRY_UPDATED",
                updated,
                f"Updated Tooth #{updated.tooth_number} ({updated.get_condition_display()}) for {entry.patient.uhid}",
            )
            messages.success(request, f"Tooth #{updated.tooth_number} updated.")
            return modal_or_redirect(request, next_url)
        status_code = 422
    return modal_or_page_render(
        request,
        "dental/_child_edit_modal.html",
        "components/_modal_wrapper.html",
        {
            "form": form,
            "modal_title": f"Edit Tooth Condition — #{entry.tooth_number}",
            "modal_subtitle": f"{entry.patient.full_name} ({entry.patient.uhid})",
            "submit_label": "Save Tooth Changes",
            "grid_cols": 1,
            "full_width_fields": (),
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


@feature_required("dental.clinical")
@transaction.atomic
def dental_tooth_delete_view(request, pk):
    _require_dental_unit(request.user)
    entry = get_object_or_404(
        ToothChartEntry.objects.select_related("patient", "consultation", "consultation__appointment"),
        pk=pk,
    )
    next_url = safe_next_url(request, _default_dental_next(entry.patient, entry.consultation))
    if request.method == "POST":
        label = f"Tooth #{entry.tooth_number} ({entry.get_condition_display()})"
        uhid = entry.patient.uhid
        entry.delete()
        log_audit(request, "TOOTH_ENTRY_DELETED", None, f"Deleted {label} for {uhid}")
        messages.success(request, f"Removed {label}.")
        return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "dental/_child_delete_modal.html",
        "components/_modal_wrapper.html",
        {
            "can_delete": True,
            "modal_title": "Remove Tooth Chart Entry",
            "item_title": f"Tooth #{entry.tooth_number} — {entry.get_condition_display()}",
            "item_subtitle": f"{entry.patient.full_name} ({entry.patient.uhid})",
            "delete_warning": "This removes the condition entry from the odontogram chart.",
            "confirm_label": "Yes, Remove Entry",
            "next_url": next_url,
            "cancel_url": next_url,
        },
    )


@feature_required("dental.clinical")
@transaction.atomic
def dental_sitting_edit_view(request, pk):
    _require_dental_unit(request.user)
    sitting = get_object_or_404(
        DentalTreatmentSitting.objects.select_related(
            "treatment_plan", "treatment_plan__patient", "treatment_plan__consultation__appointment"
        ),
        pk=pk,
    )
    plan = sitting.treatment_plan
    next_url = safe_next_url(request, _default_dental_next(plan.patient, plan.consultation))
    form = DentalTreatmentSittingForm(request.POST or None, instance=sitting)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save(commit=False)
            updated.performed_by = updated.performed_by or request.user
            updated.save()
            plan.sync_sitting_progress(allow_rollback=True)
            log_audit(
                request,
                "DENTAL_SITTING_UPDATED",
                updated,
                f"Updated Sitting #{updated.sitting_number} for {plan.procedure_name} ({plan.patient.uhid})",
            )
            messages.success(request, f"Sitting #{updated.sitting_number} updated.")
            return modal_or_redirect(request, next_url)
        status_code = 422
    return modal_or_page_render(
        request,
        "dental/_child_edit_modal.html",
        "components/_modal_wrapper.html",
        {
            "form": form,
            "modal_title": f"Edit Sitting #{sitting.sitting_number} — {plan.procedure_name}",
            "modal_subtitle": f"{plan.patient.full_name} ({plan.patient.uhid})",
            "submit_label": "Save Sitting Changes",
            "grid_cols": 2,
            "full_width_fields": ("stage_notes", "is_completed"),
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


@feature_required("dental.clinical")
@transaction.atomic
def dental_sitting_delete_view(request, pk):
    _require_dental_unit(request.user)
    sitting = get_object_or_404(
        DentalTreatmentSitting.objects.select_related(
            "treatment_plan", "treatment_plan__patient", "treatment_plan__consultation__appointment"
        ),
        pk=pk,
    )
    plan = sitting.treatment_plan
    next_url = safe_next_url(request, _default_dental_next(plan.patient, plan.consultation))
    if request.method == "POST":
        sit_no = sitting.sitting_number
        proc = plan.procedure_name
        uhid = plan.patient.uhid
        sitting.delete()
        plan.sync_sitting_progress(allow_rollback=True)
        log_audit(request, "DENTAL_SITTING_DELETED", plan, f"Deleted Sitting #{sit_no} on '{proc}' for {uhid}")
        messages.success(request, f"Deleted Sitting #{sit_no} from '{proc}'.")
        return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "dental/_child_delete_modal.html",
        "components/_modal_wrapper.html",
        {
            "can_delete": True,
            "modal_title": "Delete Treatment Sitting",
            "item_title": f"Sitting #{sitting.sitting_number} — {plan.procedure_name}",
            "item_subtitle": f"{plan.patient.full_name} ({plan.patient.uhid}) • {sitting.sitting_date}",
            "delete_warning": "Deleting this sitting will automatically recalculate the treatment plan's completed sitting progress.",
            "confirm_label": "Yes, Delete Sitting",
            "next_url": next_url,
            "cancel_url": next_url,
        },
    )


@feature_required("dental.lab_orders", "dental.clinical")
@transaction.atomic
def dental_lab_edit_view(request, pk):
    _require_dental_unit(request.user)
    order = get_object_or_404(
        DentalLabOrder.objects.select_related("patient", "consultation", "consultation__appointment"),
        pk=pk,
    )
    next_url = safe_next_url(request, reverse("dental:lab_orders"))
    form = DentalLabOrderForm(request.POST or None, instance=order)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save()
            log_audit(
                request,
                "DENTAL_LAB_ORDER_UPDATED",
                updated,
                f"Updated lab order ({updated.prosthesis_type}) for {order.patient.uhid}",
            )
            messages.success(request, f"Lab order '{updated.prosthesis_type}' updated.")
            return modal_or_redirect(request, next_url)
        status_code = 422
    return modal_or_page_render(
        request,
        "dental/_child_edit_modal.html",
        "components/_modal_wrapper.html",
        {
            "form": form,
            "modal_title": f"Edit Dental Lab Order — {order.prosthesis_type}",
            "modal_subtitle": f"{order.patient.full_name} ({order.patient.uhid}) • Teeth #{order.tooth_numbers}",
            "submit_label": "Save Lab Order",
            "grid_cols": 2,
            "full_width_fields": ("notes",),
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


@feature_required("dental.lab_orders", "dental.clinical")
@transaction.atomic
def dental_lab_delete_view(request, pk):
    _require_dental_unit(request.user)
    order = get_object_or_404(
        DentalLabOrder.objects.select_related("patient", "consultation", "consultation__appointment"),
        pk=pk,
    )
    next_url = safe_next_url(request, reverse("dental:lab_orders"))
    can_delete = order.status != DentalLabOrder.Status.DELIVERED
    block_reason = (
        "Delivered / cemented dental lab orders cannot be deleted to preserve permanent prosthesis delivery history. "
        "Edit the notes or status instead if a correction is needed."
    )
    if request.method == "POST":
        if not can_delete:
            if is_modal_request(request):
                return modal_or_page_render(
                    request,
                    "dental/_child_delete_modal.html",
                    "components/_modal_wrapper.html",
                    {
                        "can_delete": False,
                        "blocked_title": "Cannot Delete Delivered Lab Order",
                        "item_title": f"{order.prosthesis_type} (#{order.tooth_numbers})",
                        "item_subtitle": f"{order.patient.full_name} ({order.patient.uhid}) • Lab: {order.lab_name}",
                        "block_reason": block_reason,
                        "next_url": next_url,
                        "cancel_url": next_url,
                    },
                    status=422,
                )
            messages.error(request, block_reason)
            return redirect(next_url)

        desc = f"{order.prosthesis_type} (#{order.tooth_numbers})"
        uhid = order.patient.uhid
        order.delete()
        log_audit(request, "DENTAL_LAB_ORDER_DELETED", None, f"Deleted dental lab order '{desc}' for {uhid}")
        messages.success(request, f"Deleted dental lab order '{desc}'.")
        return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "dental/_child_delete_modal.html",
        "components/_modal_wrapper.html",
        {
            "can_delete": can_delete,
            "modal_title": "Delete Dental Lab Order",
            "blocked_title": "Cannot Delete Delivered Lab Order",
            "item_title": f"{order.prosthesis_type} (#{order.tooth_numbers})",
            "item_subtitle": f"{order.patient.full_name} ({order.patient.uhid}) • Lab: {order.lab_name} • {order.get_status_display()}",
            "delete_warning": "This permanently removes the un-delivered lab order record.",
            "block_reason": block_reason,
            "confirm_label": "Yes, Delete Lab Order",
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=200 if can_delete else 422,
    )


@feature_required("dental.clinical")
@transaction.atomic
def dental_attachment_edit_view(request, pk):
    _require_dental_unit(request.user)
    att = get_object_or_404(
        DentalAttachment.objects.select_related("patient", "consultation", "consultation__appointment"),
        pk=pk,
    )
    next_url = safe_next_url(request, _default_dental_next(att.patient, att.consultation))
    form = DentalAttachmentEditForm(request.POST or None, instance=att)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save()
            log_audit(
                request,
                "DENTAL_ATTACHMENT_UPDATED",
                updated,
                f"Updated dental scan metadata '{updated.title}' for {att.patient.uhid}",
            )
            messages.success(request, f"Scan details updated for '{updated.title}'.")
            return modal_or_redirect(request, next_url)
        status_code = 422
    return modal_or_page_render(
        request,
        "dental/_child_edit_modal.html",
        "components/_modal_wrapper.html",
        {
            "form": form,
            "modal_title": "Edit Scan / Attachment Details",
            "modal_subtitle": f"{att.patient.full_name} ({att.patient.uhid})",
            "submit_label": "Save Scan Details",
            "grid_cols": 1,
            "full_width_fields": (),
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


@feature_required("dental.clinical")
@transaction.atomic
def dental_attachment_delete_view(request, pk):
    _require_dental_unit(request.user)
    att = get_object_or_404(
        DentalAttachment.objects.select_related("patient", "consultation", "consultation__appointment"),
        pk=pk,
    )
    next_url = safe_next_url(request, _default_dental_next(att.patient, att.consultation))
    if request.method == "POST":
        title = att.title
        uhid = att.patient.uhid
        stored_name = att.file.name if att.file else ""
        storage = att.file.storage if att.file else None
        att.delete()
        if storage and stored_name:
            transaction.on_commit(lambda s=storage, fn=stored_name: s.delete(fn))
        log_audit(request, "DENTAL_ATTACHMENT_DELETED", None, f"Deleted dental scan '{title}' for {uhid}")
        messages.success(request, f"Removed dental scan '{title}'.")
        return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "dental/_child_delete_modal.html",
        "components/_modal_wrapper.html",
        {
            "can_delete": True,
            "modal_title": "Delete X-Ray / Scan Attachment",
            "item_title": f"{att.get_attachment_type_display()}: {att.title}",
            "item_subtitle": f"{att.patient.full_name} ({att.patient.uhid})",
            "delete_warning": "This permanently deletes the scan record and uploaded image/PDF file.",
            "confirm_label": "Yes, Delete Scan",
            "next_url": next_url,
            "cancel_url": next_url,
        },
    )
