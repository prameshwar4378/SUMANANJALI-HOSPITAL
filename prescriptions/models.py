from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

from appointments.models import Appointment
from core.models import BillingUnit, TimeStampedModel
from patients.models import Patient


class RxCounter(models.Model):
    """Atomic sequence counter for Medicine and Optical prescriptions."""

    prefix = models.CharField(max_length=12, unique=True)
    last_seq = models.PositiveIntegerField(default=0)

    @classmethod
    @transaction.atomic
    def next_number(cls, prefix: str) -> str:
        year = timezone.localdate().year
        key = f"{prefix}-{year}"
        counter, _ = cls.objects.select_for_update().get_or_create(prefix=key)
        counter.last_seq += 1
        counter.save(update_fields=["last_seq"])
        return f"{prefix}-{year}-{counter.last_seq:04d}"


class MedicinePrescription(TimeStampedModel):
    """Medicine Rx created by Dental or Eye doctors and shared strictly with Medical staff."""

    class DispenseStatus(models.TextChoices):
        PENDING = "PENDING", "Pending Dispense"
        DISPENSED = "DISPENSED", "Dispensed"
        CANCELLED = "CANCELLED", "Cancelled"

    rx_number = models.CharField(max_length=32, unique=True, editable=False, db_index=True)
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="medicine_prescriptions")
    source_unit = models.ForeignKey(BillingUnit, on_delete=models.PROTECT)
    appointment = models.ForeignKey(
        Appointment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="medicine_prescriptions",
    )
    prescribed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="issued_medicine_prescriptions",
    )
    notes = models.TextField(blank=True)
    dispense_status = models.CharField(
        max_length=16,
        choices=DispenseStatus.choices,
        default=DispenseStatus.PENDING,
        db_index=True,
    )
    dispensed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dispensed_prescriptions",
    )
    dispensed_at = models.DateTimeField(null=True, blank=True)
    dispense_notes = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.rx_number} — {self.patient.full_name}"

    def save(self, *args, **kwargs):
        if not self.rx_number:
            self.rx_number = RxCounter.next_number("RX")
        super().save(*args, **kwargs)


class MedicinePrescriptionItem(models.Model):
    """Individual drug / eye drop line inside a MedicinePrescription."""

    prescription = models.ForeignKey(
        MedicinePrescription,
        on_delete=models.CASCADE,
        related_name="items",
    )
    medicine_name = models.CharField(max_length=180)
    dosage = models.CharField(max_length=80, blank=True, help_text="e.g., 500 mg, 1 drop")
    site_or_eye = models.CharField(
        max_length=60,
        blank=True,
        default="Oral",
        help_text="e.g., Oral, Right Eye (OD), Left Eye (OS), Both Eyes (OU)",
    )
    frequency = models.CharField(max_length=80, help_text="e.g., 1-0-1, QID, HS")
    duration = models.CharField(max_length=60, help_text="e.g., 5 Days, 2 Weeks")
    instructions = models.CharField(max_length=200, blank=True)

    def __str__(self):
        return f"{self.medicine_name} ({self.frequency} x {self.duration})"


class OpticalPrescription(TimeStampedModel):
    """Spectacle / Contact Lens Rx created by Eye team and shared strictly with Opticals staff."""

    class LensType(models.TextChoices):
        SINGLE_VISION = "SINGLE_VISION", "Single Vision"
        BIFOCAL = "BIFOCAL", "Bifocal"
        PROGRESSIVE = "PROGRESSIVE", "Progressive"
        ANTI_GLARE = "ANTI_GLARE", "Anti-Glare / ARC"
        BLUE_CUT = "BLUE_CUT", "Blue-Cut"
        PHOTOCHROMIC = "PHOTOCHROMIC", "Photochromic"
        CONTACT_LENS = "CONTACT_LENS", "Contact Lens"

    class OrderStatus(models.TextChoices):
        PENDING = "PENDING", "Pending Optical Order"
        ORDERED = "ORDERED", "Frame / Lens Ordered"
        READY = "READY", "Ready for Delivery"
        DELIVERED = "DELIVERED", "Delivered to Patient"
        CANCELLED = "CANCELLED", "Cancelled"

    rx_number = models.CharField(max_length=32, unique=True, editable=False, db_index=True)
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="optical_prescriptions")
    appointment = models.ForeignKey(
        Appointment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="optical_prescriptions",
    )
    prescribed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="issued_optical_prescriptions",
    )

    # Right Eye (OD)
    od_dist_sph = models.CharField(max_length=12, blank=True, verbose_name="OD Dist SPH")
    od_dist_cyl = models.CharField(max_length=12, blank=True, verbose_name="OD Dist CYL")
    od_dist_axis = models.CharField(max_length=12, blank=True, verbose_name="OD Dist AXIS")
    od_dist_va = models.CharField(max_length=16, blank=True, verbose_name="OD Dist VA")
    od_near_add = models.CharField(max_length=12, blank=True, verbose_name="OD Near ADD")
    od_near_va = models.CharField(max_length=16, blank=True, verbose_name="OD Near VA")

    # Left Eye (OS)
    os_dist_sph = models.CharField(max_length=12, blank=True, verbose_name="OS Dist SPH")
    os_dist_cyl = models.CharField(max_length=12, blank=True, verbose_name="OS Dist CYL")
    os_dist_axis = models.CharField(max_length=12, blank=True, verbose_name="OS Dist AXIS")
    os_dist_va = models.CharField(max_length=16, blank=True, verbose_name="OS Dist VA")
    os_near_add = models.CharField(max_length=12, blank=True, verbose_name="OS Near ADD")
    os_near_va = models.CharField(max_length=16, blank=True, verbose_name="OS Near VA")

    ipd_mm = models.CharField(max_length=20, blank=True, verbose_name="IPD (mm)")
    prism = models.CharField(max_length=40, blank=True)
    lens_type = models.CharField(
        max_length=24,
        choices=LensType.choices,
        default=LensType.SINGLE_VISION,
    )
    remarks = models.TextField(blank=True)

    order_status = models.CharField(
        max_length=16,
        choices=OrderStatus.choices,
        default=OrderStatus.PENDING,
        db_index=True,
    )
    handled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="handled_optical_prescriptions",
    )
    optical_notes = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.rx_number} — {self.patient.full_name}"

    def save(self, *args, **kwargs):
        if not self.rx_number:
            self.rx_number = RxCounter.next_number("OPTX")
        super().save(*args, **kwargs)


class CrossReferral(TimeStampedModel):
    """Internal referral between Dental Hospital and Eye Hospital."""

    class Priority(models.TextChoices):
        ROUTINE = "ROUTINE", "Routine"
        URGENT = "URGENT", "Urgent / Same Day"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending Reception / Target Unit"
        BOOKED = "BOOKED", "Appointment Booked"
        COMPLETED = "COMPLETED", "Consultation Completed"

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="cross_referrals")
    from_unit = models.ForeignKey(BillingUnit, on_delete=models.PROTECT, related_name="outgoing_referrals")
    to_unit = models.ForeignKey(BillingUnit, on_delete=models.PROTECT, related_name="incoming_referrals")
    source_appointment = models.ForeignKey(
        Appointment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="outgoing_referrals",
    )
    referred_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="sent_referrals",
    )
    reason = models.TextField()
    priority = models.CharField(max_length=16, choices=Priority.choices, default=Priority.ROUTINE)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    booked_appointment = models.ForeignKey(
        Appointment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="referral_origin",
    )

    class Meta:
        ordering = ["-created_at"]


class MedicineItem(TimeStampedModel):
    """Unit-scoped master catalog of medicines, eye drops, ointments, and mouthwashes."""

    class MedicineType(models.TextChoices):
        TABLET = "TABLET", "Tablet / Capsule"
        SYRUP = "SYRUP", "Syrup / Suspension"
        EYE_DROP = "EYE_DROP", "Eye Drops"
        OINTMENT = "OINTMENT", "Ointment / Gel"
        INJECTION = "INJECTION", "Injection"
        MOUTHWASH = "MOUTHWASH", "Mouthwash / Gargle"
        OTHER = "OTHER", "Other"

    billing_unit = models.ForeignKey(
        BillingUnit,
        on_delete=models.PROTECT,
        related_name="medicine_items",
    )
    name = models.CharField(max_length=180)
    generic_name = models.CharField(max_length=180, blank=True)
    medicine_type = models.CharField(
        max_length=24,
        choices=MedicineType.choices,
        default=MedicineType.TABLET,
    )
    default_dosage = models.CharField(max_length=80, blank=True)
    default_site_or_eye = models.CharField(max_length=60, blank=True)
    default_frequency = models.CharField(max_length=80, blank=True, default="1-0-1")
    default_duration = models.CharField(max_length=60, blank=True, default="5 Days")
    default_instructions = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ["billing_unit", "name"]
        unique_together = [("billing_unit", "name")]

    def __str__(self):
        return f"[{self.billing_unit.invoice_prefix}] {self.name}"


class MedicineGroup(TimeStampedModel):
    """Unit-scoped reusable medicine package / protocol group (e.g., Post-Extraction Kit, Cataract Post-Op)."""

    billing_unit = models.ForeignKey(
        BillingUnit,
        on_delete=models.PROTECT,
        related_name="medicine_groups",
    )
    title = models.CharField(max_length=160)
    purpose = models.CharField(max_length=160, blank=True)
    default_notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_medicine_groups",
    )

    class Meta:
        ordering = ["billing_unit", "title"]
        unique_together = [("billing_unit", "title")]

    def __str__(self):
        return f"[{self.billing_unit.invoice_prefix}] {self.title}"


class MedicineGroupItem(models.Model):
    """Single pre-configured medicine row inside a MedicineGroup."""

    group = models.ForeignKey(
        MedicineGroup,
        on_delete=models.CASCADE,
        related_name="items",
    )
    medicine_item = models.ForeignKey(
        MedicineItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="group_items",
    )
    medicine_name = models.CharField(max_length=180)
    dosage = models.CharField(max_length=80, blank=True)
    site_or_eye = models.CharField(max_length=60, blank=True)
    frequency = models.CharField(max_length=80, blank=True, default="1-0-1")
    duration = models.CharField(max_length=60, blank=True, default="5 Days")
    instructions = models.CharField(max_length=200, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.medicine_name} ({self.group.title})"
