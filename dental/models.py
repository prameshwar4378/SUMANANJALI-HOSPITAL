from django.conf import settings
from django.db import models
from django.utils import timezone

from appointments.models import Appointment
from billing.models import ServiceItem
from core.models import TimeStampedModel
from patients.models import Patient


ADULT_UPPER_RIGHT = ["18", "17", "16", "15", "14", "13", "12", "11"]
ADULT_UPPER_LEFT = ["21", "22", "23", "24", "25", "26", "27", "28"]
ADULT_LOWER_RIGHT = ["48", "47", "46", "45", "44", "43", "42", "41"]
ADULT_LOWER_LEFT = ["31", "32", "33", "34", "35", "36", "37", "38"]

PEDIATRIC_UPPER_RIGHT = ["55", "54", "53", "52", "51"]
PEDIATRIC_UPPER_LEFT = ["61", "62", "63", "64", "65"]
PEDIATRIC_LOWER_RIGHT = ["85", "84", "83", "82", "81"]
PEDIATRIC_LOWER_LEFT = ["71", "72", "73", "74", "75"]


class DentalConsultation(TimeStampedModel):
    """Primary dental clinical note linked to a Dental Hospital appointment."""

    class PeriodontalStatus(models.TextChoices):
        HEALTHY = "HEALTHY", "Healthy Gingiva"
        GINGIVITIS = "GINGIVITIS", "Gingivitis"
        PERIODONTITIS = "PERIODONTITIS", "Periodontitis"
        CALCULUS = "CALCULUS", "Calculus / Stains"

    appointment = models.OneToOneField(
        Appointment,
        on_delete=models.CASCADE,
        related_name="dental_consultation",
    )
    patient = models.ForeignKey(
        Patient,
        on_delete=models.CASCADE,
        related_name="dental_consultations",
    )
    dentist = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="dental_consultations",
    )
    chief_complaint = models.TextField()
    history_of_present_illness = models.TextField(blank=True)
    extra_oral_exam = models.CharField(max_length=255, blank=True)
    intra_oral_exam = models.TextField(blank=True)
    periodontal_status = models.CharField(
        max_length=24,
        choices=PeriodontalStatus.choices,
        default=PeriodontalStatus.HEALTHY,
    )
    diagnosis = models.TextField()
    treatment_notes = models.TextField(blank=True)
    post_op_instructions = models.TextField(blank=True)
    consent_signed = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Dental EMR ({self.patient.uhid}) — {self.created_at.strftime('%Y-%m-%d')}"


class ToothChartEntry(TimeStampedModel):
    """Odontogram tooth condition entry (FDI notation)."""

    class Condition(models.TextChoices):
        HEALTHY = "HEALTHY", "Healthy"
        CARIES = "CARIES", "Caries / Decay"
        FILLED = "FILLED", "Filled / Restored"
        RCT = "RCT", "Root Canal Treated (RCT)"
        CROWN = "CROWN", "Crown / Bridge"
        IMPLANT = "IMPLANT", "Implant"
        MISSING = "MISSING", "Missing"
        IMPACTED = "IMPACTED", "Impacted"
        MOBILITY = "MOBILITY", "Mobile / Loose"
        FRACTURE = "FRACTURE", "Fractured"

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="tooth_entries")
    consultation = models.ForeignKey(
        DentalConsultation,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="tooth_entries",
    )
    tooth_number = models.CharField(max_length=4, db_index=True)
    surface = models.CharField(max_length=40, blank=True)
    condition = models.CharField(
        max_length=20,
        choices=Condition.choices,
        default=Condition.CARIES,
    )
    notes = models.CharField(max_length=255, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"Tooth {self.tooth_number}: {self.get_condition_display()} ({self.patient.uhid})"


class DentalTreatmentPlan(TimeStampedModel):
    """Multi-sitting dental procedure plan (RCT, Ortho, Crowns, Implants, Extractions)."""

    class Status(models.TextChoices):
        PLANNED = "PLANNED", "Planned"
        IN_PROGRESS = "IN_PROGRESS", "In Progress"
        COMPLETED = "COMPLETED", "Completed"
        CANCELLED = "CANCELLED", "Cancelled"

    patient = models.ForeignKey(
        Patient,
        on_delete=models.CASCADE,
        related_name="dental_treatment_plans",
    )
    consultation = models.ForeignKey(
        DentalConsultation,
        on_delete=models.CASCADE,
        related_name="treatment_plans",
    )
    service_item = models.ForeignKey(
        ServiceItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    procedure_name = models.CharField(max_length=180)
    tooth_numbers = models.CharField(max_length=80, blank=True)
    estimated_cost = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    total_sittings = models.PositiveSmallIntegerField(default=1)
    completed_sittings = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PLANNED)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.procedure_name} ({self.patient.uhid})"

    def sync_sitting_progress(self, allow_rollback=False):
        """Recalculate completed_sittings and sync lifecycle status safely."""
        done = self.sittings.filter(is_completed=True).count()
        self.completed_sittings = done
        if self.status != self.Status.CANCELLED:
            if done >= self.total_sittings and self.total_sittings > 0:
                self.status = self.Status.COMPLETED
            elif done > 0 and (
                self.status == self.Status.PLANNED
                or (allow_rollback and self.status == self.Status.COMPLETED)
            ):
                self.status = self.Status.IN_PROGRESS
            elif done == 0 and allow_rollback and self.status in (self.Status.IN_PROGRESS, self.Status.COMPLETED):
                self.status = self.Status.PLANNED
        self.save(update_fields=["completed_sittings", "status", "updated_at"])


class DentalTreatmentSitting(TimeStampedModel):
    """Individual sitting note for multi-visit procedures (e.g., RCT BMP / Obturation)."""

    treatment_plan = models.ForeignKey(
        DentalTreatmentPlan,
        on_delete=models.CASCADE,
        related_name="sittings",
    )
    sitting_number = models.PositiveSmallIntegerField(default=1)
    sitting_date = models.DateField(default=timezone.localdate)
    stage_notes = models.CharField(max_length=300)
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    is_completed = models.BooleanField(default=True)

    class Meta:
        ordering = ["sitting_number", "sitting_date"]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self.treatment_plan.sync_sitting_progress(allow_rollback=False)


class DentalLabOrder(TimeStampedModel):
    """Crown, bridge, denture, or ortho appliance tracking with dental labs."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Impression Taken / Pending Send"
        SENT_TO_LAB = "SENT_TO_LAB", "Sent to Lab"
        TRIAL_READY = "TRIAL_READY", "Received for Trial"
        DELIVERED = "DELIVERED", "Delivered / Cemented"
        CANCELLED = "CANCELLED", "Cancelled"

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="dental_lab_orders")
    consultation = models.ForeignKey(
        DentalConsultation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lab_orders",
    )
    tooth_numbers = models.CharField(max_length=60)
    prosthesis_type = models.CharField(
        max_length=100,
        help_text="e.g., PFM Crown, Zirconia, Complete Denture",
    )
    shade = models.CharField(max_length=40, blank=True)
    lab_name = models.CharField(max_length=120)
    sent_date = models.DateField(null=True, blank=True)
    expected_trial_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    notes = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.prosthesis_type} ({self.tooth_numbers}) — {self.patient.uhid}"


class DentalAttachment(models.Model):
    """RVG/IOPA X-Ray, OPG, CBCT, and consent uploads."""

    class AttachmentType(models.TextChoices):
        IOPA_RVG = "IOPA_RVG", "IOPA / RVG X-Ray"
        OPG = "OPG", "OPG (Full Mouth X-Ray)"
        CBCT = "CBCT", "CBCT Scan"
        PHOTO = "PHOTO", "Intraoral Photo"
        CONSENT = "CONSENT", "Signed Consent"

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="dental_attachments")
    consultation = models.ForeignKey(
        DentalConsultation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attachments",
    )
    attachment_type = models.CharField(
        max_length=20,
        choices=AttachmentType.choices,
        default=AttachmentType.IOPA_RVG,
    )
    title = models.CharField(max_length=140)
    file = models.FileField(upload_to="dental_records/%Y/%m/")
    notes = models.CharField(max_length=255, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at"]
