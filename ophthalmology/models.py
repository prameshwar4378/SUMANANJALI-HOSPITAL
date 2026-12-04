from django.conf import settings
from django.db import models

from appointments.models import Appointment
from billing.models import ServiceItem
from core.models import TimeStampedModel
from patients.models import Patient


class OptometryWorkup(TimeStampedModel):
    """Preliminary optometry evaluation (VA, AR, Lensometry, IOP, Vitals)."""

    class IOPMethod(models.TextChoices):
        NCT = "NCT", "Non-Contact Tonometer (NCT)"
        GOLDMANN = "GOLDMANN", "Goldmann Applanation"
        PERKINS = "PERKINS", "Perkins"
        DIGITAL = "DIGITAL", "Digital"

    appointment = models.OneToOneField(
        Appointment,
        on_delete=models.CASCADE,
        related_name="optometry_workup",
    )
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="optometry_workups")
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )

    # Visual Acuity
    od_ucva = models.CharField(max_length=20, blank=True, verbose_name="OD UCVA")
    od_bcva = models.CharField(max_length=20, blank=True, verbose_name="OD BCVA")
    od_pinhole = models.CharField(max_length=20, blank=True, verbose_name="OD Pinhole")
    od_near_va = models.CharField(max_length=20, blank=True, verbose_name="OD Near VA")
    os_ucva = models.CharField(max_length=20, blank=True, verbose_name="OS UCVA")
    os_bcva = models.CharField(max_length=20, blank=True, verbose_name="OS BCVA")
    os_pinhole = models.CharField(max_length=20, blank=True, verbose_name="OS Pinhole")
    os_near_va = models.CharField(max_length=20, blank=True, verbose_name="OS Near VA")

    # Auto-Refractometer (AR)
    od_ar_sph = models.CharField(max_length=12, blank=True)
    od_ar_cyl = models.CharField(max_length=12, blank=True)
    od_ar_axis = models.CharField(max_length=12, blank=True)
    os_ar_sph = models.CharField(max_length=12, blank=True)
    os_ar_cyl = models.CharField(max_length=12, blank=True)
    os_ar_axis = models.CharField(max_length=12, blank=True)

    # Present Glasses (Lensometry)
    od_pg_sph = models.CharField(max_length=12, blank=True)
    od_pg_cyl = models.CharField(max_length=12, blank=True)
    od_pg_axis = models.CharField(max_length=12, blank=True)
    os_pg_sph = models.CharField(max_length=12, blank=True)
    os_pg_cyl = models.CharField(max_length=12, blank=True)
    os_pg_axis = models.CharField(max_length=12, blank=True)

    # Intraocular Pressure (mmHg)
    od_iop = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True, verbose_name="OD IOP (mmHg)")
    os_iop = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True, verbose_name="OS IOP (mmHg)")
    iop_method = models.CharField(max_length=16, choices=IOPMethod.choices, default=IOPMethod.NCT)
    iop_time = models.TimeField(null=True, blank=True)

    blood_pressure = models.CharField(max_length=24, blank=True)
    rbs_mg_dl = models.CharField(max_length=24, blank=True, verbose_name="RBS (mg/dL)")
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Optometry ({self.patient.uhid}) — {self.created_at.strftime('%Y-%m-%d')}"


class EyeClinicalExam(TimeStampedModel):
    """Ophthalmologist clinical slit-lamp, fundus, diagnosis & treatment exam."""

    appointment = models.OneToOneField(
        Appointment,
        on_delete=models.CASCADE,
        related_name="eye_exam",
    )
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="eye_exams")
    ophthalmologist = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="eye_exams",
    )
    chief_complaint = models.TextField()
    ocular_history = models.TextField(blank=True)

    # Anterior Segment (Slit-Lamp)
    od_lids_conjunctiva = models.CharField(max_length=180, blank=True, default="Normal")
    os_lids_conjunctiva = models.CharField(max_length=180, blank=True, default="Normal")
    od_cornea = models.CharField(max_length=180, blank=True, default="Clear")
    os_cornea = models.CharField(max_length=180, blank=True, default="Clear")
    od_ac_pupil = models.CharField(max_length=180, blank=True, default="Deep / Round / Reactive")
    os_ac_pupil = models.CharField(max_length=180, blank=True, default="Deep / Round / Reactive")
    od_lens = models.CharField(max_length=180, blank=True, default="Clear")
    os_lens = models.CharField(max_length=180, blank=True, default="Clear")

    # Posterior Segment (Fundus)
    od_fundus_disc = models.CharField(max_length=180, blank=True)
    os_fundus_disc = models.CharField(max_length=180, blank=True)
    od_macula_retina = models.CharField(max_length=180, blank=True)
    os_macula_retina = models.CharField(max_length=180, blank=True)

    dilated = models.BooleanField(default=False)
    diagnosis = models.TextField()
    advice_plan = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Eye Exam ({self.patient.uhid}) — {self.created_at.strftime('%Y-%m-%d')}"


class EyeDiagnosticReport(models.Model):
    """Biometry / A-Scan, OCT, Perimetry, B-Scan, and Fundus photography reports."""

    class TestType(models.TextChoices):
        BIOMETRY = "BIOMETRY", "A-Scan / Biometry (IOL Calc)"
        OCT = "OCT", "OCT Scan"
        PERIMETRY = "PERIMETRY", "Visual Field (Perimetry)"
        B_SCAN = "B_SCAN", "B-Scan Ultrasonography"
        FUNDUS_PHOTO = "FUNDUS_PHOTO", "Fundus Photo"
        PACHYMETRY = "PACHYMETRY", "Pachymetry"

    class EyeSide(models.TextChoices):
        OD = "OD", "Right Eye (OD)"
        OS = "OS", "Left Eye (OS)"
        OU = "OU", "Both Eyes (OU)"

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="eye_diagnostics")
    eye_exam = models.ForeignKey(
        EyeClinicalExam,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="diagnostics",
    )
    test_type = models.CharField(max_length=24, choices=TestType.choices, default=TestType.BIOMETRY)
    eye_side = models.CharField(max_length=4, choices=EyeSide.choices, default=EyeSide.OU)
    k1 = models.CharField(max_length=24, blank=True, verbose_name="K1 Reading")
    k2 = models.CharField(max_length=24, blank=True, verbose_name="K2 Reading")
    axial_length = models.CharField(max_length=24, blank=True)
    iol_power = models.CharField(max_length=32, blank=True, verbose_name="Recommended IOL Power")
    summary = models.TextField(blank=True)
    file = models.FileField(upload_to="eye_diagnostics/%Y/%m/", null=True, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at"]


class EyeSurgeryRecord(TimeStampedModel):
    """Minor OT & Major Eye Surgery (Cataract / Phaco / IOL / Laser) tracker."""

    class ProcedureType(models.TextChoices):
        PHACO = "PHACO", "Phacoemulsification + IOL"
        SICS = "SICS", "SICS + IOL"
        PTERYGIUM = "PTERYGIUM", "Pterygium Excision + Autograft"
        YAG = "YAG", "YAG Capsulotomy / PI"
        ANTI_VEGF = "ANTI_VEGF", "Intravitreal Injection (Anti-VEGF)"
        CHALAZION = "CHALAZION", "Chalazion I&D"
        GLAUCOMA = "GLAUCOMA", "Glaucoma Surgery"
        DCR = "DCR", "DCR / Syringing & Probing"
        OTHER = "OTHER", "Other Eye Surgery / Procedure"

    class Status(models.TextChoices):
        PLANNED = "PLANNED", "Advised / Planned"
        SCHEDULED = "SCHEDULED", "OT Scheduled"
        COMPLETED = "COMPLETED", "Completed"
        CANCELLED = "CANCELLED", "Cancelled"

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="eye_surgeries")
    eye_exam = models.ForeignKey(
        EyeClinicalExam,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="surgeries",
    )
    surgeon = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="eye_surgeries",
    )
    service_item = models.ForeignKey(
        ServiceItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    procedure_type = models.CharField(
        max_length=24,
        choices=ProcedureType.choices,
        default=ProcedureType.PHACO,
    )
    procedure_name = models.CharField(max_length=180)
    eye_side = models.CharField(
        max_length=4,
        choices=EyeDiagnosticReport.EyeSide.choices,
        default=EyeDiagnosticReport.EyeSide.OD,
    )
    scheduled_date = models.DateField(null=True, blank=True)
    surgery_date = models.DateField(null=True, blank=True)
    iol_brand_model = models.CharField(max_length=120, blank=True)
    iol_power = models.CharField(max_length=32, blank=True)
    iol_batch_no = models.CharField(max_length=60, blank=True)
    pre_op_fitness_cleared = models.BooleanField(default=False)
    consent_signed = models.BooleanField(default=False)
    surgery_notes = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PLANNED)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.procedure_name} ({self.eye_side}) — {self.patient.uhid}"
