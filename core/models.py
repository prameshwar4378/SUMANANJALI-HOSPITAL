from django.conf import settings
from django.db import models, transaction
from django.utils import timezone


class TimeStampedModel(models.Model):
    """Abstract base model adding created/updated timestamps."""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class HospitalSettings(TimeStampedModel):
    """
    Dynamic SaaS tenant branding & global configuration editable from Settings UI.
    Replaces any hardcoded hospital names across dashboard, sidebar, UHIDs, and printouts.
    """

    hospital_name = models.CharField(max_length=180)
    short_code = models.CharField(
        max_length=8,
        help_text="2–4 letter monogram displayed in sidebar badge when no logo is uploaded.",
    )
    tagline = models.CharField(max_length=200, blank=True)
    uhid_prefix = models.CharField(
        max_length=8,
        default="UH",
        help_text="Prefix for patient UHID generation (e.g., UH -> UH-2026-0001).",
    )
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=60, blank=True)
    email = models.EmailField(blank=True)
    website = models.URLField(blank=True)
    logo = models.ImageField(upload_to="hospital_branding/", null=True, blank=True)
    default_print_footer = models.CharField(
        max_length=255,
        blank=True,
        default="Thank you for visiting. Get well soon!",
    )

    class Meta:
        verbose_name = "Hospital Settings"
        verbose_name_plural = "Hospital Settings"

    def __str__(self):
        return self.hospital_name

    @classmethod
    def get_solo(cls):
        obj = cls.objects.order_by("pk").first()
        if obj is not None:
            return obj
        return cls.objects.create(
            hospital_name=getattr(settings, "DEFAULT_HOSPITAL_NAME", "Hospital HMS"),
            short_code=getattr(settings, "DEFAULT_HOSPITAL_SHORT_CODE", "HM"),
            tagline=getattr(settings, "DEFAULT_HOSPITAL_TAGLINE", "Dental • Eye • Medical • Opticals"),
            uhid_prefix=getattr(settings, "DEFAULT_UHID_PREFIX", "UH"),
        )

    def brand_stem(self) -> str:
        """Return base hospital name without trailing 'Hospital' for unit billing headers."""
        name = (self.hospital_name or "").strip()
        if name.lower().endswith(" hospital"):
            stem = name[:-9].strip()
            if stem:
                return stem
        return name or "Hospital"

    @classmethod
    def unit_title_suffixes(cls) -> dict:
        return {
            BillingUnit.Code.DENTAL: "DENTAL HOSPITAL",
            BillingUnit.Code.EYE: "EYE HOSPITAL",
            BillingUnit.Code.MEDICAL: "MEDICALS",
            BillingUnit.Code.OPTICAL: "OPTICALS",
        }

    def sync_billing_units(
        self,
        *,
        previous_stem: str | None = None,
        previous_footer: str | None = None,
        force: bool = False,
    ):
        """
        Keep BillingUnit headers/footers synchronized with HospitalSettings.
        When `force=True`, refreshes all standard unit titles, footers, and addresses.
        When `force=False`, automatically updates units tracking the previous hospital stem
        (or any legacy placeholder title).
        """
        new_stem = self.brand_stem().upper()
        old_stem = (previous_stem or "").strip().upper()
        suffix_map = self.unit_title_suffixes()

        for unit in BillingUnit.objects.all():
            changed_fields = []
            suffix = suffix_map.get(unit.code)
            cur_title = (unit.billing_title or "").strip().upper()

            if suffix:
                tracks_old_stem = bool(old_stem and cur_title == f"{old_stem} {suffix}".strip())
                is_empty_or_legacy = (not cur_title) or ("SUMANAJALI" in cur_title)
                if force or tracks_old_stem or is_empty_or_legacy:
                    target_title = f"{new_stem} {suffix}".strip()
                    if unit.billing_title != target_title:
                        unit.billing_title = target_title
                        changed_fields.append("billing_title")

            new_footer = (self.default_print_footer or "").strip()
            cur_footer = (unit.footer_notes or "").strip()
            if new_footer and (
                force
                or not cur_footer
                or "sumanajali" in cur_footer.lower()
                or (previous_footer and cur_footer == previous_footer.strip())
            ):
                if unit.footer_notes != new_footer:
                    unit.footer_notes = new_footer
                    changed_fields.append("footer_notes")

            if self.address and (force or not (unit.address or "").strip()):
                if unit.address != self.address:
                    unit.address = self.address
                    changed_fields.append("address")

            if changed_fields:
                unit.save(update_fields=[*changed_fields, "updated_at"])

    def save(self, *args, **kwargs):
        old_stem = None
        old_footer = None
        if self.pk:
            prev = HospitalSettings.objects.filter(pk=self.pk).first()
            if prev:
                old_stem = prev.brand_stem()
                old_footer = prev.default_print_footer
        super().save(*args, **kwargs)
        self.sync_billing_units(previous_stem=old_stem, previous_footer=old_footer, force=False)


class BillingUnit(TimeStampedModel):
    """
    Represents a distinct hospital department / billing entity under one roof.
    Each unit maintains its own printed Billing Title and independent sequential invoice series.
    """

    class Code(models.TextChoices):
        DENTAL = "DENTAL", "Dental Hospital"
        EYE = "EYE", "Eye Hospital"
        MEDICAL = "MEDICAL", "Medical / Pharmacy"
        OPTICAL = "OPTICAL", "Opticals"

    code = models.CharField(
        max_length=20,
        unique=True,
        help_text="Unique uppercase unit code (e.g., DENTAL, EYE, MEDICAL, OPTICAL, or custom code).",
    )
    name = models.CharField(max_length=120)
    billing_title = models.CharField(
        max_length=180,
        help_text="Printed prominently at the top of invoices for this unit.",
    )
    subtitle = models.CharField(max_length=220, blank=True)
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=60, blank=True)
    email = models.EmailField(blank=True)
    registration_no = models.CharField(max_length=80, blank=True)
    tax_id = models.CharField(max_length=50, blank=True, verbose_name="GST / Tax ID")
    invoice_prefix = models.CharField(max_length=12, default="INV")
    next_invoice_seq = models.PositiveIntegerField(default=1)
    token_prefix = models.CharField(max_length=6, default="T")
    last_token_date = models.DateField(null=True, blank=True)
    last_token_seq = models.PositiveIntegerField(default=0)
    logo = models.ImageField(upload_to="unit_logos/", null=True, blank=True)
    footer_notes = models.TextField(
        blank=True,
        default="Thank you for visiting. Get well soon!",
    )
    accent_color = models.CharField(max_length=20, default="#28375C")
    is_clinical = models.BooleanField(
        default=True,
        help_text="True for clinical departments (Dental, Eye) with OPD appointments.",
    )
    is_billing_active = models.BooleanField(
        default=True,
        help_text="True if full invoicing is enabled in this phase.",
    )
    is_active = models.BooleanField(default=True)
    display_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["display_order", "name"]

    def __str__(self):
        return f"{self.name} ({self.billing_title})"

    @classmethod
    @transaction.atomic
    def allocate_invoice_number(cls, unit_id: int) -> str:
        """Atomically generate the next unit-specific sequential invoice number."""
        unit = cls.objects.select_for_update().get(pk=unit_id)
        year = timezone.localdate().year
        seq = unit.next_invoice_seq
        unit.next_invoice_seq = seq + 1
        unit.save(update_fields=["next_invoice_seq", "updated_at"])
        return f"{unit.invoice_prefix}-{year}-{seq:04d}"

    @classmethod
    @transaction.atomic
    def allocate_token_number(cls, unit_id: int, target_date=None) -> str:
        """Atomically generate a daily resetting OPD queue token for a unit."""
        today = timezone.localdate()
        target_date = target_date or today
        unit = cls.objects.select_for_update().get(pk=unit_id)
        if target_date == today:
            if unit.last_token_date != today:
                seq = 1
                unit.last_token_date = today
            else:
                seq = unit.last_token_seq + 1
            unit.last_token_seq = seq
            unit.save(update_fields=["last_token_date", "last_token_seq", "updated_at"])
            return f"{unit.token_prefix}-{seq:02d}"

        from appointments.models import Appointment
        existing_tokens = (
            Appointment.objects.filter(billing_unit_id=unit_id, appointment_date=target_date)
            .exclude(token_number="")
            .values_list("token_number", flat=True)
        )
        max_seq = 0
        for tok in existing_tokens:
            tail = (tok or "").rsplit("-", 1)[-1]
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
        return f"{unit.token_prefix}-{max_seq + 1:02d}"


class AuditLog(models.Model):
    """Immutable audit trail for sensitive clinical, billing, and role actions."""

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_logs",
    )
    action = models.CharField(max_length=80, db_index=True)
    model_name = models.CharField(max_length=80, blank=True)
    object_id = models.CharField(max_length=64, blank=True)
    summary = models.CharField(max_length=500)
    changes = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"[{self.action}] {self.summary}"
