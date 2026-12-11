from decimal import Decimal
from django import forms
from django.db.models import Case, IntegerField, When
from django.utils import timezone

from accounts.models import User
from billing.models import ServiceItem
from core.forms import StyledForm, StyledModelForm
from core.models import BillingUnit
from patients.models import Patient
from .models import (
    Appointment,
    AppointmentReminderLog,
    DoctorBlockout,
    DoctorSchedule,
    FollowUpPlan,
)


def _resolve_unit_id(unit_or_id):
    if unit_or_id is None or unit_or_id == "":
        return None
    if hasattr(unit_or_id, "pk"):
        return unit_or_id.pk
    try:
        return int(unit_or_id)
    except (TypeError, ValueError):
        return None


def get_clinical_doctors_queryset(user=None, unit=None):
    """
    Return active users explicitly flagged as consulting doctors (`is_consulting_doctor`),
    optionally scoped to `user`'s accessible units and/or a specific `unit`.
    """
    qs = (
        User.objects.filter(is_active=True)
        .select_related("custom_role")
        .prefetch_related("assigned_units")
    )
    accessible_unit_ids = (
        set(user.accessible_billing_units().values_list("id", flat=True))
        if user is not None
        else None
    )
    target_unit_id = _resolve_unit_id(unit)
    allowed_ids = []
    for doc in qs:
        if not doc.is_consulting_doctor:
            continue
        doc_unit_ids = set(doc.accessible_billing_units().values_list("id", flat=True))
        if accessible_unit_ids is not None and not doc.is_developer:
            if doc_unit_ids and not (doc_unit_ids & accessible_unit_ids):
                continue
        if target_unit_id is not None:
            if target_unit_id not in doc_unit_ids:
                continue
        allowed_ids.append(doc.pk)
    return User.objects.filter(pk__in=allowed_ids).order_by("first_name", "username")


def get_default_doctor_for_unit(unit_or_id, user=None):
    """Return the default (usually sole) consulting doctor assigned to `unit_or_id`."""
    unit_id = _resolve_unit_id(unit_or_id)
    if not unit_id:
        return None
    return get_clinical_doctors_queryset(user=user, unit=unit_id).first()


def get_unit_doctors_map(units_qs, user=None) -> dict:
    """Build {unit_id_str: [{id, label}]} for unit-aware doctor auto-selection in forms."""
    docs = list(get_clinical_doctors_queryset(user=user))
    mapping = {}
    for unit in units_qs:
        items = []
        for doc in docs:
            if unit.pk in set(doc.accessible_billing_units().values_list("id", flat=True)):
                items.append(
                    {
                        "id": str(doc.pk),
                        "label": f"{doc.display_name} ({doc.get_role_display()})",
                    }
                )
        mapping[str(unit.pk)] = items
    return mapping


def get_opd_fee_defaults_map(units_qs, user=None) -> dict:
    """Return doctor consultation fees and unit service tariffs for dynamic OPD fee/service prefill."""
    docs = list(get_clinical_doctors_queryset(user=user))
    doctor_fees = {str(doc.pk): str((doc.consultation_fee or Decimal("0.00")).quantize(Decimal("0.01"))) for doc in docs}
    unit_ids = [u.pk for u in units_qs]
    unit_consult_services = {}
    unit_services = {}
    for srv in (
        ServiceItem.objects.filter(
            billing_unit_id__in=unit_ids,
            is_active=True,
        )
        .annotate(
            cat_rank=Case(
                When(category=ServiceItem.Category.CONSULTATION, then=0),
                default=1,
                output_field=IntegerField(),
            )
        )
        .select_related("billing_unit")
        .order_by("cat_rank", "name", "id")
    ):
        uid = str(srv.billing_unit_id)
        price_str = str((srv.default_price or Decimal("0.00")).quantize(Decimal("0.01")))
        entry = {
            "id": str(srv.pk),
            "name": srv.name,
            "price": price_str,
            "tax": str((srv.tax_percent or Decimal("0.00")).quantize(Decimal("0.01"))),
            "category": srv.category,
            "is_consult": srv.category == ServiceItem.Category.CONSULTATION,
            "label": f"{srv.name} (₹{price_str})",
        }
        unit_services.setdefault(uid, []).append(entry)
        if srv.category == ServiceItem.Category.CONSULTATION and uid not in unit_consult_services:
            unit_consult_services[uid] = entry
    return {
        "doctor_fees": doctor_fees,
        "unit_consult_services": unit_consult_services,
        "unit_services": unit_services,
    }


class CatalogServiceChoiceField(forms.ModelChoiceField):
    """Format active unit catalog service items with price suffix."""

    def label_from_instance(self, obj):
        price = (obj.default_price or Decimal("0.00")).quantize(Decimal("0.01"))
        return f"{obj.name} (₹{price})"


def _get_clinical_services_queryset(unit_qs):
    return (
        ServiceItem.objects.filter(is_active=True, billing_unit__in=unit_qs)
        .annotate(
            cat_rank=Case(
                When(category=ServiceItem.Category.CONSULTATION, then=0),
                default=1,
                output_field=IntegerField(),
            )
        )
        .select_related("billing_unit")
        .order_by("cat_rank", "name", "id")
    )


def resolve_consult_defaults(unit_or_id, doctor_or_id):
    """Resolve initial (fee, description) from doctor fee -> active CONSULTATION catalog item -> unit fallback."""
    unit_id = _resolve_unit_id(unit_or_id)
    doc_id = _resolve_unit_id(doctor_or_id)
    unit_obj = unit_or_id if hasattr(unit_or_id, "pk") else (
        BillingUnit.objects.filter(pk=unit_id).first() if unit_id else None
    )
    doc_obj = doctor_or_id if hasattr(doctor_or_id, "pk") else (
        User.objects.filter(pk=doc_id).first() if doc_id else None
    )
    consult_srv = (
        ServiceItem.objects.filter(
            billing_unit_id=unit_id,
            category=ServiceItem.Category.CONSULTATION,
            is_active=True,
        )
        .order_by("id")
        .first()
        if unit_id
        else None
    )
    doc_fee = (doc_obj.consultation_fee or Decimal("0.00")) if doc_obj else Decimal("0.00")
    srv_fee = (consult_srv.default_price or Decimal("0.00")) if consult_srv else Decimal("0.00")
    fee = (doc_fee if doc_fee > Decimal("0.00") else srv_fee).quantize(Decimal("0.01"))
    if consult_srv:
        label = f"{consult_srv.name} ({doc_obj.display_name})" if doc_obj else consult_srv.name
    elif unit_obj and doc_obj:
        label = f"{unit_obj.name} OPD Consultation ({doc_obj.display_name})"
    elif unit_obj:
        label = f"{unit_obj.name} OPD Consultation"
    else:
        label = "OPD Consultation Fee"
    return fee, label[:180]


def resolve_consult_service_defaults(unit_or_id, doctor_or_id):
    """Resolve default (ServiceItem|None, fee, description) for a clinical unit & consulting doctor."""
    unit_id = _resolve_unit_id(unit_or_id)
    consult_srv = (
        ServiceItem.objects.filter(
            billing_unit_id=unit_id,
            category=ServiceItem.Category.CONSULTATION,
            is_active=True,
        )
        .order_by("id")
        .first()
        if unit_id
        else None
    )
    fee, label = resolve_consult_defaults(unit_or_id, doctor_or_id)
    return consult_srv, fee, label


class AppointmentBookForm(StyledModelForm):
    """Book or walk-in register a patient appointment with slot conflict protection."""

    allow_override = forms.BooleanField(
        required=False,
        label="Override slot conflict (Emergency / Reception priority)",
    )
    consult_service = CatalogServiceChoiceField(
        queryset=ServiceItem.objects.none(),
        required=False,
        label="Catalog Service (OPD / Checkup)",
        empty_label="-- Custom / Doctor Fee Only --",
    )
    consult_fee = forms.DecimalField(
        required=False,
        min_value=Decimal("0.00"),
        max_digits=10,
        decimal_places=2,
        label="OPD Charge (₹)",
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
    )
    consult_description = forms.CharField(
        required=False,
        max_length=180,
        label="OPD Charge Label",
    )

    class Meta:
        model = Appointment
        fields = [
            "patient",
            "billing_unit",
            "doctor",
            "appointment_date",
            "slot_time",
            "appointment_type",
            "source",
            "chief_reason",
        ]
        widgets = {
            "appointment_date": forms.DateInput(attrs={"type": "date"}),
            "slot_time": forms.TimeInput(attrs={"type": "time"}),
        }

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        unit_qs = (
            user.accessible_billing_units().filter(is_clinical=True)
            if user is not None
            else BillingUnit.objects.filter(is_active=True, is_clinical=True)
        )
        self.fields["billing_unit"].queryset = unit_qs
        self.fields["doctor"].queryset = get_clinical_doctors_queryset(user=user)
        self.fields["patient"].queryset = Patient.objects.order_by("-created_at")
        self.fields["consult_service"].queryset = _get_clinical_services_queryset(unit_qs)

        if not self.is_bound:
            if not self.initial.get("appointment_date"):
                self.initial["appointment_date"] = timezone.localdate()

            chosen_unit = self.initial.get("billing_unit") or (
                getattr(self.instance, "billing_unit", None) if self.instance and self.instance.pk else None
            )
            if not chosen_unit:
                chosen_unit = unit_qs.first()
                if chosen_unit:
                    self.initial["billing_unit"] = chosen_unit.pk

            if chosen_unit and not self.initial.get("doctor") and not (
                self.instance and self.instance.pk and self.instance.doctor_id
            ):
                default_doc = get_default_doctor_for_unit(chosen_unit, user=user)
                if default_doc:
                    self.initial["doctor"] = default_doc.pk

            chosen_doc = self.initial.get("doctor") or (
                getattr(self.instance, "doctor", None) if self.instance and self.instance.pk else None
            )
            init_srv, init_fee, init_label = resolve_consult_service_defaults(chosen_unit, chosen_doc)
            if init_srv and not self.initial.get("consult_service"):
                self.initial["consult_service"] = init_srv.pk
            self.initial.setdefault("consult_fee", init_fee)
            self.initial.setdefault("consult_description", init_label)

    def clean(self):
        cleaned = super().clean()
        billing_unit = cleaned.get("billing_unit")
        if self.user and billing_unit and not self.user.can_access_unit(billing_unit):
            raise forms.ValidationError(
                f"You do not have access to hospital unit {billing_unit.name}."
            )
        consult_srv = cleaned.get("consult_service")
        if consult_srv and billing_unit and consult_srv.billing_unit_id != billing_unit.pk:
            self.add_error("consult_service", f"Selected service does not belong to {billing_unit.name}.")
        doctor = cleaned.get("doctor")
        apt_date = cleaned.get("appointment_date")
        slot_time = cleaned.get("slot_time")
        override = cleaned.get("allow_override")

        if doctor and apt_date and slot_time and not override:
            # Check doctor blockouts
            for blk in DoctorBlockout.objects.filter(doctor=doctor, block_date=apt_date):
                if blk.start_time is None and blk.end_time is None:
                    raise forms.ValidationError(
                        f"{doctor.display_name} is marked unavailable on {apt_date} ({blk.get_block_type_display()})."
                    )
                if blk.start_time and blk.end_time and blk.start_time <= slot_time < blk.end_time:
                    raise forms.ValidationError(
                        f"Selected time {slot_time.strftime('%H:%M')} falls inside {doctor.display_name}'s {blk.get_block_type_display()}."
                    )

            conflict = (
                Appointment.objects.filter(
                    doctor=doctor,
                    appointment_date=apt_date,
                    slot_time=slot_time,
                )
                .exclude(status__in=Appointment.INACTIVE_SLOT_STATUSES)
            )
            if self.instance and self.instance.pk:
                conflict = conflict.exclude(pk=self.instance.pk)
            if conflict.exists():
                raise forms.ValidationError(
                    f"Slot {slot_time.strftime('%H:%M')} on {apt_date} is already booked for {doctor.display_name}. Choose another slot or enable override."
                )

            patient = cleaned.get("patient")
            if patient:
                p_conflict = (
                    Appointment.objects.filter(
                        patient=patient,
                        appointment_date=apt_date,
                        slot_time=slot_time,
                    )
                    .exclude(status__in=Appointment.INACTIVE_SLOT_STATUSES)
                    .select_related("billing_unit")
                )
                if self.instance and self.instance.pk:
                    p_conflict = p_conflict.exclude(pk=self.instance.pk)
                existing_p = p_conflict.first()
                if existing_p:
                    raise forms.ValidationError(
                        f"{patient.full_name} already has an active appointment ({existing_p.appointment_no} — {existing_p.billing_unit.name}) at {slot_time.strftime('%H:%M')} on {apt_date}. Enable override to double-book."
                    )
        return cleaned


class AppointmentEditForm(StyledModelForm):
    """Edit non-slot visit metadata (doctor, visit type, source, complaint) cleanly."""

    class Meta:
        model = Appointment
        fields = ["doctor", "appointment_type", "source", "chief_reason"]
        widgets = {
            "chief_reason": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        unit = self.instance.billing_unit if self.instance and self.instance.pk else None
        self.fields["doctor"].queryset = get_clinical_doctors_queryset(user=user, unit=unit)

    def clean_doctor(self):
        doctor = self.cleaned_data.get("doctor")
        if doctor and self.instance and self.instance.billing_unit_id:
            if not doctor.can_access_unit(self.instance.billing_unit):
                raise forms.ValidationError(
                    f"{doctor.display_name} is not assigned to {self.instance.billing_unit.name}."
                )
        return doctor


class DoctorScheduleForm(StyledModelForm):
    class Meta:
        model = DoctorSchedule
        fields = [
            "doctor",
            "billing_unit",
            "weekday",
            "start_time",
            "end_time",
            "slot_duration_minutes",
            "max_walkins",
            "is_active",
        ]
        widgets = {
            "start_time": forms.TimeInput(attrs={"type": "time"}),
            "end_time": forms.TimeInput(attrs={"type": "time"}),
        }

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        unit_qs = (
            user.accessible_billing_units().filter(is_clinical=True)
            if user is not None
            else BillingUnit.objects.filter(is_active=True, is_clinical=True)
        )
        self.fields["billing_unit"].queryset = unit_qs
        self.fields["doctor"].queryset = get_clinical_doctors_queryset(user=user)
        if not self.is_bound and not (self.instance and self.instance.pk):
            first_unit = unit_qs.first()
            if first_unit and not self.initial.get("billing_unit"):
                self.initial["billing_unit"] = first_unit.pk
            if first_unit and not self.initial.get("doctor"):
                default_doc = get_default_doctor_for_unit(first_unit, user=user)
                if default_doc:
                    self.initial["doctor"] = default_doc.pk

    def clean(self):
        cleaned = super().clean()
        billing_unit = cleaned.get("billing_unit")
        if self.user and billing_unit and not self.user.can_access_unit(billing_unit):
            raise forms.ValidationError(f"You do not have access to {billing_unit.name}.")
        dur = cleaned.get("slot_duration_minutes")
        if dur is not None and dur < 5:
            self.add_error("slot_duration_minutes", "Slot duration must be at least 5 minutes.")
        return cleaned


class DoctorBlockoutForm(StyledModelForm):
    class Meta:
        model = DoctorBlockout
        fields = ["doctor", "block_date", "start_time", "end_time", "block_type", "reason"]
        widgets = {
            "block_date": forms.DateInput(attrs={"type": "date"}),
            "start_time": forms.TimeInput(attrs={"type": "time"}),
            "end_time": forms.TimeInput(attrs={"type": "time"}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        doc_qs = get_clinical_doctors_queryset(user=user)
        self.fields["doctor"].queryset = doc_qs
        if not self.is_bound and not self.initial.get("doctor") and doc_qs.count() == 1:
            self.initial["doctor"] = doc_qs.first().pk


class FollowUpPlanForm(StyledModelForm):
    class Meta:
        model = FollowUpPlan
        fields = ["recommended_date", "purpose", "notes"]
        widgets = {
            "recommended_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }


class FollowUpEditForm(StyledModelForm):
    class Meta:
        model = FollowUpPlan
        fields = ["doctor", "recommended_date", "purpose", "notes", "status"]
        widgets = {
            "recommended_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        unit = self.instance.billing_unit if self.instance and self.instance.pk else None
        self.fields["doctor"].queryset = get_clinical_doctors_queryset(user=user, unit=unit)


class ReminderLogForm(StyledModelForm):
    class Meta:
        model = AppointmentReminderLog
        fields = ["channel", "status", "notes"]


class QuickWalkInTokenForm(StyledForm):
    """
    1-Step Front Desk Walk-In Register -> Instant Token & Waiting Queue Entry.
    Allows picking an existing repeat patient OR typing Name + Phone for a new walk-in.
    """

    existing_patient = forms.ModelChoiceField(
        queryset=Patient.objects.order_by("-created_at"),
        required=False,
        label="Returning Patient (Optional — Leave blank for New Walk-In)",
    )
    full_name = forms.CharField(max_length=150, required=False, label="New Patient Name")
    phone = forms.CharField(max_length=20, required=False, label="Mobile Number")
    gender = forms.ChoiceField(
        choices=Patient.Gender.choices,
        required=False,
        initial=Patient.Gender.MALE,
        label="Gender",
    )
    age_years = forms.IntegerField(required=False, min_value=0, max_value=120, label="Age (Yrs)")
    billing_unit = forms.ModelChoiceField(
        queryset=BillingUnit.objects.none(),
        label="Hospital Department",
    )
    doctor = forms.ModelChoiceField(
        queryset=User.objects.none(),
        label="Consulting Doctor",
    )
    chief_reason = forms.CharField(
        max_length=255,
        required=False,
        label="Visit Reason / Complaint (Optional)",
    )
    push_consult_fee = forms.BooleanField(
        required=False,
        initial=True,
        label="Queue Consultation Fee to Billing Desk",
    )
    consult_service = CatalogServiceChoiceField(
        queryset=ServiceItem.objects.none(),
        required=False,
        label="Catalog Service (OPD / Checkup)",
        empty_label="-- Custom / Doctor Fee Only --",
    )
    consult_fee = forms.DecimalField(
        required=False,
        min_value=Decimal("0.00"),
        max_digits=10,
        decimal_places=2,
        label="OPD Charge (₹)",
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
    )
    consult_description = forms.CharField(
        required=False,
        max_length=180,
        label="OPD Charge Label",
    )

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        unit_qs = (
            user.accessible_billing_units().filter(is_clinical=True)
            if user is not None
            else BillingUnit.objects.filter(is_active=True, is_clinical=True)
        )
        self.fields["billing_unit"].queryset = unit_qs
        self.fields["doctor"].queryset = get_clinical_doctors_queryset(user=user)
        self.fields["consult_service"].queryset = _get_clinical_services_queryset(unit_qs)

        if not self.is_bound:
            chosen_unit = self.initial.get("billing_unit") or unit_qs.first()
            if chosen_unit:
                unit_pk = chosen_unit.pk if hasattr(chosen_unit, "pk") else chosen_unit
                self.initial["billing_unit"] = unit_pk
                if not self.initial.get("doctor"):
                    doc = get_default_doctor_for_unit(unit_pk, user=user)
                    if doc:
                        self.initial["doctor"] = doc.pk
            init_srv, init_fee, init_label = resolve_consult_service_defaults(chosen_unit, self.initial.get("doctor"))
            if init_srv and not self.initial.get("consult_service"):
                self.initial["consult_service"] = init_srv.pk
            self.initial.setdefault("consult_fee", init_fee)
            self.initial.setdefault("consult_description", init_label)

    def clean(self):
        cleaned = super().clean()
        existing = cleaned.get("existing_patient")
        full_name = (cleaned.get("full_name") or "").strip()
        phone = (cleaned.get("phone") or "").strip()
        billing_unit = cleaned.get("billing_unit")

        if self.user and billing_unit and not self.user.can_access_unit(billing_unit):
            raise forms.ValidationError(f"You do not have access to {billing_unit.name}.")

        consult_srv = cleaned.get("consult_service")
        if consult_srv and billing_unit and consult_srv.billing_unit_id != billing_unit.pk:
            self.add_error("consult_service", f"Selected service does not belong to {billing_unit.name}.")

        if not existing:
            if not full_name:
                self.add_error("full_name", "Select a returning patient or enter the new patient's full name.")
            if not phone:
                self.add_error("phone", "Enter mobile number for the new walk-in patient.")
            if self.user and not self.user.has_feature("patients.manage"):
                raise forms.ValidationError(
                    "You do not have permission to register new patients. Select an existing patient."
                )

        cleaned["full_name"] = full_name
        cleaned["phone"] = phone
        return cleaned
