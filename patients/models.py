from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

from core.models import HospitalSettings, TimeStampedModel


class UHIDCounter(models.Model):
    """Atomic sequence table per year for collision-free UHID generation."""

    year = models.PositiveIntegerField(unique=True)
    last_seq = models.PositiveIntegerField(default=0)

    @classmethod
    @transaction.atomic
    def next_uhid(cls) -> str:
        year = timezone.localdate().year
        counter, _ = cls.objects.select_for_update().get_or_create(year=year)
        counter.last_seq += 1
        counter.save(update_fields=["last_seq"])
        prefix = (HospitalSettings.get_solo().uhid_prefix or "UH").strip().upper()
        return f"{prefix}-{year}-{counter.last_seq:04d}"


class Patient(TimeStampedModel):
    """Unified patient record shared across Dental, Eye, Medical, and Opticals."""

    class Gender(models.TextChoices):
        MALE = "M", "Male"
        FEMALE = "F", "Female"
        OTHER = "O", "Other"

    uhid = models.CharField(max_length=24, unique=True, editable=False, db_index=True)
    full_name = models.CharField(max_length=150, db_index=True)
    gender = models.CharField(max_length=2, choices=Gender.choices, default=Gender.MALE)
    date_of_birth = models.DateField(null=True, blank=True)
    age_years = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Used if exact date of birth is unknown.",
    )
    age_months = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Months (0-11), auto-filled from Date of Birth.",
    )
    phone = models.CharField(max_length=20, db_index=True)
    alt_phone = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    city = models.CharField(max_length=80, blank=True)
    blood_group = models.CharField(
        max_length=10,
        blank=True,
        choices=[
            ("A+", "A+"), ("A-", "A-"),
            ("B+", "B+"), ("B-", "B-"),
            ("O+", "O+"), ("O-", "O-"),
            ("AB+", "AB+"), ("AB-", "AB-"),
        ],
    )
    emergency_contact_name = models.CharField(max_length=120, blank=True)
    emergency_contact_phone = models.CharField(max_length=20, blank=True)
    family_head = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="family_members",
        help_text="Optional link to primary household member sharing contact phone.",
    )
    family_relation = models.CharField(max_length=40, blank=True, default="Self")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="registered_patients",
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        if self.phone:
            return f"{self.uhid} — {self.full_name} ({self.phone})"
        return f"{self.uhid} — {self.full_name}"

    @staticmethod
    def calculate_age_ymd(dob, ref_date=None):
        """Return exact calendar (years, months) between `dob` and `ref_date` (or today)."""
        if not dob:
            return None, None
        today = ref_date or timezone.localdate()
        if dob > today:
            return 0, 0
        years = today.year - dob.year
        months = today.month - dob.month
        if today.day < dob.day:
            months -= 1
        if months < 0:
            years -= 1
            months += 12
        return max(0, years), max(0, months)

    def save(self, *args, **kwargs):
        if not self.uhid:
            self.uhid = UHIDCounter.next_uhid()
        if self.date_of_birth:
            yrs, mos = self.calculate_age_ymd(self.date_of_birth)
            self.age_years = yrs
            self.age_months = mos
        super().save(*args, **kwargs)
        PatientMedicalProfile.objects.get_or_create(patient=self)

    @property
    def display_age(self):
        if self.date_of_birth:
            years, months = self.calculate_age_ymd(self.date_of_birth)
            if months or years == 0:
                return f"{years} yrs {months} mos"
            return f"{years} yrs"
        if self.age_years is not None or self.age_months is not None:
            years = self.age_years or 0
            months = self.age_months or 0
            if months:
                return f"{years} yrs {months} mos"
            return f"{years} yrs"
        return "—"

    @property
    def active_allergies(self):
        return self.allergies.filter(is_active=True).order_by("-recorded_at")


class PatientMedicalProfile(TimeStampedModel):
    """Structured shared medical, medication, and specialty history per patient."""

    patient = models.OneToOneField(
        Patient,
        on_delete=models.CASCADE,
        related_name="medical_profile",
    )
    has_diabetes = models.BooleanField(default=False, verbose_name="Diabetes Mellitus")
    diabetes_notes = models.CharField(max_length=120, blank=True)
    has_hypertension = models.BooleanField(default=False, verbose_name="Hypertension (BP)")
    has_cardiac_history = models.BooleanField(default=False, verbose_name="Cardiac / Heart History")
    has_asthma_copd = models.BooleanField(default=False, verbose_name="Asthma / COPD")
    has_thyroid = models.BooleanField(default=False, verbose_name="Thyroid Disorder")
    has_bleeding_disorder = models.BooleanField(default=False, verbose_name="Bleeding Disorder")
    is_pregnant_or_lactating = models.BooleanField(default=False, verbose_name="Pregnant / Lactating")
    on_blood_thinners = models.BooleanField(
        default=False,
        verbose_name="On Blood Thinners (Aspirin / Clopidogrel / Warfarin)",
    )
    on_steroids = models.BooleanField(default=False, verbose_name="On Chronic Steroids")
    other_conditions = models.TextField(blank=True)
    current_medications = models.TextField(blank=True)
    habits = models.CharField(
        max_length=255,
        blank=True,
        help_text="e.g., Tobacco, Smoking, Bruxism, Screen exposure",
    )
    past_dental_history = models.TextField(blank=True)
    past_ocular_history = models.TextField(blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_medical_profiles",
    )

    def __str__(self):
        return f"Medical Profile ({self.patient.uhid})"

    @property
    def safety_flags(self):
        flags = []
        if self.on_blood_thinners:
            flags.append("ON BLOOD THINNERS")
        if self.has_bleeding_disorder:
            flags.append("BLEEDING DISORDER")
        if self.has_diabetes:
            flags.append("Diabetes" + (f" ({self.diabetes_notes})" if self.diabetes_notes else ""))
        if self.has_hypertension:
            flags.append("Hypertension")
        if self.has_cardiac_history:
            flags.append("Cardiac History")
        if self.has_asthma_copd:
            flags.append("Asthma / COPD")
        if self.has_thyroid:
            flags.append("Thyroid")
        if self.on_steroids:
            flags.append("On Steroids")
        if self.is_pregnant_or_lactating:
            flags.append("Pregnant / Lactating")
        return flags

    def snapshot_dict(self):
        return {
            "has_diabetes": self.has_diabetes,
            "diabetes_notes": self.diabetes_notes,
            "has_hypertension": self.has_hypertension,
            "has_cardiac_history": self.has_cardiac_history,
            "has_asthma_copd": self.has_asthma_copd,
            "has_thyroid": self.has_thyroid,
            "has_bleeding_disorder": self.has_bleeding_disorder,
            "is_pregnant_or_lactating": self.is_pregnant_or_lactating,
            "on_blood_thinners": self.on_blood_thinners,
            "on_steroids": self.on_steroids,
            "other_conditions": self.other_conditions,
            "current_medications": self.current_medications,
            "habits": self.habits,
            "past_dental_history": self.past_dental_history,
            "past_ocular_history": self.past_ocular_history,
        }


class PatientAllergy(models.Model):
    """Drug, material, or clinical allergy displayed on safety banners."""

    class Category(models.TextChoices):
        DRUG = "DRUG", "Drug / Medication"
        MATERIAL = "MATERIAL", "Dental / Optical Material (Latex, Acrylic)"
        FOOD = "FOOD", "Food"
        OTHER = "OTHER", "Other"

    class Severity(models.TextChoices):
        MILD = "MILD", "Mild"
        MODERATE = "MODERATE", "Moderate"
        SEVERE = "SEVERE", "Severe"
        ANAPHYLAXIS = "ANAPHYLAXIS", "Life-Threatening / Anaphylaxis"

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="allergies")
    allergen_name = models.CharField(max_length=120)
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.DRUG)
    severity = models.CharField(max_length=20, choices=Severity.choices, default=Severity.MODERATE)
    reaction_notes = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-recorded_at"]

    def __str__(self):
        return f"{self.allergen_name} ({self.get_severity_display()})"


class PatientMedicalHistoryLog(models.Model):
    """Immutable audit log of every medical profile or allergy modification."""

    patient = models.ForeignKey(
        Patient,
        on_delete=models.CASCADE,
        related_name="medical_history_logs",
    )
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    section = models.CharField(max_length=60)
    summary = models.CharField(max_length=300)
    snapshot = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.patient.uhid} [{self.section}] {self.summary}"
