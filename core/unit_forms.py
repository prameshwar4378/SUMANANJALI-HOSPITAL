import re
from django import forms
from .forms import StyledModelForm
from .models import BillingUnit, HospitalSettings


class HospitalSettingsForm(StyledModelForm):
    """SaaS white-label tenant settings form."""

    sync_unit_titles = forms.BooleanField(
        required=False,
        initial=True,
        label="Keep all Billing Unit headers & footers synced with this Hospital Name",
    )

    class Meta:
        model = HospitalSettings
        fields = [
            "hospital_name",
            "short_code",
            "tagline",
            "uhid_prefix",
            "phone",
            "email",
            "website",
            "address",
            "logo",
            "default_print_footer",
        ]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 2}),
        }


class BillingUnitForm(StyledModelForm):
    """Admin form to create and configure Billing Units, Titles, prefixes, and unit branding."""

    class Meta:
        model = BillingUnit
        fields = [
            "code",
            "name",
            "billing_title",
            "subtitle",
            "invoice_prefix",
            "next_invoice_seq",
            "token_prefix",
            "display_order",
            "phone",
            "email",
            "registration_no",
            "tax_id",
            "accent_color",
            "logo",
            "address",
            "footer_notes",
            "is_clinical",
            "is_billing_active",
            "is_active",
        ]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 2}),
            "footer_notes": forms.Textarea(attrs={"rows": 2}),
            "code": forms.TextInput(attrs={"placeholder": "e.g. DENTAL, EYE, MEDICAL, LAB"}),
            "invoice_prefix": forms.TextInput(attrs={"placeholder": "e.g. DEN, EYE, LAB"}),
            "token_prefix": forms.TextInput(attrs={"placeholder": "e.g. D, E, L"}),
            "accent_color": forms.TextInput(attrs={"type": "color", "class": "!w-20 !p-1 cursor-pointer"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["code"].label = "Unit Code"
        self.fields["name"].label = "Department / Unit Name"
        self.fields["billing_title"].label = "Printed Billing Title"
        self.fields["next_invoice_seq"].label = "Next Invoice Seq"
        self.fields["display_order"].label = "Display Order"
        if self.instance and self.instance.pk:
            self.fields["code"].disabled = True
            self.fields["code"].help_text = "System unit code is locked after creation to preserve invoice & clinical history."

    def clean_code(self):
        if self.instance and self.instance.pk:
            return self.instance.code
        raw = (self.cleaned_data.get("code") or "").strip().upper().replace(" ", "_")
        if not raw:
            raise forms.ValidationError("Unit code is required (e.g. DENTAL, EYE, LAB).")
        if not re.match(r"^[A-Z0-9_-]{2,20}$", raw):
            raise forms.ValidationError("Use 2–20 uppercase letters, numbers, '-' or '_' only (no spaces).")
        if BillingUnit.objects.filter(code__iexact=raw).exists():
            raise forms.ValidationError(f"A billing unit with code '{raw}' already exists.")
        return raw

    def clean_invoice_prefix(self):
        val = (self.cleaned_data.get("invoice_prefix") or "").strip().upper()
        if not val:
            raise forms.ValidationError("Invoice prefix is required (e.g. DEN, EYE, INV).")
        return val

    def clean_token_prefix(self):
        val = (self.cleaned_data.get("token_prefix") or "").strip().upper()
        if not val:
            raise forms.ValidationError("Token prefix is required (e.g. D, E, T).")
        return val
