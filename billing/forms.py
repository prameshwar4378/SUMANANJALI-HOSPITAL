from decimal import Decimal
from django import forms
from core.forms import StyledModelForm
from core.models import BillingUnit
from .models import PaymentTransaction, ServiceItem


class ServiceItemForm(StyledModelForm):
    class Meta:
        model = ServiceItem
        fields = ["billing_unit", "category", "code", "name", "default_price", "tax_percent", "is_active"]

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["billing_unit"].queryset = (
            user.accessible_billing_units()
            if user is not None
            else BillingUnit.objects.filter(is_active=True)
        )


class PaymentTransactionForm(StyledModelForm):
    class Meta:
        model = PaymentTransaction
        fields = ["transaction_type", "payment_mode", "amount", "reference_no", "notes"]
        widgets = {
            "amount": forms.NumberInput(attrs={"step": "0.01", "min": "0.01"}),
        }

    def __init__(self, *args, invoice=None, **kwargs):
        self.invoice = invoice
        super().__init__(*args, **kwargs)
        if self.invoice is not None and self.invoice.due_amount > Decimal("0.00"):
            self.fields["amount"].widget.attrs["placeholder"] = f"Remaining due ₹{self.invoice.due_amount}"

    def clean(self):
        cleaned = super().clean()
        tx_type = cleaned.get("transaction_type")
        amount = cleaned.get("amount")
        if amount is not None and amount <= Decimal("0.00"):
            self.add_error("amount", "Amount must be greater than ₹0.00.")
            return cleaned

        if self.invoice is not None and amount is not None:
            if tx_type in (
                PaymentTransaction.TransactionType.PAYMENT,
                PaymentTransaction.TransactionType.ADVANCE,
            ):
                if self.invoice.due_amount <= Decimal("0.00"):
                    self.add_error(
                        "amount",
                        "This invoice is already fully paid (₹0.00 due). Select Refund to return money.",
                    )
                elif amount > self.invoice.due_amount:
                    self.add_error(
                        "amount",
                        f"Payment ₹{amount} exceeds remaining balance due (₹{self.invoice.due_amount}).",
                    )
            elif tx_type == PaymentTransaction.TransactionType.REFUND:
                if self.invoice.paid_amount <= Decimal("0.00"):
                    self.add_error(
                        "amount",
                        "Cannot issue a refund because ₹0.00 has been collected on this invoice.",
                    )
                elif amount > self.invoice.paid_amount:
                    self.add_error(
                        "amount",
                        f"Refund ₹{amount} exceeds net collected amount (₹{self.invoice.paid_amount}).",
                    )
        return cleaned
