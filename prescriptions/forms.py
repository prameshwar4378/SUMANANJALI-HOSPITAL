from django import forms
from core.forms import StyledModelForm
from core.models import BillingUnit
from .models import CrossReferral, OpticalPrescription


class OpticalPrescriptionForm(StyledModelForm):
    class Meta:
        model = OpticalPrescription
        exclude = [
            "rx_number",
            "patient",
            "appointment",
            "prescribed_by",
            "order_status",
            "handled_by",
            "optical_notes",
            "created_at",
            "updated_at",
        ]
        widgets = {"remarks": forms.Textarea(attrs={"rows": 2})}


class CrossReferralForm(StyledModelForm):
    class Meta:
        model = CrossReferral
        fields = ["to_unit", "priority", "reason"]
        widgets = {"reason": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        exclude_unit = kwargs.pop("exclude_unit", None)
        super().__init__(*args, **kwargs)
        qs = BillingUnit.objects.filter(is_active=True, is_clinical=True)
        if exclude_unit:
            qs = qs.exclude(pk=exclude_unit.pk)
        self.fields["to_unit"].queryset = qs
