"""
Sumanajali Hospital - WhatsApp Notification & Template Formatting Engine.
Builds formatted messages for all clinical, pharmacy, optical, appointment & billing workflows,
honors Global & Per-Event Automatic / Manual / Both / Off settings, and logs every dispatch safely.
"""
import logging
import queue
import re
import threading
import time
from django.conf import settings
from django.db import connections
from django.utils import timezone

from core.models import BillingUnit, HospitalSettings
from .bridge_client import (
    build_whatsapp_deeplink,
    format_whatsapp_number,
    send_bridge_message,
)
from .models import MessageTemplate, NotificationLog, WhatsAppConfig

logger = logging.getLogger(__name__)


DEFAULT_TEMPLATE_SPECS = [
    {
        'event_key': 'PATIENT_REGISTER',
        'title': 'Patient Registration Welcome',
        'description': 'Sent when a new permanent patient UHID profile is registered.',
        'default_mode': 'inherit',
        'variables': '{hospital_name}, {patient_name}, {uhid}, {age}, {gender}, {phone}, {medical_notes}, {hospital_phone}',
        'body': (
            "🏥 *{hospital_name}*\n"
            "────────────────────────\n"
            "✅ *PATIENT REGISTRATION CONFIRMED*\n\n"
            "Namaskar *{patient_name}*,\n"
            "Your permanent hospital profile has been created.\n\n"
            "• 🆔 UHID: *{uhid}*\n"
            "• 👤 Age / Gender: *{age} / {gender}*\n"
            "• 📱 Mobile: *{phone}*\n"
            "• ⚠️ Medical Notes / Allergies: {medical_notes}\n\n"
            "Please quote your UHID *{uhid}* during future Dental, Eye, Medical, or Optical visits.\n"
            "📞 Helpline: {hospital_phone}"
        ),
    },
    {
        'event_key': 'APPOINTMENT_BOOKED',
        'title': 'Scheduled Appointment Confirmation',
        'description': 'Sent when an appointment is booked or rescheduled for Dental or Eye OPD.',
        'default_mode': 'inherit',
        'variables': '{hospital_name}, {unit_title}, {unit_name}, {patient_name}, {uhid}, {appointment_no}, {appointment_date}, {slot_time}, {token_number}, {doctor_name}, {visit_type}, {chief_reason}, {hospital_phone}',
        'body': (
            "🏥 *{unit_title}*\n"
            "────────────────────────\n"
            "📅 *APPOINTMENT CONFIRMED*\n\n"
            "Namaskar *{patient_name}* ({uhid}),\n"
            "Your appointment is scheduled as below:\n\n"
            "• 📋 Appt No: *{appointment_no}*\n"
            "• 🏥 Department: *{unit_name}*\n"
            "• 🩺 Doctor: *{doctor_name}*\n"
            "• 📆 Date & Time: *{appointment_date} • {slot_time}*\n"
            "• 🔢 Token: *{token_number}*\n"
            "• 📝 Reason: {chief_reason}\n\n"
            "Please arrive 10 minutes prior to your slot.\n"
            "📞 Desk: {hospital_phone}"
        ),
    },
    {
        'event_key': 'WALKIN_TOKEN',
        'title': 'Walk-In / Check-In Token Slip',
        'description': 'Sent when a walk-in token is issued or a booked patient checks in at reception.',
        'default_mode': 'inherit',
        'variables': '{hospital_name}, {unit_title}, {unit_name}, {patient_name}, {uhid}, {appointment_no}, {token_number}, {doctor_name}, {visit_date}, {chief_reason}, {hospital_phone}',
        'body': (
            "🏥 *{unit_title}*\n"
            "────────────────────────\n"
            "🎫 *OPD CHECK-IN & TOKEN SLIP*\n\n"
            "Namaskar *{patient_name}* ({uhid}),\n"
            "Your OPD check-in is complete.\n\n"
            "• 🔢 *Queue Token: {token_number}*\n"
            "• 📋 Visit No: *{appointment_no}*\n"
            "• 🏥 Unit: *{unit_name}*\n"
            "• 🩺 Consulting Doctor: *{doctor_name}*\n"
            "• 📅 Date: *{visit_date}*\n"
            "• 📝 Reason: {chief_reason}\n\n"
            "Please wait comfortably in the waiting lounge for your token call.\n"
            "📞 Reception: {hospital_phone}"
        ),
    },
    {
        'event_key': 'TOKEN_CALLED',
        'title': 'OPD Queue Token Call Alert',
        'description': 'Sent when reception/OPD desk calls a patient token into consultation.',
        'default_mode': 'inherit',
        'variables': '{hospital_name}, {unit_title}, {unit_name}, {patient_name}, {uhid}, {token_number}, {doctor_name}, {hospital_phone}',
        'body': (
            "🏥 *{unit_title}*\n"
            "────────────────────────\n"
            "🔔 *YOUR TURN NOW — TOKEN CALLED*\n\n"
            "Dear *{patient_name}* ({uhid}),\n"
            "Token *{token_number}* has now been called for *{doctor_name}* ({unit_name}).\n\n"
            "Please proceed to the consultation room immediately.\n"
            "📞 Desk: {hospital_phone}"
        ),
    },
    {
        'event_key': 'APPOINTMENT_COMPLETED',
        'title': 'Consultation Completion Summary',
        'description': 'Sent when Dental OPD, Eye Exam, or appointment visit is marked Completed.',
        'default_mode': 'inherit',
        'variables': '{hospital_name}, {unit_title}, {unit_name}, {patient_name}, {uhid}, {appointment_no}, {doctor_name}, {visit_date}, {diagnosis}, {treatment_summary}, {follow_up_date}, {hospital_phone}',
        'body': (
            "🏥 *{unit_title}*\n"
            "────────────────────────\n"
            "✅ *CONSULTATION COMPLETED*\n\n"
            "Namaskar *{patient_name}* ({uhid}),\n"
            "Thank you for visiting *{unit_name}*.\n\n"
            "• 📋 Visit No: *{appointment_no}* ({visit_date})\n"
            "• 🩺 Treated By: *{doctor_name}*\n"
            "• 🔍 Diagnosis / Summary: {diagnosis}\n"
            "• 🩹 Treatment / Advice: {treatment_summary}\n"
            "• 📅 Next Follow-Up: *{follow_up_date}*\n\n"
            "Wishing you a speedy recovery!\n"
            "📞 Care Line: {hospital_phone}"
        ),
    },
    {
        'event_key': 'FOLLOWUP_REMINDER',
        'title': 'Follow-Up Recall Reminder',
        'description': 'Manual reminder sent from Follow-Up Recalls or Patient Profile.',
        'default_mode': 'inherit',
        'variables': '{hospital_name}, {unit_title}, {unit_name}, {patient_name}, {uhid}, {recommended_date}, {doctor_name}, {purpose}, {hospital_phone}',
        'body': (
            "🏥 *{unit_title}*\n"
            "────────────────────────\n"
            "📆 *FOLLOW-UP REVIEW REMINDER*\n\n"
            "Namaskar *{patient_name}* ({uhid}),\n"
            "This is a gentle reminder for your upcoming clinical follow-up visit.\n\n"
            "• 📅 Recommended Date: *{recommended_date}*\n"
            "• 🏥 Department: *{unit_name}*\n"
            "• 🩺 Doctor: *{doctor_name}*\n"
            "• 📝 Purpose: {purpose}\n\n"
            "Kindly call us or visit reception to confirm your slot.\n"
            "📞 Helpline: {hospital_phone}"
        ),
    },
    {
        'event_key': 'MEDICINE_RX',
        'title': 'Medicine / Eye-Drop Prescription',
        'description': 'Sent when a doctor issues a Dental or Eye medicine / eye-drop prescription.',
        'default_mode': 'inherit',
        'variables': '{hospital_name}, {unit_title}, {patient_name}, {uhid}, {rx_number}, {doctor_name}, {medicines_list}, {rx_notes}, {hospital_phone}',
        'body': (
            "🏥 *{unit_title}*\n"
            "────────────────────────\n"
            "💊 *DIGITAL PRESCRIPTION ISSUED*\n\n"
            "Patient: *{patient_name}* ({uhid})\n"
            "Rx No: *{rx_number}* | Doctor: *{doctor_name}*\n\n"
            "*Prescribed Medicines / Eye Drops:*\n"
            "{medicines_list}\n\n"
            "📝 *Instructions:* {rx_notes}\n"
            "Your prescription has been forwarded to our Pharmacy desk.\n"
            "📞 Medical Desk: {hospital_phone}"
        ),
    },
    {
        'event_key': 'MEDICINE_DISPENSED',
        'title': 'Medical / Pharmacy Dispensed',
        'description': 'Sent when Pharmacy marks a medicine prescription as Dispensed.',
        'default_mode': 'inherit',
        'variables': '{hospital_name}, {unit_title}, {patient_name}, {uhid}, {rx_number}, {medicines_list}, {dispense_notes}, {dispensed_at}, {hospital_phone}',
        'body': (
            "🏥 *{unit_title}*\n"
            "────────────────────────\n"
            "✅ *MEDICINES DISPENSED*\n\n"
            "Namaskar *{patient_name}* ({uhid}),\n"
            "Medicines for prescription *{rx_number}* have been dispensed on *{dispensed_at}*.\n\n"
            "*Items:*\n{medicines_list}\n\n"
            "📝 *Pharmacy Note:* {dispense_notes}\n"
            "Take medicines exactly as directed by your doctor.\n"
            "📞 Pharmacy: {hospital_phone}"
        ),
    },
    {
        'event_key': 'OPTICAL_RX',
        'title': 'Opticals Spectacle / Lens Order & Ready Alert',
        'description': 'Sent when Eye Hospital issues spectacle power or Opticals updates order status (e.g. Ready).',
        'default_mode': 'inherit',
        'variables': '{hospital_name}, {unit_title}, {patient_name}, {uhid}, {rx_number}, {lens_type}, {order_status}, {od_power}, {os_power}, {ipd_mm}, {optical_notes}, {doctor_name}, {hospital_phone}',
        'body': (
            "🏥 *{unit_title}*\n"
            "────────────────────────\n"
            "👓 *OPTICAL PRESCRIPTION & ORDER UPDATE*\n\n"
            "Namaskar *{patient_name}* ({uhid}),\n"
            "• 🆔 Optical Rx: *{rx_number}*\n"
            "• 📌 Status: *{order_status}*\n"
            "• 🔍 Lens Type: *{lens_type}* | IPD: {ipd_mm}\n"
            "• 👁️ Right Eye (OD): {od_power}\n"
            "• 👁️ Left Eye (OS): {os_power}\n"
            "• 🩺 Prescribed By: *{doctor_name}*\n"
            "• 📝 Note: {optical_notes}\n\n"
            "📞 Opticals Desk: {hospital_phone}"
        ),
    },
    {
        'event_key': 'INVOICE_CREATED',
        'title': 'Hospital Invoice / Bill Generated',
        'description': 'Sent when a new Dental or Eye invoice is generated at billing counter.',
        'default_mode': 'inherit',
        'variables': '{hospital_name}, {unit_title}, {patient_name}, {uhid}, {invoice_number}, {invoice_date}, {items_summary}, {net_total}, {paid_amount}, {due_amount}, {bill_status}, {hospital_phone}',
        'body': (
            "🏥 *{unit_title}*\n"
            "────────────────────────\n"
            "🧾 *HOSPITAL INVOICE SUMMARY*\n\n"
            "Namaskar *{patient_name}* ({uhid}),\n"
            "Your invoice has been generated.\n\n"
            "• 🧾 Invoice No: *{invoice_number}* ({invoice_date})\n"
            "• 📋 Services:\n{items_summary}\n"
            "• 💵 Net Bill: *₹{net_total}*\n"
            "• ✅ Paid: *₹{paid_amount}*\n"
            "• ⏳ Balance Due: *₹{due_amount}* ({bill_status})\n\n"
            "Thank you for choosing *{unit_title}*.\n"
            "📞 Billing Desk: {hospital_phone}"
        ),
    },
    {
        'event_key': 'PAYMENT_RECEIPT',
        'title': 'Official Payment Receipt',
        'description': 'Sent automatically or manually whenever a bill payment / advance is collected.',
        'default_mode': 'inherit',
        'variables': '{hospital_name}, {unit_title}, {patient_name}, {uhid}, {receipt_number}, {invoice_number}, {amount_paid}, {payment_mode}, {reference_no}, {paid_at}, {remaining_due}, {hospital_phone}',
        'body': (
            "🏥 *{unit_title}*\n"
            "────────────────────────\n"
            "🧾 *OFFICIAL PAYMENT RECEIPT*\n\n"
            "Namaskar *{patient_name}* ({uhid}),\n"
            "Thank you! We have received your payment.\n\n"
            "• 🔢 Receipt No: *{receipt_number}*\n"
            "• 🧾 Invoice Ref: *{invoice_number}*\n"
            "• 💵 Amount Received: *₹{amount_paid}*\n"
            "• 💳 Payment Mode: *{payment_mode}* ({reference_no})\n"
            "• 📅 Date & Time: *{paid_at}*\n"
            "• 📊 Remaining Balance Due: *₹{remaining_due}*\n\n"
            "Thank you!\n"
            "📞 Billing Desk: {hospital_phone}"
        ),
    },
    {
        'event_key': 'DUE_REMINDER',
        'title': 'Pending Balance Due Reminder',
        'description': 'Manual reminder sent from Unpaid/Partial Invoices or Patient Profile.',
        'default_mode': 'inherit',
        'variables': '{hospital_name}, {unit_title}, {patient_name}, {uhid}, {invoice_number}, {invoice_date}, {net_total}, {paid_amount}, {due_amount}, {hospital_phone}',
        'body': (
            "🏥 *{unit_title}*\n"
            "────────────────────────\n"
            "🔔 *FRIENDLY PAYMENT REMINDER*\n\n"
            "Namaskar *{patient_name}* ({uhid}),\n"
            "An outstanding balance remains on your hospital bill.\n\n"
            "• 🧾 Invoice No: *{invoice_number}* ({invoice_date})\n"
            "• 💵 Net Bill: *₹{net_total}*\n"
            "• ✅ Paid So Far: ₹{paid_amount}\n"
            "• ⏳ *Balance Due: ₹{due_amount}*\n\n"
            "Kindly clear the balance at the billing desk at your earliest convenience.\n"
            "📞 Billing Desk: {hospital_phone}"
        ),
    },
    {
        'event_key': 'CUSTOM_MESSAGE',
        'title': 'Custom Patient Message',
        'description': 'Manual message template opened from 360° Patient Profile or Appointment Modal.',
        'default_mode': 'inherit',
        'variables': '{hospital_name}, {patient_name}, {uhid}, {custom_text}, {hospital_phone}',
        'body': (
            "🏥 *{hospital_name}*\n"
            "────────────────────────\n"
            "Namaskar *{patient_name}* ({uhid}),\n\n"
            "{custom_text}\n\n"
            "Regards,\n"
            "*{hospital_name}*\n"
            "📞 {hospital_phone}"
        ),
    },
]


_PLACEHOLDER_RE = re.compile(r'\{([a-zA-Z0-9_]+)\}')


def _safe_format(template_str: str, context: dict) -> str:
    """Safely replace {key} placeholders without crashing on missing keys or raw braces."""
    def _replace(match):
        key = match.group(1)
        if key in context:
            val = context[key]
            return '' if val is None else str(val)
        return match.group(0)

    return _PLACEHOLDER_RE.sub(_replace, template_str or '')


def _fmt_dt(dt_val) -> str:
    if not dt_val:
        return timezone.localtime().strftime('%d %b %Y, %I:%M %p')
    try:
        if timezone.is_aware(dt_val):
            dt_val = timezone.localtime(dt_val)
        return dt_val.strftime('%d %b %Y, %I:%M %p')
    except Exception:
        return str(dt_val)


def _fmt_date(d_val) -> str:
    if not d_val:
        return 'To be advised'
    try:
        return d_val.strftime('%d %b %Y')
    except Exception:
        return str(d_val)


def _fmt_num(amount) -> str:
    try:
        return f"{float(amount):,.2f}"
    except Exception:
        return str(amount or '0.00')


def _get_unit_by_code(code: str):
    try:
        return BillingUnit.objects.filter(code=code).first()
    except Exception:
        return None


def _build_base_context(unit=None) -> dict:
    hs = HospitalSettings.get_solo()
    hospital_name = hs.hospital_name or 'Sumanajali Hospital'
    unit_title = getattr(unit, 'billing_title', '') or hospital_name
    unit_name = getattr(unit, 'name', '') or hospital_name
    unit_phone = (getattr(unit, 'phone', '') or hs.phone or 'Hospital Reception')
    return {
        'hospital_name': hospital_name,
        'unit_title': unit_title,
        'unit_name': unit_name,
        'hospital_phone': unit_phone,
        'hospital_address': (getattr(unit, 'address', '') or hs.address or ''),
        'current_time': _fmt_dt(timezone.now()),
    }


def _patient_notes_summary(patient) -> str:
    parts = []
    try:
        allergies = [al.allergen_name for al in patient.active_allergies]
        if allergies:
            parts.append(f"Allergies: {', '.join(allergies)}")
    except Exception:
        pass
    try:
        mp = getattr(patient, 'medical_profile', None)
        if mp:
            conds = []
            if getattr(mp, 'has_diabetes', False):
                conds.append('Diabetes')
            if getattr(mp, 'has_hypertension', False):
                conds.append('Hypertension')
            if getattr(mp, 'has_cardiac_disease', False):
                conds.append('Cardiac')
            if getattr(mp, 'has_bleeding_disorder', False):
                conds.append('Bleeding Disorder')
            if getattr(mp, 'chronic_conditions_notes', ''):
                conds.append(mp.chronic_conditions_notes)
            if conds:
                parts.append(', '.join(conds))
    except Exception:
        pass
    return ' | '.join(parts) if parts else 'None reported'


def resolve_entity(entity_type: str, entity_id: str):
    """Resolve model instance dynamically from entity_type & primary key."""
    if not entity_type or not entity_id:
        return None
    et = entity_type.strip().upper()
    try:
        pk = int(entity_id)
    except (TypeError, ValueError):
        return None

    try:
        if et == 'PATIENT':
            from patients.models import Patient
            return Patient.objects.filter(pk=pk).first()
        if et == 'APPOINTMENT':
            from appointments.models import Appointment
            return Appointment.objects.select_related('patient', 'billing_unit', 'doctor').filter(pk=pk).first()
        if et == 'FOLLOWUP':
            from appointments.models import FollowUpPlan
            return FollowUpPlan.objects.select_related('patient', 'billing_unit', 'doctor').filter(pk=pk).first()
        if et == 'MEDICINE_RX':
            from prescriptions.models import MedicinePrescription
            return MedicinePrescription.objects.select_related('patient', 'source_unit', 'prescribed_by').prefetch_related('items').filter(pk=pk).first()
        if et == 'OPTICAL_RX':
            from prescriptions.models import OpticalPrescription
            return OpticalPrescription.objects.select_related('patient', 'prescribed_by').filter(pk=pk).first()
        if et == 'INVOICE':
            from billing.models import Invoice
            return Invoice.objects.select_related('patient', 'billing_unit', 'doctor').prefetch_related('items', 'payments').filter(pk=pk).first()
        if et == 'PAYMENT':
            from billing.models import PaymentTransaction
            return PaymentTransaction.objects.select_related('invoice__patient', 'invoice__billing_unit').filter(pk=pk).first()
    except Exception as exc:
        logger.warning("resolve_entity failed for %s#%s: %s", entity_type, entity_id, exc)
    return None


def build_event_payload(event_key: str, obj=None, extra: dict = None) -> dict:
    """
    Build message context, rendered text, recipient info, and entity reference for an event.
    """
    extra = extra or {}
    unit = None
    patient = None
    recipient_phone = extra.get('phone', '')
    alt_phone = ''
    emergency_phone = ''
    recipient_name = extra.get('recipient_name', 'Patient')
    entity_ref = extra.get('entity_ref', '')
    ctx_updates = {}

    if event_key == 'PATIENT_REGISTER' and obj is not None:
        patient = obj
        recipient_phone = patient.phone
        alt_phone = patient.alt_phone
        emergency_phone = patient.emergency_contact_phone
        recipient_name = patient.full_name
        entity_ref = patient.uhid
        ctx_updates.update({
            'patient_name': patient.full_name,
            'uhid': patient.uhid,
            'age': patient.display_age,
            'gender': patient.get_gender_display(),
            'phone': patient.phone or '—',
            'medical_notes': _patient_notes_summary(patient),
        })

    elif event_key in ('APPOINTMENT_BOOKED', 'WALKIN_TOKEN', 'TOKEN_CALLED', 'APPOINTMENT_COMPLETED') and obj is not None:
        apt = obj
        unit = apt.billing_unit
        patient = apt.patient
        recipient_phone = patient.phone
        alt_phone = patient.alt_phone
        emergency_phone = patient.emergency_contact_phone
        recipient_name = patient.full_name
        entity_ref = apt.appointment_no
        slot_str = apt.slot_time.strftime('%I:%M %p') if apt.slot_time else 'Walk-In'
        doc_name = apt.doctor.display_name if apt.doctor else 'Duty Doctor'

        follow_up_date = extra.get('follow_up_date', '')
        diag_text = extra.get('diagnosis', '')
        treat_text = extra.get('treatment_summary', '')
        if event_key == 'APPOINTMENT_COMPLETED':
            if not diag_text:
                try:
                    if unit and unit.code == BillingUnit.Code.DENTAL:
                        from dental.models import DentalConsultation
                        dc = DentalConsultation.objects.filter(appointment=apt).first()
                        if dc:
                            diag_text = getattr(dc, 'diagnosis', '') or ''
                            treat_text = treat_text or getattr(dc, 'treatment_notes', '') or getattr(dc, 'chief_complaint', '') or ''
                    elif unit and unit.code == BillingUnit.Code.EYE:
                        from ophthalmology.models import EyeClinicalExam
                        ee = EyeClinicalExam.objects.filter(appointment=apt).first()
                        if ee:
                            diag_text = getattr(ee, 'diagnosis', '') or ''
                            treat_text = treat_text or getattr(ee, 'advice', '') or getattr(ee, 'treatment_plan', '') or getattr(ee, 'chief_complaint', '') or ''
                except Exception:
                    pass
            if not follow_up_date:
                try:
                    from appointments.models import FollowUpPlan
                    next_fu = FollowUpPlan.objects.filter(
                        patient=patient, billing_unit=unit, status='PENDING'
                    ).order_by('recommended_date').first()
                    if next_fu:
                        follow_up_date = _fmt_date(next_fu.recommended_date)
                except Exception:
                    pass

        ctx_updates.update({
            'patient_name': patient.full_name,
            'uhid': patient.uhid,
            'appointment_no': apt.appointment_no,
            'appointment_date': _fmt_date(apt.appointment_date),
            'visit_date': _fmt_date(apt.appointment_date),
            'slot_time': slot_str,
            'token_number': apt.token_number or 'Assigned on Check-In',
            'doctor_name': doc_name,
            'visit_type': apt.get_appointment_type_display(),
            'chief_reason': apt.chief_reason or 'OPD Consultation',
            'diagnosis': diag_text or apt.chief_reason or 'Clinical evaluation completed',
            'treatment_summary': treat_text or 'As recorded on clinical sheet',
            'follow_up_date': follow_up_date or 'As advised by Doctor',
        })

    elif event_key == 'FOLLOWUP_REMINDER' and obj is not None:
        fu = obj
        unit = fu.billing_unit
        patient = fu.patient
        recipient_phone = patient.phone
        alt_phone = patient.alt_phone
        emergency_phone = patient.emergency_contact_phone
        recipient_name = patient.full_name
        entity_ref = f"FU-{fu.pk}"
        doc_name = fu.doctor.display_name if fu.doctor else 'Consulting Doctor'
        ctx_updates.update({
            'patient_name': patient.full_name,
            'uhid': patient.uhid,
            'recommended_date': _fmt_date(fu.recommended_date),
            'doctor_name': doc_name,
            'purpose': fu.purpose or 'Scheduled clinical review',
        })

    elif event_key in ('MEDICINE_RX', 'MEDICINE_DISPENSED') and obj is not None:
        rx = obj
        unit = _get_unit_by_code(BillingUnit.Code.MEDICAL) if event_key == 'MEDICINE_DISPENSED' else rx.source_unit
        if unit is None:
            unit = rx.source_unit
        patient = rx.patient
        recipient_phone = patient.phone
        alt_phone = patient.alt_phone
        emergency_phone = patient.emergency_contact_phone
        recipient_name = patient.full_name
        entity_ref = rx.rx_number
        med_lines = []
        for it in rx.items.all():
            site = f" ({it.site_or_eye})" if it.site_or_eye and it.site_or_eye != 'Oral / General' else ''
            med_lines.append(f"  ◦ {it.medicine_name}{site} — {it.dosage or ''} {it.frequency} ({it.duration})".strip())
        doc_name = rx.prescribed_by.display_name if rx.prescribed_by else 'Doctor'
        ctx_updates.update({
            'patient_name': patient.full_name,
            'uhid': patient.uhid,
            'rx_number': rx.rx_number,
            'doctor_name': doc_name,
            'medicines_list': '\n'.join(med_lines) if med_lines else '  ◦ As written on prescription slip',
            'rx_notes': getattr(rx, 'notes', '') or 'Take after meals unless specified',
            'dispense_notes': getattr(rx, 'dispense_notes', '') or 'Dispensed per valid Rx',
            'dispensed_at': _fmt_dt(timezone.now()),
        })

    elif event_key == 'OPTICAL_RX' and obj is not None:
        orx = obj
        optical_unit = _get_unit_by_code(BillingUnit.Code.OPTICAL)
        eye_unit = _get_unit_by_code(BillingUnit.Code.EYE)
        unit = optical_unit or eye_unit
        patient = orx.patient
        recipient_phone = patient.phone
        alt_phone = patient.alt_phone
        emergency_phone = patient.emergency_contact_phone
        recipient_name = patient.full_name
        entity_ref = orx.rx_number
        od_parts = [
            f"SPH {orx.od_dist_sph}" if orx.od_dist_sph else '',
            f"CYL {orx.od_dist_cyl}" if orx.od_dist_cyl else '',
            f"AXIS {orx.od_dist_axis}" if orx.od_dist_axis else '',
            f"ADD {orx.od_near_add}" if orx.od_near_add else '',
        ]
        os_parts = [
            f"SPH {orx.os_dist_sph}" if orx.os_dist_sph else '',
            f"CYL {orx.os_dist_cyl}" if orx.os_dist_cyl else '',
            f"AXIS {orx.os_dist_axis}" if orx.os_dist_axis else '',
            f"ADD {orx.os_near_add}" if orx.os_near_add else '',
        ]
        od_str = ' / '.join(p for p in od_parts if p) or orx.od_dist_va or 'Plano'
        os_str = ' / '.join(p for p in os_parts if p) or orx.os_dist_va or 'Plano'
        doc_name = orx.prescribed_by.display_name if orx.prescribed_by else 'Eye Specialist'
        ctx_updates.update({
            'patient_name': patient.full_name,
            'uhid': patient.uhid,
            'rx_number': orx.rx_number,
            'lens_type': orx.get_lens_type_display(),
            'order_status': orx.get_order_status_display(),
            'od_power': od_str,
            'os_power': os_str,
            'ipd_mm': f"{orx.ipd_mm} mm" if orx.ipd_mm else '—',
            'doctor_name': doc_name,
            'optical_notes': orx.optical_notes or orx.remarks or 'Please visit our Opticals counter',
        })

    elif event_key in ('INVOICE_CREATED', 'DUE_REMINDER') and obj is not None:
        invoice = obj
        unit = invoice.billing_unit
        patient = invoice.patient
        recipient_phone = patient.phone
        alt_phone = patient.alt_phone
        emergency_phone = patient.emergency_contact_phone
        recipient_name = patient.full_name
        entity_ref = invoice.invoice_number
        item_lines = [
            f"  ◦ {it.description} x{it.quantity} — ₹{_fmt_num(it.line_total)}"
            for it in invoice.items.all()[:6]
        ]
        ctx_updates.update({
            'patient_name': patient.full_name,
            'uhid': patient.uhid,
            'invoice_number': invoice.invoice_number,
            'invoice_date': _fmt_date(invoice.invoice_date),
            'items_summary': '\n'.join(item_lines) if item_lines else '  ◦ Hospital Services',
            'net_total': _fmt_num(invoice.net_total),
            'paid_amount': _fmt_num(invoice.paid_amount),
            'due_amount': _fmt_num(invoice.due_amount),
            'bill_status': invoice.get_status_display(),
        })

    elif event_key == 'PAYMENT_RECEIPT' and obj is not None:
        if hasattr(obj, 'invoice'):
            tx = obj
            invoice = tx.invoice
            receipt_no = tx.receipt_number
            amt_paid = _fmt_num(tx.amount)
            pay_mode = tx.get_payment_mode_display()
            ref_no = tx.reference_no or 'Cash Counter'
            paid_at_str = _fmt_dt(tx.paid_at)
        else:
            invoice = obj
            latest_tx = invoice.payments.exclude(transaction_type='REFUND').order_by('-paid_at').first()
            receipt_no = latest_tx.receipt_number if latest_tx else invoice.invoice_number
            amt_paid = _fmt_num(latest_tx.amount if latest_tx else invoice.paid_amount)
            pay_mode = latest_tx.get_payment_mode_display() if latest_tx else 'Recorded'
            ref_no = (latest_tx.reference_no or 'Counter') if latest_tx else 'Counter'
            paid_at_str = _fmt_dt(latest_tx.paid_at if latest_tx else timezone.now())

        unit = invoice.billing_unit
        patient = invoice.patient
        recipient_phone = patient.phone
        alt_phone = patient.alt_phone
        emergency_phone = patient.emergency_contact_phone
        recipient_name = patient.full_name
        entity_ref = receipt_no
        ctx_updates.update({
            'patient_name': patient.full_name,
            'uhid': patient.uhid,
            'receipt_number': receipt_no,
            'invoice_number': invoice.invoice_number,
            'amount_paid': amt_paid,
            'payment_mode': pay_mode,
            'reference_no': ref_no,
            'paid_at': paid_at_str,
            'remaining_due': _fmt_num(invoice.due_amount),
        })

    elif event_key == 'CUSTOM_MESSAGE':
        if obj is not None:
            patient = obj
            recipient_phone = patient.phone
            alt_phone = patient.alt_phone
            emergency_phone = patient.emergency_contact_phone
            recipient_name = patient.full_name
            entity_ref = patient.uhid
            ctx_updates.update({
                'patient_name': patient.full_name,
                'uhid': patient.uhid,
            })
        ctx_updates['custom_text'] = extra.get('custom_text', 'Please contact hospital reception regarding your care.')

    base_ctx = _build_base_context(unit=unit)
    base_ctx.update(ctx_updates)

    template = MessageTemplate.get_for_event(event_key)
    raw_body = template.body_template if template else f"Hospital Update for {recipient_name}"
    rendered_message = _safe_format(raw_body, base_ctx).strip()

    config = WhatsAppConfig.get_settings()
    phone_choices = []
    seen_digits = set()
    for label, num in (
        ('Primary Mobile', recipient_phone),
        ('Alternate Mobile', alt_phone),
        ('Emergency Contact', emergency_phone),
    ):
        norm = format_whatsapp_number(num, config.default_country_code)
        if num and norm and norm not in seen_digits:
            seen_digits.add(norm)
            phone_choices.append({'label': f"{label}: {num}", 'phone': num})

    return {
        'event_key': event_key,
        'template': template,
        'patient': patient,
        'recipient_name': recipient_name,
        'recipient_phone': recipient_phone or alt_phone or emergency_phone or '',
        'alt_phone': alt_phone or '',
        'emergency_phone': emergency_phone or '',
        'phone_choices': phone_choices,
        'entity_ref': entity_ref,
        'context': base_ctx,
        'rendered_message': rendered_message,
        'deeplink_url': build_whatsapp_deeplink(
            recipient_phone or '',
            rendered_message,
            default_country_code=config.default_country_code,
        ),
    }


def _sync_appointment_reminder_log(message_type, status, message_text, entity_ref, sent_by, entity_obj=None):
    """Sync WhatsApp follow-up recall reminders into AppointmentReminderLog cleanly."""
    if message_type != 'FOLLOWUP_REMINDER':
        return
    if not entity_obj and not entity_ref:
        return
    try:
        from appointments.models import AppointmentReminderLog, FollowUpPlan

        fu = None
        if isinstance(entity_obj, FollowUpPlan):
            fu = entity_obj
        elif entity_ref and entity_ref.startswith('FU-'):
            try:
                fu = FollowUpPlan.objects.filter(pk=int(entity_ref.split('-', 1)[1])).first()
            except Exception:
                pass

        if fu is not None:
            rem_status = 'SENT' if status in ('SENT', 'SIMULATED', 'MANUAL') else 'FAILED'
            AppointmentReminderLog.objects.create(
                appointment=getattr(fu, 'source_appointment', None),
                follow_up=fu,
                channel=AppointmentReminderLog.Channel.WHATSAPP,
                status=rem_status,
                notes=f"[{message_type}] {(message_text or '')[:180]}",
                logged_by=sent_by if getattr(sent_by, 'is_authenticated', False) else None,
            )
    except Exception as exc:
        logger.debug("AppointmentReminderLog sync skipped: %s", exc)


def dispatch_whatsapp_message(
    recipient_phone: str,
    message_text: str,
    message_type: str = 'CUSTOM_MESSAGE',
    recipient_name: str = 'Patient',
    patient=None,
    entity_ref: str = '',
    sent_by=None,
    dispatch_trigger: str = 'manual',
    mark_manual_only: bool = False,
    entity_obj=None,
) -> dict:
    """
    Execute delivery through configured provider (LOCAL_WHATSAPP, SIMULATOR, or MANUAL_DEEPLINK)
    and persist an immutable NotificationLog entry.
    """
    config = WhatsAppConfig.get_settings()
    norm_phone = format_whatsapp_number(recipient_phone, default_country_code=config.default_country_code)
    manual_url = build_whatsapp_deeplink(
        recipient_phone,
        message_text,
        default_country_code=config.default_country_code,
    )

    if not norm_phone:
        log = NotificationLog.objects.create(
            patient=patient,
            recipient_name=recipient_name or 'Patient',
            recipient_mobile=recipient_phone or 'MISSING',
            message_type=message_type,
            message_text=message_text,
            status='FAILED',
            provider=config.provider,
            dispatch_trigger=dispatch_trigger,
            entity_ref=entity_ref,
            response_payload='Invalid or missing patient mobile number.',
            sent_by=sent_by if getattr(sent_by, 'is_authenticated', False) else None,
        )
        return {
            'success': False,
            'status': 'FAILED',
            'log_id': log.id,
            'manual_url': manual_url,
            'error': 'Valid 10-digit patient mobile number is required.',
        }

    if mark_manual_only or config.provider == 'MANUAL_DEEPLINK':
        log = NotificationLog.objects.create(
            patient=patient,
            recipient_name=recipient_name or 'Patient',
            recipient_mobile=norm_phone,
            message_type=message_type,
            message_text=message_text,
            status='MANUAL',
            provider='MANUAL_DEEPLINK',
            dispatch_trigger='manual',
            entity_ref=entity_ref,
            response_payload='Opened WhatsApp Web (wa.me) manual compose link.',
            sent_by=sent_by if getattr(sent_by, 'is_authenticated', False) else None,
        )
        _sync_appointment_reminder_log(message_type, 'MANUAL', message_text, entity_ref, sent_by, entity_obj=entity_obj)
        return {
            'success': True,
            'status': 'MANUAL',
            'log_id': log.id,
            'manual_url': manual_url,
            'message': f'Prepared WhatsApp link for +{norm_phone}.',
        }

    if config.provider == 'SIMULATOR':
        log = NotificationLog.objects.create(
            patient=patient,
            recipient_name=recipient_name or 'Patient',
            recipient_mobile=norm_phone,
            message_type=message_type,
            message_text=message_text,
            status='SIMULATED',
            provider='SIMULATOR',
            dispatch_trigger=dispatch_trigger,
            entity_ref=entity_ref,
            response_payload='Simulated successfully in Simulator mode.',
            sent_by=sent_by if getattr(sent_by, 'is_authenticated', False) else None,
        )
        _sync_appointment_reminder_log(message_type, 'SIMULATED', message_text, entity_ref, sent_by, entity_obj=entity_obj)
        return {
            'success': True,
            'status': 'SIMULATED',
            'log_id': log.id,
            'manual_url': manual_url,
            'message': f'Message simulated for +{norm_phone} (check WhatsApp Logs).',
        }

    timeout_sec = (
        8.0
        if dispatch_trigger == 'automatic' and getattr(settings, 'WHATSAPP_ASYNC_DISPATCH', False)
        else (2.0 if dispatch_trigger == 'automatic' else 6.0)
    )
    result = send_bridge_message(norm_phone, message_text, config=config, timeout=timeout_sec)

    final_status = 'SENT' if result.get('success') else 'FAILED'
    log = NotificationLog.objects.create(
        patient=patient,
        recipient_name=recipient_name or 'Patient',
        recipient_mobile=norm_phone,
        message_type=message_type,
        message_text=message_text,
        status=final_status,
        provider='LOCAL_WHATSAPP',
        dispatch_trigger=dispatch_trigger,
        entity_ref=entity_ref,
        response_payload=result.get('response_payload', ''),
        sent_by=sent_by if getattr(sent_by, 'is_authenticated', False) else None,
    )
    _sync_appointment_reminder_log(message_type, final_status, message_text, entity_ref, sent_by, entity_obj=entity_obj)

    if result.get('success'):
        return {
            'success': True,
            'status': 'SENT',
            'log_id': log.id,
            'manual_url': manual_url,
            'message': f'WhatsApp message sent to +{norm_phone}!',
        }

    return {
        'success': False,
        'status': 'FAILED',
        'log_id': log.id,
        'manual_url': manual_url,
        'error': result.get('error', 'Failed to deliver via WhatsApp Bridge.'),
    }


_WA_DISPATCH_QUEUE = queue.Queue()
_WA_WORKER_LOCK = threading.Lock()
_WA_WORKER_THREAD = None


def _close_thread_db_connections():
    try:
        connections.close_all()
    except Exception:
        pass


def _run_queued_job(job: dict) -> dict:
    """Resolve snapshot IDs cleanly on the worker thread and perform WhatsApp dispatch."""
    patient = None
    sent_by = None
    entity_obj = None
    if job.get('patient_id'):
        from patients.models import Patient
        patient = Patient.objects.filter(pk=job['patient_id']).first()
    if job.get('sent_by_id'):
        from django.contrib.auth import get_user_model
        sent_by = get_user_model().objects.filter(pk=job['sent_by_id']).first()
    if job.get('followup_id'):
        from appointments.models import FollowUpPlan
        entity_obj = FollowUpPlan.objects.filter(pk=job['followup_id']).first()
    return dispatch_whatsapp_message(
        recipient_phone=job['recipient_phone'],
        message_text=job['message_text'],
        message_type=job['message_type'],
        recipient_name=job['recipient_name'],
        patient=patient,
        entity_ref=job['entity_ref'],
        sent_by=sent_by,
        dispatch_trigger=job.get('dispatch_trigger', 'automatic'),
        entity_obj=entity_obj,
    )


def _whatsapp_worker_loop():
    """Single sequential daemon worker thread so sends never stall HTTP requests or contend on SQLite."""
    while True:
        job = _WA_DISPATCH_QUEUE.get()
        try:
            if job is None:
                return
            _close_thread_db_connections()
            _run_queued_job(job)
        except Exception as exc:
            logger.exception("Background WhatsApp worker failed safely: %s", exc)
        finally:
            _close_thread_db_connections()
            _WA_DISPATCH_QUEUE.task_done()


def _ensure_whatsapp_worker():
    global _WA_WORKER_THREAD
    if _WA_WORKER_THREAD is not None and _WA_WORKER_THREAD.is_alive():
        return
    with _WA_WORKER_LOCK:
        if _WA_WORKER_THREAD is not None and _WA_WORKER_THREAD.is_alive():
            return
        worker = threading.Thread(
            target=_whatsapp_worker_loop,
            name="whatsapp-dispatch-worker",
            daemon=True,
        )
        worker.start()
        _WA_WORKER_THREAD = worker


def enqueue_whatsapp_dispatch(job: dict) -> dict:
    """Place a serialized dispatch job onto the non-blocking background WhatsApp queue."""
    _ensure_whatsapp_worker()
    _WA_DISPATCH_QUEUE.put(job)
    return {
        'success': True,
        'status': 'QUEUED',
        'recipient': job.get('recipient_phone') or '',
        'message': 'Queued WhatsApp notification for background delivery.',
    }


def flush_whatsapp_queue(timeout: float = 5.0) -> bool:
    """Wait up to timeout seconds for currently queued background WhatsApp jobs to finish."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if getattr(_WA_DISPATCH_QUEUE, 'unfinished_tasks', 0) == 0:
            return True
        time.sleep(0.02)
    return getattr(_WA_DISPATCH_QUEUE, 'unfinished_tasks', 0) == 0


def _dispatch_target(
    *,
    use_async: bool,
    recipient_phone: str,
    message_text: str,
    event_key: str,
    recipient_name: str,
    patient,
    entity_ref: str,
    user,
    entity_obj=None,
) -> dict:
    if use_async:
        job = {
            'recipient_phone': recipient_phone,
            'message_text': message_text,
            'message_type': event_key,
            'recipient_name': recipient_name,
            'patient_id': getattr(patient, 'pk', None),
            'entity_ref': entity_ref or '',
            'sent_by_id': getattr(user, 'pk', None) if getattr(user, 'is_authenticated', False) else None,
            'dispatch_trigger': 'automatic',
            'followup_id': (
                getattr(entity_obj, 'pk', None)
                if getattr(getattr(entity_obj, '_meta', None), 'model_name', '') == 'followupplan'
                else None
            ),
        }
        conn = connections['default']
        if conn.in_atomic_block:
            conn.on_commit(lambda j=job: enqueue_whatsapp_dispatch(j))
            return {
                'success': True,
                'status': 'QUEUED',
                'recipient': recipient_phone or '',
                'message': 'Scheduled WhatsApp notification after transaction commit.',
            }
        return enqueue_whatsapp_dispatch(job)

    return dispatch_whatsapp_message(
        recipient_phone=recipient_phone,
        message_text=message_text,
        message_type=event_key,
        recipient_name=recipient_name,
        patient=patient,
        entity_ref=entity_ref,
        sent_by=user,
        dispatch_trigger='automatic',
        entity_obj=entity_obj,
    )


def trigger_auto_notification(event_key: str, obj=None, user=None, extra: dict = None) -> list:
    """
    Safely execute automatic notification for a clinical/billing transaction if enabled.
    When WHATSAPP_ASYNC_DISPATCH is active, offloads HTTP delivery to a daemon background
    worker thread so the hospital UI responds immediately.
    Never raises exceptions to calling business views.
    """
    results = []
    try:
        config = WhatsAppConfig.get_settings()
        template = MessageTemplate.get_for_event(event_key)
        if not config.is_auto_enabled_for(event_key, template=template):
            return results

        payload = build_event_payload(event_key, obj=obj, extra=extra)
        primary_phone = payload['recipient_phone']
        use_async = bool(getattr(settings, 'WHATSAPP_ASYNC_DISPATCH', False))

        res = _dispatch_target(
            use_async=use_async,
            recipient_phone=primary_phone,
            message_text=payload['rendered_message'],
            event_key=event_key,
            recipient_name=payload['recipient_name'],
            patient=payload['patient'],
            entity_ref=payload['entity_ref'],
            user=user,
            entity_obj=obj,
        )
        results.append(res)

        if (
            config.notify_emergency_contact
            and event_key in ('APPOINTMENT_BOOKED', 'OPTICAL_RX', 'APPOINTMENT_COMPLETED')
            and payload['emergency_phone']
        ):
            norm_primary = format_whatsapp_number(primary_phone, config.default_country_code)
            norm_emg = format_whatsapp_number(payload['emergency_phone'], config.default_country_code)
            if norm_emg and norm_emg != norm_primary:
                emg_res = _dispatch_target(
                    use_async=use_async,
                    recipient_phone=payload['emergency_phone'],
                    message_text=payload['rendered_message'],
                    event_key=event_key,
                    recipient_name=f"{payload['recipient_name']} (Emergency Contact)",
                    patient=payload['patient'],
                    entity_ref=payload['entity_ref'],
                    user=user,
                    entity_obj=None,
                )
                results.append(emg_res)
    except Exception as exc:
        logger.exception("Auto WhatsApp trigger failed safely for %s: %s", event_key, exc)

    return results
