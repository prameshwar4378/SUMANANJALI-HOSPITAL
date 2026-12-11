from django import forms
from django.utils import timezone
from core.forms import StyledModelForm
from .models import Patient, PatientAllergy, PatientMedicalProfile


class PatientRegistrationForm(StyledModelForm):
    """Unified patient registration & demographic update form."""

    class Meta:
        model = Patient
        fields = [
            "full_name",
            "gender",
            "date_of_birth",
            "age_years",
            "age_months",
            "phone",
            "alt_phone",
            "email",
            "blood_group",
            "address",
            "city",
            "emergency_contact_name",
            "emergency_contact_phone",
            "family_head",
            "family_relation",
        ]
        widgets = {
            "date_of_birth": forms.DateInput(attrs={"type": "date"}),
            "age_years": forms.NumberInput(
                attrs={
                    "min": 0,
                    "max": 130,
                    "placeholder": "Years",
                }
            ),
            "age_months": forms.NumberInput(
                attrs={
                    "min": 0,
                    "max": 11,
                    "placeholder": "Months (0-11)",
                    "readonly": True,
                    "tabindex": "-1",
                    "class": "read-only:bg-muted/60 read-only:cursor-not-allowed read-only:focus-visible:ring-0",
                }
            ),
            "address": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["family_head"].queryset = Patient.objects.order_by("-created_at")
        self.fields["family_head"].required = False
        self.fields["date_of_birth"].widget.attrs.setdefault("max", timezone.localdate().isoformat())

    def clean_date_of_birth(self):
        dob = self.cleaned_data.get("date_of_birth")
        if dob and dob > timezone.localdate():
            raise forms.ValidationError("Date of birth cannot be in the future.")
        return dob

    def clean_age_years(self):
        yrs = self.cleaned_data.get("age_years")
        if yrs is not None and (yrs < 0 or yrs > 130):
            raise forms.ValidationError("Age in years must be between 0 and 130.")
        return yrs

    def clean_age_months(self):
        months = self.cleaned_data.get("age_months")
        if months is not None and (months < 0 or months > 11):
            raise forms.ValidationError("Months must be between 0 and 11.")
        return months

    def clean(self):
        cleaned = super().clean()
        dob = cleaned.get("date_of_birth")
        if dob:
            yrs, mos = Patient.calculate_age_ymd(dob)
            cleaned["age_years"] = yrs
            cleaned["age_months"] = mos
        return cleaned


class PatientMedicalProfileForm(StyledModelForm):
    """Structured medical, medication, and specialty past history form."""

    class Meta:
        model = PatientMedicalProfile
        fields = [
            "has_diabetes",
            "diabetes_notes",
            "has_hypertension",
            "has_cardiac_history",
            "has_asthma_copd",
            "has_thyroid",
            "has_bleeding_disorder",
            "is_pregnant_or_lactating",
            "on_blood_thinners",
            "on_steroids",
            "other_conditions",
            "current_medications",
            "habits",
            "past_dental_history",
            "past_ocular_history",
        ]
        widgets = {
            "other_conditions": forms.Textarea(attrs={"rows": 2}),
            "current_medications": forms.Textarea(attrs={"rows": 2}),
            "past_dental_history": forms.Textarea(attrs={"rows": 2}),
            "past_ocular_history": forms.Textarea(attrs={"rows": 2}),
        }


class PatientAllergyForm(StyledModelForm):
    """Add a new allergy entry to a patient's medical safety record."""

    class Meta:
        model = PatientAllergy
        fields = ["allergen_name", "category", "severity", "reaction_notes"]


class PatientAllergyEditForm(StyledModelForm):
    """Edit an existing allergy entry including active status."""

    class Meta:
        model = PatientAllergy
        fields = ["allergen_name", "category", "severity", "reaction_notes", "is_active"]
