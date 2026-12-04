from django import forms
from billing.models import ServiceItem
from core.forms import StyledModelForm
from core.models import BillingUnit
from .models import EyeClinicalExam, EyeDiagnosticReport, EyeSurgeryRecord, OptometryWorkup


class OptometryWorkupForm(StyledModelForm):
    class Meta:
        model = OptometryWorkup
        exclude = ["appointment", "patient", "recorded_by", "created_at", "updated_at"]
        widgets = {
            "iop_time": forms.TimeInput(attrs={"type": "time"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }


class EyeClinicalExamForm(StyledModelForm):
    class Meta:
        model = EyeClinicalExam
        exclude = ["appointment", "patient", "ophthalmologist", "created_at", "updated_at"]
        widgets = {
            "chief_complaint": forms.Textarea(attrs={"rows": 2}),
            "ocular_history": forms.Textarea(attrs={"rows": 2}),
            "diagnosis": forms.Textarea(attrs={"rows": 2}),
            "advice_plan": forms.Textarea(attrs={"rows": 2}),
        }


class EyeDiagnosticReportForm(StyledModelForm):
    push_to_billing = forms.BooleanField(
        required=False,
        initial=False,
        label="Push diagnostic test fee to Eye Billing",
    )

    class Meta:
        model = EyeDiagnosticReport
        fields = [
            "test_type",
            "eye_side",
            "k1",
            "k2",
            "axial_length",
            "iol_power",
            "summary",
            "file",
        ]
        widgets = {"summary": forms.Textarea(attrs={"rows": 2})}


class EyeSurgeryRecordForm(StyledModelForm):
    push_to_billing = forms.BooleanField(
        required=False,
        initial=True,
        label="Send procedure / surgery package to Eye Billing Queue",
    )
    auto_schedule_postop = forms.BooleanField(
        required=False,
        initial=True,
        label="Auto-create Post-Op Recall Plans (Day 1, Week 1, Month 1) when completed",
    )

    class Meta:
        model = EyeSurgeryRecord
        fields = [
            "service_item",
            "procedure_type",
            "procedure_name",
            "eye_side",
            "scheduled_date",
            "surgery_date",
            "iol_brand_model",
            "iol_power",
            "iol_batch_no",
            "pre_op_fitness_cleared",
            "consent_signed",
            "surgery_notes",
            "status",
        ]
        widgets = {
            "scheduled_date": forms.DateInput(attrs={"type": "date"}),
            "surgery_date": forms.DateInput(attrs={"type": "date"}),
            "surgery_notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["service_item"].queryset = ServiceItem.objects.filter(
            is_active=True,
            billing_unit__code=BillingUnit.Code.EYE,
        )
        self.fields["service_item"].required = False
