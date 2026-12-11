from django import forms
from billing.models import ServiceItem
from core.forms import StyledModelForm
from core.models import BillingUnit
from .models import (
    DentalAttachment,
    DentalConsultation,
    DentalLabOrder,
    DentalTreatmentPlan,
    DentalTreatmentSitting,
    ToothChartEntry,
)


class DentalConsultationForm(StyledModelForm):
    class Meta:
        model = DentalConsultation
        fields = [
            "chief_complaint",
            "history_of_present_illness",
            "extra_oral_exam",
            "intra_oral_exam",
            "periodontal_status",
            "diagnosis",
            "treatment_notes",
            "post_op_instructions",
            "consent_signed",
        ]
        widgets = {
            "chief_complaint": forms.Textarea(attrs={"rows": 2}),
            "history_of_present_illness": forms.Textarea(attrs={"rows": 2}),
            "intra_oral_exam": forms.Textarea(attrs={"rows": 2}),
            "diagnosis": forms.Textarea(attrs={"rows": 2}),
            "treatment_notes": forms.Textarea(attrs={"rows": 2}),
            "post_op_instructions": forms.Textarea(attrs={"rows": 2}),
        }


class ToothChartEntryForm(StyledModelForm):
    class Meta:
        model = ToothChartEntry
        fields = ["tooth_number", "surface", "condition", "notes"]


class DentalTreatmentPlanForm(StyledModelForm):
    push_to_billing = forms.BooleanField(
        required=False,
        initial=True,
        label="Send procedure to Dental Billing Queue",
    )

    class Meta:
        model = DentalTreatmentPlan
        fields = [
            "service_item",
            "procedure_name",
            "tooth_numbers",
            "estimated_cost",
            "total_sittings",
            "notes",
        ]
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 2}),
            "total_sittings": forms.NumberInput(attrs={"min": 1}),
            "estimated_cost": forms.NumberInput(attrs={"min": 0, "step": "0.01"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["service_item"].queryset = ServiceItem.objects.filter(
            is_active=True,
            billing_unit__code=BillingUnit.Code.DENTAL,
        )
        self.fields["service_item"].required = False

    def clean_total_sittings(self):
        val = self.cleaned_data.get("total_sittings")
        if val is None or val < 1:
            raise forms.ValidationError("Total sittings must be at least 1.")
        return val


class DentalTreatmentPlanUpdateForm(StyledModelForm):
    class Meta:
        model = DentalTreatmentPlan
        fields = [
            "status",
            "service_item",
            "procedure_name",
            "tooth_numbers",
            "estimated_cost",
            "total_sittings",
            "notes",
        ]
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 3}),
            "total_sittings": forms.NumberInput(attrs={"min": 1}),
            "estimated_cost": forms.NumberInput(attrs={"min": 0, "step": "0.01"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["service_item"].queryset = ServiceItem.objects.filter(
            is_active=True,
            billing_unit__code=BillingUnit.Code.DENTAL,
        )
        self.fields["service_item"].required = False

    def clean_total_sittings(self):
        val = self.cleaned_data.get("total_sittings")
        if val is None or val < 1:
            raise forms.ValidationError("Total sittings must be at least 1.")
        return val


class DentalTreatmentSittingForm(StyledModelForm):
    class Meta:
        model = DentalTreatmentSitting
        fields = ["sitting_number", "sitting_date", "stage_notes", "is_completed"]
        widgets = {
            "sitting_date": forms.DateInput(attrs={"type": "date"}),
            "sitting_number": forms.NumberInput(attrs={"min": 1}),
        }

    def clean_sitting_number(self):
        val = self.cleaned_data.get("sitting_number")
        if val is None or val < 1:
            raise forms.ValidationError("Sitting number must be at least 1.")
        return val


class DentalLabOrderForm(StyledModelForm):
    class Meta:
        model = DentalLabOrder
        fields = [
            "tooth_numbers",
            "prosthesis_type",
            "shade",
            "lab_name",
            "sent_date",
            "expected_trial_date",
            "status",
            "notes",
        ]
        widgets = {
            "sent_date": forms.DateInput(attrs={"type": "date"}),
            "expected_trial_date": forms.DateInput(attrs={"type": "date"}),
        }


class DentalAttachmentForm(StyledModelForm):
    class Meta:
        model = DentalAttachment
        fields = ["attachment_type", "title", "file", "notes"]


class DentalAttachmentEditForm(StyledModelForm):
    class Meta:
        model = DentalAttachment
        fields = ["attachment_type", "title", "notes"]
