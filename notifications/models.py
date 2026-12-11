from django.conf import settings
from django.db import models


EVENT_CHOICES = [
    ('PATIENT_REGISTER', 'Patient Registration Welcome'),
    ('APPOINTMENT_BOOKED', 'Scheduled Appointment Confirmation'),
    ('WALKIN_TOKEN', 'Walk-In / Check-In Token Slip'),
    ('TOKEN_CALLED', 'OPD Queue Token Call Alert'),
    ('APPOINTMENT_COMPLETED', 'Consultation Completion Summary'),
    ('FOLLOWUP_REMINDER', 'Follow-Up Recall Reminder'),
    ('MEDICINE_RX', 'Medicine / Eye-Drop Prescription'),
    ('MEDICINE_DISPENSED', 'Medical / Pharmacy Dispensed'),
    ('OPTICAL_RX', 'Opticals Spectacle / Lens Order & Ready Alert'),
    ('INVOICE_CREATED', 'Hospital Invoice / Bill Generated'),
    ('PAYMENT_RECEIPT', 'Official Payment Receipt'),
    ('DUE_REMINDER', 'Pending Balance Due Reminder'),
    ('CUSTOM_MESSAGE', 'Custom Patient Message'),
]

MANUAL_ONLY_EVENTS = (
    'DUE_REMINDER',
    'FOLLOWUP_REMINDER',
    'CUSTOM_MESSAGE',
    'SYSTEM_TEST',
)


class WhatsAppConfig(models.Model):
    """
    Singleton configuration for the Hospital WhatsApp Bridge & Messaging Engine.
    """
    PROVIDER_CHOICES = [
        ('LOCAL_WHATSAPP', 'Local WhatsApp Bridge (Self-Hosted QR Login)'),
        ('MANUAL_DEEPLINK', 'Manual WhatsApp Web Link (wa.me 1-Click)'),
        ('SIMULATOR', 'Simulator / Test Logger (No Live Dispatch)'),
    ]

    DISPATCH_MODE_CHOICES = [
        ('both', 'Both (Automatic Dispatch + Manual Buttons)'),
        ('automatic', 'Automatic Only (Auto Dispatch; Hide Manual Buttons)'),
        ('manual', 'Manual Only (Manual Send Buttons; No Auto Dispatch)'),
        ('off', 'Disabled (Turn Off All WhatsApp Messaging)'),
    ]

    is_enabled = models.BooleanField(
        default=True,
        verbose_name='WhatsApp Service Active',
        help_text='Master switch to enable or pause WhatsApp messaging across the hospital.',
    )
    provider = models.CharField(
        max_length=30,
        choices=PROVIDER_CHOICES,
        default='LOCAL_WHATSAPP',
        verbose_name='Gateway Provider',
    )
    dispatch_mode = models.CharField(
        max_length=20,
        choices=DISPATCH_MODE_CHOICES,
        default='both',
        verbose_name='Dispatch Mode',
    )
    bridge_endpoint = models.CharField(
        max_length=255,
        default='http://127.0.0.1:3000',
        verbose_name='WhatsApp Bridge URL',
        help_text='Base URL of the local Node.js WhatsApp Bridge (default: http://127.0.0.1:3000).',
    )
    bridge_token = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name='Bridge Auth Token (Optional)',
        help_text='Optional shared secret matching WHATSAPP_BRIDGE_TOKEN if configured.',
    )
    default_country_code = models.CharField(
        max_length=10,
        default='91',
        verbose_name='Default Country Code',
        help_text='Prepended automatically to 10-digit local mobile numbers (e.g. 91 for India).',
    )
    notify_emergency_contact = models.BooleanField(
        default=False,
        verbose_name='Also Notify Emergency Contact',
        help_text='Send appointment/optical ready alerts to patient emergency contact number when set.',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'WhatsApp Configuration'
        verbose_name_plural = 'WhatsApp Configuration'

    def __str__(self):
        status = 'Active' if self.is_enabled else 'Paused'
        return f"WhatsApp Bridge Config ({self.get_provider_display()} - {status})"

    def save(self, *args, **kwargs):
        if not self.pk and WhatsAppConfig.objects.exists():
            existing = WhatsAppConfig.objects.first()
            self.pk = existing.pk
        super().save(*args, **kwargs)

    @classmethod
    def get_settings(cls):
        obj, _ = cls.objects.get_or_create(id=1)
        return obj

    @classmethod
    def get_instance(cls):
        return cls.get_settings()

    def resolve_effective_mode(self, template=None) -> str:
        """
        Resolve effective mode ('both', 'automatic', 'manual', 'off')
        combining master switch, global dispatch_mode, and optional MessageTemplate override.
        """
        if not self.is_enabled or self.dispatch_mode == 'off':
            return 'off'

        if template is not None:
            override = template.delivery_mode
            if override == 'disabled':
                return 'off'
            if override in ('automatic', 'manual'):
                return override

        return self.dispatch_mode

    def is_auto_enabled_for(self, event_key: str, template=None) -> bool:
        if event_key in MANUAL_ONLY_EVENTS:
            return False
        if not self.is_enabled or self.dispatch_mode == 'off':
            return False
        if self.provider == 'MANUAL_DEEPLINK':
            return False
        if template is None:
            template = MessageTemplate.get_for_event(event_key)
        eff = self.resolve_effective_mode(template=template)
        return eff in ('automatic', 'both')

    def is_manual_enabled_for(self, event_key: str = None, template=None) -> bool:
        if not self.is_enabled or self.dispatch_mode == 'off':
            return False
        if event_key and template is None:
            template = MessageTemplate.get_for_event(event_key)
        eff = self.resolve_effective_mode(template=template)
        if self.provider == 'MANUAL_DEEPLINK' and eff != 'off':
            return True
        return eff in ('manual', 'both')


class MessageTemplate(models.Model):
    """
    Customizable WhatsApp message format & per-transaction automation control.
    """
    DELIVERY_MODE_CHOICES = [
        ('inherit', 'Use Global Setting'),
        ('automatic', 'Automatic Only (Auto Send on Transaction)'),
        ('manual', 'Manual Only (Button Only, No Auto Send)'),
        ('disabled', 'Disabled (Off for This Event)'),
    ]

    event_key = models.CharField(max_length=32, unique=True, choices=EVENT_CHOICES)
    title = models.CharField(max_length=120)
    description = models.CharField(max_length=255, blank=True)
    delivery_mode = models.CharField(
        max_length=20,
        choices=DELIVERY_MODE_CHOICES,
        default='inherit',
        verbose_name='Transaction Mode',
    )
    body_template = models.TextField()
    default_body = models.TextField()
    available_variables = models.CharField(max_length=500, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['id']
        verbose_name = 'Message Template'
        verbose_name_plural = 'Message Templates'

    def __str__(self):
        return f"{self.title} ({self.get_delivery_mode_display()})"

    @classmethod
    def ensure_defaults(cls):
        from .services import DEFAULT_TEMPLATE_SPECS
        existing_keys = set(cls.objects.values_list('event_key', flat=True))
        for spec in DEFAULT_TEMPLATE_SPECS:
            if spec['event_key'] not in existing_keys:
                cls.objects.create(
                    event_key=spec['event_key'],
                    title=spec['title'],
                    description=spec['description'],
                    delivery_mode=spec.get('default_mode', 'inherit'),
                    body_template=spec['body'],
                    default_body=spec['body'],
                    available_variables=spec['variables'],
                )

    @classmethod
    def get_for_event(cls, event_key: str):
        cls.ensure_defaults()
        return cls.objects.filter(event_key=event_key).first()


class NotificationLog(models.Model):
    """
    Audit log of every WhatsApp message sent, simulated, prepared manually, or failed.
    """
    MESSAGE_TYPE_CHOICES = [
        ('SYSTEM_TEST', 'Bridge Connection Test'),
    ] + EVENT_CHOICES

    STATUS_CHOICES = [
        ('SENT', 'Sent'),
        ('FAILED', 'Failed'),
        ('SIMULATED', 'Simulated'),
        ('MANUAL', 'Opened in WhatsApp Web'),
    ]

    patient = models.ForeignKey(
        'patients.Patient',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='whatsapp_logs',
    )
    recipient_name = models.CharField(max_length=200, default='Patient')
    recipient_mobile = models.CharField(max_length=30, db_index=True)
    message_type = models.CharField(
        max_length=32,
        choices=MESSAGE_TYPE_CHOICES,
        default='CUSTOM_MESSAGE',
        db_index=True,
    )
    message_text = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='SENT', db_index=True)
    provider = models.CharField(max_length=30, default='LOCAL_WHATSAPP')
    dispatch_trigger = models.CharField(
        max_length=20,
        default='manual',
        help_text='automatic or manual',
    )
    entity_ref = models.CharField(max_length=100, blank=True, db_index=True)
    response_payload = models.TextField(blank=True)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sent_whatsapp_logs',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'WhatsApp Notification Log'
        verbose_name_plural = 'WhatsApp Notification Logs'

    def __str__(self):
        return f"[{self.status}] {self.get_message_type_display()} -> {self.recipient_mobile}"
