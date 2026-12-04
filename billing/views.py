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
from patients.models import Patient
from .forms import PaymentTransactionForm, ServiceItemForm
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
        qs = qs.filter(invoice_date=date_str)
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


@feature_required(*BILLING_ORDER_CREATOR_FEATURES)
@transaction.atomic
def invoice_create_view(request):
    """Create a unit-isolated invoice OR queue billable items to the Billing Counter."""
    can_generate_invoice = request.user.has_feature("billing.create_invoice")
    accessible_units = list(
        request.user.accessible_billing_units().filter(is_billing_active=True).order_by("display_order")
    )
    selected_patient = None
    selected_unit = accessible_units[0] if accessible_units else None
    prefill_orders = []

    if request.GET.get("patient"):
        selected_patient = Patient.objects.filter(pk=request.GET.get("patient")).first()
    if request.GET.get("unit"):
        u = next((x for x in accessible_units if str(x.pk) == request.GET.get("unit") or x.code == request.GET.get("unit")), None)
        if u:
            selected_unit = u

    order_ids = request.GET.getlist("orders")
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

    next_url = safe_next_url(request, "")
    error_message = None
    status_code = 200

    if request.method == "POST":
        submit_action = (request.POST.get("submit_action") or ("create_invoice" if can_generate_invoice else "send_to_billing")).strip()
        if submit_action != "send_to_billing" and not can_generate_invoice:
            raise PermissionDenied("You do not have permission to generate final invoices. Use Send to Billing Counter instead.")

        unit_id = request.POST.get("billing_unit")
        patient_id = request.POST.get("patient")
        unit = get_object_or_404(BillingUnit, pk=unit_id, is_active=True, is_billing_active=True)
        if not request.user.can_access_unit(unit):
            fallback = reverse("billing:invoice_list") if can_generate_invoice else reverse("patients:patient_list")
            messages.error(request, f"You are not authorized to bill under {unit.billing_title}.")
            return modal_or_redirect(request, next_url or fallback)

        if not patient_id:
            error_message = "Please select a patient first."
            status_code = 422
        else:
            patient = get_object_or_404(Patient, pk=patient_id)
            doctor_id = request.POST.get("doctor") or None
            apt_id = request.POST.get("appointment") or None

            try:
                discount_amount = Decimal(request.POST.get("discount_amount") or "0")
                if discount_amount < 0:
                    discount_amount = Decimal("0.00")
            except InvalidOperation:
                discount_amount = Decimal("0.00")

            descriptions = request.POST.getlist("item_description")
            service_ids = request.POST.getlist("item_service_id")
            quantities = request.POST.getlist("item_quantity")
            prices = request.POST.getlist("item_price")
            taxes = request.POST.getlist("item_tax")

            valid_lines = []
            est_gross = Decimal("0.00")
            for idx, desc in enumerate(descriptions):
                desc = (desc or "").strip()
                if not desc:
                    continue
                try:
                    qty = max(1, int(quantities[idx]))
                    price = max(Decimal("0.00"), Decimal(prices[idx] or "0"))
                    tax_pct = max(Decimal("0.00"), Decimal(taxes[idx] or "0"))
                except (IndexError, ValueError, InvalidOperation):
                    continue
                srv_id = service_ids[idx] if idx < len(service_ids) else ""
                srv = ServiceItem.objects.filter(pk=srv_id, billing_unit=unit).first() if srv_id else None
                valid_lines.append((srv, desc, qty, price, tax_pct))
                line_base = price * qty
                est_gross += line_base + (line_base * tax_pct / Decimal("100.00"))

            if not valid_lines:
                error_message = "Please add at least one billable item."
                status_code = 422
            elif submit_action == "send_to_billing":
                apt_obj = Appointment.objects.filter(pk=apt_id).first() if apt_id else None
                created_orders = []
                for srv, desc, qty, price, tax_pct in valid_lines:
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
                    f"Sent {len(created_orders)} item(s) to Billing Counter under {unit.billing_title} for {patient.uhid}",
                )
                messages.success(
                    request,
                    f"Sent {len(created_orders)} item(s) for {patient.full_name} to Billing Counter ({unit.billing_title}).",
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

                pay_amount_str = (request.POST.get("initial_payment_amount") or "").strip()
                initial_pay_amt = Decimal("0.00")
                if not error_message and pay_amount_str:
                    try:
                        initial_pay_amt = Decimal(pay_amount_str)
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
                invoice = Invoice.objects.create(
                    billing_unit=unit,
                    patient=patient,
                    appointment=Appointment.objects.filter(pk=apt_id).first() if apt_id else None,
                    doctor=User.objects.filter(pk=doctor_id).first() if doctor_id else None,
                    invoice_date=timezone.localdate(),
                    discount_amount=discount_amount,
                    discount_reason=(request.POST.get("discount_reason") or "").strip()[:200],
                    notes=(request.POST.get("notes") or "").strip(),
                    created_by=request.user,
                )

                for srv, desc, qty, price, tax_pct in valid_lines:
                    InvoiceItem.objects.create(
                        invoice=invoice,
                        service_item=srv,
                        description=desc,
                        quantity=qty,
                        unit_price=price,
                        tax_percent=tax_pct,
                    )

                invoice.recalculate_totals()

                posted_order_ids = request.POST.getlist("fulfilled_order_ids")
                if posted_order_ids:
                    BillableOrder.objects.filter(
                        pk__in=posted_order_ids,
                        billing_unit=unit,
                        patient=patient,
                        status=BillableOrder.Status.PENDING,
                    ).update(status=BillableOrder.Status.BILLED, invoice=invoice)

                if initial_pay_amt > 0:
                    PaymentTransaction.objects.create(
                        invoice=invoice,
                        transaction_type=request.POST.get("initial_payment_type") or PaymentTransaction.TransactionType.PAYMENT,
                        payment_mode=request.POST.get("initial_payment_mode") or PaymentTransaction.PaymentMode.CASH,
                        amount=initial_pay_amt,
                        reference_no=(request.POST.get("initial_payment_ref") or "").strip()[:80],
                        received_by=request.user,
                    )

                log_audit(
                    request,
                    "INVOICE_CREATED",
                    invoice,
                    f"Issued {invoice.invoice_number} under {unit.billing_title} for ₹{invoice.net_total}",
                )
                messages.success(
                    request,
                    f"Invoice {invoice.invoice_number} generated under '{unit.billing_title}'.",
                )
                if request.POST.get("save_and_print") == "1":
                    return modal_or_redirect(request, reverse("billing:invoice_print", args=[invoice.pk]))
                return modal_or_redirect(request, reverse("billing:invoice_detail", args=[invoice.pk]))

    unit_services = ServiceItem.objects.filter(
        is_active=True,
        billing_unit__in=accessible_units,
    ).select_related("billing_unit")
    doctors = get_clinical_doctors_queryset(user=request.user)
    selected_doctor_id = None
    if prefill_orders and prefill_orders[0].appointment and prefill_orders[0].appointment.doctor_id:
        selected_doctor_id = prefill_orders[0].appointment.doctor_id
    elif selected_unit:
        default_doc = get_default_doctor_for_unit(selected_unit, user=request.user)
        if default_doc:
            selected_doctor_id = default_doc.pk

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
            "selected_doctor_id": selected_doctor_id,
            "prefill_orders": prefill_orders,
            "unit_services": unit_services,
            "doctors": doctors,
            "unit_doctors_json": json.dumps(get_unit_doctors_map(accessible_units, user=request.user)),
            "payment_modes": PaymentTransaction.PaymentMode.choices,
            "can_generate_invoice": can_generate_invoice,
            "next_url": next_url,
            "error_message": error_message,
            "modal_size_class": "max-w-5xl",
            "cancel_url": next_url or default_cancel,
        },
        status=status_code,
    )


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
                messages.success(
                    request,
                    f"Recorded {tx.get_transaction_type_display()} of ₹{tx.amount} ({tx.receipt_number}).",
                )
                return redirect("billing:invoice_detail", pk=locked_invoice.pk)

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

    return render(
        request,
        "billing/invoice_detail.html",
        {
            "invoice": invoice,
            "pay_form": pay_form,
            "can_modify_payments": can_modify_payments,
        },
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
        tx = get_object_or_404(PaymentTransaction, pk=tx_id, invoice=invoice)
        receipt_no = tx.receipt_number
        amount = tx.amount
        tx_type = tx.get_transaction_type_display()
        mode = tx.get_payment_mode_display()
        tx.delete()
        log_audit(
            request,
            "PAYMENT_TRANSACTION_REMOVED",
            invoice,
            f"Removed {tx_type} receipt {receipt_no} (₹{amount}, {mode}) from {invoice.invoice_number}",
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
    invoice.status = Invoice.Status.CANCELLED
    invoice.due_amount = Decimal("0.00")
    invoice.save(update_fields=["status", "due_amount", "updated_at"])
    log_audit(request, "INVOICE_CANCELLED", invoice, f"Cancelled {invoice.invoice_number}")
    messages.warning(request, f"Invoice {invoice.invoice_number} marked as Cancelled.")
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


@feature_required("billing.services")
def service_create_view(request):
    form = ServiceItemForm(request.POST or None, user=request.user)
    status_code = 200
    if request.method == "POST":
        if form.is_valid():
            if not request.user.can_access_unit(form.cleaned_data["billing_unit"]):
                raise PermissionDenied("You cannot create tariffs for a unit outside your access.")
            srv = form.save()
            log_audit(request, "SERVICE_CREATED", srv, f"Added service {srv.code} — {srv.name}")
            messages.success(request, f"Service '{srv.name}' added to {srv.billing_unit.name}.")
            return modal_or_redirect(request, reverse("billing:service_list"))
        status_code = 422
    return modal_or_page_render(
        request,
        "billing/_service_modal.html",
        "billing/service_form.html",
        {"form": form, "is_create": True, "cancel_url": reverse("billing:service_list")},
        status=status_code,
    )


@feature_required("billing.services")
def service_edit_view(request, pk):
    srv = get_object_or_404(ServiceItem, pk=pk)
    if not request.user.can_access_unit(srv.billing_unit):
        raise PermissionDenied("You cannot edit tariffs outside your assigned hospital units.")
    form = ServiceItemForm(request.POST or None, instance=srv, user=request.user)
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


@feature_required("billing.invoices", "billing.create_invoice", "billing.orders", "billing.services", "dental.clinical", "eye.optometry", "eye.exam", "eye.surgery")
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
