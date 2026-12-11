from decimal import Decimal
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

from appointments.models import Appointment
from core.models import BillingUnit, TimeStampedModel
from patients.models import Patient


class ReceiptCounter(models.Model):
    """Atomic sequence counter for payment receipts."""

    year = models.PositiveIntegerField(unique=True)
    last_seq = models.PositiveIntegerField(default=0)

    @classmethod
    @transaction.atomic
    def next_receipt(cls) -> str:
        year = timezone.localdate().year
        counter, _ = cls.objects.select_for_update().get_or_create(year=year)
        counter.last_seq += 1
        counter.save(update_fields=["last_seq"])
        return f"RCP-{year}-{counter.last_seq:04d}"


class ServiceItem(TimeStampedModel):
    """Tariff catalog item scoped to one BillingUnit (Dental, Eye, etc.)."""

    class Category(models.TextChoices):
        CONSULTATION = "CONSULTATION", "Consultation"
        DIAGNOSTIC = "DIAGNOSTIC", "Diagnostic / Imaging"
        PROCEDURE = "PROCEDURE", "Procedure"
        SURGERY = "SURGERY", "Surgery / OT"
        PACKAGE = "PACKAGE", "Package / Ortho / Cataract"
        CONSUMABLE = "CONSUMABLE", "Consumable / Lens / Implant"

    billing_unit = models.ForeignKey(
        BillingUnit,
        on_delete=models.PROTECT,
        related_name="service_items",
    )
    category = models.CharField(max_length=24, choices=Category.choices, default=Category.PROCEDURE)
    code = models.CharField(max_length=32, unique=True)
    name = models.CharField(max_length=180)
    default_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["billing_unit", "category", "name"]

    def __str__(self):
        return f"[{self.billing_unit.invoice_prefix}] {self.name} (₹{self.default_price})"


class Invoice(TimeStampedModel):
    """
    Unit-isolated invoice.
    A single invoice strictly belongs to ONE BillingUnit (and prints its Billing Title).
    """

    class Status(models.TextChoices):
        UNPAID = "UNPAID", "Unpaid"
        PARTIAL = "PARTIAL", "Partial Paid"
        PAID = "PAID", "Paid"
        CANCELLED = "CANCELLED", "Cancelled"
        REFUNDED = "REFUNDED", "Refunded"

    billing_unit = models.ForeignKey(
        BillingUnit,
        on_delete=models.PROTECT,
        related_name="invoices",
    )
    invoice_number = models.CharField(max_length=32, unique=True, editable=False, db_index=True)
    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="invoices")
    appointment = models.ForeignKey(
        Appointment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invoices",
    )
    doctor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="billed_invoices",
    )
    invoice_date = models.DateField(default=timezone.localdate, db_index=True)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    discount_reason = models.CharField(max_length=200, blank=True)
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    net_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    paid_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    due_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    refunded_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.UNPAID, db_index=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_invoices",
    )

    class Meta:
        ordering = ["-invoice_date", "-created_at"]

    def __str__(self):
        return f"{self.invoice_number} — {self.patient.full_name}"

    def save(self, *args, **kwargs):
        if not self.invoice_number:
            self.invoice_number = BillingUnit.allocate_invoice_number(self.billing_unit_id)
        super().save(*args, **kwargs)

    def recalculate_totals(self):
        """Recompute subtotal, tax, net total, paid/due amounts, and status."""
        if not self.pk or self.status == self.Status.CANCELLED:
            return
        # Bypass any stale prefetch cache so post-save recalculations always include new rows.
        if hasattr(self, "_prefetched_objects_cache"):
            self._prefetched_objects_cache = {}
        items = list(InvoiceItem.objects.filter(invoice_id=self.pk))
        subtotal = sum((item.unit_price * item.quantity for item in items), Decimal("0.00"))
        tax_total = sum((item.line_tax for item in items), Decimal("0.00"))
        discount = min(self.discount_amount or Decimal("0.00"), subtotal + tax_total)
        net_total = max(Decimal("0.00"), (subtotal + tax_total) - discount)

        txs = list(PaymentTransaction.objects.filter(invoice_id=self.pk))
        paid = sum(
            (tx.amount for tx in txs if tx.transaction_type in ("PAYMENT", "ADVANCE")),
            Decimal("0.00"),
        )
        refunded = sum(
            (tx.amount for tx in txs if tx.transaction_type == "REFUND"),
            Decimal("0.00"),
        )
        effective_paid = max(Decimal("0.00"), paid - refunded)
        due = max(Decimal("0.00"), net_total - effective_paid)

        self.subtotal = subtotal.quantize(Decimal("0.01"))
        self.tax_amount = tax_total.quantize(Decimal("0.01"))
        self.discount_amount = discount.quantize(Decimal("0.01"))
        self.net_total = net_total.quantize(Decimal("0.01"))
        self.paid_amount = effective_paid.quantize(Decimal("0.01"))
        self.refunded_amount = refunded.quantize(Decimal("0.01"))
        self.due_amount = due.quantize(Decimal("0.01"))

        if refunded > 0 and effective_paid == 0 and (net_total > 0 or paid > 0):
            self.status = self.Status.REFUNDED
        elif self.due_amount <= Decimal("0.00") and (self.net_total > Decimal("0.00") or bool(items)):
            self.status = self.Status.PAID
        elif self.paid_amount > Decimal("0.00"):
            self.status = self.Status.PARTIAL
        else:
            self.status = self.Status.UNPAID

        self.save(
            update_fields=[
                "subtotal",
                "tax_amount",
                "discount_amount",
                "net_total",
                "paid_amount",
                "refunded_amount",
                "due_amount",
                "status",
                "updated_at",
            ]
        )

    @property
    def overpaid_amount(self) -> Decimal:
        return max(Decimal("0.00"), (self.paid_amount or Decimal("0.00")) - (self.net_total or Decimal("0.00"))).quantize(
            Decimal("0.01")
        )

    def can_user_edit(self, user) -> bool:
        """Allow unpaid edits by billing/doctors, and post-payment revisions by doctors/admins/developers."""
        if not user or not user.is_authenticated:
            return False
        if not user.can_access_unit(self.billing_unit):
            return False
        if self.status in (self.Status.CANCELLED, self.Status.REFUNDED):
            return False
        has_billing_right = (
            user.has_feature("billing.create_invoice")
            or user.has_feature("billing.cancel_invoice")
            or (
                user.is_consulting_doctor
                and user.has_any_feature("billing.orders", "billing.invoices", "dental.clinical", "eye.exam")
            )
        )
        if not has_billing_right:
            return False
        has_payments = (self.paid_amount or Decimal("0.00")) > Decimal("0.00") or self.payments.exists()
        if self.status == self.Status.UNPAID and not has_payments:
            return True
        return bool(user.is_full_developer or user.is_consulting_doctor or user.has_feature("billing.cancel_invoice"))


class InvoiceItem(models.Model):
    """Line item inside an invoice, enforcing same BillingUnit as parent invoice."""

    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="items")
    service_item = models.ForeignKey(
        ServiceItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    description = models.CharField(max_length=220)
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    line_tax = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    line_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))

    def clean(self):
        if self.service_item and self.invoice_id:
            if self.service_item.billing_unit_id != self.invoice.billing_unit_id:
                raise ValidationError(
                    "Service item billing unit must match the invoice's Billing Title."
                )

    def save(self, *args, **kwargs):
        self.full_clean()
        base = (self.unit_price * self.quantity).quantize(Decimal("0.01"))
        self.line_tax = (base * (self.tax_percent or Decimal("0.00")) / Decimal("100.00")).quantize(
            Decimal("0.01")
        )
        self.line_total = (base + self.line_tax).quantize(Decimal("0.01"))
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        invoice = self.invoice
        result = super().delete(*args, **kwargs)
        if invoice.pk and Invoice.objects.filter(pk=invoice.pk).exists():
            invoice.recalculate_totals()
        return result


class BillableOrder(TimeStampedModel):
    """Pending procedure/consultation order pushed by Reception or Doctors for billing."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending Billing"
        BILLED = "BILLED", "Billed"
        CANCELLED = "CANCELLED", "Cancelled"

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="billable_orders")
    appointment = models.ForeignKey(
        Appointment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="billable_orders",
    )
    billing_unit = models.ForeignKey(BillingUnit, on_delete=models.PROTECT)
    service_item = models.ForeignKey(
        ServiceItem,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    description = models.CharField(max_length=220)
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    ordered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ordered_billables",
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING, db_index=True)
    invoice = models.ForeignKey(
        Invoice,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="fulfilled_orders",
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"[{self.billing_unit.invoice_prefix}] {self.description} — {self.patient.uhid}"

    @property
    def estimated_total(self):
        base = self.unit_price * self.quantity
        tax = base * (self.tax_percent or Decimal("0.00")) / Decimal("100.00")
        return (base + tax).quantize(Decimal("0.01"))


class PaymentTransaction(models.Model):
    """Individual payment, advance installment, or refund against an invoice."""

    class TransactionType(models.TextChoices):
        PAYMENT = "PAYMENT", "Payment"
        ADVANCE = "ADVANCE", "Advance / Installment"
        REFUND = "REFUND", "Refund"

    class PaymentMode(models.TextChoices):
        CASH = "CASH", "Cash"
        UPI = "UPI", "UPI / QR"
        CARD = "CARD", "Debit / Credit Card"
        BANK_TRANSFER = "BANK_TRANSFER", "Bank Transfer / NEFT"

    receipt_number = models.CharField(max_length=32, unique=True, editable=False)
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="payments")
    transaction_type = models.CharField(
        max_length=16,
        choices=TransactionType.choices,
        default=TransactionType.PAYMENT,
    )
    payment_mode = models.CharField(
        max_length=20,
        choices=PaymentMode.choices,
        default=PaymentMode.CASH,
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reference_no = models.CharField(max_length=80, blank=True, help_text="UPI UTR / Card Ref")
    notes = models.CharField(max_length=200, blank=True)
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    paid_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-paid_at"]

    def save(self, *args, **kwargs):
        if not self.receipt_number:
            self.receipt_number = ReceiptCounter.next_receipt()
        super().save(*args, **kwargs)
        self.invoice.recalculate_totals()

    def delete(self, *args, **kwargs):
        invoice = self.invoice
        result = super().delete(*args, **kwargs)
        if invoice.pk and Invoice.objects.filter(pk=invoice.pk).exists():
            invoice.recalculate_totals()
        return result


def get_visit_billing_context(patient, billing_unit, user) -> dict:
    """Shared context helper exposing pending orders, invoices, totals, and edit rights for clinical EMRs."""
    visit_pending_orders = list(
        BillableOrder.objects.filter(
            patient=patient,
            billing_unit=billing_unit,
            status=BillableOrder.Status.PENDING,
        )
        .select_related("service_item", "ordered_by", "appointment")
        .order_by("-created_at")
    )
    all_unit_invoices = list(
        Invoice.objects.filter(
            patient=patient,
            billing_unit=billing_unit,
        )
        .prefetch_related("items", "payments")
        .order_by("-created_at")
    )
    active_unit_invoices = [i for i in all_unit_invoices if i.status != Invoice.Status.CANCELLED]
    visit_invoices = all_unit_invoices[:15]
    for inv in visit_invoices:
        inv.can_edit_now = inv.can_user_edit(user)
    visit_pending_total = sum((o.estimated_total for o in visit_pending_orders), Decimal("0.00"))
    visit_billed_total = sum((i.net_total for i in active_unit_invoices), Decimal("0.00"))
    visit_paid_total = sum((i.paid_amount for i in active_unit_invoices), Decimal("0.00"))
    visit_due_total = sum((i.due_amount for i in active_unit_invoices), Decimal("0.00"))
    visit_all_pending_query = (
        "&".join(f"orders={o.pk}" for o in visit_pending_orders)
        if len(visit_pending_orders) > 1
        else ""
    )
    can_manage_visit_orders = bool(
        user
        and user.is_authenticated
        and user.can_access_unit(billing_unit)
        and (
            user.has_any_feature("billing.orders", "billing.create_invoice")
            or user.is_consulting_doctor
        )
    )
    can_open_visit_billing = bool(
        user
        and user.is_authenticated
        and user.can_access_unit(billing_unit)
        and billing_unit.is_billing_active
        and user.has_any_feature(
            "billing.create_invoice",
            "billing.orders",
            "dental.clinical",
            "eye.optometry",
            "eye.exam",
            "eye.surgery",
        )
    )
    return {
        "visit_pending_orders": visit_pending_orders,
        "visit_pending_total": visit_pending_total,
        "visit_all_pending_query": visit_all_pending_query,
        "visit_invoices": visit_invoices,
        "visit_invoices_total_count": len(active_unit_invoices),
        "visit_billed_total": visit_billed_total,
        "visit_paid_total": visit_paid_total,
        "visit_due_total": visit_due_total,
        "can_manage_visit_orders": can_manage_visit_orders,
        "can_open_visit_billing": can_open_visit_billing,
    }
