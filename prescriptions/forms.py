from django import forms
from core.forms import StyledModelForm
from core.models import BillingUnit
from .models import CrossReferral, MedicineGroup, MedicineItem, OpticalPrescription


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


class MedicineItemForm(StyledModelForm):
    """Master Medicine / Eye Drop form scoped strictly by Billing Unit (Dental / Eye)."""

    class Meta:
        model = MedicineItem
        fields = [
            "billing_unit",
            "medicine_type",
            "name",
            "generic_name",
            "default_dosage",
            "default_site_or_eye",
            "default_frequency",
            "default_duration",
            "default_instructions",
            "is_active",
        ]
        labels = {
            "billing_unit": "Department (Dental / Eye)",
            "name": "Medicine / Eye Drop Name",
            "generic_name": "Composition / Generic (Optional)",
            "default_dosage": "Default Dosage",
            "default_site_or_eye": "Default Route / Eye Side",
            "default_frequency": "Default Frequency",
            "default_duration": "Default Duration",
            "default_instructions": "Default Instructions",
        }
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "e.g. Tab Amoxicillin 500mg / Moxifloxacin 0.5% Drops"}),
            "generic_name": forms.TextInput(attrs={"placeholder": "e.g. Amoxicillin / Moxifloxacin"}),
            "default_dosage": forms.TextInput(attrs={"placeholder": "500 mg or 1 drop"}),
            "default_site_or_eye": forms.TextInput(attrs={"placeholder": "Oral / Dental or Both Eyes (OU)"}),
            "default_frequency": forms.TextInput(attrs={"placeholder": "1-0-1 / QID / BD"}),
            "default_duration": forms.TextInput(attrs={"placeholder": "5 Days / 2 Weeks"}),
            "default_instructions": forms.TextInput(attrs={"placeholder": "After food / Shake well"}),
        }

    def __init__(self, *args, units_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        qs = units_qs if units_qs is not None else BillingUnit.objects.filter(is_active=True, is_clinical=True)
        self.fields["billing_unit"].queryset = qs

    def clean(self):
        cleaned = super().clean()
        unit = cleaned.get("billing_unit")
        name = (cleaned.get("name") or "").strip()
        if unit and name:
            cleaned["name"] = name
            dup = MedicineItem.objects.filter(billing_unit=unit, name__iexact=name)
            if self.instance and self.instance.pk:
                dup = dup.exclude(pk=self.instance.pk)
            if dup.exists():
                self.add_error("name", f"'{name}' already exists under {unit.name}.")
        return cleaned


class MedicineGroupForm(StyledModelForm):
    """Master Medicine Package / Protocol Group scoped by Billing Unit (Dental / Eye)."""

    class Meta:
        model = MedicineGroup
        fields = ["billing_unit", "title", "purpose", "default_notes", "is_active"]
        labels = {
            "billing_unit": "Department (Dental / Eye)",
            "title": "Package / Group Title",
            "purpose": "Purpose / Indication (Optional)",
            "default_notes": "Default Rx Notes / Instructions (Optional)",
        }
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "e.g. Post-Extraction Kit / Cataract Post-Op Protocol"}),
            "purpose": forms.TextInput(attrs={"placeholder": "e.g. Root Canal / Minor OT / Dry Eye"}),
            "default_notes": forms.Textarea(attrs={"rows": 2, "placeholder": "Auto-fills Rx notes when doctor applies this group..."}),
        }

    def __init__(self, *args, units_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        qs = units_qs if units_qs is not None else BillingUnit.objects.filter(is_active=True, is_clinical=True)
        self.fields["billing_unit"].queryset = qs

    def clean(self):
        cleaned = super().clean()
        unit = cleaned.get("billing_unit")
        title = (cleaned.get("title") or "").strip()
        if unit and title:
            cleaned["title"] = title
            dup = MedicineGroup.objects.filter(billing_unit=unit, title__iexact=title)
            if self.instance and self.instance.pk:
                dup = dup.exclude(pk=self.instance.pk)
            if dup.exists():
                self.add_error("title", f"Group '{title}' already exists under {unit.name}.")
        return cleaned
