from decimal import Decimal
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Max, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.mixins import feature_required
from appointments.models import Appointment, FollowUpPlan
from billing.models import BillableOrder, Invoice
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
from dental.forms import DentalTreatmentSittingForm
from dental.models import DentalLabOrder, DentalTreatmentPlan
from ophthalmology.models import EyeSurgeryRecord
from .forms import (
    PatientAllergyEditForm,
    PatientAllergyForm,
    PatientMedicalProfileForm,
    PatientRegistrationForm,
)
from .models import Patient, PatientAllergy, PatientMedicalHistoryLog, PatientMedicalProfile

ALLOWED_PATIENT_TABS = {
    "tab-medical",
    "tab-appointments",
    "tab-dental",
    "tab-eye",
    "tab-rx",
    "tab-billing",
}


@feature_required("patients.view")
def patient_list_view(request):
    qs = Patient.objects.select_related("medical_profile").prefetch_related("allergies").annotate(
        visit_count=Count("appointments", distinct=True)
    )
    q = (request.GET.get("q") or "").strip()
    gender = (request.GET.get("gender") or "ALL").strip()
    blood = (request.GET.get("blood_group") or "ALL").strip()
    alerts_only = request.GET.get("alerts_only") == "1"

    if q:
        qs = filter_by_search_tokens(qs, q, ("uhid", "full_name", "phone", "alt_phone", "city"))
    if gender and gender != "ALL":
        qs = qs.filter(gender=gender)
    if blood and blood != "ALL":
        qs = qs.filter(blood_group=blood)
    if alerts_only:
        qs = qs.filter(
            Q(allergies__is_active=True)
            | Q(medical_profile__on_blood_thinners=True)
            | Q(medical_profile__has_diabetes=True)
            | Q(medical_profile__has_cardiac_history=True)
            | Q(medical_profile__has_bleeding_disorder=True)
        ).distinct()

    allowed_sorts = {"uhid", "-uhid", "full_name", "-full_name", "created_at", "-created_at"}
    sort = request.GET.get("sort", "-created_at")
    qs = qs.order_by(sort if sort in allowed_sorts else "-created_at")

    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    page_phones = [p.phone for p in page_obj.object_list if p.phone]
    shared_counts = {}
    if page_phones:
        shared_counts = {
            row["phone"]: row["cnt"]
            for row in Patient.objects.filter(phone__in=page_phones).values("phone").annotate(cnt=Count("id"))
        }
    for p in page_obj.object_list:
        p.shared_phone_count = shared_counts.get(p.phone, 1) if p.phone else 1
    return render(
        request,
        "patients/patient_list.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "q": q,
            "gender_filter": gender,
            "blood_filter": blood,
            "alerts_only": alerts_only,
            "gender_choices": Patient.Gender.choices,
            "blood_choices": ["A+", "A-", "B+", "B-", "O+", "O-", "AB+", "AB-"],
        },
    )


@feature_required("patients.manage")
def patient_create_view(request):
    is_inline = (request.GET.get("inline") == "1") or (request.POST.get("inline") == "1")
    initial = {}
    if request.method == "GET":
        if request.GET.get("name"):
            initial["full_name"] = request.GET.get("name").strip()[:150]
        if request.GET.get("phone"):
            initial["phone"] = request.GET.get("phone").strip()[:20]

    form = PatientRegistrationForm(request.POST or None, initial=initial)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            patient = form.save(commit=False)
            patient.created_by = request.user
            patient.save()
            log_audit(request, "PATIENT_REGISTERED", patient, f"Registered {patient.uhid} — {patient.full_name}")
            from notifications.services import trigger_auto_notification
            trigger_auto_notification("PATIENT_REGISTER", obj=patient, user=request.user)
            if is_inline:
                return JsonResponse(
                    {
                        "ok": True,
                        "inline": True,
                        "patient": {
                            "id": patient.pk,
                            "name": patient.full_name,
                            "uhid": patient.uhid,
                            "phone": patient.phone,
                            "label": f"{patient.full_name} ({patient.uhid})",
                            "option_label": str(patient),
                        },
                    }
                )
            messages.success(request, f"Patient registered with UHID {patient.uhid}.")
            return modal_or_redirect(request, reverse("patients:patient_detail", args=[patient.pk]))
        status_code = 422
    return modal_or_page_render(
        request,
        "patients/_patient_modal.html",
        "patients/patient_form.html",
        {
            "form": form,
            "is_create": True,
            "is_inline": is_inline,
            "cancel_url": reverse("patients:patient_list"),
        },
        status=status_code,
    )


@feature_required("patients.view")
def patient_info_view(request, pk):
    """Display complete customer / registration demographics in a clean detail popup or page."""
    patient = get_object_or_404(
        Patient.objects.select_related("family_head", "created_by", "medical_profile"),
        pk=pk,
    )
    family_members = list(patient.family_members.order_by("full_name"))
    shared_phone_patients = []
    if patient.phone:
        shared_phone_patients = list(
            Patient.objects.filter(Q(phone=patient.phone) | Q(alt_phone=patient.phone))
            .exclude(pk=patient.pk)
            .order_by("full_name")[:15]
        )
    next_url = safe_next_url(request, reverse("patients:patient_detail", args=[patient.pk]))
    return modal_or_page_render(
        request,
        "patients/_patient_info_modal.html",
        "patients/patient_info_page.html",
        {
            "patient": patient,
            "family_members": family_members,
            "shared_phone_patients": shared_phone_patients,
            "next_url": next_url,
            "cancel_url": next_url,
        },
    )


@feature_required("patients.manage")
def patient_edit_view(request, pk):
    patient = get_object_or_404(Patient, pk=pk)
    form = PatientRegistrationForm(request.POST or None, instance=patient)
    default_next = reverse("patients:patient_detail", args=[patient.pk])
    next_url = safe_next_url(request, default_next)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save()
            log_audit(request, "PATIENT_UPDATED", updated, f"Updated demographics for {updated.uhid}")
            messages.success(request, f"Updated patient {updated.uhid}.")
            return modal_or_redirect(request, safe_next_url(request, reverse("patients:patient_detail", args=[updated.pk])))
        status_code = 422
    return modal_or_page_render(
        request,
        "patients/_patient_modal.html",
        "patients/patient_form.html",
        {
            "form": form,
            "patient": patient,
            "is_create": False,
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


def _patient_linked_refs(patient):
    """Collect human-readable clinical, financial, or dependent blockers before allowing UHID deletion."""
    refs = []
    profile = getattr(patient, "medical_profile", None)
    if profile and (
        profile.safety_flags
        or (profile.other_conditions or "").strip()
        or (profile.current_medications or "").strip()
        or (profile.habits or "").strip()
        or (profile.past_dental_history or "").strip()
        or (profile.past_ocular_history or "").strip()
    ):
        refs.append("Medical History Profile details")

    skip_models = {"PatientMedicalProfile", "PatientMedicalHistoryLog", "NotificationLog"}
    for rel in Patient._meta.related_objects:
        model_cls = rel.related_model
        if model_cls.__name__ in skip_models:
            continue
        cnt = model_cls._base_manager.filter(**{rel.field.name: patient}).count()
        if cnt:
            label = (
                "Household dependents"
                if model_cls is Patient
                else str(model_cls._meta.verbose_name_plural).capitalize()
            )
            refs.append(f"{label}: {cnt}")
    return refs


@feature_required("patients.manage")
@transaction.atomic
def patient_delete_view(request, pk):
    patient = get_object_or_404(Patient.objects.select_related("medical_profile"), pk=pk)
    list_url = reverse("patients:patient_list")
    detail_url = reverse("patients:patient_detail", args=[patient.pk])
    next_url = safe_next_url(request, list_url)
    linked_refs = _patient_linked_refs(patient)
    can_delete = len(linked_refs) == 0

    if request.method == "POST":
        if not can_delete:
            if is_modal_request(request):
                return modal_or_page_render(
                    request,
                    "patients/_patient_delete_modal.html",
                    "components/_modal_wrapper.html",
                    {
                        "patient": patient,
                        "can_delete": False,
                        "linked_refs": linked_refs,
                        "next_url": detail_url,
                        "cancel_url": detail_url,
                    },
                    status=422,
                )
            messages.error(
                request,
                f"Cannot delete {patient.uhid} because linked records exist ({'; '.join(linked_refs)}).",
            )
            return redirect(detail_url)

        uhid = patient.uhid
        full_name = patient.full_name
        patient.delete()
        log_audit(request, "PATIENT_DELETED", None, f"Deleted empty patient {uhid} ({full_name})")
        messages.success(request, f"Deleted empty patient record {uhid} ({full_name}).")
        return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "patients/_patient_delete_modal.html",
        "components/_modal_wrapper.html",
        {
            "patient": patient,
            "can_delete": can_delete,
            "linked_refs": linked_refs,
            "next_url": next_url if can_delete else detail_url,
            "cancel_url": detail_url,
        },
        status=200 if can_delete else 422,
    )


def _enrich_appointment_clinical_context(apt, user, can_view_dental, can_view_eye):
    """Attach unit-and-feature-scoped EMR links & applied clinical summary onto an appointment."""
    apt.clinical_diagnosis = ""
    apt.clinical_treatment = ""
    apt.emr_url = ""
    apt.emr_label = ""
    apt.optometry_url = ""

    unit_code = apt.billing_unit.code
    if unit_code == BillingUnit.Code.DENTAL and can_view_dental:
        if user.has_feature("dental.clinical"):
            apt.emr_url = reverse("dental:consult", args=[apt.pk])
            apt.emr_label = "Dental EMR"
        dc = getattr(apt, "dental_consultation", None)
        if dc:
            apt.clinical_diagnosis = dc.diagnosis
            apt.clinical_treatment = dc.treatment_notes or dc.post_op_instructions
    elif unit_code == BillingUnit.Code.EYE and can_view_eye:
        if user.has_any_feature("eye.optometry", "eye.exam"):
            apt.optometry_url = reverse("ophthalmology:optometry", args=[apt.pk])
        if user.has_feature("eye.exam"):
            apt.emr_url = reverse("ophthalmology:exam", args=[apt.pk])
            apt.emr_label = "Eye Exam"
        ee = getattr(apt, "eye_exam", None)
        ow = getattr(apt, "optometry_workup", None)
        if ee:
            apt.clinical_diagnosis = ee.diagnosis
            apt.clinical_treatment = ee.advice_plan
        elif ow:
            va_parts = []
            if ow.od_bcva or ow.od_ucva:
                va_parts.append(f"OD VA: {ow.od_bcva or ow.od_ucva}")
            if ow.os_bcva or ow.os_ucva:
                va_parts.append(f"OS VA: {ow.os_bcva or ow.os_ucva}")
            if ow.od_iop is not None or ow.os_iop is not None:
                va_parts.append(f"IOP: {ow.od_iop or '—'}/{ow.os_iop or '—'}")
            apt.clinical_treatment = " • ".join(va_parts)


@feature_required("patients.view")
def patient_detail_view(request, pk):
    """Feature-and-unit-filtered 360-degree longitudinal patient history timeline."""
    patient = get_object_or_404(
        Patient.objects.select_related("medical_profile", "family_head", "created_by"),
        pk=pk,
    )
    profile, _ = PatientMedicalProfile.objects.get_or_create(patient=patient)
    user = request.user
    accessible_units = user.accessible_billing_units()
    today = timezone.localdate()

    requested_tab = (request.GET.get("tab") or "tab-medical").strip()
    active_tab = requested_tab if requested_tab in ALLOWED_PATIENT_TABS else "tab-medical"

    family_members = patient.family_members.order_by("full_name")
    shared_phone_patients = []
    if patient.phone:
        shared_phone_patients = list(
            Patient.objects.filter(Q(phone=patient.phone) | Q(alt_phone=patient.phone))
            .exclude(pk=patient.pk)
            .order_by("full_name")[:15]
        )

    appointments = list(
        patient.appointments.filter(billing_unit__in=accessible_units)
        .select_related("billing_unit", "doctor", "dental_consultation", "optometry_workup", "eye_exam")
        .order_by("-appointment_date", "-slot_time", "-created_at")
    )
    followups = list(
        patient.followup_plans.filter(billing_unit__in=accessible_units)
        .select_related("billing_unit", "doctor")
        .order_by("recommended_date")
    )
    history_logs = patient.medical_history_logs.select_related("changed_by").all()[:20]

    can_access_dental_unit = user.can_access_unit(BillingUnit.Code.DENTAL)
    can_view_dental_clinics = user.has_any_feature("dental.queue", "dental.clinical") and can_access_dental_unit
    can_view_dental_labs = user.has_any_feature("dental.queue", "dental.clinical", "dental.lab_orders") and can_access_dental_unit

    can_access_eye_unit = user.can_access_unit(BillingUnit.Code.EYE)
    can_view_eye_clinics = (
        user.has_any_feature("eye.queue", "eye.optometry", "eye.exam", "eye.surgery") and can_access_eye_unit
    )

    for apt in appointments:
        _enrich_appointment_clinical_context(apt, user, can_view_dental_clinics, can_view_eye_clinics)

    # Identify Last Visit & Today/Next Upcoming Visit cleanly
    last_visit = next(
        (
            a
            for a in appointments
            if a.status not in Appointment.INACTIVE_SLOT_STATUSES
            and (
                a.appointment_date < today
                or a.status
                in {
                    Appointment.Status.COMPLETED,
                    Appointment.Status.IN_CONSULT,
                    Appointment.Status.PROCEDURE,
                    Appointment.Status.BILLING_PENDING,
                    Appointment.Status.OPTOMETRY,
                    Appointment.Status.CALLED,
                    Appointment.Status.CHECKED_IN,
                }
            )
        ),
        None,
    )
    today_or_next_visit = next(
        (
            a
            for a in reversed(appointments)
            if a.appointment_date >= today
            and a.status not in (Appointment.INACTIVE_SLOT_STATUSES | {Appointment.Status.COMPLETED})
        ),
        None,
    )

    # Dynamic feature + unit scoped clinical datasets
    dental_consultations = dental_plans = dental_labs = dental_attachments = tooth_latest = None
    if can_view_dental_clinics:
        dental_consultations = list(patient.dental_consultations.select_related("dentist", "appointment").all())
        dental_plans = list(
            patient.dental_treatment_plans.select_related("service_item", "consultation")
            .prefetch_related("sittings__performed_by")
            .all()
        )
        for tp in dental_plans:
            total = tp.total_sittings or 0
            tp.progress_pct = min(100, int((tp.completed_sittings * 100) / total)) if total > 0 else 0
            tp.next_sitting_no = (tp.sittings.count() or 0) + 1
        dental_attachments = list(patient.dental_attachments.select_related("uploaded_by").all())
        latest_map = {}
        for entry in patient.tooth_entries.order_by("-updated_at", "-id"):
            if entry.tooth_number not in latest_map:
                latest_map[entry.tooth_number] = entry
        tooth_latest = list(latest_map.values())

    if can_view_dental_labs:
        dental_labs = list(patient.dental_lab_orders.all())

    eye_optometry = eye_exams = eye_diagnostics = eye_surgeries = None
    if can_view_eye_clinics:
        eye_optometry = list(patient.optometry_workups.select_related("recorded_by", "appointment").all())
        eye_exams = list(patient.eye_exams.select_related("ophthalmologist", "appointment").all())
        eye_diagnostics = list(patient.eye_diagnostics.select_related("uploaded_by").all())
        eye_surgeries = list(patient.eye_surgeries.select_related("surgeon", "service_item").all())

    medicine_rxs = None
    if user.has_any_feature("dental.clinical", "eye.exam", "sharing.medical_rx"):
        medicine_rxs = list(
            patient.medicine_prescriptions.select_related("source_unit", "prescribed_by", "dispensed_by")
            .prefetch_related("items")
            .all()
        )

    optical_rxs = None
    if user.has_any_feature("eye.optometry", "eye.exam", "sharing.optical_rx"):
        optical_rxs = list(patient.optical_prescriptions.select_related("prescribed_by", "handled_by").all())

    cross_referrals = None
    if user.has_any_feature("sharing.referrals", "appointments.view", "appointments.book", "dental.clinical", "eye.exam"):
        cross_referrals = list(
            patient.cross_referrals.filter(Q(from_unit__in=accessible_units) | Q(to_unit__in=accessible_units))
            .select_related("from_unit", "to_unit", "referred_by", "booked_appointment")
        )

    can_open_invoice_modal = user.has_any_feature(
        "billing.create_invoice",
        "billing.orders",
        "dental.clinical",
        "eye.optometry",
        "eye.exam",
        "eye.surgery",
    )
    invoices = None
    pending_orders = None
    billing_summary = None
    if user.has_any_feature("billing.invoices", "billing.create_invoice"):
        invoices = list(
            patient.invoices.filter(billing_unit__in=accessible_units)
            .select_related("billing_unit", "doctor")
            .prefetch_related("payments")
        )
        for inv in invoices:
            inv.can_edit_now = inv.can_user_edit(user)
    if user.has_any_feature("billing.orders", "billing.create_invoice", "billing.invoices") or can_open_invoice_modal:
        pending_orders = list(
            patient.billable_orders.filter(billing_unit__in=accessible_units, status=BillableOrder.Status.PENDING)
            .select_related("billing_unit", "service_item", "ordered_by", "appointment")
        )

    if invoices is not None or pending_orders is not None:
        valid_invoices = [inv for inv in (invoices or []) if inv.status != Invoice.Status.CANCELLED]
        total_billed = sum((inv.net_total for inv in valid_invoices), Decimal("0.00"))
        total_paid = sum((inv.paid_amount for inv in valid_invoices), Decimal("0.00"))
        total_due = sum((inv.due_amount for inv in valid_invoices), Decimal("0.00"))
        pending_total = sum((o.estimated_total for o in (pending_orders or [])), Decimal("0.00"))
        due_invoices = [inv for inv in valid_invoices if inv.due_amount > Decimal("0.00")]
        pending_unit_groups = {}
        for ord_obj in (pending_orders or []):
            grp = pending_unit_groups.setdefault(
                ord_obj.billing_unit_id,
                {"unit": ord_obj.billing_unit, "ids": [], "total": Decimal("0.00")},
            )
            grp["ids"].append(str(ord_obj.pk))
            grp["total"] += ord_obj.estimated_total
        bulk_bill_unit_links = [
            {
                "unit": grp["unit"],
                "count": len(grp["ids"]),
                "total": grp["total"].quantize(Decimal("0.01")),
                "query": "&".join(f"orders={oid}" for oid in grp["ids"]),
            }
            for grp in pending_unit_groups.values()
            if len(grp["ids"]) > 1
        ]
        billing_summary = {
            "invoice_count": len(valid_invoices),
            "total_billed": total_billed,
            "total_paid": total_paid,
            "total_due": total_due,
            "pending_orders_count": len(pending_orders or []),
            "pending_orders_total": pending_total,
            "combined_outstanding": (total_due + pending_total).quantize(Decimal("0.01")),
            "first_due_invoice": due_invoices[0] if due_invoices else None,
            "bulk_bill_unit_links": bulk_bill_unit_links,
        }

    active_dental_plans = [tp for tp in (dental_plans or []) if tp.status in ("PLANNED", "IN_PROGRESS")]
    active_dental_labs = [lo for lo in (dental_labs or []) if lo.status in ("PENDING", "SENT_TO_LAB", "TRIAL_READY")]
    active_eye_surgeries = [sr for sr in (eye_surgeries or []) if sr.status in ("PLANNED", "SCHEDULED")]
    pending_followups = [fu for fu in followups if fu.status == FollowUpPlan.Status.PENDING]
    pending_referrals = [cr for cr in (cross_referrals or []) if cr.status == "PENDING"]
    active_care_count = (
        len(active_dental_plans) + len(active_dental_labs) + len(active_eye_surgeries) + len(pending_referrals)
    )

    dental_visits_count = sum(1 for a in appointments if a.billing_unit.code == BillingUnit.Code.DENTAL)
    eye_visits_count = sum(1 for a in appointments if a.billing_unit.code == BillingUnit.Code.EYE)

    profile_form = PatientMedicalProfileForm(instance=profile)
    allergy_form = PatientAllergyForm()

    return render(
        request,
        "patients/patient_detail.html",
        {
            "patient": patient,
            "profile": profile,
            "profile_form": profile_form,
            "allergy_form": allergy_form,
            "active_tab": active_tab,
            "family_members": family_members,
            "shared_phone_patients": shared_phone_patients,
            "appointments": appointments,
            "recent_appointments": appointments[:6],
            "last_visit": last_visit,
            "today_or_next_visit": today_or_next_visit,
            "dental_visits_count": dental_visits_count,
            "eye_visits_count": eye_visits_count,
            "followups": followups,
            "pending_followups": pending_followups,
            "followup_status_choices": FollowUpPlan.Status.choices,
            "history_logs": history_logs,
            "dental_consultations": dental_consultations,
            "dental_plans": dental_plans,
            "active_dental_plans": active_dental_plans,
            "dental_plan_status_choices": DentalTreatmentPlan.Status.choices,
            "dental_labs": dental_labs,
            "active_dental_labs": active_dental_labs,
            "dental_lab_status_choices": DentalLabOrder.Status.choices,
            "dental_attachments": dental_attachments,
            "tooth_latest": tooth_latest,
            "eye_optometry": eye_optometry,
            "eye_exams": eye_exams,
            "eye_diagnostics": eye_diagnostics,
            "eye_surgeries": eye_surgeries,
            "active_eye_surgeries": active_eye_surgeries,
            "eye_surgery_status_choices": EyeSurgeryRecord.Status.choices,
            "medicine_rxs": medicine_rxs,
            "optical_rxs": optical_rxs,
            "cross_referrals": cross_referrals,
            "pending_referrals": pending_referrals,
            "invoices": invoices,
            "pending_orders": pending_orders,
            "billing_summary": billing_summary,
            "can_open_invoice_modal": can_open_invoice_modal,
            "next_billing_tab_url": f"{reverse('patients:patient_detail', args=[patient.pk])}?tab=tab-billing",
            "active_care_count": active_care_count,
        },
    )


@feature_required("patients.medical_history")
def medical_profile_edit_view(request, pk):
    patient = get_object_or_404(Patient, pk=pk)
    profile, _ = PatientMedicalProfile.objects.get_or_create(patient=patient)
    form = PatientMedicalProfileForm(request.POST or None, instance=profile)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save(commit=False)
            updated.updated_by = request.user
            updated.save()
            flags = ", ".join(updated.safety_flags) or "No systemic risk flags"
            PatientMedicalHistoryLog.objects.create(
                patient=patient,
                changed_by=request.user,
                section="MEDICAL_PROFILE",
                summary=f"Updated medical history ({flags})",
                snapshot=updated.snapshot_dict(),
            )
            log_audit(request, "MEDICAL_HISTORY_UPDATED", patient, f"Updated medical history for {patient.uhid}")
            messages.success(request, "Medical profile updated and logged in audit history.")
            return modal_or_redirect(request, reverse("patients:patient_detail", args=[patient.pk]))
        status_code = 422
    return modal_or_page_render(
        request,
        "patients/_medical_profile_modal.html",
        "patients/patient_form.html",
        {
            "form": form,
            "patient": patient,
            "cancel_url": reverse("patients:patient_detail", args=[patient.pk]),
        },
        status=status_code,
    )


@feature_required("patients.medical_history")
def allergy_add_view(request, pk):
    patient = get_object_or_404(Patient, pk=pk)
    form = PatientAllergyForm(request.POST or None)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            allergy = form.save(commit=False)
            allergy.patient = patient
            allergy.recorded_by = request.user
            allergy.save()
            PatientMedicalHistoryLog.objects.create(
                patient=patient,
                changed_by=request.user,
                section="ALLERGY_ADDED",
                summary=f"Added allergy: {allergy.allergen_name} ({allergy.get_severity_display()})",
                snapshot={"allergen": allergy.allergen_name, "severity": allergy.severity},
            )
            log_audit(request, "ALLERGY_ADDED", allergy, f"Allergy {allergy.allergen_name} added to {patient.uhid}")
            messages.success(request, f"Allergy '{allergy.allergen_name}' added to safety alert banner.")
            return modal_or_redirect(request, reverse("patients:patient_detail", args=[patient.pk]))
        status_code = 422
    return modal_or_page_render(
        request,
        "patients/_allergy_modal.html",
        "patients/patient_form.html",
        {
            "form": form,
            "patient": patient,
            "is_edit": False,
            "next_url": f"{reverse('patients:patient_detail', args=[patient.pk])}?tab=tab-medical",
            "cancel_url": reverse("patients:patient_detail", args=[patient.pk]),
        },
        status=status_code,
    )


@feature_required("patients.medical_history")
@transaction.atomic
def allergy_edit_view(request, pk, allergy_id):
    patient = get_object_or_404(Patient, pk=pk)
    allergy = get_object_or_404(PatientAllergy, pk=allergy_id, patient=patient)
    default_next = f"{reverse('patients:patient_detail', args=[patient.pk])}?tab=tab-medical"
    next_url = safe_next_url(request, default_next)
    form = PatientAllergyEditForm(request.POST or None, instance=allergy)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save()
            PatientMedicalHistoryLog.objects.create(
                patient=patient,
                changed_by=request.user,
                section="ALLERGY_UPDATED",
                summary=f"Updated allergy: {updated.allergen_name} ({updated.get_severity_display()})",
                snapshot={
                    "allergen": updated.allergen_name,
                    "category": updated.category,
                    "severity": updated.severity,
                    "is_active": updated.is_active,
                },
            )
            log_audit(request, "ALLERGY_UPDATED", updated, f"Updated allergy {updated.allergen_name} for {patient.uhid}")
            messages.success(request, f"Updated allergy '{updated.allergen_name}'.")
            return modal_or_redirect(request, next_url)
        status_code = 422
    return modal_or_page_render(
        request,
        "patients/_allergy_modal.html",
        "components/_modal_wrapper.html",
        {
            "form": form,
            "patient": patient,
            "allergy": allergy,
            "is_edit": True,
            "next_url": next_url,
            "cancel_url": next_url,
        },
        status=status_code,
    )


@feature_required("patients.medical_history")
@transaction.atomic
def allergy_delete_view(request, pk, allergy_id):
    patient = get_object_or_404(Patient, pk=pk)
    allergy = get_object_or_404(PatientAllergy, pk=allergy_id, patient=patient)
    default_next = f"{reverse('patients:patient_detail', args=[patient.pk])}?tab=tab-medical"
    next_url = safe_next_url(request, default_next)
    if request.method == "POST":
        name = allergy.allergen_name
        sev = allergy.get_severity_display()
        allergy.delete()
        PatientMedicalHistoryLog.objects.create(
            patient=patient,
            changed_by=request.user,
            section="ALLERGY_DELETED",
            summary=f"Removed allergy: {name} ({sev})",
        )
        log_audit(request, "ALLERGY_DELETED", patient, f"Removed allergy '{name}' from {patient.uhid}")
        messages.success(request, f"Removed allergy '{name}'.")
        return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "patients/_allergy_delete_modal.html",
        "components/_modal_wrapper.html",
        {
            "patient": patient,
            "allergy": allergy,
            "next_url": next_url,
            "cancel_url": next_url,
        },
    )


@feature_required("patients.medical_history")
@require_POST
def allergy_toggle_view(request, pk, allergy_id):
    patient = get_object_or_404(Patient, pk=pk)
    allergy = get_object_or_404(PatientAllergy, pk=allergy_id, patient=patient)
    allergy.is_active = not allergy.is_active
    allergy.save(update_fields=["is_active"])
    state = "Reactivated" if allergy.is_active else "Marked inactive"
    PatientMedicalHistoryLog.objects.create(
        patient=patient,
        changed_by=request.user,
        section="ALLERGY_STATUS",
        summary=f"{state} allergy: {allergy.allergen_name}",
    )
    messages.info(request, f"{state} allergy '{allergy.allergen_name}'.")
    return redirect(safe_next_url(request, reverse("patients:patient_detail", args=[patient.pk])))


@feature_required("dental.clinical")
def dental_sitting_add_view(request, pk, plan_id):
    """Log an individual DentalTreatmentSitting directly from Patient 360° profile."""
    if not request.user.can_access_unit(BillingUnit.Code.DENTAL):
        raise PermissionDenied("You do not have access to the Dental Hospital unit.")
    patient = get_object_or_404(Patient, pk=pk)
    plan = get_object_or_404(DentalTreatmentPlan, pk=plan_id, patient=patient)
    max_num = plan.sittings.aggregate(m=Max("sitting_number"))["m"] or 0
    next_num = max_num + 1
    form = DentalTreatmentSittingForm(
        request.POST or None,
        initial={"sitting_number": next_num, "sitting_date": timezone.localdate(), "is_completed": True},
    )
    status_code = 200
    target_url = safe_next_url(request, f"{reverse('patients:patient_detail', args=[patient.pk])}?tab=tab-dental")
    if request.method == "POST":
        if form.is_valid():
            with transaction.atomic():
                sitting = form.save(commit=False)
                sitting.treatment_plan = plan
                sitting.performed_by = request.user
                sitting.save()
                log_audit(
                    request,
                    "DENTAL_SITTING_LOGGED",
                    sitting,
                    f"Sitting #{sitting.sitting_number} for {plan.procedure_name} ({patient.uhid})",
                )
            messages.success(
                request,
                f"Sitting #{sitting.sitting_number} logged for '{plan.procedure_name}'.",
            )
            return modal_or_redirect(request, target_url)
        status_code = 422
    return modal_or_page_render(
        request,
        "patients/_dental_sitting_modal.html",
        "patients/patient_form.html",
        {
            "form": form,
            "patient": patient,
            "plan": plan,
            "cancel_url": target_url,
        },
        status=status_code,
    )


@feature_required("dental.clinical")
@require_POST
def dental_plan_status_view(request, pk, plan_id):
    """Update multi-sitting dental treatment plan lifecycle status from Patient 360°."""
    if not request.user.can_access_unit(BillingUnit.Code.DENTAL):
        raise PermissionDenied("You do not have access to the Dental Hospital unit.")
    patient = get_object_or_404(Patient, pk=pk)
    plan = get_object_or_404(DentalTreatmentPlan, pk=plan_id, patient=patient)
    new_status = request.POST.get("status")
    if new_status in dict(DentalTreatmentPlan.Status.choices):
        plan.status = new_status
        plan.save(update_fields=["status", "updated_at"])
        log_audit(
            request,
            "DENTAL_PLAN_STATUS_UPDATED",
            plan,
            f"{patient.uhid}: {plan.procedure_name} -> {plan.status}",
        )
        messages.success(request, f"'{plan.procedure_name}' marked {plan.get_status_display()}.")
    return redirect(f"{reverse('patients:patient_detail', args=[patient.pk])}?tab=tab-dental")


@feature_required("patients.view", "appointments.view", "appointments.book", "billing.create_invoice")
def patient_search_json(request):
    """AJAX autocomplete endpoint returning matching patient names, UHIDs, phones, and detail URLs."""
    q = (request.GET.get("q") or "").strip()
    qs = Patient.objects.all()
    if q:
        qs = filter_by_search_tokens(qs, q, ("uhid", "full_name", "phone", "alt_phone"))
        qs = qs.order_by("full_name", "-created_at")
    else:
        qs = qs.order_by("-created_at")

    results = []
    for p in qs[:30]:
        phone_info = f"{p.phone} / {p.alt_phone}" if p.alt_phone else p.phone
        rel = f" • {p.family_relation}" if p.family_relation and p.family_relation != "Self" else ""
        results.append(
            {
                "id": p.pk,
                "name": p.full_name,
                "uhid": p.uhid,
                "phone": p.phone,
                "alt_phone": p.alt_phone,
                "url": reverse("patients:patient_detail", args=[p.pk]),
                "label": f"{p.full_name} ({p.uhid})",
                "option_label": str(p),
                "sublabel": f"{phone_info} • {p.get_gender_display()} • {p.display_age}{rel}",
                "meta": p.city or "",
            }
        )
    return JsonResponse({"results": results})
