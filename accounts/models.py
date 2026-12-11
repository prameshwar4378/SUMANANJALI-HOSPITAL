from django.contrib.auth.models import AbstractUser
from django.db import models

from core.models import BillingUnit, TimeStampedModel
from .permissions import ALL_FEATURE_KEYS


class DynamicRole(TimeStampedModel):
    """
    Admin-defined role template bundling feature keys and default hospital units.
    Completely dynamic: admins can create, rename, edit, or delete roles anytime.
    """

    name = models.CharField(max_length=120, unique=True)
    description = models.CharField(max_length=255, blank=True)
    default_units = models.ManyToManyField(
        BillingUnit,
        blank=True,
        related_name="dynamic_roles",
    )
    features = models.JSONField(
        default=list,
        blank=True,
        help_text="List of feature permission keys enabled for this role template.",
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class User(AbstractUser):
    """
    Hospital user account with dynamic per-user feature permissions and
    hospital-unit scoping (controlled from Admin Panel).
    """

    is_developer = models.BooleanField(
        default=False,
        verbose_name="Master Admin Access",
        help_text="Full admin control across all dynamic roles, features, and hospital units.",
    )
    job_title = models.CharField(
        max_length=100,
        blank=True,
        help_text="Optional display title (e.g., Dental Super Admin, Front Desk, Phaco Surgeon).",
    )
    custom_role = models.ForeignKey(
        DynamicRole,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="users",
        help_text="Optional dynamic role template.",
    )
    override_role_features = models.BooleanField(
        default=False,
        help_text="If checked, uses this user's own feature checkboxes instead of their role template.",
    )
    granted_features = models.JSONField(
        default=list,
        blank=True,
        help_text="Per-user feature permission keys.",
    )
    assigned_units = models.ManyToManyField(
        BillingUnit,
        blank=True,
        related_name="staff_members",
        help_text="Hospital units (Dental, Eye, Medical, Opticals) this user can access.",
    )
    qualification = models.CharField(max_length=120, blank=True)
    registration_number = models.CharField(
        max_length=80,
        blank=True,
        help_text="DCI / MCI / State Council Registration No.",
    )
    phone = models.CharField(max_length=20, blank=True)
    consultation_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        help_text="Default OPD consultation fee if marked as a consulting doctor.",
    )
    max_discount_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
        help_text="Maximum invoice discount percentage allowed for this user.",
    )

    class Meta:
        ordering = ["first_name", "username"]

    def __str__(self):
        full = self.get_full_name().strip()
        return full or self.username

    @property
    def display_name(self):
        full = self.get_full_name().strip()
        return full or self.username

    @property
    def is_full_developer(self) -> bool:
        """Internal master-admin check (superuser or Master Admin Access flag)."""
        return bool(self.is_superuser or self.is_developer)

    @property
    def is_full_admin(self) -> bool:
        """Full hospital Master Admin access across all units and roles."""
        return self.is_full_developer

    @property
    def is_super_admin(self) -> bool:
        """Backward-compatible property for Master Admin / super-admin checks."""
        return self.is_full_developer

    def get_role_display(self) -> str:
        """Human-readable label for topbar, sidebar, and tables."""
        if self.is_full_admin:
            return self.job_title or "Master Admin"
        if self.job_title:
            return self.job_title
        if self.custom_role:
            return self.custom_role.name
        return "Custom Access User"

    def active_feature_set(self) -> set:
        """Return set of effective feature permission keys for this user."""
        if not self.is_active:
            return set()
        if self.is_full_developer:
            return set(ALL_FEATURE_KEYS)
        if self.override_role_features or not self.custom_role_id:
            return set(self.granted_features or [])
        return set(self.custom_role.features or [])

    def has_feature(self, feature_key: str) -> bool:
        if not self.is_active:
            return False
        if self.is_full_developer:
            return True
        return feature_key in self.active_feature_set()

    def has_any_feature(self, *feature_keys: str) -> bool:
        if not self.is_active:
            return False
        if self.is_full_developer:
            return True
        active = self.active_feature_set()
        return any(k in active for k in feature_keys)

    @property
    def is_consulting_doctor(self) -> bool:
        """
        True only when explicitly marked with `appointments.is_doctor`
        (admin/superuser accounts are NOT treated as doctors unless explicitly flagged).
        """
        if not self.is_active:
            return False
        if self.is_full_developer:
            if self.custom_role_id and not self.override_role_features:
                return "appointments.is_doctor" in (self.custom_role.features or [])
            return "appointments.is_doctor" in (self.granted_features or [])
        return self.has_feature("appointments.is_doctor")

    def accessible_billing_units(self):
        """Return BillingUnit queryset scoped to this user's assigned units."""
        qs = BillingUnit.objects.filter(is_active=True)
        if self.is_full_developer:
            return qs
        return self.assigned_units.filter(is_active=True)

    def can_access_unit(self, unit) -> bool:
        if self.is_full_developer:
            return True
        unit_code = unit.code if hasattr(unit, "code") else str(unit)
        return self.assigned_units.filter(code=unit_code, is_active=True).exists()

    # Clean dynamic feature properties used across views & templates
    @property
    def can_access_dental_clinical(self) -> bool:
        return self.has_any_feature("dental.queue", "dental.clinical", "dental.lab_orders") and self.can_access_unit(
            BillingUnit.Code.DENTAL
        )

    @property
    def can_access_eye_clinical(self) -> bool:
        return self.has_any_feature("eye.queue", "eye.optometry", "eye.exam", "eye.surgery") and self.can_access_unit(
            BillingUnit.Code.EYE
        )

    @property
    def can_access_billing(self) -> bool:
        return self.has_any_feature(
            "billing.orders",
            "billing.invoices",
            "billing.create_invoice",
            "billing.services",
        )

    @property
    def can_access_medical_portal(self) -> bool:
        return self.has_feature("sharing.medical_rx")

    @property
    def can_access_optical_portal(self) -> bool:
        return self.has_feature("sharing.optical_rx")

    @property
    def can_manage_appointments(self) -> bool:
        return self.has_any_feature(
            "patients.manage",
            "appointments.book",
            "appointments.schedules",
        )

    @property
    def can_view_reports(self) -> bool:
        return self.has_feature("reports.view")
