from decimal import Decimal
from django import forms
from django.db.models import Q
from accounts.models import User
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
    diagnostic_service = forms.ModelChoiceField(
        queryset=ServiceItem.objects.none(),
        required=False,
        label="Diagnostic Catalog Tariff (Optional)",
    )
    billing_fee = forms.DecimalField(
        required=False,
        min_value=Decimal("0.00"),
        max_digits=10,
        decimal_places=2,
        label="Diagnostic Charge (₹)",
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
    )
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

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        diag_qs = ServiceItem.objects.filter(
            is_active=True,
            billing_unit__code=BillingUnit.Code.EYE,
        ).order_by("category", "name")
        self.fields["diagnostic_service"].queryset = diag_qs
        default_diag = diag_qs.filter(category=ServiceItem.Category.DIAGNOSTIC).first()
        if not self.is_bound and default_diag:
            self.initial.setdefault("diagnostic_service", default_diag.pk)
            self.initial.setdefault("billing_fee", default_diag.default_price)


class EyeSurgeryRecordForm(StyledModelForm):
    billing_fee = forms.DecimalField(
        required=False,
        min_value=Decimal("0.00"),
        max_digits=10,
        decimal_places=2,
        label="Surgery / Procedure Charge (₹)",
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
    )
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


class EyeDiagnosticReportEditForm(StyledModelForm):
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


class EyeSurgeryEditForm(StyledModelForm):
    class Meta:
        model = EyeSurgeryRecord
        fields = [
            "service_item",
            "procedure_type",
            "procedure_name",
            "eye_side",
            "surgeon",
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

        from appointments.forms import get_clinical_doctors_queryset

        eye_unit = BillingUnit.objects.filter(code=BillingUnit.Code.EYE).first()
        doc_ids = list(
            get_clinical_doctors_queryset(unit=eye_unit).values_list("pk", flat=True)
        )
        if self.instance and self.instance.surgeon_id and self.instance.surgeon_id not in doc_ids:
            doc_ids.append(self.instance.surgeon_id)
        if doc_ids:
            self.fields["surgeon"].queryset = User.objects.filter(pk__in=doc_ids).order_by("first_name", "username")
        else:
            self.fields["surgeon"].queryset = User.objects.filter(
                Q(is_active=True) | Q(pk=getattr(self.instance, "surgeon_id", None))
            ).order_by("first_name", "username")
