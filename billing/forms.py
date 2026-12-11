from decimal import Decimal
from django import forms
from core.forms import StyledModelForm
from core.models import BillingUnit
from .models import BillableOrder, PaymentTransaction, ServiceItem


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


class BillableOrderForm(StyledModelForm):
    """Edit an unbilled pending BillableOrder strictly within its BillingUnit."""

    class Meta:
        model = BillableOrder
        fields = ["service_item", "description", "quantity", "unit_price", "tax_percent"]
        widgets = {
            "quantity": forms.NumberInput(attrs={"min": "1"}),
            "unit_price": forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
            "tax_percent": forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
        }

    def __init__(self, *args, billing_unit=None, **kwargs):
        self.billing_unit = billing_unit or (kwargs.get("instance").billing_unit if kwargs.get("instance") else None)
        super().__init__(*args, **kwargs)
        srv_qs = (
            ServiceItem.objects.filter(is_active=True, billing_unit=self.billing_unit)
            if self.billing_unit
            else ServiceItem.objects.none()
        )
        if self.instance and self.instance.service_item_id:
            srv_qs = ServiceItem.objects.filter(
                billing_unit=self.billing_unit
            ).filter(pk=self.instance.service_item_id) | srv_qs
        self.fields["service_item"].queryset = srv_qs.distinct()
        self.fields["service_item"].required = False
        self.fields["service_item"].empty_label = "-- Custom / Non-Catalog Item --"
        self.fields["service_item"].label = "Catalog Service (Optional)"

    def clean_quantity(self):
        qty = self.cleaned_data.get("quantity")
        if qty is None or qty < 1:
            raise forms.ValidationError("Quantity must be at least 1.")
        return qty

    def clean_unit_price(self):
        price = self.cleaned_data.get("unit_price")
        if price is None or price < Decimal("0.00"):
            raise forms.ValidationError("Unit price cannot be negative.")
        return price

    def clean_tax_percent(self):
        tax = self.cleaned_data.get("tax_percent")
        if tax is None or tax < Decimal("0.00"):
            raise forms.ValidationError("Tax percentage cannot be negative.")
        return tax

    def clean(self):
        cleaned = super().clean()
        srv = cleaned.get("service_item")
        if srv and self.billing_unit and srv.billing_unit_id != self.billing_unit.pk:
            self.add_error("service_item", f"Selected service does not belong to {self.billing_unit.name}.")
        return cleaned
