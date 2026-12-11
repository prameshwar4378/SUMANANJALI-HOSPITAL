from datetime import datetime, timedelta
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

from core.models import BillingUnit, TimeStampedModel
from patients.models import Patient


class AppointmentCounter(models.Model):
    """Atomic sequence counter for appointment numbers."""

    year = models.PositiveIntegerField(unique=True)
    last_seq = models.PositiveIntegerField(default=0)

    @classmethod
    @transaction.atomic
    def next_number(cls) -> str:
        year = timezone.localdate().year
        counter, _ = cls.objects.select_for_update().get_or_create(year=year)
        counter.last_seq += 1
        counter.save(update_fields=["last_seq"])
        return f"APT-{year}-{counter.last_seq:04d}"


class DoctorSchedule(TimeStampedModel):
    """Recurring weekly clinic shift schedule for a clinician."""

    class Weekday(models.IntegerChoices):
        MONDAY = 0, "Monday"
        TUESDAY = 1, "Tuesday"
        WEDNESDAY = 2, "Wednesday"
        THURSDAY = 3, "Thursday"
        FRIDAY = 4, "Friday"
        SATURDAY = 5, "Saturday"
        SUNDAY = 6, "Sunday"

    doctor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="clinic_schedules",
    )
    billing_unit = models.ForeignKey(
        BillingUnit,
        on_delete=models.CASCADE,
        related_name="doctor_schedules",
    )
    weekday = models.PositiveSmallIntegerField(choices=Weekday.choices)
    start_time = models.TimeField()
    end_time = models.TimeField()
    slot_duration_minutes = models.PositiveSmallIntegerField(default=15)
    max_walkins = models.PositiveSmallIntegerField(default=5)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["doctor", "weekday", "start_time"]
        unique_together = ("doctor", "weekday", "start_time")

    def __str__(self):
        return (
            f"{self.doctor} — {self.get_weekday_display()} "
            f"({self.start_time.strftime('%H:%M')}–{self.end_time.strftime('%H:%M')})"
        )

    def clean(self):
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValidationError("End time must be after start time.")

    @property
    def slot_capacity(self) -> int:
        if not self.start_time or not self.end_time or self.end_time <= self.start_time:
            return 0
        duration = max(5, int(self.slot_duration_minutes or 15))
        total_mins = (
            (self.end_time.hour * 60 + self.end_time.minute)
            - (self.start_time.hour * 60 + self.start_time.minute)
        )
        return max(0, total_mins // duration)


class DoctorBlockout(TimeStampedModel):
    """Leave, holiday, or OT schedule blockout disabling OPD slots."""

    class BlockType(models.TextChoices):
        OT = "OT", "Surgery / OT Block"
        LEAVE = "LEAVE", "Doctor Leave"
        HOLIDAY = "HOLIDAY", "Hospital Holiday"
        OTHER = "OTHER", "Other Unavailable"

    doctor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="blockouts",
    )
    block_date = models.DateField(db_index=True)
    start_time = models.TimeField(null=True, blank=True, help_text="Leave blank for full-day block.")
    end_time = models.TimeField(null=True, blank=True)
    block_type = models.CharField(max_length=20, choices=BlockType.choices, default=BlockType.LEAVE)
    reason = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_blockouts",
    )

    class Meta:
        ordering = ["-block_date", "start_time"]

    def __str__(self):
        return f"{self.doctor} blocked on {self.block_date} ({self.get_block_type_display()})"


class Appointment(TimeStampedModel):
    """Unified patient appointment and live OPD visit tracker across Dental & Eye."""

    class AppointmentType(models.TextChoices):
        NEW_CONSULT = "NEW_CONSULT", "New Consultation"
        FOLLOW_UP = "FOLLOW_UP", "Follow-Up Review"
        PROCEDURE = "PROCEDURE", "Procedure Sitting (RCT / Ortho / Laser)"
        POST_OP = "POST_OP", "Post-Op Check"
        DIAGNOSTIC = "DIAGNOSTIC", "Diagnostic / Scan Only"
        WALK_IN = "WALK_IN", "Walk-In / Emergency"

    class Source(models.TextChoices):
        WALK_IN = "WALK_IN", "Walk-In"
        PHONE = "PHONE", "Phone Booking"
        FOLLOW_UP = "FOLLOW_UP", "Follow-Up Recall"
        REFERRAL = "REFERRAL", "Internal Cross-Referral"

    class Status(models.TextChoices):
        BOOKED = "BOOKED", "Booked"
        CONFIRMED = "CONFIRMED", "Confirmed"
        CHECKED_IN = "CHECKED_IN", "Checked-In"
        OPTOMETRY = "OPTOMETRY", "With Optometrist"
        CALLED = "CALLED", "Token Called (Next)"
        IN_CONSULT = "IN_CONSULT", "In Consultation"
        PROCEDURE = "PROCEDURE", "In Procedure / Diagnostic"
        BILLING_PENDING = "BILLING_PENDING", "Billing Pending"
        COMPLETED = "COMPLETED", "Completed"
        RESCHEDULED = "RESCHEDULED", "Rescheduled"
        CANCELLED = "CANCELLED", "Cancelled"
        NO_SHOW = "NO_SHOW", "No-Show"

    INACTIVE_SLOT_STATUSES = {Status.CANCELLED, Status.RESCHEDULED, Status.NO_SHOW}
    UPCOMING_STATUSES = {Status.BOOKED, Status.CONFIRMED}
    WAITING_STATUSES = {Status.CHECKED_IN, Status.OPTOMETRY, Status.CALLED}
    IN_CARE_STATUSES = {Status.IN_CONSULT, Status.PROCEDURE, Status.BILLING_PENDING}

    appointment_no = models.CharField(max_length=24, unique=True, editable=False, db_index=True)
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="appointments")
    billing_unit = models.ForeignKey(
        BillingUnit,
        on_delete=models.PROTECT,
        related_name="appointments",
    )
    doctor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="doctor_appointments",
    )
    appointment_date = models.DateField(db_index=True)
    slot_time = models.TimeField(null=True, blank=True)
    appointment_type = models.CharField(
        max_length=20,
        choices=AppointmentType.choices,
        default=AppointmentType.NEW_CONSULT,
    )
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.WALK_IN)
    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.BOOKED,
        db_index=True,
    )
    token_number = models.CharField(max_length=16, blank=True)
    chief_reason = models.CharField(max_length=255, blank=True)
    rescheduled_from = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="rescheduled_to",
    )
    cancellation_reason = models.CharField(max_length=255, blank=True)

    checked_in_at = models.DateTimeField(null=True, blank=True)
    precheck_started_at = models.DateTimeField(null=True, blank=True)
    called_at = models.DateTimeField(null=True, blank=True)
    consult_started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_appointments",
    )

    class Meta:
        ordering = ["-appointment_date", "slot_time", "created_at"]

    def __str__(self):
        return f"{self.appointment_no} — {self.patient.full_name} ({self.billing_unit.name})"

    def save(self, *args, **kwargs):
        if not self.appointment_no:
            self.appointment_no = AppointmentCounter.next_number()
        super().save(*args, **kwargs)

    @property
    def wait_minutes(self):
        if not self.checked_in_at:
            return None
        if self.consult_started_at:
            start_point = self.consult_started_at
        elif self.precheck_started_at and not self.is_actively_waiting:
            start_point = self.precheck_started_at
        else:
            return None
        delta = start_point - self.checked_in_at
        return max(0, int(delta.total_seconds() // 60))

    @property
    def is_actively_waiting(self) -> bool:
        return bool(
            self.checked_in_at
            and not self.consult_started_at
            and self.status in (self.Status.CHECKED_IN, self.Status.OPTOMETRY, self.Status.CALLED)
        )

    @property
    def live_wait_minutes(self):
        """Return historical wait time if started, or live elapsed waiting-room minutes if still waiting."""
        if self.wait_minutes is not None:
            return self.wait_minutes
        if self.is_actively_waiting:
            return max(0, int((timezone.now() - self.checked_in_at).total_seconds() // 60))
        return None

    @property
    def consult_duration_minutes(self):
        if self.consult_started_at and self.completed_at:
            return max(0, int((self.completed_at - self.consult_started_at).total_seconds() // 60))
        return None

    @property
    def reschedule_hops(self) -> int:
        hops = 0
        seen = {self.pk}
        cur = self.rescheduled_from
        while cur is not None and cur.pk not in seen and hops < 20:
            hops += 1
            seen.add(cur.pk)
            cur = cur.rescheduled_from
        return hops

    @classmethod
    def get_available_slots(cls, doctor, target_date):
        """Return list of slot dicts {time, label, status: 'available'|'booked'|'blocked'}."""
        weekday = target_date.weekday()
        schedules = DoctorSchedule.objects.filter(
            doctor=doctor,
            weekday=weekday,
            is_active=True,
        ).order_by("start_time")

        blockouts = list(DoctorBlockout.objects.filter(doctor=doctor, block_date=target_date))
        for blk in blockouts:
            if blk.start_time is None and blk.end_time is None:
                return []  # Full day blocked

        booked_times = set(
            cls.objects.filter(
                doctor=doctor,
                appointment_date=target_date,
                slot_time__isnull=False,
            )
            .exclude(status__in=cls.INACTIVE_SLOT_STATUSES)
            .values_list("slot_time", flat=True)
        )

        slots = []
        for sched in schedules:
            cursor = datetime.combine(target_date, sched.start_time)
            end_dt = datetime.combine(target_date, sched.end_time)
            step = timedelta(minutes=max(5, sched.slot_duration_minutes))
            while cursor < end_dt:
                t = cursor.time()
                is_blocked = any(
                    blk.start_time and blk.end_time and blk.start_time <= t < blk.end_time
                    for blk in blockouts
                )
                if is_blocked:
                    slot_state = "blocked"
                elif t in booked_times:
                    slot_state = "booked"
                else:
                    slot_state = "available"
                slots.append(
                    {
                        "value": t.strftime("%H:%M"),
                        "label": cursor.strftime("%I:%M %p"),
                        "state": slot_state,
                    }
                )
                cursor += step
        return slots


class FollowUpPlan(TimeStampedModel):
    """Doctor-initiated follow-up recommendation queued for Reception recall."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending Scheduling"
        BOOKED = "BOOKED", "Appointment Booked"
        COMPLETED = "COMPLETED", "Completed"
        MISSED = "MISSED", "Missed"
        CANCELLED = "CANCELLED", "Cancelled"

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="followup_plans")
    billing_unit = models.ForeignKey(BillingUnit, on_delete=models.PROTECT)
    doctor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="recommended_followups",
    )
    source_appointment = models.ForeignKey(
        Appointment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="generated_followups",
    )
    recommended_date = models.DateField(db_index=True)
    purpose = models.CharField(max_length=200)
    notes = models.TextField(blank=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    linked_appointment = models.ForeignKey(
        Appointment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="fulfilled_followup",
    )

    class Meta:
        ordering = ["recommended_date", "created_at"]

    def __str__(self):
        return f"{self.patient.uhid} — {self.purpose} on {self.recommended_date}"


class AppointmentReminderLog(models.Model):
    """Tracks call/SMS/WhatsApp reminders for appointments and follow-up recalls."""

    class Channel(models.TextChoices):
        CALL = "CALL", "Phone Call"
        SMS = "SMS", "SMS"
        WHATSAPP = "WHATSAPP", "WhatsApp"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        SENT = "SENT", "Sent"
        CONFIRMED = "CONFIRMED", "Confirmed by Patient"
        FAILED = "FAILED", "Unreachable / Failed"

    appointment = models.ForeignKey(
        Appointment,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="reminders",
    )
    follow_up = models.ForeignKey(
        FollowUpPlan,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="reminders",
    )
    channel = models.CharField(max_length=16, choices=Channel.choices, default=Channel.CALL)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.SENT)
    notes = models.CharField(max_length=255, blank=True)
    logged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
