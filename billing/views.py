import json
from decimal import Decimal, InvalidOperation
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import ProtectedError, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.mixins import feature_required
from accounts.models import User
from appointments.forms import (
    get_clinical_doctors_queryset,
    get_default_doctor_for_unit,
    get_unit_doctors_map,
)
from appointments.models import Appointment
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
from .forms import BillableOrderForm, PaymentTransactionForm, ServiceItemForm
from .models import BillableOrder, Invoice, InvoiceItem, PaymentTransaction, ServiceItem


@feature_required("billing.orders", "billing.create_invoice")
def pending_orders_view(request):
    """Display doctor/reception billable orders waiting to be invoiced per BillingUnit."""
    accessible_units = request.user.accessible_billing_units().filter(is_billing_active=True)
    unit_code = (request.GET.get("unit") or "ALL").strip()
    q = (request.GET.get("q") or "").strip()

    qs = BillableOrder.objects.filter(
        status=BillableOrder.Status.PENDING,
        billing_unit__in=accessible_units,
    ).select_related("patient", "billing_unit", "service_item", "ordered_by", "appointment")

    if unit_code and unit_code != "ALL":
        qs = qs.filter(billing_unit__code=unit_code)
    if q:
        qs = filter_by_search_tokens(
            qs,
            q,
            ("patient__uhid", "patient__full_name", "patient__phone", "patient__alt_phone", "description"),
        )

    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    group_orders = {}
    for ord_obj in page_obj.object_list:
        key = (ord_obj.patient_id, ord_obj.billing_unit_id)
        group_orders.setdefault(key, []).append(str(ord_obj.pk))
    for ord_obj in page_obj.object_list:
        ids = group_orders.get((ord_obj.patient_id, ord_obj.billing_unit_id), [])
        ord_obj.same_group_count = len(ids)
        ord_obj.same_group_query = "&".join(f"orders={oid}" for oid in ids)
    return render(
        request,
        "billing/pending_orders.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "accessible_units": accessible_units,
            "unit_filter": unit_code,
            "q": q,
        },
    )


def _get_manageable_pending_order(request, pk):
    order = get_object_or_404(
        BillableOrder.objects.select_related("patient", "billing_unit", "service_item", "invoice"),
        pk=pk,
    )
    if not request.user.can_access_unit(order.billing_unit):
        raise PermissionDenied("You cannot manage pending orders outside your assigned hospital units.")
    return order


@feature_required("billing.orders", "billing.create_invoice", "dental.clinical", "eye.exam")
def pending_order_edit_view(request, pk):
    """Edit an unbilled PENDING BillableOrder's catalog item, description, quantity, price, or tax."""
    if not (
        request.user.has_any_feature("billing.orders", "billing.create_invoice")
        or request.user.is_consulting_doctor
    ):
        raise PermissionDenied("Only authorized billing staff or consulting doctors can edit billable orders.")
    order = _get_manageable_pending_order(request, pk)
    next_url = safe_next_url(request, reverse("billing:pending_orders"))

    if order.status != BillableOrder.Status.PENDING or order.invoice_id is not None:
        messages.error(request, "Only unbilled pending orders can be edited.")
        return modal_or_redirect(request, next_url)

    form = BillableOrderForm(request.POST or None, instance=order, billing_unit=order.billing_unit)
    if request.user.has_feature("billing.services"):
        attach_quick_add(
            form.fields["service_item"],
            f"{reverse('billing:service_create')}?inline=1&unit={order.billing_unit_id}",
            "Add New Catalogue Service",
            size="md",
        )

    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            updated = form.save()
            log_audit(
                request,
                "BILLABLE_ORDER_UPDATED",
                updated,
                f"Updated pending order '{updated.description}' (Qty {updated.quantity}, ₹{updated.estimated_total}) for {updated.patient.uhid}",
            )
            messages.success(request, f"Updated pending order '{updated.description}'.")
            return modal_or_redirect(request, next_url)
        status_code = 422

    unit_services_meta = {
        str(s.pk): {"name": s.name, "price": str(s.default_price), "tax": str(s.tax_percent)}
        for s in form.fields["service_item"].queryset
    }
    return modal_or_page_render(
        request,
        "billing/_order_modal.html",
        "billing/service_form.html",
        {
            "form": form,
            "order": order,
            "service_meta_json": json.dumps(unit_services_meta),
            "next_url": next_url,
            "cancel_url": next_url,
            "modal_size_class": "max-w-xl",
        },
        status=status_code,
    )


@feature_required("billing.orders", "billing.create_invoice", "dental.clinical", "eye.exam")
def pending_order_delete_view(request, pk):
    """Confirm and safely remove an unbilled PENDING BillableOrder."""
    if not (
        request.user.has_any_feature("billing.orders", "billing.create_invoice")
        or request.user.is_consulting_doctor
    ):
        raise PermissionDenied("Only authorized billing staff or consulting doctors can remove billable orders.")
    order = _get_manageable_pending_order(request, pk)
    next_url = safe_next_url(request, reverse("billing:pending_orders"))
    can_delete = order.status == BillableOrder.Status.PENDING and order.invoice_id is None

    if request.method == "POST":
        if not can_delete:
            messages.error(request, "Cannot remove this order because it is already billed or closed.")
            return modal_or_redirect(request, next_url)
        desc = order.description
        uhid = order.patient.uhid
        est = order.estimated_total
        unit_title = order.billing_unit.billing_title
        order.delete()
        log_audit(
            request,
            "BILLABLE_ORDER_DELETED",
            None,
            f"Removed pending order '{desc}' (₹{est}) for {uhid} under {unit_title}",
        )
        messages.success(request, f"Removed pending order '{desc}' ({uhid}).")
        return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "billing/_order_delete_modal.html",
        "billing/service_form.html",
        {
            "order": order,
            "can_delete": can_delete,
            "next_url": next_url,
            "cancel_url": next_url,
        },
    )


@feature_required("billing.invoices", "billing.create_invoice")
def invoice_list_view(request):
    accessible_units = request.user.accessible_billing_units().filter(is_billing_active=True)
    unit_code = (request.GET.get("unit") or "ALL").strip()
    status = (request.GET.get("status") or "ALL").strip()
    date_str = (request.GET.get("date") or "").strip()
    q = (request.GET.get("q") or "").strip()

    qs = Invoice.objects.filter(billing_unit__in=accessible_units).select_related(
        "billing_unit", "patient", "doctor", "created_by"
    )
    if unit_code and unit_code != "ALL":
        qs = qs.filter(billing_unit__code=unit_code)
    if status == "PENDING_DUE":
        qs = qs.filter(due_amount__gt=0).exclude(status=Invoice.Status.CANCELLED)
    elif status and status != "ALL":
        qs = qs.filter(status=status)
    if date_str:
        parsed_date = parse_iso_date(date_str)
        if parsed_date:
            qs = qs.filter(invoice_date=parsed_date)
        else:
            date_str = ""
    if q:
        qs = filter_by_search_tokens(
            qs,
            q,
            ("invoice_number", "patient__uhid", "patient__full_name", "patient__phone", "patient__alt_phone"),
        )

    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    status_choices = [
        ("PENDING_DUE", "Pending Dues (Unpaid + Partial)"),
        *Invoice.Status.choices,
    ]
    return render(
        request,
        "billing/invoice_list.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "accessible_units": accessible_units,
            "unit_filter": unit_code,
            "status_filter": status,
            "date_filter": date_str,
            "q": q,
            "status_choices": status_choices,
        },
    )


BILLING_ORDER_CREATOR_FEATURES = (
    "billing.create_invoice",
    "billing.orders",
    "dental.clinical",
    "eye.optometry",
    "eye.exam",
    "eye.surgery",
)


def _patient_unit_billing_snapshot(patient, unit, user):
    """Return existing non-cancelled invoices and recent clinical visits for patient+unit."""
    if not patient or not unit or not user.can_access_unit(unit):
        return {"recent_invoices": [], "recent_appointments": []}
    inv_qs = (
        Invoice.objects.filter(patient=patient, billing_unit=unit)
        .exclude(status=Invoice.Status.CANCELLED)
        .order_by("-created_at")[:8]
    )
    recent_invoices = [
        {
            "id": str(inv.pk),
            "invoice_number": inv.invoice_number,
            "date": inv.invoice_date.strftime("%d %b %Y"),
            "net_total": str(inv.net_total),
            "paid_amount": str(inv.paid_amount),
            "due_amount": str(inv.due_amount),
            "status_display": inv.get_status_display(),
            "can_edit": inv.can_user_edit(user),
            "detail_url": reverse("billing:invoice_detail", args=[inv.pk]),
            "edit_url": reverse("billing:invoice_edit", args=[inv.pk]),
        }
        for inv in inv_qs
    ]
    apt_qs = (
        Appointment.objects.filter(patient=patient, billing_unit=unit)
        .exclude(status__in=[Appointment.Status.CANCELLED, Appointment.Status.RESCHEDULED])
        .select_related("doctor")
        .order_by("-appointment_date", "-created_at")[:15]
    )
    recent_appointments = [
        {
            "id": str(a.pk),
            "label": f"{a.appointment_no} • {a.appointment_date.strftime('%d %b %Y')} • {a.doctor.display_name if a.doctor else 'Doctor'} ({a.get_status_display()})",
        }
        for a in apt_qs
    ]
    return {
        "recent_invoices": recent_invoices,
        "recent_appointments": recent_appointments,
    }


@feature_required(*BILLING_ORDER_CREATOR_FEATURES)
def invoice_create_view(request):
    """Create a unit-isolated invoice OR queue billable items to the Billing Counter."""
    can_generate_invoice = request.user.has_feature("billing.create_invoice")
    accessible_units = list(
        request.user.accessible_billing_units().filter(is_billing_active=True).order_by("display_order")
    )
    selected_patient = None
    selected_unit = accessible_units[0] if accessible_units else None
    selected_apt = None
    requested_doctor_id = None
    prefill_orders = []
    prefill_custom_lines = []
    auto_loaded_pending = False
    other_pending_count = 0
    initial_notes = (request.POST.get("notes") or "").strip() if request.method == "POST" else ""
    plan_obj = None
    surgery_obj = None

    if request.GET.get("apt"):
        selected_apt = Appointment.objects.select_related("patient", "billing_unit", "doctor").filter(
            pk=request.GET.get("apt")
        ).first()
        if selected_apt:
            selected_patient = selected_apt.patient
            if any(u.pk == selected_apt.billing_unit_id for u in accessible_units):
                selected_unit = selected_apt.billing_unit

    if request.GET.get("plan") and str(request.GET.get("plan")).isdigit():
        from dental.models import DentalTreatmentPlan

        plan_cand = (
            DentalTreatmentPlan.objects.select_related(
                "patient", "service_item", "consultation__appointment", "consultation__dentist"
            )
            .filter(pk=int(request.GET.get("plan")))
            .first()
        )
        if plan_cand and request.user.can_access_unit(BillingUnit.Code.DENTAL):
            dental_u = next((u for u in accessible_units if u.code == BillingUnit.Code.DENTAL), None)
            if dental_u:
                plan_obj = plan_cand
                selected_patient = plan_cand.patient
                selected_unit = dental_u
                selected_apt = selected_apt or plan_cand.consultation.appointment
                if plan_cand.consultation and plan_cand.consultation.dentist_id:
                    requested_doctor_id = plan_cand.consultation.dentist_id

    if not plan_obj and request.GET.get("surgery") and str(request.GET.get("surgery")).isdigit():
        from ophthalmology.models import EyeSurgeryRecord

        surg_cand = (
            EyeSurgeryRecord.objects.select_related(
                "patient", "service_item", "eye_exam__appointment", "surgeon"
            )
            .filter(pk=int(request.GET.get("surgery")))
            .first()
        )
        if surg_cand and request.user.can_access_unit(BillingUnit.Code.EYE):
            eye_u = next((u for u in accessible_units if u.code == BillingUnit.Code.EYE), None)
            if eye_u:
                surgery_obj = surg_cand
                selected_patient = surg_cand.patient
                selected_unit = eye_u
                if not selected_apt and surg_cand.eye_exam:
                    selected_apt = surg_cand.eye_exam.appointment
                if surg_cand.surgeon_id:
                    requested_doctor_id = surg_cand.surgeon_id

    if not selected_patient and request.GET.get("patient"):
        selected_patient = Patient.objects.filter(pk=request.GET.get("patient")).first()
    if request.GET.get("unit"):
        u = next((x for x in accessible_units if str(x.pk) == request.GET.get("unit") or x.code == request.GET.get("unit")), None)
        if u:
            selected_unit = u
    if request.GET.get("doctor") and str(request.GET.get("doctor")).isdigit():
        requested_doctor_id = int(request.GET.get("doctor"))

    order_ids = request.GET.getlist("orders")
    explicit_orders_mode = bool(order_ids)
    explicit_item_scope = bool(order_ids or plan_obj or surgery_obj)
    if order_ids:
        prefill_orders = list(
            BillableOrder.objects.filter(
                pk__in=order_ids,
                status=BillableOrder.Status.PENDING,
                billing_unit__in=accessible_units,
            ).select_related("patient", "billing_unit", "service_item", "appointment")
        )
        if prefill_orders:
            selected_patient = prefill_orders[0].patient
            selected_unit = prefill_orders[0].billing_unit
            # Enforce single billing unit across selected orders
            prefill_orders = [o for o in prefill_orders if o.billing_unit_id == selected_unit.pk and o.patient_id == selected_patient.pk]
    elif request.method == "GET" and selected_patient:
        pat_pending = list(
            BillableOrder.objects.filter(
                patient=selected_patient,
                status=BillableOrder.Status.PENDING,
                billing_unit__in=accessible_units,
            )
            .select_related("patient", "billing_unit", "service_item", "appointment")
            .order_by("created_at")
        )
        if plan_obj and selected_unit:
            unit_pending = [o for o in pat_pending if o.billing_unit_id == selected_unit.pk]
            matched = [
                o
                for o in unit_pending
                if (plan_obj.service_item_id and o.service_item_id == plan_obj.service_item_id)
                or (plan_obj.procedure_name and plan_obj.procedure_name.lower() in o.description.lower())
            ]
            if matched:
                prefill_orders = matched
                auto_loaded_pending = True
                other_pending_count = max(0, len(unit_pending) - len(matched))
            else:
                other_pending_count = len(unit_pending)
                fee = plan_obj.estimated_cost if (plan_obj.estimated_cost and plan_obj.estimated_cost > Decimal("0.00")) else (
                    plan_obj.service_item.default_price if plan_obj.service_item else Decimal("0.00")
                )
                tax = plan_obj.service_item.tax_percent if plan_obj.service_item else Decimal("0.00")
                desc = plan_obj.procedure_name
                if plan_obj.tooth_numbers:
                    desc = f"{desc} (Teeth: {plan_obj.tooth_numbers})"
                prefill_custom_lines.append(
                    {
                        "service_item_id": str(plan_obj.service_item_id or ""),
                        "service_name": plan_obj.service_item.name if plan_obj.service_item_id else "",
                        "description": desc[:220],
                        "quantity": 1,
                        "unit_price": fee,
                        "tax_percent": tax,
                        "line_total": (fee + (fee * tax / Decimal("100.00"))).quantize(Decimal("0.01")),
                    }
                )
            initial_notes = initial_notes or f"Dental Treatment Plan: {plan_obj.procedure_name}"
        elif surgery_obj and selected_unit:
            unit_pending = [o for o in pat_pending if o.billing_unit_id == selected_unit.pk]
            matched = [
                o
                for o in unit_pending
                if (surgery_obj.service_item_id and o.service_item_id == surgery_obj.service_item_id)
                or (surgery_obj.procedure_name and surgery_obj.procedure_name.lower() in o.description.lower())
            ]
            if matched:
                prefill_orders = matched
                auto_loaded_pending = True
                other_pending_count = max(0, len(unit_pending) - len(matched))
            else:
                other_pending_count = len(unit_pending)
                fee = surgery_obj.service_item.default_price if surgery_obj.service_item else Decimal("0.00")
                tax = surgery_obj.service_item.tax_percent if surgery_obj.service_item else Decimal("0.00")
                desc = f"{surgery_obj.procedure_name} ({surgery_obj.eye_side})"
                prefill_custom_lines.append(
                    {
                        "service_item_id": str(surgery_obj.service_item_id or ""),
                        "service_name": surgery_obj.service_item.name if surgery_obj.service_item_id else "",
                        "description": desc[:220],
                        "quantity": 1,
                        "unit_price": fee,
                        "tax_percent": tax,
                        "line_total": (fee + (fee * tax / Decimal("100.00"))).quantize(Decimal("0.01")),
                    }
                )
            initial_notes = initial_notes or f"Eye Surgery / OT: {surgery_obj.procedure_name} ({surgery_obj.eye_side})"
        elif pat_pending:
            if not request.GET.get("unit") and not selected_apt and selected_unit:
                if not any(o.billing_unit_id == selected_unit.pk for o in pat_pending):
                    selected_unit = pat_pending[0].billing_unit
            if selected_unit:
                prefill_orders = [o for o in pat_pending if o.billing_unit_id == selected_unit.pk]
                if selected_apt:
                    apt_first = [o for o in prefill_orders if o.appointment_id == selected_apt.pk]
                    other = [o for o in prefill_orders if o.appointment_id != selected_apt.pk]
                    prefill_orders = apt_first + other
                auto_loaded_pending = bool(prefill_orders)

    next_url = safe_next_url(request, "")
    error_message = None
    status_code = 200
    discount_val_str = "0"
    discount_reason_val = ""
    initial_pay_type_val = PaymentTransaction.TransactionType.PAYMENT
    initial_pay_mode_val = PaymentTransaction.PaymentMode.CASH
    initial_pay_amt_val = ""
    initial_pay_ref_val = ""

    if request.method == "POST":
        submit_action = (request.POST.get("submit_action") or ("create_invoice" if can_generate_invoice else "send_to_billing")).strip()
        if submit_action != "send_to_billing" and not can_generate_invoice:
            raise PermissionDenied("You do not have permission to generate final invoices. Use Send to Billing Counter instead.")

        unit_id = (request.POST.get("billing_unit") or "").strip()
        patient_id = (request.POST.get("patient") or "").strip()
        if not unit_id.isdigit():
            raise PermissionDenied("Valid billing unit is required.")
        unit = get_object_or_404(BillingUnit, pk=int(unit_id), is_active=True, is_billing_active=True)
        selected_unit = unit
        if not request.user.can_access_unit(unit):
            fallback = reverse("billing:invoice_list") if can_generate_invoice else reverse("patients:patient_list")
            messages.error(request, f"You are not authorized to bill under {unit.billing_title}.")
            return modal_or_redirect(request, next_url or fallback)

        doctor_raw = (request.POST.get("doctor") or "").strip()
        doctor_id = int(doctor_raw) if doctor_raw.isdigit() else None
        if doctor_id:
            requested_doctor_id = doctor_id
        apt_raw = (request.POST.get("appointment") or "").strip()
        apt_id = int(apt_raw) if apt_raw.isdigit() else None
        if apt_id:
            selected_apt = Appointment.objects.filter(pk=apt_id).first()

        discount_val_str = (request.POST.get("discount_amount") or "0").strip()
        discount_reason_val = (request.POST.get("discount_reason") or "").strip()[:200]
        initial_notes = (request.POST.get("notes") or "").strip()
        initial_pay_type_val = (request.POST.get("initial_payment_type") or PaymentTransaction.TransactionType.PAYMENT).strip()
        initial_pay_mode_val = (request.POST.get("initial_payment_mode") or PaymentTransaction.PaymentMode.CASH).strip()
        initial_pay_amt_val = (request.POST.get("initial_payment_amount") or "").strip()
        initial_pay_ref_val = (request.POST.get("initial_payment_ref") or "").strip()[:80]

        descriptions = request.POST.getlist("item_description")
        service_ids = request.POST.getlist("item_service_id")
        row_order_ids = request.POST.getlist("row_order_id")
        quantities = request.POST.getlist("item_quantity")
        prices = request.POST.getlist("item_price")
        taxes = request.POST.getlist("item_tax")

        valid_lines = []
        posted_custom_preview = []
        est_gross = Decimal("0.00")
        row_parse_error = False
        service_unit_error = False
        for idx, desc in enumerate(descriptions):
            desc = (desc or "").strip()
            if not desc:
                continue
            raw_qty = (quantities[idx] if idx < len(quantities) else "1").strip()
            raw_price = (prices[idx] if idx < len(prices) else "0").strip()
            raw_tax = (taxes[idx] if idx < len(taxes) else "0").strip()
            raw_srv = (service_ids[idx] if idx < len(service_ids) else "").strip()
            raw_oid = (row_order_ids[idx] if idx < len(row_order_ids) else "").strip()

            srv = None
            if raw_srv:
                if raw_srv.isdigit():
                    srv = ServiceItem.objects.filter(pk=int(raw_srv), billing_unit=unit).first()
                if srv is None:
                    service_unit_error = True

            try:
                qty = int(raw_qty or "1")
                price = Decimal(raw_price or "0")
                tax_pct = Decimal(raw_tax or "0")
                if qty < 1 or price < Decimal("0.00") or tax_pct < Decimal("0.00"):
                    row_parse_error = True
                    posted_custom_preview.append(
                        {
                            "row_order_id": raw_oid if raw_oid.isdigit() else "",
                            "service_item_id": str(srv.pk) if srv else "",
                            "service_name": srv.name if srv else "",
                            "description": desc,
                            "quantity": raw_qty or "1",
                            "unit_price": raw_price or "0",
                            "tax_percent": raw_tax or "0",
                            "line_total": "0.00",
                        }
                    )
                    continue
            except (ValueError, InvalidOperation):
                row_parse_error = True
                posted_custom_preview.append(
                    {
                        "row_order_id": raw_oid if raw_oid.isdigit() else "",
                        "service_item_id": str(srv.pk) if srv else "",
                        "service_name": srv.name if srv else "",
                        "description": desc,
                        "quantity": raw_qty or "1",
                        "unit_price": raw_price or "0",
                        "tax_percent": raw_tax or "0",
                        "line_total": "0.00",
                    }
                )
                continue

            oid = int(raw_oid) if raw_oid.isdigit() else None
            valid_lines.append((srv, desc, qty, price, tax_pct, oid))
            line_base = (price * qty).quantize(Decimal("0.01"))
            line_tax = (line_base * tax_pct / Decimal("100.00")).quantize(Decimal("0.01"))
            line_tot = (line_base + line_tax).quantize(Decimal("0.01"))
            est_gross += line_tot
            posted_custom_preview.append(
                {
                    "row_order_id": str(oid) if oid else "",
                    "service_item_id": str(srv.pk) if srv else "",
                    "service_name": srv.name if srv else "",
                    "description": desc,
                    "quantity": qty,
                    "unit_price": price,
                    "tax_percent": tax_pct,
                    "line_total": line_tot,
                }
            )

        if not patient_id or not patient_id.isdigit():
            error_message = "Please select a patient first."
            status_code = 422
            if posted_custom_preview:
                prefill_orders = []
                prefill_custom_lines = posted_custom_preview
        else:
            patient = get_object_or_404(Patient, pk=int(patient_id))
            selected_patient = patient

            discount_amount = Decimal("0.00")
            discount_invalid = False
            try:
                discount_amount = Decimal(discount_val_str or "0")
                if discount_amount < 0:
                    discount_invalid = True
            except InvalidOperation:
                discount_invalid = True

            if row_parse_error:
                error_message = "Please enter valid whole quantities (>= 1), prices, and tax percentages on all rows."
                status_code = 422
            elif service_unit_error:
                error_message = "Selected catalog service does not belong to this invoice's billing unit."
                status_code = 422
            elif not valid_lines:
                error_message = "Please add at least one billable item."
                status_code = 422
            elif discount_invalid and submit_action != "send_to_billing":
                error_message = "Please enter a valid non-negative discount amount."
                status_code = 422
            elif submit_action == "send_to_billing":
                apt_obj = Appointment.objects.filter(pk=apt_id).first() if apt_id else None
                created_orders = []
                updated_orders = 0
                with transaction.atomic():
                    for srv, desc, qty, price, tax_pct, oid in valid_lines:
                        if oid:
                            existing_ord = BillableOrder.objects.select_for_update().filter(
                                pk=oid,
                                patient=patient,
                                billing_unit=unit,
                                status=BillableOrder.Status.PENDING,
                            ).first()
                            if existing_ord:
                                existing_ord.service_item = srv
                                existing_ord.description = desc[:220]
                                existing_ord.quantity = qty
                                existing_ord.unit_price = price
                                existing_ord.tax_percent = tax_pct
                                existing_ord.save(
                                    update_fields=[
                                        "service_item",
                                        "description",
                                        "quantity",
                                        "unit_price",
                                        "tax_percent",
                                        "updated_at",
                                    ]
                                )
                                updated_orders += 1
                                continue
                        created_orders.append(
                            BillableOrder.objects.create(
                                patient=patient,
                                appointment=apt_obj,
                                billing_unit=unit,
                                service_item=srv,
                                description=desc[:220],
                                quantity=qty,
                                unit_price=price,
                                tax_percent=tax_pct,
                                ordered_by=request.user,
                                status=BillableOrder.Status.PENDING,
                            )
                        )
                    log_audit(
                        request,
                        "SENT_TO_BILLING_QUEUE",
                        patient,
                        f"Queued +{len(created_orders)} / updated {updated_orders} item(s) under {unit.billing_title} for {patient.uhid}",
                    )
                messages.success(
                    request,
                    f"Saved {len(created_orders) + updated_orders} billable item(s) for {patient.full_name} ({unit.billing_title}).",
                )
                if next_url:
                    target = next_url
                elif request.user.has_any_feature("billing.orders", "billing.create_invoice"):
                    target = f"{reverse('billing:pending_orders')}?unit={unit.code}"
                else:
                    target = f"{reverse('patients:patient_detail', args=[patient.pk])}?tab=tab-billing"
                return modal_or_redirect(request, target)
            else:
                max_pct = request.user.max_discount_percent or Decimal("0.00")
                if not request.user.is_full_developer and est_gross > 0 and discount_amount > 0:
                    allowed_amt = (est_gross * max_pct / Decimal("100.00")).quantize(Decimal("0.01"))
                    if discount_amount > allowed_amt:
                        error_message = f"Discount ₹{discount_amount} exceeds your role cap of {max_pct}% (₹{allowed_amt})."
                        status_code = 422

                allowed_pay_types = (
                    PaymentTransaction.TransactionType.PAYMENT,
                    PaymentTransaction.TransactionType.ADVANCE,
                )
                if initial_pay_type_val not in allowed_pay_types:
                    initial_pay_type_val = PaymentTransaction.TransactionType.PAYMENT
                if initial_pay_mode_val not in PaymentTransaction.PaymentMode.values:
                    initial_pay_mode_val = PaymentTransaction.PaymentMode.CASH

                initial_pay_amt = Decimal("0.00")
                if not error_message and initial_pay_amt_val:
                    try:
                        initial_pay_amt = Decimal(initial_pay_amt_val)
                        est_net = max(Decimal("0.00"), est_gross - min(discount_amount, est_gross)).quantize(Decimal("0.01"))
                        if initial_pay_amt < 0:
                            error_message = "Amount received cannot be negative."
                            status_code = 422
                        elif initial_pay_amt > est_net:
                            error_message = f"Amount received ₹{initial_pay_amt} exceeds Net Payable (₹{est_net})."
                            status_code = 422
                    except InvalidOperation:
                        error_message = "Please enter a valid payment amount."
                        status_code = 422

            if not error_message and submit_action != "send_to_billing":
                posted_order_ids = list(
                    dict.fromkeys(
                        int(str(oid).strip())
                        for oid in (
                            request.POST.getlist("fulfilled_order_ids") + row_order_ids
                        )
                        if str(oid).strip().isdigit()
                    )
                )
                invoice = None
                init_tx = None
                with transaction.atomic():
                    if posted_order_ids:
                        pending_orders_qs = BillableOrder.objects.select_for_update().filter(
                            pk__in=posted_order_ids,
                            billing_unit=unit,
                            patient=patient,
                            status=BillableOrder.Status.PENDING,
                        )
                        if pending_orders_qs.count() != len(posted_order_ids):
                            error_message = "Selected pending orders have already been billed."
                            status_code = 422
                    if not error_message:
                        apt_for_inv = Appointment.objects.filter(pk=apt_id).first() if apt_id else None
                        if not apt_for_inv and posted_order_ids:
                            first_ord = (
                                BillableOrder.objects.filter(pk__in=posted_order_ids, appointment__isnull=False)
                                .select_related("appointment")
                                .first()
                            )
                            if first_ord:
                                apt_for_inv = first_ord.appointment
                        invoice = Invoice.objects.create(
                            billing_unit=unit,
                            patient=patient,
                            appointment=apt_for_inv,
                            doctor=User.objects.filter(pk=doctor_id).first() if doctor_id else None,
                            invoice_date=timezone.localdate(),
                            discount_amount=discount_amount,
                            discount_reason=discount_reason_val,
                            notes=initial_notes,
                            created_by=request.user,
                        )

                        for srv, desc, qty, price, tax_pct, _oid in valid_lines:
                            InvoiceItem.objects.create(
                                invoice=invoice,
                                service_item=srv,
                                description=desc[:220],
                                quantity=qty,
                                unit_price=price,
                                tax_percent=tax_pct,
                            )

                        invoice.recalculate_totals()

                        if posted_order_ids:
                            BillableOrder.objects.filter(
                                pk__in=posted_order_ids,
                                billing_unit=unit,
                                patient=patient,
                                status=BillableOrder.Status.PENDING,
                            ).update(status=BillableOrder.Status.BILLED, invoice=invoice)

                        if initial_pay_amt > 0:
                            init_tx = PaymentTransaction.objects.create(
                                invoice=invoice,
                                transaction_type=initial_pay_type_val,
                                payment_mode=initial_pay_mode_val,
                                amount=initial_pay_amt,
                                reference_no=initial_pay_ref_val,
                                received_by=request.user,
                            )

                        log_audit(
                            request,
                            "INVOICE_CREATED",
                            invoice,
                            f"Issued {invoice.invoice_number} under {unit.billing_title} for ₹{invoice.net_total}",
                        )

                if invoice is not None:
                    from notifications.services import trigger_auto_notification
                    trigger_auto_notification("INVOICE_CREATED", obj=invoice, user=request.user)
                    if init_tx is not None:
                        trigger_auto_notification("PAYMENT_RECEIPT", obj=init_tx, user=request.user)
                    messages.success(
                        request,
                        f"Invoice {invoice.invoice_number} generated under '{unit.billing_title}'.",
                    )
                    if request.POST.get("save_and_print") == "1":
                        return modal_or_redirect(request, reverse("billing:invoice_print", args=[invoice.pk]))
                    return modal_or_redirect(request, reverse("billing:invoice_detail", args=[invoice.pk]))

            if error_message and posted_custom_preview:
                prefill_orders = []
                prefill_custom_lines = posted_custom_preview

    unit_services = ServiceItem.objects.filter(
        is_active=True,
        billing_unit__in=accessible_units,
    ).select_related("billing_unit")
    doctors = get_clinical_doctors_queryset(user=request.user)
    selected_doctor_id = None
    if requested_doctor_id and User.objects.filter(pk=requested_doctor_id, is_active=True).exists():
        selected_doctor_id = requested_doctor_id
    elif selected_apt and selected_apt.doctor_id:
        selected_doctor_id = selected_apt.doctor_id
    elif prefill_orders and prefill_orders[0].appointment and prefill_orders[0].appointment.doctor_id:
        selected_doctor_id = prefill_orders[0].appointment.doctor_id
    elif selected_unit:
        default_doc = get_default_doctor_for_unit(selected_unit, user=request.user)
        if default_doc:
            selected_doctor_id = default_doc.pk

    snapshot = _patient_unit_billing_snapshot(selected_patient, selected_unit, request.user)
    default_cancel = reverse("billing:invoice_list") if can_generate_invoice else (
        reverse("billing:pending_orders")
        if request.user.has_feature("billing.orders")
        else (reverse("patients:patient_detail", args=[selected_patient.pk]) if selected_patient else reverse("patients:patient_list"))
    )

    return modal_or_page_render(
        request,
        "billing/_invoice_modal.html",
        "billing/invoice_form.html",
        {
            "accessible_units": accessible_units,
            "selected_unit": selected_unit,
            "selected_patient": selected_patient,
            "selected_apt": selected_apt,
            "selected_doctor_id": selected_doctor_id,
            "prefill_orders": prefill_orders,
            "prefill_custom_lines": prefill_custom_lines,
            "initial_notes": initial_notes,
            "auto_loaded_pending": auto_loaded_pending,
            "other_pending_count": other_pending_count,
            "explicit_orders_mode": explicit_orders_mode,
            "explicit_item_scope": explicit_item_scope,
            "existing_patient_invoices": snapshot["recent_invoices"],
            "patient_recent_appointments": snapshot["recent_appointments"],
            "unit_services": unit_services,
            "doctors": doctors,
            "unit_doctors_json": json.dumps(get_unit_doctors_map(accessible_units, user=request.user)),
            "payment_modes": PaymentTransaction.PaymentMode.choices,
            "can_generate_invoice": can_generate_invoice,
            "next_url": next_url,
            "error_message": error_message,
            "discount_amount_val": discount_val_str,
            "discount_reason_val": discount_reason_val,
            "initial_pay_type_val": initial_pay_type_val,
            "initial_pay_mode_val": initial_pay_mode_val,
            "initial_pay_amt_val": initial_pay_amt_val,
            "initial_pay_ref_val": initial_pay_ref_val,
            "modal_size_class": "max-w-5xl",
            "cancel_url": next_url or default_cancel,
        },
        status=status_code,
    )


def _can_edit_invoice(user, invoice):
    """Single source of truth delegating to Invoice.can_user_edit(user)."""
    return invoice.can_user_edit(user)


@feature_required("billing.invoices", "billing.create_invoice", "billing.cancel_invoice")
def invoice_detail_view(request, pk):
    invoice = get_object_or_404(
        Invoice.objects.select_related("billing_unit", "patient", "doctor", "created_by")
        .prefetch_related("items", "payments__received_by"),
        pk=pk,
    )
    if not request.user.can_access_unit(invoice.billing_unit):
        raise PermissionDenied("You do not have access to this billing unit.")

    can_modify_payments = invoice.status != Invoice.Status.CANCELLED and (
        request.user.has_feature("billing.create_invoice")
        or request.user.has_feature("billing.cancel_invoice")
    )

    if request.method == "POST":
        if not request.user.has_feature("billing.create_invoice"):
            raise PermissionDenied("You do not have permission to record invoice payments.")
        if invoice.status == Invoice.Status.CANCELLED:
            messages.error(request, "Cannot record payment on a cancelled invoice.")
            return redirect("billing:invoice_detail", pk=invoice.pk)

        created_tx = None
        with transaction.atomic():
            locked_invoice = get_object_or_404(
                Invoice.objects.select_for_update(),
                pk=invoice.pk,
            )
            # Reconcile totals from DB rows before validating overpayment / over-refund.
            locked_invoice.recalculate_totals()
            pay_form = PaymentTransactionForm(request.POST, invoice=locked_invoice)
            if pay_form.is_valid():
                tx = pay_form.save(commit=False)
                tx.invoice = locked_invoice
                tx.received_by = request.user
                tx.save()
                log_audit(
                    request,
                    f"INVOICE_{tx.transaction_type}",
                    locked_invoice,
                    f"{tx.receipt_number}: ₹{tx.amount} ({tx.get_payment_mode_display()}) on {locked_invoice.invoice_number}",
                )
                created_tx = tx

        if created_tx is not None:
            if created_tx.transaction_type in (
                PaymentTransaction.TransactionType.PAYMENT,
                PaymentTransaction.TransactionType.ADVANCE,
            ):
                from notifications.services import trigger_auto_notification
                trigger_auto_notification("PAYMENT_RECEIPT", obj=created_tx, user=request.user)
            messages.success(
                request,
                f"Recorded {created_tx.get_transaction_type_display()} of ₹{created_tx.amount} ({created_tx.receipt_number}).",
            )
            return redirect("billing:invoice_detail", pk=invoice.pk)

        # Reload with fresh DB values & payments so summary + table match on validation error.
        invoice = get_object_or_404(
            Invoice.objects.select_related("billing_unit", "patient", "doctor", "created_by")
            .prefetch_related("items", "payments__received_by"),
            pk=invoice.pk,
        )
    else:
        pay_form = PaymentTransactionForm(
            None,
            invoice=invoice,
            initial={"amount": invoice.due_amount if invoice.due_amount > 0 else ""},
        )

    overpaid_amount = max(Decimal("0.00"), invoice.paid_amount - invoice.net_total).quantize(Decimal("0.01"))
    return render(
        request,
        "billing/invoice_detail.html",
        {
            "invoice": invoice,
            "pay_form": pay_form,
            "can_modify_payments": can_modify_payments,
            "can_edit_invoice": _can_edit_invoice(request.user, invoice),
            "overpaid_amount": overpaid_amount,
        },
    )


@feature_required("billing.create_invoice", "billing.cancel_invoice", "billing.orders", "billing.invoices", "dental.clinical", "eye.exam")
def invoice_edit_view(request, pk):
    """Edit/adjust invoice items, prices, doctor, or discount (unpaid for billing desk; partial/paid for doctors & admins)."""
    invoice = get_object_or_404(
        Invoice.objects.select_related("billing_unit", "patient", "doctor")
        .prefetch_related("items__service_item", "payments"),
        pk=pk,
    )
    if not request.user.can_access_unit(invoice.billing_unit):
        raise PermissionDenied("You do not have access to this billing unit.")
    if not (
        request.user.has_any_feature("billing.create_invoice", "billing.cancel_invoice")
        or (request.user.is_consulting_doctor and request.user.has_any_feature("billing.orders", "billing.invoices", "dental.clinical", "eye.exam"))
    ):
        raise PermissionDenied("You do not have permission to edit invoice items.")

    next_url = safe_next_url(request, reverse("billing:invoice_detail", args=[invoice.pk]))
    is_editable = _can_edit_invoice(request.user, invoice)
    error_message = None
    status_code = 200

    editable_lines = [
        {
            "service_item_id": str(it.service_item_id or ""),
            "service_name": it.service_item.name if it.service_item_id else "",
            "description": it.description,
            "quantity": it.quantity,
            "unit_price": it.unit_price,
            "tax_percent": it.tax_percent,
            "line_total": it.line_total,
        }
        for it in invoice.items.all()
    ]
    selected_doctor_id = invoice.doctor_id
    discount_amount = invoice.discount_amount
    discount_reason = invoice.discount_reason
    notes_val = invoice.notes

    if request.method == "POST":
        if not is_editable:
            msg = f"Invoice {invoice.invoice_number} cannot be edited because it already has payments or is {invoice.get_status_display()}."
            if is_modal_request(request):
                error_message = msg
                status_code = 422
            else:
                messages.error(request, msg)
                return redirect(next_url)
        else:
            doctor_raw = (request.POST.get("doctor") or "").strip()
            selected_doctor_id = int(doctor_raw) if doctor_raw.isdigit() else None
            discount_reason = (request.POST.get("discount_reason") or "").strip()[:200]
            notes_val = (request.POST.get("notes") or "").strip()

            try:
                discount_amount = Decimal(request.POST.get("discount_amount") or "0")
                if discount_amount < 0:
                    discount_amount = Decimal("0.00")
            except InvalidOperation:
                discount_amount = Decimal("0.00")

            descriptions = request.POST.getlist("item_description")
            service_ids = request.POST.getlist("item_service_id")
            row_order_ids = request.POST.getlist("row_order_id")
            quantities = request.POST.getlist("item_quantity")
            prices = request.POST.getlist("item_price")
            taxes = request.POST.getlist("item_tax")

            valid_lines = []
            posted_rows = []
            pulled_order_ids = []
            est_gross = Decimal("0.00")
            row_parse_error = False
            for idx, desc in enumerate(descriptions):
                desc = (desc or "").strip()
                if not desc:
                    continue
                raw_qty = (quantities[idx] if idx < len(quantities) else "1").strip()
                raw_price = (prices[idx] if idx < len(prices) else "0").strip()
                raw_tax = (taxes[idx] if idx < len(taxes) else "0").strip()
                srv_id = (service_ids[idx] if idx < len(service_ids) else "").strip()
                srv = None
                if srv_id:
                    if srv_id.isdigit():
                        srv = ServiceItem.objects.filter(pk=int(srv_id), billing_unit=invoice.billing_unit).first()
                    if srv is None:
                        error_message = "Selected catalog service does not belong to this invoice's billing unit."
                        status_code = 422
                raw_oid = (row_order_ids[idx] if idx < len(row_order_ids) else "").strip()
                try:
                    qty = int(raw_qty or "1")
                    price = Decimal(raw_price or "0")
                    tax_pct = Decimal(raw_tax or "0")
                    if qty < 1 or price < Decimal("0.00") or tax_pct < Decimal("0.00"):
                        row_parse_error = True
                        continue
                except (ValueError, InvalidOperation):
                    row_parse_error = True
                    continue
                if raw_oid.isdigit() and int(raw_oid) not in pulled_order_ids:
                    pulled_order_ids.append(int(raw_oid))
                valid_lines.append((srv, desc, qty, price, tax_pct))
                line_base = (price * qty).quantize(Decimal("0.01"))
                line_tax = (line_base * tax_pct / Decimal("100.00")).quantize(Decimal("0.01"))
                line_tot = (line_base + line_tax).quantize(Decimal("0.01"))
                est_gross += line_tot
                posted_rows.append(
                    {
                        "row_order_id": raw_oid if raw_oid.isdigit() else "",
                        "service_item_id": str(srv.pk) if srv else "",
                        "service_name": srv.name if srv else "",
                        "description": desc,
                        "quantity": qty,
                        "unit_price": price,
                        "tax_percent": tax_pct,
                        "line_total": line_tot,
                    }
                )
            if posted_rows:
                editable_lines = posted_rows

            if row_parse_error and not error_message:
                error_message = "Please enter valid whole quantities (>= 1), prices, and tax percentages on all rows."
                status_code = 422

            if not error_message:
                if not valid_lines:
                    error_message = "Please keep at least one billable item on the invoice."
                    status_code = 422
                else:
                    max_pct = request.user.max_discount_percent or Decimal("0.00")
                    if not request.user.is_full_developer and est_gross > 0 and discount_amount > 0:
                        allowed_amt = (est_gross * max_pct / Decimal("100.00")).quantize(Decimal("0.01"))
                        if discount_amount > allowed_amt:
                            error_message = f"Discount ₹{discount_amount} exceeds your role cap of {max_pct}% (₹{allowed_amt})."
                            status_code = 422
                    if not error_message and invoice.refunded_amount > Decimal("0.00"):
                        est_net = max(Decimal("0.00"), est_gross - min(discount_amount, est_gross)).quantize(Decimal("0.01"))
                        if est_net < invoice.refunded_amount:
                            error_message = (
                                f"Net total ₹{est_net} cannot be less than already refunded amount ₹{invoice.refunded_amount}."
                            )
                            status_code = 422

            if not error_message:
                updated_locked = None
                with transaction.atomic():
                    locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
                    if not _can_edit_invoice(request.user, locked):
                        is_editable = False
                        error_message = f"Invoice {locked.invoice_number} is no longer editable."
                        status_code = 422
                    else:
                        est_net_locked = max(Decimal("0.00"), est_gross - min(discount_amount, est_gross)).quantize(Decimal("0.01"))
                        if locked.refunded_amount > Decimal("0.00") and est_net_locked < locked.refunded_amount:
                            error_message = (
                                f"Net total ₹{est_net_locked} cannot be less than already refunded amount ₹{locked.refunded_amount}."
                            )
                            status_code = 422
                        elif pulled_order_ids:
                            pulled_qs = BillableOrder.objects.select_for_update().filter(
                                pk__in=pulled_order_ids,
                                billing_unit=locked.billing_unit,
                                patient=locked.patient,
                                status=BillableOrder.Status.PENDING,
                            )
                            if pulled_qs.count() != len(pulled_order_ids):
                                error_message = "One or more selected pending orders have already been billed."
                                status_code = 422
                    if not error_message:
                        doc_obj = None
                        if selected_doctor_id:
                            cand_doc = User.objects.filter(pk=selected_doctor_id, is_active=True).first()
                            if cand_doc and cand_doc.can_access_unit(locked.billing_unit):
                                doc_obj = cand_doc
                        locked.doctor = doc_obj
                        locked.discount_amount = discount_amount
                        locked.discount_reason = discount_reason
                        locked.notes = notes_val
                        locked.save(update_fields=["doctor", "discount_amount", "discount_reason", "notes", "updated_at"])
                        locked.items.all().delete()
                        for srv, desc, qty, price, tax_pct in valid_lines:
                            InvoiceItem.objects.create(
                                invoice=locked,
                                service_item=srv,
                                description=desc[:220],
                                quantity=qty,
                                unit_price=price,
                                tax_percent=tax_pct,
                            )
                        if pulled_order_ids:
                            BillableOrder.objects.filter(
                                pk__in=pulled_order_ids,
                                billing_unit=locked.billing_unit,
                                patient=locked.patient,
                                status=BillableOrder.Status.PENDING,
                            ).update(status=BillableOrder.Status.BILLED, invoice=locked)
                        locked.recalculate_totals()
                        log_audit(
                            request,
                            "INVOICE_UPDATED",
                            locked,
                            f"Updated invoice {locked.invoice_number} ({len(valid_lines)} item(s), Net ₹{locked.net_total})",
                        )
                        updated_locked = locked
                if updated_locked is not None:
                    messages.success(request, f"Updated invoice {updated_locked.invoice_number} (Net ₹{updated_locked.net_total}).")
                    return modal_or_redirect(request, next_url)
                if not is_modal_request(request):
                    messages.error(request, error_message)
                    return redirect(next_url)

    unit_services = ServiceItem.objects.filter(is_active=True, billing_unit=invoice.billing_unit)
    doctors = get_clinical_doctors_queryset(user=request.user, unit=invoice.billing_unit)
    is_post_payment_revision = bool(is_editable and (invoice.paid_amount > Decimal("0.00") or invoice.payments.exists()))
    unbilled_orders = [
        {
            "id": str(o.pk),
            "service_item_id": str(o.service_item_id or ""),
            "description": o.description,
            "quantity": o.quantity,
            "unit_price": str(o.unit_price),
            "tax_percent": str(o.tax_percent),
            "estimated_total": str(o.estimated_total),
        }
        for o in (
            BillableOrder.objects.filter(
                patient=invoice.patient,
                billing_unit=invoice.billing_unit,
                status=BillableOrder.Status.PENDING,
            )
            .select_related("service_item")
            .order_by("created_at")
        )
    ]
    return modal_or_page_render(
        request,
        "billing/_invoice_edit_modal.html",
        "billing/invoice_form.html",
        {
            "invoice": invoice,
            "is_editable": is_editable,
            "is_post_payment_revision": is_post_payment_revision,
            "editable_lines": editable_lines,
            "unbilled_orders_json": json.dumps(unbilled_orders),
            "unbilled_orders_count": len(unbilled_orders),
            "doctors": doctors,
            "selected_doctor_id": selected_doctor_id,
            "discount_amount": discount_amount,
            "discount_reason": discount_reason,
            "notes_val": notes_val,
            "unit_services": unit_services,
            "next_url": next_url,
            "cancel_url": next_url,
            "error_message": error_message,
            "modal_size_class": "max-w-5xl",
        },
        status=status_code,
    )


@require_POST
@feature_required("billing.create_invoice", "billing.cancel_invoice")
def transaction_delete_view(request, pk, tx_id):
    """Remove an erroneous payment/refund receipt and recalculate invoice totals with audit trail."""
    invoice = get_object_or_404(Invoice, pk=pk)
    if not request.user.can_access_unit(invoice.billing_unit):
        raise PermissionDenied("You do not have access to this billing unit.")
    if invoice.status == Invoice.Status.CANCELLED:
        messages.error(request, "Cannot modify receipts on a cancelled invoice.")
        return redirect("billing:invoice_detail", pk=invoice.pk)

    with transaction.atomic():
        locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if locked.status == Invoice.Status.CANCELLED:
            messages.error(request, "Cannot modify receipts on a cancelled invoice.")
            return redirect("billing:invoice_detail", pk=invoice.pk)
        tx = get_object_or_404(PaymentTransaction, pk=tx_id, invoice=locked)
        if tx.transaction_type in ("PAYMENT", "ADVANCE"):
            other_paid = sum(
                (t.amount for t in locked.payments.exclude(pk=tx.pk) if t.transaction_type in ("PAYMENT", "ADVANCE")),
                Decimal("0.00"),
            )
            total_refunded = sum(
                (t.amount for t in locked.payments.all() if t.transaction_type == "REFUND"),
                Decimal("0.00"),
            )
            if other_paid < total_refunded:
                messages.error(
                    request,
                    f"Cannot remove payment receipt {tx.receipt_number}: ₹{total_refunded} in refund receipt(s) depends on it. Remove the refund receipt first.",
                )
                return redirect("billing:invoice_detail", pk=invoice.pk)
        receipt_no = tx.receipt_number
        amount = tx.amount
        tx_type = tx.get_transaction_type_display()
        mode = tx.get_payment_mode_display()
        tx.delete()
        log_audit(
            request,
            "PAYMENT_TRANSACTION_REMOVED",
            locked,
            f"Removed {tx_type} receipt {receipt_no} (₹{amount}, {mode}) from {locked.invoice_number}",
        )

    messages.success(
        request,
        f"Removed receipt {receipt_no} (₹{amount}). Invoice totals updated.",
    )
    return redirect("billing:invoice_detail", pk=invoice.pk)


@feature_required("billing.invoices", "billing.create_invoice", "billing.cancel_invoice", "patients.view")
def invoice_print_view(request, pk):
    """Print-ready receipt prominently displaying the unit's specific Billing Title."""
    invoice = get_object_or_404(
        Invoice.objects.select_related("billing_unit", "patient", "doctor", "created_by")
        .prefetch_related("items", "payments"),
        pk=pk,
    )
    if not request.user.can_access_unit(invoice.billing_unit):
        raise PermissionDenied("You do not have access to print receipts for this billing unit.")
    return render(request, "billing/invoice_print.html", {"invoice": invoice})


@feature_required("billing.cancel_invoice")
@require_POST
def invoice_cancel_view(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk)
    if not request.user.can_access_unit(invoice.billing_unit):
        raise PermissionDenied("You do not have access to this billing unit.")
    released = 0
    net_paid = Decimal("0.00")
    with transaction.atomic():
        locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if locked.status == Invoice.Status.CANCELLED:
            messages.info(request, f"Invoice {locked.invoice_number} is already cancelled.")
            return redirect("billing:invoice_detail", pk=invoice.pk)
        locked.recalculate_totals()
        net_paid = locked.paid_amount
        locked.status = Invoice.Status.CANCELLED
        locked.due_amount = Decimal("0.00")
        locked.save(update_fields=["status", "due_amount", "updated_at"])
        released = BillableOrder.objects.filter(
            invoice=locked,
            status=BillableOrder.Status.BILLED,
        ).update(status=BillableOrder.Status.PENDING, invoice=None)
        log_audit(
            request,
            "INVOICE_CANCELLED",
            locked,
            f"Cancelled {locked.invoice_number} (released {released} pending order(s); net_paid={net_paid})",
        )
    msg = f"Invoice {invoice.invoice_number} marked as Cancelled."
    if released:
        msg += f" {released} linked pending order(s) released back to Billing Queue."
    if net_paid > Decimal("0.00"):
        msg += f" Note: ₹{net_paid} net payment receipt(s) remain in the ledger — record a Refund if returning money."
    messages.warning(request, msg)
    return redirect("billing:invoice_detail", pk=invoice.pk)


@feature_required("billing.services", "billing.invoices", "billing.orders")
def service_list_view(request):
    accessible_units = request.user.accessible_billing_units()
    unit_code = (request.GET.get("unit") or "ALL").strip()
    q = (request.GET.get("q") or "").strip()
    qs = ServiceItem.objects.select_related("billing_unit").filter(billing_unit__in=accessible_units)
    if unit_code and unit_code != "ALL":
        qs = qs.filter(billing_unit__code=unit_code)
    if q:
        qs = qs.filter(Q(code__icontains=q) | Q(name__icontains=q))
    page_obj, page_size = paginate_queryset(request, qs, default_size=25)
    return render(
        request,
        "billing/service_list.html",
        {
            "page_obj": page_obj,
            "page_size": page_size,
            "unit_filter": unit_code,
            "q": q,
            "units": accessible_units,
        },
    )


def _suggest_service_code(unit_obj):
    prefix = (unit_obj.invoice_prefix if unit_obj and unit_obj.invoice_prefix else "SRV").upper()[:8]
    seq = ServiceItem.objects.filter(billing_unit=unit_obj).count() + 1 if unit_obj else ServiceItem.objects.count() + 1
    while seq < 9999:
        candidate = f"{prefix}-{seq:03d}"[:32]
        if not ServiceItem.objects.filter(code=candidate).exists():
            return candidate
        seq += 1
    return ""


@feature_required("billing.services")
def service_create_view(request):
    is_inline = (request.GET.get("inline") == "1") or (request.POST.get("inline") == "1")
    preset_unit_id = (request.GET.get("unit") or request.POST.get("preset_unit") or "").strip()

    accessible_units = list(request.user.accessible_billing_units())
    initial = {}
    unit_obj = None
    if preset_unit_id and preset_unit_id.isdigit():
        unit_obj = next((u for u in accessible_units if u.pk == int(preset_unit_id)), None)
        if unit_obj:
            initial["billing_unit"] = unit_obj.pk

    if request.method == "GET":
        if request.GET.get("name"):
            initial["name"] = request.GET.get("name").strip()[:180]
        req_cat = (request.GET.get("category") or "").strip().upper()
        if req_cat in {c for c, _ in ServiceItem.Category.choices}:
            initial["category"] = req_cat
        target_unit = unit_obj or (accessible_units[0] if accessible_units else None)
        if target_unit and "billing_unit" not in initial:
            initial["billing_unit"] = target_unit.pk
        suggested_code = _suggest_service_code(target_unit)
        if suggested_code:
            initial["code"] = suggested_code

    unit_code_suggestions = {str(u.pk): _suggest_service_code(u) for u in accessible_units}

    form = ServiceItemForm(request.POST or None, user=request.user, initial=initial)
    if not is_inline and request.user.has_feature("admin.billing_units"):
        attach_quick_add(
            form.fields["billing_unit"],
            f"{reverse('core:billing_unit_create')}?inline=1",
            "Add New Billing Unit",
            size="lg",
        )

    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            if not request.user.can_access_unit(form.cleaned_data["billing_unit"]):
                raise PermissionDenied("You cannot create tariffs for a unit outside your access.")
            srv = form.save()
            log_audit(request, "SERVICE_CREATED", srv, f"Added service {srv.code} — {srv.name}")
            if is_inline:
                return JsonResponse(
                    {
                        "ok": True,
                        "inline": True,
                        "record": {
                            "id": str(srv.pk),
                            "code": srv.code,
                            "name": srv.name,
                            "category": srv.category,
                            "price": str(srv.default_price),
                            "tax": str(srv.tax_percent),
                            "unit_id": str(srv.billing_unit_id),
                            "label": f"{srv.name} (₹{srv.default_price})",
                            "option_label": str(srv),
                            "clinical_label": str(srv),
                        },
                    }
                )
            messages.success(request, f"Service '{srv.name}' added to {srv.billing_unit.name}.")
            return modal_or_redirect(request, reverse("billing:service_list"))
        status_code = 422
    return modal_or_page_render(
        request,
        "billing/_service_modal.html",
        "billing/service_form.html",
        {
            "form": form,
            "is_create": True,
            "is_inline": is_inline,
            "preset_unit_id": preset_unit_id,
            "unit_code_suggestions_json": json.dumps(unit_code_suggestions),
            "cancel_url": reverse("billing:service_list"),
        },
        status=status_code,
    )


@feature_required("billing.services")
def service_edit_view(request, pk):
    srv = get_object_or_404(ServiceItem, pk=pk)
    if not request.user.can_access_unit(srv.billing_unit):
        raise PermissionDenied("You cannot edit tariffs outside your assigned hospital units.")
    form = ServiceItemForm(request.POST or None, instance=srv, user=request.user)
    if request.user.has_feature("admin.billing_units"):
        attach_quick_add(
            form.fields["billing_unit"],
            f"{reverse('core:billing_unit_create')}?inline=1",
            "Add New Billing Unit",
            size="lg",
        )
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            if not request.user.can_access_unit(form.cleaned_data["billing_unit"]):
                raise PermissionDenied("You cannot assign tariffs outside your assigned hospital units.")
            updated = form.save()
            log_audit(request, "SERVICE_UPDATED", updated, f"Updated tariff {updated.code} (₹{updated.default_price})")
            messages.success(request, f"Updated '{updated.name}'.")
            return modal_or_redirect(request, reverse("billing:service_list"))
        status_code = 422
    return modal_or_page_render(
        request,
        "billing/_service_modal.html",
        "billing/service_form.html",
        {"form": form, "service": srv, "is_create": False, "cancel_url": reverse("billing:service_list")},
        status=status_code,
    )


def _service_linked_refs(srv):
    """Return human-readable dependency counts preventing deletion of a ServiceItem."""
    refs = []
    order_cnt = srv.billableorder_set.count()
    inv_cnt = srv.invoiceitem_set.count()
    dental_plan_cnt = srv.dentaltreatmentplan_set.count()
    eye_surg_cnt = srv.eyesurgeryrecord_set.count()
    if order_cnt:
        refs.append(f"{order_cnt} billable order(s)")
    if inv_cnt:
        refs.append(f"{inv_cnt} invoice item(s)")
    if dental_plan_cnt:
        refs.append(f"{dental_plan_cnt} dental treatment plan(s)")
    if eye_surg_cnt:
        refs.append(f"{eye_surg_cnt} eye surgery record(s)")
    return refs


@feature_required("billing.services")
def service_delete_view(request, pk):
    """Show delete confirmation/restriction modal on GET; delete unused ServiceItem on POST."""
    srv = get_object_or_404(ServiceItem, pk=pk)
    if not request.user.can_access_unit(srv.billing_unit):
        raise PermissionDenied("You cannot delete tariffs outside your assigned hospital units.")

    next_url = safe_next_url(request, reverse("billing:service_list"))
    linked_refs = _service_linked_refs(srv)

    if request.method == "POST":
        if linked_refs:
            if is_modal_request(request):
                return modal_or_page_render(
                    request,
                    "billing/_service_delete_modal.html",
                    "billing/service_form.html",
                    {
                        "service": srv,
                        "linked_refs": linked_refs,
                        "can_delete": False,
                        "next_url": next_url,
                        "cancel_url": next_url,
                    },
                    status=422,
                )
            messages.error(
                request,
                f"Cannot delete '{srv.code} — {srv.name}' because it has linked records ({', '.join(linked_refs)}). Edit it and uncheck Active instead.",
            )
            return redirect(next_url)

        code, name = srv.code, srv.name
        try:
            srv.delete()
        except ProtectedError:
            messages.error(
                request,
                f"Cannot delete '{code} — {name}' because it is referenced by existing hospital records.",
            )
            return modal_or_redirect(request, next_url)

        log_audit(request, "SERVICE_DELETED", None, f"Deleted service tariff {code} — {name}")
        messages.success(request, f"Deleted service '{code} — {name}'.")
        return modal_or_redirect(request, next_url)

    return modal_or_page_render(
        request,
        "billing/_service_delete_modal.html",
        "billing/service_form.html",
        {
            "service": srv,
            "linked_refs": linked_refs,
            "can_delete": not linked_refs,
            "next_url": next_url,
            "cancel_url": next_url,
        },
    )


@feature_required("billing.invoices", "billing.create_invoice", "billing.orders", "billing.services", "appointments.book", "dental.clinical", "eye.optometry", "eye.exam", "eye.surgery")
def service_search_json(request):
    """Return active services scoped to a BillingUnit for dynamic invoice rows."""
    unit_id = request.GET.get("unit")
    q = (request.GET.get("q") or "").strip()
    qs = ServiceItem.objects.filter(
        is_active=True, billing_unit__in=request.user.accessible_billing_units()
    )
    if unit_id:
        qs = qs.filter(billing_unit_id=unit_id)
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q))
    data = [
        {
            "id": s.pk,
            "code": s.code,
            "name": s.name,
            "price": str(s.default_price),
            "tax": str(s.tax_percent),
        }
        for s in qs[:200]
    ]
    return JsonResponse({"services": data})


@feature_required(*BILLING_ORDER_CREATOR_FEATURES)
def pending_orders_json(request):
    """Return unbilled PENDING BillableOrders, existing invoices, and visits for patient+unit."""
    patient_id = (request.GET.get("patient") or "").strip()
    unit_id = (request.GET.get("unit") or "").strip()
    if not patient_id.isdigit():
        return JsonResponse({"orders": [], "recent_invoices": [], "recent_appointments": []})
    accessible_units = request.user.accessible_billing_units().filter(is_billing_active=True)
    qs = (
        BillableOrder.objects.filter(
            patient_id=int(patient_id),
            status=BillableOrder.Status.PENDING,
            billing_unit__in=accessible_units,
        )
        .select_related("service_item", "billing_unit", "appointment")
        .order_by("created_at")
    )
    unit_obj = None
    if unit_id.isdigit():
        qs = qs.filter(billing_unit_id=int(unit_id))
        unit_obj = accessible_units.filter(pk=int(unit_id)).first()
    orders = [
        {
            "id": str(o.pk),
            "unit_id": str(o.billing_unit_id),
            "appointment_id": str(o.appointment_id or ""),
            "doctor_id": str(o.appointment.doctor_id or "") if o.appointment_id else "",
            "service_item_id": str(o.service_item_id or ""),
            "service_name": o.service_item.name if o.service_item_id else "",
            "description": o.description,
            "quantity": o.quantity,
            "unit_price": str(o.unit_price),
            "tax_percent": str(o.tax_percent),
            "estimated_total": str(o.estimated_total),
        }
        for o in qs[:100]
    ]
    pat_obj = Patient.objects.filter(pk=int(patient_id)).first()
    snap = _patient_unit_billing_snapshot(pat_obj, unit_obj, request.user)
    return JsonResponse(
        {
            "orders": orders,
            "recent_invoices": snap["recent_invoices"],
            "recent_appointments": snap["recent_appointments"],
        }
    )
