from datetime import date, datetime, time, timedelta
from decimal import Decimal
from django.db.models import Count, F, Q, Sum
from django.utils import timezone

from accounts.models import User
from appointments.forms import get_clinical_doctors_queryset
from appointments.models import Appointment
from billing.models import BillableOrder, Invoice, InvoiceItem, PaymentTransaction
from core.models import BillingUnit
from core.utils import filter_by_search_tokens
from dental.models import DentalConsultation, DentalLabOrder, DentalTreatmentPlan
from ophthalmology.models import EyeClinicalExam, EyeDiagnosticReport, EyeSurgeryRecord, OptometryWorkup
from patients.models import Patient
from prescriptions.models import CrossReferral, MedicinePrescription, OpticalPrescription


REPORT_TABS = (
    ("overview", "Executive Overview"),
    ("financial", "Financial & Services"),
    ("dues", "Pending Dues & Unbilled"),
    ("doctor", "Doctor Performance"),
    ("clinical", "OPD & Clinical Ops"),
    ("patients", "Patient Demographics"),
)

DATE_PRESETS = (
    ("today", "Today"),
    ("yesterday", "Yesterday"),
    ("week", "This Week"),
    ("month", "This Month"),
    ("last_month", "Last Month"),
    ("last_30", "Last 30 Days"),
)

INV_STATUS_FILTER_CHOICES = (
    ("ALL", "All Active Invoices"),
    ("PENDING_DUE", "Pending Dues (Unpaid + Partial)"),
    *Invoice.Status.choices,
)


def _parse_iso_date(val, fallback):
    if not val:
        return fallback
    try:
        return datetime.strptime(val.strip(), "%Y-%m-%d").date()
    except (ValueError, AttributeError):
        return fallback


def _resolve_preset_dates(preset, today):
    if preset == "today":
        return today, today
    if preset == "yesterday":
        y = today - timedelta(days=1)
        return y, y
    if preset == "week":
        start = today - timedelta(days=today.weekday())
        return start, today
    if preset == "month":
        return today.replace(day=1), today
    if preset == "last_month":
        first_this = today.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        return last_prev.replace(day=1), last_prev
    if preset == "last_30":
        return today - timedelta(days=29), today
    return None, None


def _unit_clinical_patient_q(accessible_units):
    """Q predicate scoping Patient records to units accessible by the user."""
    return (
        Q(appointments__billing_unit__in=accessible_units)
        | Q(invoices__billing_unit__in=accessible_units)
        | Q(billable_orders__billing_unit__in=accessible_units)
    )


def parse_report_filters(request):
    today = timezone.localdate()
    default_from = today.replace(day=1)

    preset = (request.GET.get("preset") or "").strip().lower()
    raw_from = request.GET.get("from_date")
    raw_to = request.GET.get("to_date")

    if preset in {p for p, _ in DATE_PRESETS} and not (raw_from or raw_to):
        from_obj, to_obj = _resolve_preset_dates(preset, today)
    elif preset in {p for p, _ in DATE_PRESETS} and request.GET.get("apply_preset") == "1":
        from_obj, to_obj = _resolve_preset_dates(preset, today)
    else:
        from_obj = _parse_iso_date(raw_from, default_from)
        to_obj = _parse_iso_date(raw_to, today)

    if from_obj > to_obj:
        from_obj, to_obj = to_obj, from_obj

    accessible_units = list(
        request.user.accessible_billing_units().order_by("display_order", "name")
    )
    unit_codes = {u.code: u for u in accessible_units}
    raw_unit = (request.GET.get("unit") or "ALL").strip().upper()
    if raw_unit in unit_codes:
        unit_filter = raw_unit
        scoped_units = [unit_codes[raw_unit]]
        selected_unit_obj = unit_codes[raw_unit]
    else:
        unit_filter = "ALL"
        scoped_units = accessible_units
        selected_unit_obj = None

    doctors = list(get_clinical_doctors_queryset(user=request.user))
    doctor_ids = {str(d.pk): d for d in doctors}
    raw_doctor = (request.GET.get("doctor") or "ALL").strip()
    if raw_doctor in doctor_ids:
        doctor_filter = raw_doctor
        selected_doctor_obj = doctor_ids[raw_doctor]
    else:
        doctor_filter = "ALL"
        selected_doctor_obj = None

    valid_modes = {c for c, _ in PaymentTransaction.PaymentMode.choices}
    raw_mode = (request.GET.get("payment_mode") or "ALL").strip().upper()
    payment_mode_filter = raw_mode if raw_mode in valid_modes else "ALL"

    valid_inv_statuses = {c for c, _ in INV_STATUS_FILTER_CHOICES}
    raw_inv_status = (request.GET.get("inv_status") or "ALL").strip().upper()
    inv_status_filter = raw_inv_status if raw_inv_status in valid_inv_statuses else "ALL"

    q = (request.GET.get("q") or "").strip()

    valid_tabs = {k for k, _ in REPORT_TABS}
    raw_tab = (request.GET.get("tab") or "overview").strip().lower()
    active_tab = raw_tab if raw_tab in valid_tabs else "overview"

    tz = timezone.get_current_timezone()
    range_start = timezone.make_aware(datetime.combine(from_obj, time.min), tz)
    range_end = timezone.make_aware(datetime.combine(to_obj + timedelta(days=1), time.min), tz)

    return {
        "today": today,
        "from_date_obj": from_obj,
        "to_date_obj": to_obj,
        "from_date": from_obj.isoformat(),
        "to_date": to_obj.isoformat(),
        "range_start": range_start,
        "range_end": range_end,
        "preset": preset,
        "accessible_units": accessible_units,
        "scoped_units": scoped_units,
        "unit_filter": unit_filter,
        "selected_unit_obj": selected_unit_obj,
        "doctors": doctors,
        "doctor_filter": doctor_filter,
        "selected_doctor_obj": selected_doctor_obj,
        "payment_mode_filter": payment_mode_filter,
        "inv_status_filter": inv_status_filter,
        "q": q,
        "active_tab": active_tab,
    }


def build_hospital_report_data(request):
    """Build complete, unit/RBAC-scoped hospital operational, billing, and clinical report datasets."""
    f = parse_report_filters(request)
    from_date_obj = f["from_date_obj"]
    to_date_obj = f["to_date_obj"]
    range_start = f["range_start"]
    range_end = f["range_end"]
    scoped_units = f["scoped_units"]
    unit_filter = f["unit_filter"]
    selected_doctor_obj = f["selected_doctor_obj"]
    payment_mode_filter = f["payment_mode_filter"]
    inv_status_filter = f["inv_status_filter"]
    q = f["q"]

    billing_units = [u for u in scoped_units if u.is_billing_active]
    clinical_units = [u for u in scoped_units if u.is_clinical]
    mode_labels = dict(PaymentTransaction.PaymentMode.choices)

    # ---- Base Scoped Queries ----
    base_inv_qs = (
        Invoice.objects.filter(
            billing_unit__in=billing_units,
            invoice_date__gte=from_date_obj,
            invoice_date__lte=to_date_obj,
        )
        .select_related("billing_unit", "patient", "doctor", "created_by")
        .order_by("-invoice_date", "-created_at")
    )
    if selected_doctor_obj:
        base_inv_qs = base_inv_qs.filter(doctor=selected_doctor_obj)
    if payment_mode_filter != "ALL":
        base_inv_qs = base_inv_qs.filter(payments__payment_mode=payment_mode_filter).distinct()
    if q:
        base_inv_qs = filter_by_search_tokens(
            base_inv_qs,
            q,
            (
                "invoice_number",
                "patient__uhid",
                "patient__full_name",
                "patient__phone",
                "doctor__first_name",
                "doctor__last_name",
                "items__description",
            ),
        ).distinct()

    if inv_status_filter == "ALL":
        inv_qs = base_inv_qs.exclude(status=Invoice.Status.CANCELLED)
    elif inv_status_filter == "PENDING_DUE":
        inv_qs = base_inv_qs.filter(due_amount__gt=0).exclude(status=Invoice.Status.CANCELLED)
    else:
        inv_qs = base_inv_qs.filter(status=inv_status_filter)

    # Transactions in date range (collections & refunds)
    tx_qs = (
        PaymentTransaction.objects.filter(
            invoice__billing_unit__in=billing_units,
            paid_at__gte=range_start,
            paid_at__lt=range_end,
        )
        .exclude(invoice__status=Invoice.Status.CANCELLED)
        .select_related("invoice", "invoice__billing_unit", "invoice__patient", "invoice__doctor", "received_by")
        .order_by("-paid_at")
    )
    if selected_doctor_obj:
        tx_qs = tx_qs.filter(invoice__doctor=selected_doctor_obj)
    if payment_mode_filter != "ALL":
        tx_qs = tx_qs.filter(payment_mode=payment_mode_filter)
    if inv_status_filter == "PENDING_DUE":
        tx_qs = tx_qs.filter(invoice__due_amount__gt=0)
    elif inv_status_filter != "ALL":
        tx_qs = tx_qs.filter(invoice__status=inv_status_filter)
    if q:
        tx_qs = filter_by_search_tokens(
            tx_qs,
            q,
            (
                "receipt_number",
                "reference_no",
                "invoice__invoice_number",
                "invoice__patient__uhid",
                "invoice__patient__full_name",
                "invoice__patient__phone",
            ),
        )

    # Pending Dues Register (all non-cancelled outstanding invoices across scoped units)
    pending_due_base_qs = (
        Invoice.objects.filter(billing_unit__in=billing_units, due_amount__gt=0)
        .exclude(status=Invoice.Status.CANCELLED)
        .select_related("billing_unit", "patient", "doctor")
        .order_by("-due_amount", "-invoice_date")
    )
    if selected_doctor_obj:
        pending_due_base_qs = pending_due_base_qs.filter(doctor=selected_doctor_obj)
    if q:
        pending_due_base_qs = filter_by_search_tokens(
            pending_due_base_qs,
            q,
            ("invoice_number", "patient__uhid", "patient__full_name", "patient__phone"),
        )
    pending_due_invoices = list(pending_due_base_qs[:200])
    unpaid_invoices_list = [i for i in pending_due_invoices if i.status != Invoice.Status.PARTIAL]
    partial_invoices_list = [i for i in pending_due_invoices if i.status == Invoice.Status.PARTIAL]

    # Pending Billable Orders (Unbilled Queue at Counter)
    pending_orders_qs = (
        BillableOrder.objects.filter(
            billing_unit__in=billing_units,
            status=BillableOrder.Status.PENDING,
        )
        .select_related("billing_unit", "patient", "service_item", "ordered_by", "appointment")
        .order_by("-created_at")
    )
    if selected_doctor_obj:
        pending_orders_qs = pending_orders_qs.filter(
            Q(appointment__doctor=selected_doctor_obj) | Q(ordered_by=selected_doctor_obj)
        )
    if q:
        pending_orders_qs = filter_by_search_tokens(
            pending_orders_qs,
            q,
            ("description", "patient__uhid", "patient__full_name", "patient__phone"),
        )
    pending_orders_all = list(pending_orders_qs)
    pending_orders_list = pending_orders_all[:200]

    # ---- 1. Unit Revenue Breakdown ----
    unit_revenue = []
    grand_gross = Decimal("0.00")
    grand_tax = Decimal("0.00")
    grand_discount = Decimal("0.00")
    grand_billed = Decimal("0.00")
    grand_paid_on_invoices = Decimal("0.00")
    grand_collected_period = Decimal("0.00")
    grand_refunded_period = Decimal("0.00")
    grand_due = Decimal("0.00")
    grand_unpaid_due = Decimal("0.00")
    grand_partial_due = Decimal("0.00")
    grand_unbilled_total = Decimal("0.00")
    grand_unbilled_count = 0
    grand_count = 0

    for unit in billing_units:
        u_inv = inv_qs.filter(billing_unit=unit)
        agg = u_inv.aggregate(
            gross=Sum("subtotal"),
            tax=Sum("tax_amount"),
            discount=Sum("discount_amount"),
            net=Sum("net_total"),
            paid=Sum("paid_amount"),
            due=Sum("due_amount"),
        )
        cnt = u_inv.count()
        gross = (agg["gross"] or Decimal("0.00")).quantize(Decimal("0.01"))
        tax = (agg["tax"] or Decimal("0.00")).quantize(Decimal("0.01"))
        discount = (agg["discount"] or Decimal("0.00")).quantize(Decimal("0.01"))
        net = (agg["net"] or Decimal("0.00")).quantize(Decimal("0.01"))
        paid_inv = (agg["paid"] or Decimal("0.00")).quantize(Decimal("0.01"))

        # Receipts collected inside selected date range
        u_tx = tx_qs.filter(invoice__billing_unit=unit)
        u_paid_in_range = (
            u_tx.filter(transaction_type__in=["PAYMENT", "ADVANCE"]).aggregate(t=Sum("amount"))["t"]
            or Decimal("0.00")
        )
        u_ref_in_range = (
            u_tx.filter(transaction_type="REFUND").aggregate(t=Sum("amount"))["t"]
            or Decimal("0.00")
        )
        u_collected = max(Decimal("0.00"), u_paid_in_range - u_ref_in_range).quantize(Decimal("0.01"))

        # Outstanding Invoice Dues + Unbilled Orders (current outstanding for unit)
        u_due_qs = pending_due_base_qs.filter(billing_unit=unit)
        u_unpaid_due = (
            u_due_qs.exclude(status=Invoice.Status.PARTIAL).aggregate(d=Sum("due_amount"))["d"]
            or Decimal("0.00")
        ).quantize(Decimal("0.01"))
        u_partial_due = (
            u_due_qs.filter(status=Invoice.Status.PARTIAL).aggregate(d=Sum("due_amount"))["d"]
            or Decimal("0.00")
        ).quantize(Decimal("0.01"))
        u_invoice_due = (u_unpaid_due + u_partial_due).quantize(Decimal("0.01"))

        u_pending_orders = [o for o in pending_orders_all if o.billing_unit_id == unit.pk]
        u_unbilled_count = len(u_pending_orders)
        u_unbilled_total = sum((o.estimated_total for o in u_pending_orders), Decimal("0.00")).quantize(Decimal("0.01"))
        u_actual_pending = (u_unbilled_total + u_unpaid_due).quantize(Decimal("0.01"))
        u_total_pending = (u_actual_pending + u_partial_due).quantize(Decimal("0.01"))

        grand_gross += gross
        grand_tax += tax
        grand_discount += discount
        grand_billed += net
        grand_paid_on_invoices += paid_inv
        grand_collected_period += u_collected
        grand_refunded_period += u_ref_in_range
        grand_due += u_invoice_due
        grand_unpaid_due += u_unpaid_due
        grand_partial_due += u_partial_due
        grand_unbilled_total += u_unbilled_total
        grand_unbilled_count += u_unbilled_count
        grand_count += cnt

        unit_revenue.append(
            {
                "unit": unit,
                "count": cnt,
                "gross": gross,
                "tax": tax,
                "discount": discount,
                "net": net,
                "paid": paid_inv,
                "collected": u_collected,
                "refunded": u_ref_in_range.quantize(Decimal("0.01")),
                "due": u_invoice_due,
                "unpaid_due": u_unpaid_due,
                "partial_due": u_partial_due,
                "unbilled_count": u_unbilled_count,
                "unbilled_total": u_unbilled_total,
                "actual_pending": u_actual_pending,
                "total_pending": u_total_pending,
            }
        )

    # ---- 2. Payment Mode Breakdown ----
    raw_modes = list(
        tx_qs.filter(transaction_type__in=["PAYMENT", "ADVANCE"])
        .order_by()
        .values("payment_mode")
        .annotate(total=Sum("amount"), count=Count("id"))
        .order_by("-total")
    )
    total_mode_amt = sum((m["total"] or Decimal("0.00") for m in raw_modes), Decimal("0.00"))
    mode_totals = []
    for m in raw_modes:
        amt = (m["total"] or Decimal("0.00")).quantize(Decimal("0.01"))
        pct = round(float(amt * 100 / total_mode_amt), 1) if total_mode_amt > 0 else 0.0
        mode_totals.append(
            {
                "payment_mode": m["payment_mode"],
                "payment_mode_label": mode_labels.get(m["payment_mode"], m["payment_mode"]),
                "count": m["count"],
                "total": amt,
                "pct": pct,
            }
        )

    # ---- 3. Service / Procedure Breakdown ----
    inv_item_qs = InvoiceItem.objects.filter(invoice__in=inv_qs).select_related(
        "service_item", "invoice", "invoice__billing_unit"
    )
    service_map = {}
    for item in inv_item_qs:
        code = item.service_item.code if item.service_item else "CUSTOM"
        name = item.service_item.name if item.service_item else item.description
        cat = item.service_item.get_category_display() if item.service_item else "Custom Item"
        unit_title = item.invoice.billing_unit.billing_title
        key = (unit_title, code, name, cat)
        if key not in service_map:
            service_map[key] = {
                "unit_title": unit_title,
                "code": code,
                "name": name,
                "category": cat,
                "qty": 0,
                "tax": Decimal("0.00"),
                "revenue": Decimal("0.00"),
            }
        service_map[key]["qty"] += int(item.quantity or 0)
        service_map[key]["tax"] += item.line_tax or Decimal("0.00")
        service_map[key]["revenue"] += item.line_total or Decimal("0.00")

    service_revenue = sorted(service_map.values(), key=lambda x: x["revenue"], reverse=True)
    for row in service_revenue:
        row["tax"] = row["tax"].quantize(Decimal("0.01"))
        row["revenue"] = row["revenue"].quantize(Decimal("0.01"))
        row["share_pct"] = round(float(row["revenue"] * 100 / grand_billed), 1) if grand_billed > 0 else 0.0

    # ---- 4. Daily Revenue & Collections Trend ----
    invoices_list = list(inv_qs[:300])
    transactions_list = list(tx_qs[:300])

    daily_map = {}
    for inv in inv_qs.select_related(None).only("invoice_date", "net_total", "paid_amount", "due_amount"):
        d = inv.invoice_date
        slot = daily_map.setdefault(
            d,
            {"date": d, "invoices": 0, "billed": Decimal("0.00"), "collected": Decimal("0.00"), "due": Decimal("0.00")},
        )
        slot["invoices"] += 1
        slot["billed"] += inv.net_total or Decimal("0.00")
        slot["due"] += inv.due_amount or Decimal("0.00")

    for tx in tx_qs.select_related(None).only("paid_at", "transaction_type", "amount"):
        d = timezone.localtime(tx.paid_at).date()
        slot = daily_map.setdefault(
            d,
            {"date": d, "invoices": 0, "billed": Decimal("0.00"), "collected": Decimal("0.00"), "due": Decimal("0.00")},
        )
        if tx.transaction_type in ("PAYMENT", "ADVANCE"):
            slot["collected"] += tx.amount or Decimal("0.00")
        elif tx.transaction_type == "REFUND":
            slot["collected"] -= tx.amount or Decimal("0.00")

    for slot in daily_map.values():
        if slot["collected"] < Decimal("0.00"):
            slot["collected"] = Decimal("0.00")

    daily_series = sorted(daily_map.values(), key=lambda x: x["date"])

    # ---- 5. Appointment & Wait-Time Analytics + Doctor Performance ----
    apt_base_qs = (
        Appointment.objects.filter(
            billing_unit__in=clinical_units,
            appointment_date__gte=from_date_obj,
            appointment_date__lte=to_date_obj,
        )
        .select_related("billing_unit", "doctor", "patient")
    )
    if selected_doctor_obj:
        apt_base_qs = apt_base_qs.filter(doctor=selected_doctor_obj)
    if q:
        apt_base_qs = filter_by_search_tokens(
            apt_base_qs,
            q,
            ("appointment_no", "token_number", "patient__uhid", "patient__full_name", "patient__phone", "chief_reason"),
        )

    all_apts = list(apt_base_qs)
    apt_stats = []
    all_waits = []
    for unit in clinical_units:
        u_apts = [a for a in all_apts if a.billing_unit_id == unit.pk]
        w_vals = [a.wait_minutes for a in u_apts if a.wait_minutes is not None]
        all_waits.extend(w_vals)
        avg_wait = round(sum(w_vals) / len(w_vals), 1) if w_vals else None
        apt_stats.append(
            {
                "unit": unit,
                "total": len(u_apts),
                "completed": sum(1 for a in u_apts if a.status == Appointment.Status.COMPLETED),
                "in_consult": sum(1 for a in u_apts if a.status in Appointment.IN_CARE_STATUSES),
                "waiting": sum(1 for a in u_apts if a.status in Appointment.WAITING_STATUSES),
                "no_show": sum(1 for a in u_apts if a.status == Appointment.Status.NO_SHOW),
                "cancelled": sum(1 for a in u_apts if a.status == Appointment.Status.CANCELLED),
                "avg_wait": avg_wait,
            }
        )

    apt_type_labels = dict(Appointment.AppointmentType.choices)
    apt_type_counts = {}
    for a in all_apts:
        apt_type_counts[a.appointment_type] = apt_type_counts.get(a.appointment_type, 0) + 1
    apt_type_breakdown = [
        {"code": k, "label": apt_type_labels.get(k, k), "count": v}
        for k, v in sorted(apt_type_counts.items(), key=lambda kv: kv[1], reverse=True)
    ]

    # Doctor Performance Matrix
    doctor_map = {}
    for doc in f["doctors"]:
        if selected_doctor_obj and doc.pk != selected_doctor_obj.pk:
            continue
        doc_unit_names = ", ".join(
            u.name for u in doc.accessible_billing_units() if u in clinical_units
        ) or "—"
        doctor_map[doc.pk] = {
            "doctor": doc,
            "name": doc.display_name,
            "role": doc.get_role_display(),
            "units": doc_unit_names,
            "apts_total": 0,
            "apts_completed": 0,
            "apts_no_show": 0,
            "waits": [],
            "invoices_count": 0,
            "net_billed": Decimal("0.00"),
            "paid": Decimal("0.00"),
            "due": Decimal("0.00"),
        }

    for a in all_apts:
        slot = doctor_map.get(a.doctor_id)
        if not slot:
            continue
        slot["apts_total"] += 1
        if a.status == Appointment.Status.COMPLETED:
            slot["apts_completed"] += 1
        elif a.status == Appointment.Status.NO_SHOW:
            slot["apts_no_show"] += 1
        if a.wait_minutes is not None:
            slot["waits"].append(a.wait_minutes)

    for inv in inv_qs:
        if inv.doctor_id and inv.doctor_id in doctor_map:
            slot = doctor_map[inv.doctor_id]
            slot["invoices_count"] += 1
            slot["net_billed"] += inv.net_total or Decimal("0.00")
            slot["paid"] += inv.paid_amount or Decimal("0.00")
            slot["due"] += inv.due_amount or Decimal("0.00")

    doctor_performance = []
    for slot in doctor_map.values():
        w = slot.pop("waits")
        slot["avg_wait"] = round(sum(w) / len(w), 1) if w else None
        slot["net_billed"] = slot["net_billed"].quantize(Decimal("0.01"))
        slot["paid"] = slot["paid"].quantize(Decimal("0.01"))
        slot["due"] = slot["due"].quantize(Decimal("0.01"))
        if slot["apts_total"] > 0 or slot["invoices_count"] > 0 or selected_doctor_obj:
            doctor_performance.append(slot)
    doctor_performance.sort(key=lambda x: (x["net_billed"], x["apts_total"]), reverse=True)

    # ---- 6. Clinical Department & Cross-Sharing Metrics (strictly unit/RBAC scoped) ----
    has_dental_scope = request.user.can_access_unit(BillingUnit.Code.DENTAL) and unit_filter in ("ALL", BillingUnit.Code.DENTAL)
    has_eye_scope = request.user.can_access_unit(BillingUnit.Code.EYE) and unit_filter in ("ALL", BillingUnit.Code.EYE)

    dental_ops = None
    lab_pending = 0
    if has_dental_scope:
        lab_pending = DentalLabOrder.objects.exclude(
            status__in=[DentalLabOrder.Status.DELIVERED, DentalLabOrder.Status.CANCELLED]
        ).count()
        d_plans_qs = DentalTreatmentPlan.objects.filter(
            created_at__gte=range_start, created_at__lt=range_end
        )
        d_labs_qs = DentalLabOrder.objects.filter(
            created_at__gte=range_start, created_at__lt=range_end
        )
        dental_ops = {
            "consultations": DentalConsultation.objects.filter(
                created_at__gte=range_start, created_at__lt=range_end
            ).count(),
            "plans_total": d_plans_qs.count(),
            "plans_completed": d_plans_qs.filter(status=DentalTreatmentPlan.Status.COMPLETED).count(),
            "plans_est_value": (d_plans_qs.aggregate(v=Sum("estimated_cost"))["v"] or Decimal("0.00")).quantize(Decimal("0.01")),
            "labs_in_period": d_labs_qs.count(),
            "labs_pending_active": lab_pending,
            "labs_delivered": d_labs_qs.filter(status=DentalLabOrder.Status.DELIVERED).count(),
        }

    eye_ops = None
    surgeries_summary = []
    if has_eye_scope:
        eye_surgeries_qs = EyeSurgeryRecord.objects.filter(
            created_at__gte=range_start, created_at__lt=range_end
        )
        surgeries_summary = list(
            eye_surgeries_qs.order_by().values("status").annotate(count=Count("id"))
        )
        eye_ops = {
            "optometry_workups": OptometryWorkup.objects.filter(
                created_at__gte=range_start, created_at__lt=range_end
            ).count(),
            "clinical_exams": EyeClinicalExam.objects.filter(
                created_at__gte=range_start, created_at__lt=range_end
            ).count(),
            "diagnostics": EyeDiagnosticReport.objects.filter(
                uploaded_at__gte=range_start, uploaded_at__lt=range_end
            ).count(),
            "surgeries_total": eye_surgeries_qs.count(),
            "surgeries_planned": eye_surgeries_qs.filter(status=EyeSurgeryRecord.Status.PLANNED).count(),
            "surgeries_scheduled": eye_surgeries_qs.filter(status=EyeSurgeryRecord.Status.SCHEDULED).count(),
            "surgeries_completed": eye_surgeries_qs.filter(status=EyeSurgeryRecord.Status.COMPLETED).count(),
        }

    # Pharmacy / Optical / Referrals scoped cleanly
    med_rx_qs = MedicinePrescription.objects.filter(
        source_unit__in=scoped_units,
        created_at__gte=range_start,
        created_at__lt=range_end,
    ) if clinical_units else MedicinePrescription.objects.filter(
        created_at__gte=range_start,
        created_at__lt=range_end,
    )
    if selected_doctor_obj:
        med_rx_qs = med_rx_qs.filter(prescribed_by=selected_doctor_obj)

    optical_rx_qs = (
        OpticalPrescription.objects.filter(created_at__gte=range_start, created_at__lt=range_end)
        if has_eye_scope or request.user.has_feature("sharing.optical_rx")
        else OpticalPrescription.objects.none()
    )
    if selected_doctor_obj:
        optical_rx_qs = optical_rx_qs.filter(prescribed_by=selected_doctor_obj)

    referrals_qs = CrossReferral.objects.filter(
        Q(from_unit__in=scoped_units) | Q(to_unit__in=scoped_units),
        created_at__gte=range_start,
        created_at__lt=range_end,
    ).distinct()

    sharing_ops = {
        "med_rx_total": med_rx_qs.count(),
        "med_rx_pending": med_rx_qs.filter(dispense_status=MedicinePrescription.DispenseStatus.PENDING).count(),
        "med_rx_dispensed": med_rx_qs.filter(dispense_status=MedicinePrescription.DispenseStatus.DISPENSED).count(),
        "optical_rx_total": optical_rx_qs.count(),
        "optical_rx_pending": optical_rx_qs.filter(order_status=OpticalPrescription.OrderStatus.PENDING).count(),
        "optical_rx_delivered": optical_rx_qs.filter(order_status=OpticalPrescription.OrderStatus.DELIVERED).count(),
        "referrals_total": referrals_qs.count(),
        "referrals_pending": referrals_qs.filter(status=CrossReferral.Status.PENDING).count(),
    }

    # ---- 7. Patient Demographics & New Registrations (unit/search scoped) ----
    patient_qs = Patient.objects.filter(created_at__gte=range_start, created_at__lt=range_end)
    if unit_filter != "ALL":
        patient_qs = patient_qs.filter(_unit_clinical_patient_q(scoped_units)).distinct()
    elif not request.user.is_full_developer and len(f["accessible_units"]) < BillingUnit.objects.filter(is_active=True).count():
        # Unit-restricted user sees patients with activity in their assigned units OR created by unit staff
        patient_qs = patient_qs.filter(
            _unit_clinical_patient_q(scoped_units) | Q(created_by=request.user)
        ).distinct()
    if q:
        patient_qs = filter_by_search_tokens(patient_qs, q, ("uhid", "full_name", "phone", "city"))

    new_patients_all = list(patient_qs.order_by("-created_at"))
    new_patients_count = len(new_patients_all)
    new_patients = new_patients_all[:200]

    gender_counts = {"Male": 0, "Female": 0, "Other": 0}
    age_buckets = {"0-12 yrs (Pediatric)": 0, "13-25 yrs (Youth)": 0, "26-45 yrs (Adult)": 0, "46-60 yrs (Middle)": 0, "60+ yrs (Senior)": 0}
    city_counts = {}
    for pt in new_patients_all:
        g_lbl = pt.get_gender_display()
        gender_counts[g_lbl] = gender_counts.get(g_lbl, 0) + 1
        yr = pt.calculate_age_ymd(pt.date_of_birth)[0] if pt.date_of_birth else pt.age_years
        if yr is not None:
            if yr <= 12:
                age_buckets["0-12 yrs (Pediatric)"] += 1
            elif yr <= 25:
                age_buckets["13-25 yrs (Youth)"] += 1
            elif yr <= 45:
                age_buckets["26-45 yrs (Adult)"] += 1
            elif yr <= 60:
                age_buckets["46-60 yrs (Middle)"] += 1
            else:
                age_buckets["60+ yrs (Senior)"] += 1
        c = (pt.city or "Not Specified").strip() or "Not Specified"
        city_counts[c] = city_counts.get(c, 0) + 1

    patient_stats = {
        "new_count": new_patients_count,
        "gender_rows": [{"label": k, "count": v} for k, v in gender_counts.items()],
        "age_rows": [{"label": k, "count": v} for k, v in age_buckets.items()],
        "city_rows": [{"label": k, "count": v} for k, v in sorted(city_counts.items(), key=lambda x: x[1], reverse=True)[:10]],
    }

    # ---- Summary KPIs ----
    grand_actual_pending = (grand_unbilled_total + grand_unpaid_due).quantize(Decimal("0.01"))
    grand_total_pending_all = (grand_actual_pending + grand_partial_due).quantize(Decimal("0.01"))
    collection_rate = (
        round(float(grand_collected_period * 100 / grand_billed), 1)
        if grand_billed > 0
        else (100.0 if grand_collected_period > 0 else 0.0)
    )
    total_apts_count = sum(a["total"] for a in apt_stats)
    completed_apts_count = sum(a["completed"] for a in apt_stats)
    noshow_apts_count = sum(a["no_show"] for a in apt_stats)
    overall_avg_wait = round(sum(all_waits) / len(all_waits), 1) if all_waits else None

    filter_parts = [f"{from_date_obj.strftime('%d %b %Y')} – {to_date_obj.strftime('%d %b %Y')}"]
    filter_parts.append(f["selected_unit_obj"].billing_title if f["selected_unit_obj"] else "All Billing Units")
    if selected_doctor_obj:
        filter_parts.append(f"Dr. {selected_doctor_obj.display_name}")
    if payment_mode_filter != "ALL":
        filter_parts.append(f"Mode: {mode_labels.get(payment_mode_filter, payment_mode_filter)}")
    if inv_status_filter != "ALL":
        filter_parts.append(f"Status: {dict(INV_STATUS_FILTER_CHOICES).get(inv_status_filter, inv_status_filter)}")
    if q:
        filter_parts.append(f'Search: "{q}"')

    return {
        **f,
        "tabs": REPORT_TABS,
        "date_presets": DATE_PRESETS,
        "payment_mode_choices": PaymentTransaction.PaymentMode.choices,
        "inv_status_choices": INV_STATUS_FILTER_CHOICES,
        "filter_summary_label": " • ".join(filter_parts),
        "kpis": {
            "total_invoices": grand_count,
            "gross_billed": grand_gross.quantize(Decimal("0.01")),
            "total_tax": grand_tax.quantize(Decimal("0.01")),
            "total_discount": grand_discount.quantize(Decimal("0.01")),
            "net_billed": grand_billed.quantize(Decimal("0.01")),
            "total_collected": grand_collected_period.quantize(Decimal("0.01")),
            "total_refunded": grand_refunded_period.quantize(Decimal("0.01")),
            "total_invoice_due": grand_due.quantize(Decimal("0.01")),
            "unpaid_invoice_due": grand_unpaid_due.quantize(Decimal("0.01")),
            "partial_invoice_due": grand_partial_due.quantize(Decimal("0.01")),
            "unbilled_orders_total": grand_unbilled_total.quantize(Decimal("0.01")),
            "unbilled_orders_count": grand_unbilled_count,
            "actual_full_pending": grand_actual_pending,
            "total_pending_all": grand_total_pending_all,
            "collection_rate_pct": collection_rate,
            "total_appointments": total_apts_count,
            "completed_appointments": completed_apts_count,
            "no_show_count": noshow_apts_count,
            "avg_wait_mins": overall_avg_wait,
            "new_patients_count": new_patients_count,
        },
        "unit_revenue": unit_revenue,
        "grand_totals": {
            "count": grand_count,
            "gross": grand_gross.quantize(Decimal("0.01")),
            "tax": grand_tax.quantize(Decimal("0.01")),
            "discount": grand_discount.quantize(Decimal("0.01")),
            "net": grand_billed.quantize(Decimal("0.01")),
            "paid": grand_collected_period.quantize(Decimal("0.01")),
            "due": grand_due.quantize(Decimal("0.01")),
            "unbilled": grand_unbilled_total.quantize(Decimal("0.01")),
            "actual_pending": grand_actual_pending,
            "partial_due": grand_partial_due.quantize(Decimal("0.01")),
            "total_pending": grand_total_pending_all,
        },
        "mode_totals": mode_totals,
        "service_revenue": service_revenue,
        "daily_series": daily_series,
        "invoices": invoices_list,
        "transactions": transactions_list,
        "pending_due_invoices": pending_due_invoices,
        "unpaid_invoices_list": unpaid_invoices_list,
        "partial_invoices_list": partial_invoices_list,
        "pending_orders_list": pending_orders_list,
        "apt_stats": apt_stats,
        "apt_type_breakdown": apt_type_breakdown,
        "doctor_performance": doctor_performance,
        "dental_ops": dental_ops,
        "eye_ops": eye_ops,
        "sharing_ops": sharing_ops,
        "patient_stats": patient_stats,
        "new_patients": new_patients,
        "lab_pending": lab_pending,
        "surgeries_summary": surgeries_summary,
    }
