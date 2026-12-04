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
    """Admin form to configure Billing Titles, prefixes, and unit headers."""

    class Meta:
        model = BillingUnit
        fields = [
            "name",
            "billing_title",
            "subtitle",
            "address",
            "phone",
            "email",
            "registration_no",
            "tax_id",
            "invoice_prefix",
            "token_prefix",
            "logo",
            "footer_notes",
            "accent_color",
            "is_clinical",
            "is_billing_active",
            "is_active",
        ]
