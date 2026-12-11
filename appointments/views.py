import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from accounts.mixins import feature_required
from accounts.models import User
from billing.models import BillableOrder, Invoice, InvoiceItem, ServiceItem
from core.forms import attach_quick_add
from core.models import BillingUnit
from core.utils import (
    filter_by_search_tokens,
    is_modal_request,
    log_audit,
    modal_or_page_render,
    modal_or_redirect,
    paginate_queryset,
    parse_iso_date,
    safe_next_url,
)
from patients.models import Patient
from prescriptions.models import CrossReferral
from .forms import (
    AppointmentBookForm,
    AppointmentEditForm,
    DoctorBlockoutForm,
    DoctorScheduleForm,
    FollowUpEditForm,
    QuickWalkInTokenForm,
    ReminderLogForm,
    get_clinical_doctors_queryset,
    get_opd_fee_defaults_map,
    get_unit_doctors_map,
)
from .models import (
    Appointment,
    AppointmentReminderLog,
    DoctorBlockout,
    DoctorSchedule,
    FollowUpPlan,
)


@feature_required("appointments.view", "appointments.book")
def appointment_list_view(request):
    today = timezone.localdate()
    date_range = (request.GET.get("date_range") or "").strip().lower()
    show_all_dates = request.GET.get("all_dates") == "1"
    if show_all_dates and not date_range:
        date_range = "all"

    date_str = request.GET.get("date", today.isoformat())
    if date_range == "today":
        date_str = today.isoformat()
        show_all_dates = False
    elif date_range == "tomorrow":
        date_str = (today + timedelta(days=1)).isoformat()
        show_all_dates = False
    elif date_range in ("week", "overdue", "all"):
        show_all_dates = True

    unit_code = (request.GET.get("unit") or "ALL").strip()
    doctor_id = (request.GET.get("doctor") or "ALL").strip()
    status = (request.GET.get("status") or "ALL").strip()
    queue_tab = (request.GET.get("queue") or "ALL").strip().upper()
    q = (request.GET.get("q") or "").strip()

    accessible_units = request.user.accessible_billing_units().filter(is_clinical=True)
    base_qs = Appointment.objects.filter(billing_unit__in=accessible_units)

    if date_range == "week":
        base_qs = base_qs.filter(appointment_date__gte=today, appointment_date__lte=today + timedelta(days=6))
    elif date_range == "overdue":
        base_qs = base_qs.filter(appointment_date__lt=today).exclude(
            status__in=Appointment.INACTIVE_SLOT_STATUSES | {Appointment.Status.COMPLETED}
        )
    elif not show_all_dates and date_str:
        parsed_date = parse_iso_date(date_str)
        if parsed_date:
            base_qs = base_qs.filter(appointment_date=parsed_date)
        else:
            date_str = ""

    if unit_code and unit_code != "ALL":
        base_qs = base_qs.filter(billing_unit__code=unit_code)
    if doctor_id and doctor_id != "ALL" and doctor_id.isdigit():
        base_qs = base_qs.filter(doctor_id=int(doctor_id))
    if q:
        base_qs = filter_by_search_tokens(
            base_qs,
            q,
            (
                "appointment_no",
                "token_number",
                "patient__uhid",
                "patient__full_name",
                "patient__phone",
                "patient__alt_phone",
                "chief_reason",
            ),
        )

    # Management KPI strip computed on scoped base_qs before stage/status narrowing
    kpi_snapshot = list(base_qs.only(
        "id",
        "status",
        "billing_unit_id",
        "checked_in_at",
        "precheck_started_at",
        "consult_started_at",
    ))
    kpi_total = len(kpi_snapshot)
    kpi_upcoming = sum(1 for a in kpi_snapshot if a.status in Appointment.UPCOMING_STATUSES)
    kpi_waiting = sum(1 for a in kpi_snapshot if a.status in Appointment.WAITING_STATUSES)
    kpi_in_care = sum(1 for a in kpi_snapshot if a.status in Appointment.IN_CARE_STATUSES)
    kpi_completed = sum(1 for a in kpi_snapshot if a.status == Appointment.Status.COMPLETED)
    kpi_dropped = sum(1 for a in kpi_snapshot if a.status in Appointment.INACTIVE_SLOT_STATUSES)
    wait_samples = [a.live_wait_minutes for a in kpi_snapshot if a.live_wait_minutes is not None]
    avg_wait_minutes = round(sum(wait_samples) / len(wait_samples)) if wait_samples else None

    unit_counts = []
    for u in accessible_units:
        unit_counts.append({
            "code": u.code,
            "name": u.name,
            "count": sum(1 for a in kpi_snapshot if a.billing_unit_id == u.pk),
        })

    qs = base_qs.select_related(
        "patient",
        "patient__medical_profile",
        "billing_unit",
        "doctor",
        "rescheduled_from",
    ).prefetch_related("patient__allergies", "billable_orders", "reminders")
    if queue_tab == "UPCOMING":
        qs = qs.filter(status__in=Appointment.UPCOMING_STATUSES)
    elif queue_tab == "WAITING":
        qs = qs.filter(status__in=Appointment.WAITING_STATUSES)
    elif queue_tab == "IN_CARE":
        qs = qs.filter(status__in=Appointment.IN_CARE_STATUSES)
    elif queue_tab == "COMPLETED":
        qs = qs.filter(status=Appointment.Status.COMPLETED)
    elif queue_tab == "DROPPED":
        qs = qs.filter(status__in=Appointment.INACTIVE_SLOT_STATUSES)

    if status and status != "ALL":
        qs = qs.filter(status=status)

    qs = qs.order_by("-appointment_date", "slot_time", "token_number", "-created_at")
    page_obj, page_size = paginate_queryset(request, qs, default_size=25)

    clinical_units = accessible_units
    doctors = get_clinical_doctors_queryset(user=request.user)
    return render(
        request,
        "appointments/appointment_list.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "today": today,
            "date_filter": date_str,
            "date_range": date_range,
            "show_all_dates": show_all_dates,
            "unit_filter": unit_code,
            "doctor_filter": doctor_id,
            "status_filter": status,
            "queue_tab": queue_tab,
            "q": q,
            "clinical_units": clinical_units,
            "doctors": doctors,
            "status_choices": Appointment.Status.choices,
            "kpi": {
                "total": kpi_total,
                "upcoming": kpi_upcoming,
                "waiting": kpi_waiting,
                "in_care": kpi_in_care,
                "completed": kpi_completed,
                "dropped": kpi_dropped,
                "avg_wait": avg_wait_minutes,
                "unit_counts": unit_counts,
            },
        },
    )


def _push_consultation_billable_order(
    apt,
    actor,
    *,
    selected_service=None,
    custom_fee=None,
    custom_description=None,
    respect_empty_service=False,
):
    """Create a pending consultation BillableOrder from selected service, custom fee, doctor fee, or unit tariff."""
    if selected_service is not None:
        consult_service = selected_service
    elif respect_empty_service:
        consult_service = None
    else:
        consult_service = (
            ServiceItem.objects.filter(
                billing_unit=apt.billing_unit,
                category=ServiceItem.Category.CONSULTATION,
                is_active=True,
            )
            .order_by("id")
            .first()
        )
    if custom_fee is not None:
        fee = max(Decimal("0.00"), Decimal(custom_fee))
    elif selected_service is not None:
        fee = max(Decimal("0.00"), Decimal(consult_service.default_price or "0"))
    else:
        doc_fee = apt.doctor.consultation_fee or Decimal("0.00")
        fee = doc_fee if doc_fee > Decimal("0.00") else (
            consult_service.default_price if consult_service else Decimal("0.00")
        )

    if fee <= Decimal("0.00") and not (custom_fee is None and consult_service is not None):
        return None

    desc = (custom_description or "").strip()
    if not desc:
        if consult_service:
            desc = f"{consult_service.name} ({apt.doctor.display_name})"
        else:
            desc = f"{apt.billing_unit.name} OPD Consultation ({apt.doctor.display_name})"

    return BillableOrder.objects.create(
        patient=apt.patient,
        appointment=apt,
        billing_unit=apt.billing_unit,
        service_item=consult_service,
        description=desc[:220],
        quantity=1,
        unit_price=fee,
        tax_percent=consult_service.tax_percent if consult_service else Decimal("0.00"),
        ordered_by=actor,
    )


def _create_consult_invoice_from_order(request, apt, consult_order):
    """Immediately convert an appointment OPD consultation BillableOrder into an invoice."""
    if not consult_order or not apt.billing_unit.is_billing_active:
        return None
    inv = Invoice.objects.create(
        billing_unit=apt.billing_unit,
        patient=apt.patient,
        appointment=apt,
        doctor=apt.doctor,
        invoice_date=apt.appointment_date,
        created_by=request.user,
    )
    InvoiceItem.objects.create(
        invoice=inv,
        service_item=consult_order.service_item,
        description=consult_order.description,
        quantity=consult_order.quantity,
        unit_price=consult_order.unit_price,
        tax_percent=consult_order.tax_percent,
    )
    inv.recalculate_totals()
    consult_order.status = BillableOrder.Status.BILLED
    consult_order.invoice = inv
    consult_order.save(update_fields=["status", "invoice", "updated_at"])
    log_audit(
        request,
        "INVOICE_CREATED",
        inv,
        f"Issued OPD invoice {inv.invoice_number} ({apt.billing_unit.billing_title}) for ₹{inv.net_total}",
    )
    return inv


def _attach_appointment_quick_add(
    form,
    user,
    *,
    unit_field="billing_unit",
    doctor_field="doctor",
    service_field="consult_service",
    unit_selector="#id_billing_unit",
    include_patient=False,
):
    """Attach inline '+ Add New ...' nested modal config to key relational appointment fields."""
    if unit_field and unit_field in form.fields and user.has_feature("admin.billing_units"):
        attach_quick_add(
            form.fields[unit_field],
            f"{reverse('core:billing_unit_create')}?inline=1&clinical=1",
            "Add New Billing Unit",
            size="lg",
        )
    if doctor_field and doctor_field in form.fields and user.has_feature("admin.staff"):
        attach_quick_add(
            form.fields[doctor_field],
            f"{reverse('accounts:staff_create')}?inline=1&doctor=1",
            "Add New Consulting Doctor",
            size="xl",
            unit_selector=unit_selector,
        )
    if service_field and service_field in form.fields and user.has_feature("billing.services"):
        attach_quick_add(
            form.fields[service_field],
            f"{reverse('billing:service_create')}?inline=1&category=CONSULTATION",
            "Add New OPD / Catalog Service",
            size="md",
            unit_selector=unit_selector,
        )
    if include_patient and "patient" in form.fields and user.has_feature("patients.manage"):
        attach_quick_add(
            form.fields["patient"],
            f"{reverse('patients:patient_create')}?inline=1",
            "Register New Patient",
            size="md",
        )


@feature_required("appointments.book")
def appointment_book_view(request):
    initial = {}
    selected_patient = None
    followup_obj = None
    referral_obj = None

    if request.GET.get("patient"):
        selected_patient = Patient.objects.filter(pk=request.GET.get("patient")).first()
        if selected_patient:
            initial["patient"] = selected_patient
    if request.GET.get("unit"):
        initial["billing_unit"] = request.GET.get("unit")
    if request.GET.get("doctor"):
        initial["doctor"] = request.GET.get("doctor")
    if request.GET.get("followup"):
        followup_obj = FollowUpPlan.objects.filter(pk=request.GET.get("followup")).first()
        if followup_obj:
            selected_patient = followup_obj.patient
            initial["patient"] = followup_obj.patient
            initial["billing_unit"] = followup_obj.billing_unit
            initial["doctor"] = followup_obj.doctor
            initial["appointment_date"] = max(followup_obj.recommended_date, timezone.localdate())
            initial["appointment_type"] = Appointment.AppointmentType.FOLLOW_UP
            initial["source"] = Appointment.Source.FOLLOW_UP
            initial["chief_reason"] = followup_obj.purpose
    if request.GET.get("referral"):
        referral_obj = CrossReferral.objects.filter(pk=request.GET.get("referral")).first()
        if referral_obj:
            selected_patient = referral_obj.patient
            initial["patient"] = referral_obj.patient
            initial["billing_unit"] = referral_obj.to_unit
            initial["source"] = Appointment.Source.REFERRAL
            initial["chief_reason"] = f"Cross-referral: {referral_obj.reason[:180]}"

    form = AppointmentBookForm(request.POST or None, initial=initial, user=request.user)
    _attach_appointment_quick_add(form, request.user, include_patient=True)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            created_inv = None
            consult_order = None
            want_consult_invoice = (
                request.POST.get("create_consult_invoice") == "1"
                and request.user.has_feature("billing.create_invoice")
            )
            push_consult_fee = (request.POST.get("push_consult_fee") == "1") or want_consult_invoice
            with transaction.atomic():
                apt = form.save(commit=False)
                apt.created_by = request.user
                immediate_checkin = request.POST.get("immediate_checkin") == "1"

                if immediate_checkin:
                    apt.status = Appointment.Status.CHECKED_IN
                    apt.token_number = BillingUnit.allocate_token_number(apt.billing_unit_id, apt.appointment_date)
                    apt.checked_in_at = timezone.now()

                apt.save()

                if followup_obj:
                    followup_obj.status = FollowUpPlan.Status.BOOKED
                    followup_obj.linked_appointment = apt
                    followup_obj.save(update_fields=["status", "linked_appointment", "updated_at"])

                if referral_obj:
                    referral_obj.status = CrossReferral.Status.BOOKED
                    referral_obj.booked_appointment = apt
                    referral_obj.save(update_fields=["status", "booked_appointment", "updated_at"])

                if push_consult_fee:
                    consult_order = _push_consultation_billable_order(
                        apt,
                        request.user,
                        selected_service=form.cleaned_data.get("consult_service"),
                        custom_fee=form.cleaned_data.get("consult_fee"),
                        custom_description=form.cleaned_data.get("consult_description"),
                        respect_empty_service=("consult_service" in request.POST),
                    )
                    if consult_order and want_consult_invoice:
                        created_inv = _create_consult_invoice_from_order(request, apt, consult_order)

                log_audit(
                    request,
                    "APPOINTMENT_BOOKED",
                    apt,
                    f"Booked {apt.appointment_no} for {apt.patient.uhid} ({apt.billing_unit.name})",
                )
            from notifications.services import trigger_auto_notification
            trigger_auto_notification("APPOINTMENT_BOOKED", obj=apt, user=request.user)
            if created_inv is not None:
                trigger_auto_notification("INVOICE_CREATED", obj=created_inv, user=request.user)
                messages.success(
                    request,
                    f"Appointment {apt.appointment_no} booked & OPD Invoice {created_inv.invoice_number} (₹{created_inv.net_total}) created.",
                )
                return modal_or_redirect(request, reverse("billing:invoice_detail", args=[created_inv.pk]))
            if push_consult_fee and not consult_order:
                messages.warning(
                    request,
                    "OPD consultation charge was ₹0.00 (no Consultation tariff or custom fee set), so no billing order was added.",
                )
            messages.success(
                request,
                f"Appointment {apt.appointment_no} booked."
                + (f" Token: {apt.token_number}" if apt.token_number else "")
                + (f" • OPD Charge ₹{consult_order.estimated_total} queued." if consult_order else ""),
            )
            return modal_or_redirect(request, reverse("appointments:appointment_list"))
        status_code = 422

    clinical_units = request.user.accessible_billing_units().filter(is_clinical=True)
    return modal_or_page_render(
        request,
        "appointments/_appointment_modal.html",
        "appointments/appointment_form.html",
        {
            "form": form,
            "selected_patient": selected_patient,
            "followup_obj": followup_obj,
            "referral_obj": referral_obj,
            "unit_doctors_json": json.dumps(get_unit_doctors_map(clinical_units, user=request.user)),
            "opd_fee_defaults_json": json.dumps(get_opd_fee_defaults_map(clinical_units, user=request.user)),
            "modal_size_class": "max-w-5xl",
            "cancel_url": reverse("appointments:appointment_list"),
        },
        status=status_code,
    )


@feature_required("appointments.book")
def appointment_reschedule_view(request, pk):
    old_apt = get_object_or_404(Appointment, pk=pk)
    if not request.user.can_access_unit(old_apt.billing_unit):
        raise PermissionDenied("You do not have access to this hospital unit.")
    form = AppointmentBookForm(
        request.POST or None,
        initial={
            "patient": old_apt.patient,
            "billing_unit": old_apt.billing_unit,
            "doctor": old_apt.doctor,
            "appointment_date": timezone.localdate(),
            "appointment_type": old_apt.appointment_type,
            "source": old_apt.source,
            "chief_reason": old_apt.chief_reason,
        },
        user=request.user,
    )
    _attach_appointment_quick_add(form, request.user, include_patient=True)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            with transaction.atomic():
                new_apt = form.save(commit=False)
                new_apt.rescheduled_from = old_apt
                new_apt.created_by = request.user
                new_apt.save()

                reason = (request.POST.get("reschedule_reason") or "Rescheduled by front desk").strip()
                old_apt.status = Appointment.Status.RESCHEDULED
                old_apt.cancellation_reason = reason[:255]
                old_apt.save(update_fields=["status", "cancellation_reason", "updated_at"])

                FollowUpPlan.objects.filter(linked_appointment=old_apt).update(linked_appointment=new_apt)
                CrossReferral.objects.filter(booked_appointment=old_apt).update(booked_appointment=new_apt)
                BillableOrder.objects.filter(
                    appointment=old_apt,
                    status=BillableOrder.Status.PENDING,
                ).update(appointment=new_apt)

                log_audit(
                    request,
                    "APPOINTMENT_RESCHEDULED",
                    new_apt,
                    f"Rescheduled {old_apt.appointment_no} -> {new_apt.appointment_no}",
                )
            from notifications.services import trigger_auto_notification
            trigger_auto_notification("APPOINTMENT_BOOKED", obj=new_apt, user=request.user)
            messages.success(request, f"Rescheduled to {new_apt.appointment_no}.")
            return modal_or_redirect(request, reverse("appointments:appointment_list"))
        status_code = 422

    clinical_units = request.user.accessible_billing_units().filter(is_clinical=True)
    return modal_or_page_render(
        request,
        "appointments/_reschedule_modal.html",
        "appointments/appointment_reschedule.html",
        {
            "form": form,
            "old_apt": old_apt,
            "unit_doctors_json": json.dumps(get_unit_doctors_map(clinical_units, user=request.user)),
            "cancel_url": reverse("appointments:appointment_list"),
        },
        status=status_code,
    )


def _appointment_detail_context(apt, rem_form):
    return {
        "apt": apt,
        "reminders": apt.reminders.select_related("logged_by").all(),
        "orders": apt.billable_orders.select_related("invoice", "service_item").all(),
        "visit_invoices": apt.invoices.select_related("billing_unit", "doctor").prefetch_related("payments").order_by("-created_at"),
        "generated_followups": apt.generated_followups.select_related("linked_appointment").all(),
        "rescheduled_next": apt.rescheduled_to.select_related("doctor").all(),
        "reminder_form": rem_form,
        "modal_size_class": "max-w-4xl",
        "cancel_url": reverse("appointments:appointment_list"),
    }


@feature_required("appointments.view", "appointments.book", "dental.clinical", "eye.optometry", "eye.exam")
def appointment_detail_view(request, pk):
    """Unified appointment journey timeline, reminder logger, and billing/clinical links."""
    apt = get_object_or_404(
        Appointment.objects.select_related(
            "patient",
            "patient__medical_profile",
            "billing_unit",
            "doctor",
            "created_by",
            "rescheduled_from",
        ).prefetch_related("patient__allergies"),
        pk=pk,
    )
    if not request.user.can_access_unit(apt.billing_unit):
        raise PermissionDenied("You do not have access to this hospital unit.")

    rem_form = ReminderLogForm(request.POST or None)
    status_code = 200
    if request.method == "POST":
        if rem_form.is_valid():
            rem = rem_form.save(commit=False)
            rem.appointment = apt
            rem.logged_by = request.user
            rem.save()
            log_audit(
                request,
                "APPOINTMENT_REMINDER_LOGGED",
                apt,
                f"{apt.appointment_no}: {rem.get_channel_display()} ({rem.get_status_display()})",
            )
            if is_modal_request(request):
                return modal_or_page_render(
                    request,
                    "appointments/_detail_modal.html",
                    "appointments/appointment_detail.html",
                    _appointment_detail_context(apt, ReminderLogForm()),
                )
            messages.success(request, f"Logged reminder for {apt.patient.full_name}.")
            return redirect(reverse("appointments:appointment_detail", args=[apt.pk]))
        status_code = 422

    return modal_or_page_render(
        request,
        "appointments/_detail_modal.html",
        "appointments/appointment_detail.html",
        _appointment_detail_context(apt, rem_form),
        status=status_code,
    )


@feature_required("appointments.view", "appointments.book", "dental.clinical", "eye.optometry", "eye.exam")
@require_POST
def reminder_delete_view(request, pk, reminder_id):
    """Delete an appointment reminder/call log with unit access validation and audit log."""
    apt = get_object_or_404(
        Appointment.objects.select_related(
            "patient",
            "patient__medical_profile",
            "billing_unit",
            "doctor",
            "created_by",
            "rescheduled_from",
        ).prefetch_related("patient__allergies"),
        pk=pk,
    )
    if not request.user.can_access_unit(apt.billing_unit):
        raise PermissionDenied("You do not have access to this hospital unit.")

    rem = get_object_or_404(AppointmentReminderLog, pk=reminder_id, appointment=apt)
    channel_label = rem.get_channel_display()
    status_label = rem.get_status_display()
    rem.delete()
    log_audit(
        request,
        "APPOINTMENT_REMINDER_DELETED",
        apt,
        f"Deleted reminder log on {apt.appointment_no}: {channel_label} ({status_label})",
    )
    if is_modal_request(request):
        return modal_or_page_render(
            request,
            "appointments/_detail_modal.html",
            "appointments/appointment_detail.html",
            _appointment_detail_context(apt, ReminderLogForm()),
        )
    messages.success(request, f"Deleted {channel_label} reminder log.")
    return redirect(safe_next_url(request, reverse("appointments:appointment_detail", args=[apt.pk])))


def _appointment_linked_refs(apt):
    refs = []
    if apt.status not in {Appointment.Status.BOOKED, Appointment.Status.CANCELLED}:
        refs.append(
            f"Current status is '{apt.get_status_display()}' (only Booked or Cancelled appointments without records can be removed)"
        )
    skip_models = {"AppointmentReminderLog"}
    seen = {}
    for rel in Appointment._meta.related_objects:
        if rel.many_to_many or rel.related_model.__name__ in skip_models:
            continue
        model = rel.related_model
        field_name = rel.field.name
        cnt = model.objects.filter(**{field_name: apt}).count()
        if cnt:
            label = str(model._meta.verbose_name_plural).capitalize()
            seen[label] = seen.get(label, 0) + cnt
    for label, cnt in seen.items():
        refs.append(f"{cnt} linked {label}")
    return refs


@feature_required("appointments.book", "appointments.view", "dental.clinical", "eye.exam")
def appointment_edit_view(request, pk):
    """Edit consulting doctor, visit type, source, chief complaint, or notes on an active appointment."""
    apt = get_object_or_404(Appointment.objects.select_related("patient", "billing_unit", "doctor"), pk=pk)
    if not request.user.can_access_unit(apt.billing_unit):
        raise PermissionDenied("You do not have access to this hospital unit.")
    next_url = safe_next_url(request, reverse("appointments:appointment_list"))
    is_locked = apt.status in Appointment.INACTIVE_SLOT_STATUSES | {Appointment.Status.COMPLETED}
    form = AppointmentEditForm(request.POST or None, instance=apt, user=request.user)
    if request.user.has_feature("admin.staff"):
        attach_quick_add(
            form.fields["doctor"],
            f"{reverse('accounts:staff_create')}?inline=1&doctor=1&unit={apt.billing_unit_id}",
            "Add New Consulting Doctor",
            size="xl",
        )
    status_code = 200
    if request.method == "POST":
        if is_locked:
            msg = f"Closed/cancelled appointment ({apt.appointment_no}) cannot be edited."
            if is_modal_request(request):
                form.add_error(None, msg)
                status_code = 422
            else:
                messages.error(request, msg)
                return redirect(next_url)
        elif form.is_valid():
            updated = form.save()
            log_audit(
                request,
                "APPOINTMENT_UPDATED",
                updated,
                f"Updated {updated.appointment_no} (Doctor: {updated.doctor.display_name}, Type: {updated.get_appointment_type_display()})",
            )
            messages.success(request, f"Updated appointment {updated.appointment_no}.")
            return modal_or_redirect(request, next_url)
        status_code = 422

    return modal_or_page_render(
        request,
        "appointments/_appointment_edit_modal.html",
        "components/_modal_wrapper.html",
        {
            "apt": apt,
            "form": form,
            "is_locked": is_locked,
            "next_url": next_url,
            "cancel_url": next_url,
            "modal_size_class": "max-w-xl",
        },
        status=status_code,
    )


@feature_required("appointments.book", "appointments.view")
def appointment_delete_view(request, pk):
    """Safely delete an erroneous BOOKED or CANCELLED appointment with zero linked clinical/billing records."""
    apt = get_object_or_404(Appointment.objects.select_related("patient", "billing_unit", "doctor"), pk=pk)
    if not request.user.can_access_unit(apt.billing_unit):
        raise PermissionDenied("You do not have access to this hospital unit.")
    next_url = safe_next_url(request, reverse("appointments:appointment_list"))
    blockers = _appointment_linked_refs(apt)
    can_delete = len(blockers) == 0
    status_code = 200

    if request.method == "POST":
        if not can_delete:
            status_code = 422
            if not request.headers.get("X-Modal-Form"):
                messages.error(request, blockers[0])
                return redirect(next_url)
        else:
            apt_no = apt.appointment_no
            p_name = apt.patient.full_name
            unit_name = apt.billing_unit.name
            apt.delete()
            log_audit(
                request,
                "APPOINTMENT_DELETED",
                None,
                f"Deleted empty appointment {apt_no} for {p_name} ({unit_name})",
            )
            messages.success(request, f"Removed empty appointment {apt_no}.")
            return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "appointments/_appointment_delete_modal.html",
        "components/_modal_wrapper.html",
        {
            "apt": apt,
            "can_delete": can_delete,
            "linked_refs": blockers,
            "next_url": next_url,
            "cancel_url": next_url,
            "modal_size_class": "max-w-lg",
        },
        status=status_code,
    )


@feature_required("appointments.view", "appointments.book", "dental.clinical", "eye.optometry", "eye.exam")
@require_POST
def appointment_status_view(request, pk):
    apt = get_object_or_404(Appointment, pk=pk)
    if not request.user.can_access_unit(apt.billing_unit):
        raise PermissionDenied("You do not have access to this hospital unit.")
    action = request.POST.get("action")
    reason = (request.POST.get("reason") or "").strip()[:255]
    now = timezone.now()

    with transaction.atomic():
        apt = Appointment.objects.select_for_update().get(pk=apt.pk)
        if action == "CHECK_IN":
            if not apt.token_number:
                apt.token_number = BillingUnit.allocate_token_number(apt.billing_unit_id, apt.appointment_date)
            apt.status = Appointment.Status.CHECKED_IN
            apt.checked_in_at = apt.checked_in_at or now
            apt.save(update_fields=["token_number", "status", "checked_in_at", "updated_at"])
            messages.success(request, f"Checked in {apt.patient.full_name} — Token {apt.token_number}.")
        elif action == "CONFIRM":
            apt.status = Appointment.Status.CONFIRMED
            apt.save(update_fields=["status", "updated_at"])
            messages.success(request, "Appointment confirmed.")
        elif action == "OPTOMETRY":
            if not apt.token_number:
                apt.token_number = BillingUnit.allocate_token_number(apt.billing_unit_id, apt.appointment_date)
            apt.status = Appointment.Status.OPTOMETRY
            apt.checked_in_at = apt.checked_in_at or now
            apt.precheck_started_at = apt.precheck_started_at or now
            apt.save(update_fields=["token_number", "status", "checked_in_at", "precheck_started_at", "updated_at"])
        elif action == "CALL":
            if not apt.token_number:
                apt.token_number = BillingUnit.allocate_token_number(apt.billing_unit_id, apt.appointment_date)
            apt.status = Appointment.Status.CALLED
            apt.checked_in_at = apt.checked_in_at or now
            apt.called_at = now
            apt.save(update_fields=["token_number", "status", "checked_in_at", "called_at", "updated_at"])
            messages.success(request, f"Now Calling Token {apt.token_number} — {apt.patient.full_name} ({apt.doctor.display_name}).")
        elif action == "IN_CONSULT":
            if not apt.token_number:
                apt.token_number = BillingUnit.allocate_token_number(apt.billing_unit_id, apt.appointment_date)
            apt.status = Appointment.Status.IN_CONSULT
            apt.checked_in_at = apt.checked_in_at or now
            apt.consult_started_at = apt.consult_started_at or now
            apt.save(update_fields=["token_number", "status", "checked_in_at", "consult_started_at", "updated_at"])
        elif action == "PROCEDURE":
            if not apt.token_number:
                apt.token_number = BillingUnit.allocate_token_number(apt.billing_unit_id, apt.appointment_date)
            apt.status = Appointment.Status.PROCEDURE
            apt.checked_in_at = apt.checked_in_at or now
            apt.consult_started_at = apt.consult_started_at or now
            apt.save(update_fields=["token_number", "status", "checked_in_at", "consult_started_at", "updated_at"])
            messages.success(request, f"{apt.appointment_no} moved to In Procedure.")
        elif action == "BILLING_PENDING":
            apt.status = Appointment.Status.BILLING_PENDING
            apt.save(update_fields=["status", "updated_at"])
            messages.info(request, f"{apt.appointment_no} marked as Billing Pending.")
        elif action == "COMPLETE":
            apt.status = Appointment.Status.COMPLETED
            apt.completed_at = now
            apt.save(update_fields=["status", "completed_at", "updated_at"])
            FollowUpPlan.objects.filter(linked_appointment=apt).update(status=FollowUpPlan.Status.COMPLETED)
            CrossReferral.objects.filter(booked_appointment=apt).update(status=CrossReferral.Status.COMPLETED)
            messages.success(request, f"Marked {apt.appointment_no} as Completed.")
        elif action == "NO_SHOW":
            apt.status = Appointment.Status.NO_SHOW
            if reason:
                apt.cancellation_reason = reason
            apt.save(update_fields=["status", "cancellation_reason", "updated_at"])
            FollowUpPlan.objects.filter(
                linked_appointment=apt, status=FollowUpPlan.Status.BOOKED
            ).update(status=FollowUpPlan.Status.PENDING, linked_appointment=None)
            CrossReferral.objects.filter(
                booked_appointment=apt, status=CrossReferral.Status.BOOKED
            ).update(status=CrossReferral.Status.PENDING, booked_appointment=None)
            messages.warning(request, f"Marked {apt.appointment_no} as No-Show.")
        elif action == "CANCEL":
            apt.status = Appointment.Status.CANCELLED
            apt.cancellation_reason = reason or "Cancelled"
            apt.save(update_fields=["status", "cancellation_reason", "updated_at"])
            FollowUpPlan.objects.filter(
                linked_appointment=apt, status=FollowUpPlan.Status.BOOKED
            ).update(status=FollowUpPlan.Status.PENDING, linked_appointment=None)
            CrossReferral.objects.filter(
                booked_appointment=apt, status=CrossReferral.Status.BOOKED
            ).update(status=CrossReferral.Status.PENDING, booked_appointment=None)
            BillableOrder.objects.filter(
                appointment=apt, status=BillableOrder.Status.PENDING
            ).update(status=BillableOrder.Status.CANCELLED)
            messages.info(request, f"Cancelled {apt.appointment_no}.")

        log_audit(request, f"APPOINTMENT_{action}", apt, f"{apt.appointment_no} -> {apt.status}" + (f" ({reason})" if reason else ""))

    from notifications.services import trigger_auto_notification
    if action == "CHECK_IN":
        trigger_auto_notification("WALKIN_TOKEN", obj=apt, user=request.user)
    elif action == "COMPLETE":
        trigger_auto_notification("APPOINTMENT_COMPLETED", obj=apt, user=request.user)
    next_url = request.POST.get("next") or ""
    if not next_url or not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        next_url = reverse("appointments:appointment_list")
    return redirect(next_url)


@feature_required("appointments.view", "appointments.book", "dental.clinical", "eye.exam")
def followup_list_view(request):
    today = timezone.localdate()
    status_filter = (request.GET.get("status") or "PENDING").strip()
    window_filter = (request.GET.get("window") or "ALL").strip().upper()
    unit_filter = (request.GET.get("unit") or "ALL").strip()
    q = (request.GET.get("q") or "").strip()

    accessible_units = request.user.accessible_billing_units().filter(is_clinical=True)
    scoped_all = FollowUpPlan.objects.select_related(
        "patient", "billing_unit", "doctor", "linked_appointment"
    ).prefetch_related("reminders").filter(billing_unit__in=accessible_units)

    if unit_filter and unit_filter != "ALL":
        scoped_all = scoped_all.filter(billing_unit__code=unit_filter)

    # Follow-Up conversion funnel KPIs across unit scope
    total_recalls = scoped_all.count()
    kpi_overdue = scoped_all.filter(status=FollowUpPlan.Status.PENDING, recommended_date__lt=today).count()
    kpi_due_today = scoped_all.filter(status=FollowUpPlan.Status.PENDING, recommended_date=today).count()
    kpi_upcoming_week = scoped_all.filter(
        status=FollowUpPlan.Status.PENDING,
        recommended_date__gt=today,
        recommended_date__lte=today + timedelta(days=7),
    ).count()
    kpi_converted = scoped_all.filter(
        status__in=[FollowUpPlan.Status.BOOKED, FollowUpPlan.Status.COMPLETED]
    ).count()
    conversion_rate = round((kpi_converted * 100) / total_recalls) if total_recalls else 0

    qs = scoped_all
    if status_filter and status_filter != "ALL":
        qs = qs.filter(status=status_filter)
    if window_filter == "OVERDUE":
        qs = qs.filter(recommended_date__lt=today)
    elif window_filter == "TODAY":
        qs = qs.filter(recommended_date=today)
    elif window_filter == "WEEK":
        qs = qs.filter(recommended_date__gte=today, recommended_date__lte=today + timedelta(days=7))
    if q:
        qs = filter_by_search_tokens(
            qs,
            q,
            ("patient__uhid", "patient__full_name", "patient__phone", "patient__alt_phone", "purpose"),
        )

    if request.method == "POST":
        fu_id = request.POST.get("followup_id")
        fu = get_object_or_404(FollowUpPlan, pk=fu_id)
        if not request.user.can_access_unit(fu.billing_unit):
            raise PermissionDenied("You do not have access to this hospital unit.")
        rem_form = ReminderLogForm(request.POST)
        if rem_form.is_valid():
            rem = rem_form.save(commit=False)
            rem.follow_up = fu
            rem.logged_by = request.user
            rem.save()
            messages.success(request, f"Logged reminder for {fu.patient.full_name}.")
            return redirect("appointments:followup_list")

    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    return render(
        request,
        "appointments/followup_list.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "today": today,
            "status_filter": status_filter,
            "window_filter": window_filter,
            "unit_filter": unit_filter,
            "q": q,
            "status_choices": FollowUpPlan.Status.choices,
            "clinical_units": accessible_units,
            "reminder_form": ReminderLogForm(),
            "kpi": {
                "total": total_recalls,
                "overdue": kpi_overdue,
                "due_today": kpi_due_today,
                "upcoming_week": kpi_upcoming_week,
                "converted": kpi_converted,
                "conversion_rate": conversion_rate,
            },
        },
    )


@feature_required("appointments.view", "appointments.book", "dental.clinical", "eye.exam")
def followup_edit_view(request, pk):
    fu = get_object_or_404(FollowUpPlan.objects.select_related("patient", "billing_unit", "doctor"), pk=pk)
    if not request.user.can_access_unit(fu.billing_unit):
        raise PermissionDenied("You do not have access to this hospital unit.")
    next_url = safe_next_url(request, reverse("appointments:followup_list"))
    form = FollowUpEditForm(request.POST or None, instance=fu, user=request.user)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save()
            log_audit(
                request,
                "FOLLOWUP_UPDATED",
                updated,
                f"Updated recall {updated.patient.uhid}: {updated.recommended_date} ({updated.purpose})",
            )
            messages.success(request, f"Updated follow-up recall for {updated.patient.full_name}.")
            return modal_or_redirect(request, next_url)
        status_code = 422
    return modal_or_page_render(
        request,
        "appointments/_followup_edit_modal.html",
        "components/_modal_wrapper.html",
        {
            "fu": fu,
            "form": form,
            "next_url": next_url,
            "cancel_url": next_url,
            "modal_size_class": "max-w-lg",
        },
        status=status_code,
    )


@feature_required("appointments.book", "dental.clinical", "eye.exam")
@require_POST
def followup_delete_view(request, pk):
    fu = get_object_or_404(FollowUpPlan.objects.select_related("patient", "billing_unit"), pk=pk)
    if not request.user.can_access_unit(fu.billing_unit):
        raise PermissionDenied("You do not have access to this hospital unit.")
    next_url = safe_next_url(request, reverse("appointments:followup_list"))
    if fu.linked_appointment_id:
        messages.error(request, "Cannot delete a follow-up recall already linked to an appointment; cancel or mark completed instead.")
        return redirect(next_url)
    summary = f"{fu.patient.uhid} — {fu.purpose} ({fu.recommended_date})"
    fu.delete()
    log_audit(request, "FOLLOWUP_DELETED", None, f"Deleted follow-up recall: {summary}")
    messages.warning(request, f"Deleted follow-up recall ({summary}).")
    return redirect(next_url)


@feature_required("appointments.view", "appointments.book", "dental.clinical", "eye.exam")
@require_POST
def followup_status_view(request, pk):
    fu = get_object_or_404(FollowUpPlan, pk=pk)
    if not request.user.can_access_unit(fu.billing_unit):
        raise PermissionDenied("You do not have access to this hospital unit.")
    new_status = request.POST.get("status")
    allowed = {
        FollowUpPlan.Status.PENDING,
        FollowUpPlan.Status.COMPLETED,
        FollowUpPlan.Status.MISSED,
        FollowUpPlan.Status.CANCELLED,
    }
    if new_status in allowed:
        fu.status = new_status
        fu.save(update_fields=["status", "updated_at"])
        log_audit(request, "FOLLOWUP_STATUS_UPDATED", fu, f"{fu.patient.uhid} recall -> {fu.status}")
        messages.info(request, f"Updated recall status for {fu.patient.full_name} to {fu.get_status_display()}.")
    return redirect(safe_next_url(request, reverse("appointments:followup_list")))


@feature_required("appointments.schedules")
def schedule_list_view(request):
    accessible_units = request.user.accessible_billing_units().filter(is_clinical=True)
    unit_doctors = get_clinical_doctors_queryset(user=request.user)
    schedules = DoctorSchedule.objects.select_related("doctor", "billing_unit").filter(
        billing_unit__in=accessible_units
    )
    blockouts = DoctorBlockout.objects.select_related("doctor").filter(
        doctor__in=unit_doctors
    ).order_by("-block_date")[:30]

    schedule_form = DoctorScheduleForm(
        request.POST if request.POST.get("form_kind") == "schedule" else None,
        user=request.user,
    )
    _attach_appointment_quick_add(schedule_form, request.user)
    blockout_form = DoctorBlockoutForm(
        request.POST if request.POST.get("form_kind") == "blockout" else None,
        user=request.user,
    )
    _attach_appointment_quick_add(blockout_form, request.user, unit_field=None, unit_selector=None)

    if request.method == "POST":
        if request.POST.get("form_kind") == "schedule" and schedule_form.is_valid():
            sc = schedule_form.save()
            log_audit(request, "SCHEDULE_CREATED", sc, f"{sc.doctor.display_name} ({sc.get_weekday_display()})")
            messages.success(request, "Doctor clinic shift added.")
            return redirect("appointments:schedule_list")
        if request.POST.get("form_kind") == "blockout" and blockout_form.is_valid():
            blk = blockout_form.save(commit=False)
            blk.created_by = request.user
            blk.save()
            log_audit(request, "BLOCKOUT_CREATED", blk, f"{blk.doctor.display_name} blocked {blk.block_date}")
            messages.success(request, "Leave / OT blockout saved.")
            return redirect("appointments:schedule_list")

    active_schedules = [s for s in schedules if s.is_active]
    weekly_slot_capacity = sum(s.slot_capacity for s in active_schedules)

    return render(
        request,
        "appointments/schedule_list.html",
        {
            "schedules": schedules,
            "blockouts": blockouts,
            "schedule_form": schedule_form,
            "blockout_form": blockout_form,
            "active_shift_count": len(active_schedules),
            "weekly_slot_capacity": weekly_slot_capacity,
            "unit_doctors_json": json.dumps(get_unit_doctors_map(accessible_units, user=request.user)),
        },
    )


@feature_required("appointments.schedules")
def schedule_edit_view(request, pk):
    sc = get_object_or_404(DoctorSchedule.objects.select_related("doctor", "billing_unit"), pk=pk)
    if not request.user.can_access_unit(sc.billing_unit):
        raise PermissionDenied("You do not have access to this hospital unit.")
    next_url = safe_next_url(request, reverse("appointments:schedule_list"))
    form = DoctorScheduleForm(request.POST or None, instance=sc, user=request.user)
    _attach_appointment_quick_add(form, request.user)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save()
            log_audit(request, "SCHEDULE_UPDATED", updated, f"Updated shift: {updated.doctor.display_name} ({updated.get_weekday_display()})")
            messages.success(request, f"Updated clinic shift for {updated.doctor.display_name}.")
            return modal_or_redirect(request, next_url)
        status_code = 422
    accessible_units = request.user.accessible_billing_units().filter(is_clinical=True)
    return modal_or_page_render(
        request,
        "appointments/_schedule_edit_modal.html",
        "components/_modal_wrapper.html",
        {
            "sc": sc,
            "form": form,
            "unit_doctors_json": json.dumps(get_unit_doctors_map(accessible_units, user=request.user)),
            "next_url": next_url,
            "cancel_url": next_url,
            "modal_size_class": "max-w-lg",
        },
        status=status_code,
    )


@feature_required("appointments.schedules")
@require_POST
def schedule_toggle_view(request, pk):
    sc = get_object_or_404(DoctorSchedule, pk=pk)
    if not request.user.can_access_unit(sc.billing_unit):
        raise PermissionDenied("You do not have access to this hospital unit.")
    sc.is_active = not sc.is_active
    sc.save(update_fields=["is_active", "updated_at"])
    log_audit(request, "SCHEDULE_TOGGLED", sc, f"{sc.doctor.display_name} {sc.get_weekday_display()} active={sc.is_active}")
    messages.info(request, f"{sc.doctor.display_name} shift on {sc.get_weekday_display()} {'activated' if sc.is_active else 'paused'}.")
    return redirect("appointments:schedule_list")


@feature_required("appointments.schedules")
@require_POST
def schedule_delete_view(request, pk):
    sc = get_object_or_404(DoctorSchedule, pk=pk)
    if not request.user.can_access_unit(sc.billing_unit):
        raise PermissionDenied("You do not have access to this hospital unit.")
    label = f"{sc.doctor.display_name} ({sc.get_weekday_display()})"
    sc.delete()
    log_audit(request, "SCHEDULE_DELETED", None, f"Deleted shift: {label}")
    messages.warning(request, f"Removed shift {label}.")
    return redirect("appointments:schedule_list")


@feature_required("appointments.schedules")
@require_POST
def blockout_delete_view(request, pk):
    blk = get_object_or_404(DoctorBlockout, pk=pk)
    if not request.user.is_full_developer:
        user_units = set(request.user.accessible_billing_units().values_list("id", flat=True))
        doc_units = set(blk.doctor.accessible_billing_units().values_list("id", flat=True))
        if doc_units and not (doc_units & user_units):
            raise PermissionDenied("You do not have access to this doctor's hospital unit.")
    label = f"{blk.doctor.display_name} on {blk.block_date}"
    blk.delete()
    log_audit(request, "BLOCKOUT_DELETED", None, f"Removed blockout: {label}")
    messages.warning(request, f"Removed blockout for {label}.")
    return redirect("appointments:schedule_list")


@feature_required("appointments.view", "appointments.book", "appointments.schedules")
def slots_json_view(request):
    """Return available/booked/blocked time slots and summary counts for a doctor on a given date."""
    doc_id = request.GET.get("doctor")
    date_str = request.GET.get("date")
    if not doc_id or not date_str:
        return JsonResponse({"slots": [], "summary": {"available": 0, "booked": 0, "blocked": 0}})
    doctor = User.objects.filter(pk=doc_id).first()
    if not doctor:
        return JsonResponse({"slots": [], "summary": {"available": 0, "booked": 0, "blocked": 0}})
    if not request.user.is_full_developer:
        user_units = set(request.user.accessible_billing_units().values_list("id", flat=True))
        doc_units = set(doctor.accessible_billing_units().values_list("id", flat=True))
        if doc_units and not (doc_units & user_units):
            raise PermissionDenied("You do not have access to this doctor's unit.")
    try:
        target_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return JsonResponse({"slots": [], "summary": {"available": 0, "booked": 0, "blocked": 0}})
    slots = Appointment.get_available_slots(doctor, target_date)
    summary = {
        "available": sum(1 for s in slots if s["state"] == "available"),
        "booked": sum(1 for s in slots if s["state"] == "booked"),
        "blocked": sum(1 for s in slots if s["state"] == "blocked"),
    }
    return JsonResponse({"slots": slots, "summary": summary})


@feature_required("appointments.book")
def quick_walkin_view(request):
    """
    1-Step Front Desk Walk-In Register -> Instant Token & Waiting Queue Entry.
    Eliminates separate Patient Registration + Booking + Check-In popups for walk-ins.
    """
    initial = {}
    if request.GET.get("unit"):
        initial["billing_unit"] = request.GET.get("unit")
    if request.GET.get("patient"):
        p = Patient.objects.filter(pk=request.GET.get("patient")).first()
        if p:
            initial["existing_patient"] = p

    form = QuickWalkInTokenForm(request.POST or None, initial=initial, user=request.user)
    _attach_appointment_quick_add(form, request.user)
    status_code = 200
    next_url = request.POST.get("next") or request.GET.get("next") or reverse("appointments:token_queue")
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        next_url = reverse("appointments:token_queue")

    if request.method == "POST":
        if form.is_valid():
            created_inv = None
            consult_order = None
            want_consult_invoice = (
                request.POST.get("create_consult_invoice") == "1"
                and request.user.has_feature("billing.create_invoice")
            )
            want_push_fee = bool(form.cleaned_data.get("push_consult_fee")) or want_consult_invoice
            with transaction.atomic():
                today = timezone.localdate()
                now = timezone.now()
                patient = form.cleaned_data.get("existing_patient")
                if not patient:
                    patient = Patient.objects.create(
                        full_name=form.cleaned_data["full_name"],
                        phone=form.cleaned_data["phone"],
                        gender=form.cleaned_data.get("gender") or Patient.Gender.MALE,
                        age_years=form.cleaned_data.get("age_years"),
                        created_by=request.user,
                    )

                unit = form.cleaned_data["billing_unit"]
                doctor = form.cleaned_data["doctor"]
                token_no = BillingUnit.allocate_token_number(unit.pk, today)
                apt = Appointment.objects.create(
                    patient=patient,
                    billing_unit=unit,
                    doctor=doctor,
                    appointment_date=today,
                    appointment_type=Appointment.AppointmentType.WALK_IN,
                    source=Appointment.Source.WALK_IN,
                    status=Appointment.Status.CHECKED_IN,
                    token_number=token_no,
                    checked_in_at=now,
                    chief_reason=(form.cleaned_data.get("chief_reason") or "").strip(),
                    created_by=request.user,
                )

                if want_push_fee:
                    consult_order = _push_consultation_billable_order(
                        apt,
                        request.user,
                        selected_service=form.cleaned_data.get("consult_service"),
                        custom_fee=form.cleaned_data.get("consult_fee"),
                        custom_description=form.cleaned_data.get("consult_description"),
                        respect_empty_service=("consult_service" in request.POST),
                    )
                    if consult_order and want_consult_invoice:
                        created_inv = _create_consult_invoice_from_order(request, apt, consult_order)

                log_audit(
                    request,
                    "WALKIN_TOKEN_ISSUED",
                    apt,
                    f"Issued Token {token_no} ({unit.name}) for {patient.uhid} — {patient.full_name}",
                )
            from notifications.services import trigger_auto_notification
            trigger_auto_notification("WALKIN_TOKEN", obj=apt, user=request.user)
            if created_inv is not None:
                trigger_auto_notification("INVOICE_CREATED", obj=created_inv, user=request.user)
                messages.success(
                    request,
                    f"Token {token_no} issued & OPD Invoice {created_inv.invoice_number} (₹{created_inv.net_total}) created.",
                )
                return modal_or_redirect(request, reverse("billing:invoice_detail", args=[created_inv.pk]))
            if want_push_fee and not consult_order:
                messages.warning(
                    request,
                    "OPD consultation charge was ₹0.00 (no Consultation tariff or custom fee set), so no billing order was added.",
                )
            messages.success(
                request,
                f"Token {token_no} issued for {patient.full_name} ({patient.uhid}) — added to {unit.name} Waiting Queue."
                + (f" OPD Charge ₹{consult_order.estimated_total} queued." if consult_order else ""),
            )
            return modal_or_redirect(request, next_url)
        status_code = 422

    clinical_units = request.user.accessible_billing_units().filter(is_clinical=True)
    return modal_or_page_render(
        request,
        "appointments/_quick_walkin_modal.html",
        "appointments/quick_walkin.html",
        {
            "form": form,
            "next_url": next_url,
            "unit_doctors_json": json.dumps(get_unit_doctors_map(clinical_units, user=request.user)),
            "opd_fee_defaults_json": json.dumps(get_opd_fee_defaults_map(clinical_units, user=request.user)),
            "modal_size_class": "max-w-2xl",
            "cancel_url": next_url,
        },
        status=status_code,
    )


def _build_token_board_data(user, target_date):
    clinical_units = list(user.accessible_billing_units().filter(is_clinical=True).order_by("display_order"))
    base_apts = list(
        Appointment.objects.filter(
            appointment_date=target_date,
            billing_unit__in=clinical_units,
        )
        .select_related("patient", "patient__medical_profile", "billing_unit", "doctor")
        .prefetch_related("patient__allergies")
        .exclude(status__in=Appointment.INACTIVE_SLOT_STATUSES)
        .order_by("checked_in_at", "slot_time", "token_number", "created_at")
    )

    boards = []
    for unit in clinical_units:
        u_apts = [a for a in base_apts if a.billing_unit_id == unit.pk]
        in_consult = [a for a in u_apts if a.status in (Appointment.Status.IN_CONSULT, Appointment.Status.PROCEDURE)]
        called = [a for a in u_apts if a.status == Appointment.Status.CALLED]
        waiting = [a for a in u_apts if a.status in (Appointment.Status.CHECKED_IN, Appointment.Status.OPTOMETRY)]
        waiting.sort(key=lambda a: (a.checked_in_at or a.created_at, a.token_number or ""))
        arriving = [a for a in u_apts if a.status in (Appointment.Status.BOOKED, Appointment.Status.CONFIRMED)]
        arriving.sort(key=lambda a: (str(a.slot_time or "99:99"), a.created_at))
        completed_count = sum(1 for a in u_apts if a.status == Appointment.Status.COMPLETED)
        boards.append(
            {
                "unit": unit,
                "in_consult": in_consult,
                "called": called,
                "waiting": waiting,
                "arriving": arriving,
                "completed_count": completed_count,
                "next_waiting": waiting[0] if waiting else None,
            }
        )
    return boards


@feature_required("appointments.view", "appointments.book", "dental.queue", "dental.clinical", "eye.queue", "eye.optometry", "eye.exam")
def token_queue_view(request):
    """Live per-department Reception & OPD Token Waiting Queue board."""
    today = timezone.localdate()
    boards = _build_token_board_data(request.user, today)
    return render(
        request,
        "appointments/token_queue.html",
        {"today": today, "boards": boards},
    )


@feature_required("appointments.view", "appointments.book", "dental.queue", "dental.clinical", "eye.queue", "eye.optometry", "eye.exam")
def consultation_list_view(request):
    """Cross-date list of all patients currently in consultation or completed clinical visits."""
    from patients.views import _enrich_appointment_clinical_context

    today = timezone.localdate()
    user = request.user
    accessible_units = user.accessible_billing_units().filter(is_clinical=True)

    stage = (request.GET.get("stage") or "IN_CONSULT").strip().upper()
    if stage not in {"IN_CONSULT", "WAITING", "COMPLETED", "ALL"}:
        stage = "IN_CONSULT"
    unit_code = (request.GET.get("unit") or "ALL").strip()
    doctor_id = (request.GET.get("doctor") or "ALL").strip()
    date_str = (request.GET.get("date") or "").strip()
    q = (request.GET.get("q") or "").strip()

    base_qs = Appointment.objects.filter(billing_unit__in=accessible_units).exclude(
        status__in=Appointment.INACTIVE_SLOT_STATUSES
    )
    if date_str:
        parsed_date = parse_iso_date(date_str)
        if parsed_date:
            base_qs = base_qs.filter(appointment_date=parsed_date)
        else:
            date_str = ""
    if unit_code and unit_code != "ALL":
        base_qs = base_qs.filter(billing_unit__code=unit_code)
    if doctor_id and doctor_id != "ALL" and doctor_id.isdigit():
        base_qs = base_qs.filter(doctor_id=int(doctor_id))
    if q:
        base_qs = filter_by_search_tokens(
            base_qs,
            q,
            (
                "appointment_no",
                "token_number",
                "patient__uhid",
                "patient__full_name",
                "patient__phone",
                "chief_reason",
                "dental_consultation__chief_complaint",
                "dental_consultation__diagnosis",
                "eye_exam__chief_complaint",
                "eye_exam__diagnosis",
            ),
        )

    in_consult_statuses = Appointment.IN_CARE_STATUSES
    waiting_statuses = Appointment.WAITING_STATUSES

    in_consult_count = base_qs.filter(status__in=in_consult_statuses).count()
    waiting_count = base_qs.filter(status__in=waiting_statuses).count()
    completed_count = base_qs.filter(status=Appointment.Status.COMPLETED).count()
    all_count = base_qs.count()

    qs = base_qs
    if stage == "IN_CONSULT":
        qs = qs.filter(status__in=in_consult_statuses)
    elif stage == "WAITING":
        qs = qs.filter(status__in=waiting_statuses)
    elif stage == "COMPLETED":
        qs = qs.filter(status=Appointment.Status.COMPLETED)

    qs = (
        qs.select_related(
            "patient",
            "patient__medical_profile",
            "billing_unit",
            "doctor",
            "dental_consultation",
            "optometry_workup",
            "eye_exam",
        )
        .prefetch_related("patient__allergies")
        .order_by("-appointment_date", "-consult_started_at", "-updated_at", "-created_at")
    )
    page_obj, page_size = paginate_queryset(request, qs, default_size=25)

    can_view_dental = user.has_any_feature("dental.queue", "dental.clinical") and user.can_access_unit(BillingUnit.Code.DENTAL)
    can_view_eye = user.has_any_feature("eye.queue", "eye.optometry", "eye.exam", "eye.surgery") and user.can_access_unit(BillingUnit.Code.EYE)
    for apt in page_obj:
        _enrich_appointment_clinical_context(apt, user, can_view_dental, can_view_eye)
        dc = getattr(apt, "dental_consultation", None)
        ee = getattr(apt, "eye_exam", None)
        apt.clinical_complaint = (
            (dc.chief_complaint if dc and dc.chief_complaint else "")
            or (ee.chief_complaint if ee and ee.chief_complaint else "")
            or apt.chief_reason
            or ""
        )
        apt.is_prev_day_open = apt.appointment_date < today and apt.status != Appointment.Status.COMPLETED

    return render(
        request,
        "appointments/consultation_list.html",
        {
            "today": today,
            "page_obj": page_obj,
            "page_size": page_size,
            "stage": stage,
            "unit_filter": unit_code,
            "doctor_filter": doctor_id,
            "date_filter": date_str,
            "q": q,
            "clinical_units": accessible_units,
            "doctors": get_clinical_doctors_queryset(user=user),
            "counts": {
                "in_consult": in_consult_count,
                "waiting": waiting_count,
                "completed": completed_count,
                "all": all_count,
            },
        },
    )


@feature_required("appointments.view", "appointments.book", "dental.queue", "dental.clinical", "eye.queue", "eye.optometry", "eye.exam")
@require_POST
def call_next_token_view(request, unit_id):
    """Call the earliest waiting patient token for a hospital unit."""
    unit = get_object_or_404(BillingUnit, pk=unit_id, is_active=True, is_clinical=True)
    if not request.user.can_access_unit(unit):
        raise PermissionDenied("You do not have access to this hospital unit.")
    today = timezone.localdate()
    now = timezone.now()

    with transaction.atomic():
        next_apt = (
            Appointment.objects.select_for_update()
            .filter(
                billing_unit=unit,
                appointment_date=today,
                status__in=[Appointment.Status.CHECKED_IN, Appointment.Status.OPTOMETRY],
            )
            .order_by("checked_in_at", "token_number", "created_at")
            .first()
        )
        if not next_apt:
            messages.info(request, f"No patients currently waiting in {unit.name}.")
            return redirect("appointments:token_queue")

        if not next_apt.token_number:
            next_apt.token_number = BillingUnit.allocate_token_number(unit.pk, today)
        next_apt.status = Appointment.Status.CALLED
        next_apt.checked_in_at = next_apt.checked_in_at or now
        next_apt.called_at = now
        next_apt.save(update_fields=["token_number", "status", "checked_in_at", "called_at", "updated_at"])

        log_audit(
            request,
            "APPOINTMENT_CALL_NEXT",
            next_apt,
            f"Called Token {next_apt.token_number} — {next_apt.patient.full_name} ({unit.name})",
        )
    messages.success(
        request,
        f"Now Calling Token {next_apt.token_number} — {next_apt.patient.full_name} to {next_apt.doctor.display_name}.",
    )
    return redirect("appointments:token_queue")
