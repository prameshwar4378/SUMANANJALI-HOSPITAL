"""
Idempotent command to feed realistic multi-customer dummy data across Dental, Eye,
Medical, Opticals, Appointments, Billing, Clinical EMR, Follow-Ups, and Referrals.

STRICT RULE: Every customer/patient and seeded phone number uses ONLY:
  - 7776824564
  - 9373453785
Never triggers live WhatsApp dispatches during seeding.
"""
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from appointments.models import (
    Appointment,
    AppointmentReminderLog,
    DoctorBlockout,
    DoctorSchedule,
    FollowUpPlan,
)
from billing.models import BillableOrder, Invoice, InvoiceItem, PaymentTransaction, ServiceItem
from core.models import BillingUnit, HospitalSettings
from core.standard_catalog import ensure_standard_units_catalog_and_roles
from dental.models import (
    DentalConsultation,
    DentalLabOrder,
    DentalTreatmentPlan,
    DentalTreatmentSitting,
    ToothChartEntry,
)
from ophthalmology.models import (
    EyeClinicalExam,
    EyeDiagnosticReport,
    EyeSurgeryRecord,
    OptometryWorkup,
)
from patients.models import Patient, PatientAllergy, PatientMedicalHistoryLog
from prescriptions.models import (
    CrossReferral,
    MedicinePrescription,
    MedicinePrescriptionItem,
    OpticalPrescription,
)


PHONE_PRIMARY = "7776824564"
PHONE_SECONDARY = "9373453785"
ALLOWED_DEMO_PHONES = frozenset({PHONE_PRIMARY, PHONE_SECONDARY})


class Command(BaseCommand):
    help = (
        "Seed realistic demo customers, appointments, Dental & Eye EMRs, "
        "prescriptions, opticals, billing, and follow-ups using strictly 7776824564 & 9373453785."
    )

    @transaction.atomic
    def handle(self, *args, **options):
        today = timezone.localdate()
        now = timezone.now()
        tz = timezone.get_current_timezone()

        hs = HospitalSettings.get_solo()
        hs_changed = []
        if not (hs.phone or "").strip():
            hs.phone = PHONE_PRIMARY
            hs_changed.append("phone")
        if not (hs.address or "").strip():
            hs.address = "Station Road, Near City Square, Pune - 411001"
            hs_changed.append("address")
        if not (hs.email or "").strip():
            hs.email = "care@hospital-hms.local"
            hs_changed.append("email")
        if hs_changed:
            hs.save(update_fields=[*hs_changed, "updated_at"])

        setup_res = ensure_standard_units_catalog_and_roles(sync_role_units=True)
        units = setup_res["units"]
        roles = setup_res["roles"]

        dental_unit = units[BillingUnit.Code.DENTAL]
        eye_unit = units[BillingUnit.Code.EYE]
        medical_unit = units[BillingUnit.Code.MEDICAL]
        optical_unit = units[BillingUnit.Code.OPTICAL]

        # Normalize blank unit phones strictly to the two approved numbers
        for unit_obj, u_phone in [
            (dental_unit, PHONE_PRIMARY),
            (eye_unit, PHONE_SECONDARY),
            (medical_unit, PHONE_PRIMARY),
            (optical_unit, PHONE_SECONDARY),
        ]:
            if not (unit_obj.phone or "").strip():
                unit_obj.phone = u_phone
                unit_obj.save(update_fields=["phone", "updated_at"])

        # Ensure standard clinicians & portal staff exist (without modifying existing users' passwords/names)
        staff_specs = [
            {
                "username": "dr_dental",
                "first_name": "Dr. Ananya",
                "last_name": "Deshmukh",
                "job_title": "Senior Endodontist",
                "custom_role": roles["Dentist"],
                "qualification": "MDS (Endodontics)",
                "registration_number": "DCI-MH-44210",
                "phone": PHONE_PRIMARY,
                "consultation_fee": Decimal("300.00"),
                "max_discount_percent": Decimal("100.00"),
                "units": [dental_unit],
            },
            {
                "username": "dr_eye",
                "first_name": "Dr. Vikram",
                "last_name": "Patil",
                "job_title": "Phaco Surgeon & Ophthalmologist",
                "custom_role": roles["Ophthalmologist"],
                "qualification": "MS (Ophthalmology)",
                "registration_number": "MMC-2015-08912",
                "phone": PHONE_SECONDARY,
                "consultation_fee": Decimal("400.00"),
                "max_discount_percent": Decimal("100.00"),
                "units": [eye_unit],
            },
            {
                "username": "optometrist",
                "first_name": "Rohan",
                "last_name": "Kulkarni",
                "job_title": "Senior Optometrist",
                "custom_role": roles["Optometrist"],
                "qualification": "B.Optom",
                "registration_number": "OPT-1189",
                "phone": PHONE_SECONDARY,
                "consultation_fee": Decimal("0.00"),
                "max_discount_percent": Decimal("10.00"),
                "units": [eye_unit],
            },
            {
                "username": "reception",
                "first_name": "Priya",
                "last_name": "Nair",
                "job_title": "Front Desk Receptionist",
                "custom_role": roles["Dual-Hospital Receptionist"],
                "phone": PHONE_PRIMARY,
                "max_discount_percent": Decimal("15.00"),
                "units": [dental_unit, eye_unit],
            },
            {
                "username": "cashier",
                "first_name": "Amit",
                "last_name": "Verma",
                "job_title": "Billing Cashier",
                "custom_role": roles["Billing Cashier"],
                "phone": PHONE_SECONDARY,
                "max_discount_percent": Decimal("15.00"),
                "units": [dental_unit, eye_unit],
            },
            {
                "username": "medical_staff",
                "first_name": "Sanjay",
                "last_name": "Kadam",
                "job_title": "Pharmacist",
                "custom_role": roles["Medical / Pharmacy Staff"],
                "phone": PHONE_PRIMARY,
                "units": [medical_unit],
            },
            {
                "username": "optical_staff",
                "first_name": "Neha",
                "last_name": "Joshi",
                "job_title": "Optician",
                "custom_role": roles["Opticals Staff"],
                "phone": PHONE_SECONDARY,
                "units": [optical_unit],
            },
        ]

        demo_users = {}
        for spec in staff_specs:
            unit_list = spec.pop("units")
            username = spec["username"]
            user, created = User.objects.get_or_create(username=username, defaults=spec)
            if created:
                user.set_password("hospital123")
                user.save()
            elif not user.assigned_units.exists():
                user.assigned_units.set(unit_list)
            demo_users[username] = user

        # Ensure any existing custom doctors/staff who already hold unit feature flags
        # also get access to newly created Eye / Medical / Optical units if needed
        for existing_user in User.objects.filter(is_active=True, is_superuser=False):
            if existing_user.username in demo_users:
                continue
            feats = existing_user.active_feature_set()
            to_add = []
            if not existing_user.assigned_units.exists() and any(f.startswith("dental.") for f in feats):
                to_add.append(dental_unit)
            if any(f.startswith("eye.") for f in feats):
                to_add.append(eye_unit)
            if "sharing.medical_rx" in feats or any(f.startswith("prescriptions.") for f in feats):
                to_add.append(medical_unit)
            if "sharing.optical_rx" in feats:
                to_add.append(optical_unit)
            if to_add:
                existing_user.assigned_units.add(*to_add)

        dr_dental = demo_users["dr_dental"]
        dr_eye = demo_users["dr_eye"]
        optometrist = demo_users["optometrist"]
        reception = demo_users["reception"]
        cashier = demo_users["cashier"]
        medical_staff = demo_users["medical_staff"]
        optical_staff = demo_users["optical_staff"]

        # Ensure weekly schedules for consulting doctors (so booking slot grids work out of the box)
        sched_pairs = [
            (dr_dental, dental_unit),
            (dr_eye, eye_unit),
        ]
        for existing_doc in User.objects.filter(is_active=True):
            if existing_doc not in (dr_dental, dr_eye) and existing_doc.is_consulting_doctor:
                if existing_doc.can_access_unit(dental_unit):
                    sched_pairs.append((existing_doc, dental_unit))
                elif existing_doc.can_access_unit(eye_unit):
                    sched_pairs.append((existing_doc, eye_unit))

        for doc, unit in sched_pairs:
            if DoctorSchedule.objects.filter(doctor=doc).exists():
                continue
            for weekday in range(0, 6):
                DoctorSchedule.objects.get_or_create(
                    doctor=doc,
                    weekday=weekday,
                    start_time=time(9, 30),
                    defaults={
                        "billing_unit": unit,
                        "end_time": time(13, 30),
                        "slot_duration_minutes": 15,
                        "max_walkins": 6,
                    },
                )
                DoctorSchedule.objects.get_or_create(
                    doctor=doc,
                    weekday=weekday,
                    start_time=time(16, 30),
                    defaults={
                        "billing_unit": unit,
                        "end_time": time(20, 0),
                        "slot_duration_minutes": 15,
                        "max_walkins": 6,
                    },
                )

        # Upcoming OT blockout sample
        DoctorBlockout.objects.get_or_create(
            doctor=dr_eye,
            block_date=today + timedelta(days=3),
            start_time=time(9, 30),
            defaults={
                "end_time": time(12, 0),
                "block_type": DoctorBlockout.BlockType.OT,
                "reason": "Scheduled Morning Cataract OT List",
                "created_by": reception,
            },
        )

        # Service lookup helper
        srv = {s.code: s for s in ServiceItem.objects.all()}

        # Multiple Customers — strictly ONLY PHONE_PRIMARY (7776824564) and PHONE_SECONDARY (9373453785)
        patient_specs = [
            {
                "key": "prashant",
                "full_name": "Prashant Kulkarni",
                "gender": "M",
                "age_years": 42,
                "phone": PHONE_PRIMARY,
                "alt_phone": PHONE_SECONDARY,
                "city": "Pune",
                "address": "14/2 Prabhat Road, Deccan Gymkhana",
                "blood_group": "B+",
                "emergency_contact_name": "Sunanda Kulkarni",
                "emergency_contact_phone": PHONE_SECONDARY,
                "profile": {
                    "has_hypertension": True,
                    "current_medications": "Telmisartan 40mg OD",
                    "past_dental_history": "Crown on #16 3 years ago",
                },
                "allergies": [],
            },
            {
                "key": "aarav",
                "full_name": "Aarav Kulkarni",
                "gender": "M",
                "age_years": 9,
                "age_months": 4,
                "phone": PHONE_PRIMARY,
                "city": "Pune",
                "address": "14/2 Prabhat Road, Deccan Gymkhana",
                "blood_group": "B+",
                "family_head_key": "prashant",
                "family_relation": "Son",
                "emergency_contact_name": "Prashant Kulkarni",
                "emergency_contact_phone": PHONE_PRIMARY,
                "profile": {"habits": "Frequent chocolates", "past_dental_history": "Primary molar #55 pit fissure caries"},
                "allergies": [],
            },
            {
                "key": "sneha",
                "full_name": "Sneha Deshpande",
                "gender": "F",
                "age_years": 34,
                "phone": PHONE_SECONDARY,
                "alt_phone": PHONE_PRIMARY,
                "city": "Pune",
                "address": "B-402 Riverside Residency, Karve Nagar",
                "blood_group": "O+",
                "emergency_contact_name": "Raghav Deshpande",
                "emergency_contact_phone": PHONE_PRIMARY,
                "profile": {"past_ocular_history": "Wears spectacles since age 18"},
                "allergies": [
                    ("Penicillin / Amoxicillin", "DRUG", "SEVERE", "Generalized urticaria & facial puffiness"),
                ],
            },
            {
                "key": "ananya_sr",
                "full_name": "Ananya Deshpande",
                "gender": "F",
                "age_years": 64,
                "phone": PHONE_SECONDARY,
                "city": "Pune",
                "address": "B-402 Riverside Residency, Karve Nagar",
                "blood_group": "A+",
                "family_head_key": "sneha",
                "family_relation": "Mother",
                "emergency_contact_name": "Sneha Deshpande",
                "emergency_contact_phone": PHONE_SECONDARY,
                "profile": {
                    "has_diabetes": True,
                    "diabetes_notes": "Type 2 DM (HbA1c 7.1%)",
                    "has_hypertension": True,
                    "current_medications": "Metformin 500mg BD, Amlodipine 5mg",
                    "past_ocular_history": "Gradual blurring OD > OS since 8 months",
                },
                "allergies": [],
            },
            {
                "key": "vikram",
                "full_name": "Vikramaditya More",
                "gender": "M",
                "age_years": 58,
                "phone": PHONE_PRIMARY,
                "city": "Pimpri-Chinchwad",
                "address": "Plot 28, Sector 24, Nigdi Pradhikaran",
                "blood_group": "AB+",
                "emergency_contact_name": "Pallavi More",
                "emergency_contact_phone": PHONE_SECONDARY,
                "profile": {
                    "has_cardiac_history": True,
                    "on_blood_thinners": True,
                    "current_medications": "Ecosprin 75mg, Atorvastatin 20mg",
                    "other_conditions": "PTCA stent 2022 - obtain physician clearance before extractions/surgery",
                },
                "allergies": [],
            },
            {
                "key": "meenakshi",
                "full_name": "Meenakshi Bhosale",
                "gender": "F",
                "age_years": 49,
                "phone": PHONE_SECONDARY,
                "city": "Wakad",
                "address": "Flat 703, Emerald Park, Wakad",
                "blood_group": "O+",
                "emergency_contact_name": "Suresh Bhosale",
                "emergency_contact_phone": PHONE_PRIMARY,
                "profile": {"has_thyroid": True, "current_medications": "Thyronorm 50mcg OD"},
                "allergies": [],
            },
            {
                "key": "siddharth",
                "full_name": "Siddharth Gokhale",
                "gender": "M",
                "age_years": 31,
                "phone": PHONE_PRIMARY,
                "city": "Kothrud",
                "address": "22 Paud Road, Ideal Colony",
                "blood_group": "A-",
                "emergency_contact_name": "Nandini Gokhale",
                "emergency_contact_phone": PHONE_PRIMARY,
                "profile": {"habits": "Long screen hours (10 hrs/day)"},
                "allergies": [],
            },
            {
                "key": "kavita",
                "full_name": "Kavita Shinde",
                "gender": "F",
                "age_years": 27,
                "phone": PHONE_SECONDARY,
                "city": "Baner",
                "address": "Skyline Homes, Pancard Club Road",
                "blood_group": "B+",
                "emergency_contact_name": "Nikhil Shinde",
                "emergency_contact_phone": PHONE_SECONDARY,
                "profile": {"is_pregnant_or_lactating": True, "other_conditions": "2nd Trimester — avoid radiographs & NSAIDs"},
                "allergies": [
                    ("Latex Gloves", "MATERIAL", "MILD", "Contact itching — use nitrile gloves"),
                ],
            },
            {
                "key": "mohanrao",
                "full_name": "Mohanrao Chavan",
                "gender": "M",
                "age_years": 69,
                "phone": PHONE_PRIMARY,
                "city": "Hadapsar",
                "address": "89 Magarpatta Annexe, Hadapsar",
                "blood_group": "O-",
                "emergency_contact_name": "Rajesh Chavan",
                "emergency_contact_phone": PHONE_SECONDARY,
                "profile": {
                    "has_diabetes": True,
                    "diabetes_notes": "Controlled on diet & Glimepiride 1mg",
                    "past_dental_history": "Upper edentulous arch",
                    "past_ocular_history": "Pseudophakia OD",
                },
                "allergies": [],
            },
            {
                "key": "pooja",
                "full_name": "Pooja Patwardhan",
                "gender": "F",
                "age_years": 22,
                "phone": PHONE_SECONDARY,
                "city": "Shivajinagar",
                "address": "Model Colony, Lane 3",
                "blood_group": "B-",
                "emergency_contact_name": "Madhav Patwardhan",
                "emergency_contact_phone": PHONE_PRIMARY,
                "profile": {"past_dental_history": "Upper crowding undergoing fixed ortho", "habits": "Bruxism mild"},
                "allergies": [],
            },
            {
                "key": "rohan_s",
                "full_name": "Rohan Sawant",
                "gender": "M",
                "age_years": 45,
                "phone": PHONE_PRIMARY,
                "city": "Aundh",
                "address": "ITI Road, Aundh",
                "blood_group": "A+",
                "emergency_contact_name": "Shilpa Sawant",
                "emergency_contact_phone": PHONE_SECONDARY,
                "profile": {
                    "has_diabetes": True,
                    "diabetes_notes": "FBS 154 mg/dL, referred for Fundus check",
                },
                "allergies": [],
            },
            {
                "key": "sunita",
                "full_name": "Sunita Mane",
                "gender": "F",
                "age_years": 53,
                "phone": PHONE_SECONDARY,
                "city": "Nashik",
                "address": "College Road, Nashik",
                "blood_group": "AB-",
                "emergency_contact_name": "Vikas Mane",
                "emergency_contact_phone": PHONE_PRIMARY,
                "profile": {"past_ocular_history": "Nasal pterygium OS growing gradually"},
                "allergies": [
                    ("Sulfonamides (Sulfa)", "DRUG", "MODERATE", "Maculopapular rash"),
                ],
            },
            {
                "key": "nikhil",
                "full_name": "Nikhil Jadhav",
                "gender": "M",
                "age_years": 37,
                "phone": PHONE_PRIMARY,
                "city": "Satara",
                "address": "Powai Naka, Satara",
                "blood_group": "O+",
                "emergency_contact_name": "Aarti Jadhav",
                "emergency_contact_phone": PHONE_PRIMARY,
                "profile": {"habits": "Workshop welding exposure"},
                "allergies": [],
            },
            {
                "key": "priyanka",
                "full_name": "Priyanka Kale",
                "gender": "F",
                "age_years": 39,
                "phone": PHONE_SECONDARY,
                "city": "Pune",
                "address": "Sahakar Nagar, Pune",
                "blood_group": "A+",
                "emergency_contact_name": "Amol Kale",
                "emergency_contact_phone": PHONE_SECONDARY,
                "profile": {"has_asthma_copd": True, "current_medications": "Budecort Inhaler PRN"},
                "allergies": [],
            },
        ]

        patients = {}
        created_patients = 0
        for pspec in patient_specs:
            p_phone = pspec["phone"]
            p_alt = pspec.get("alt_phone", "")
            p_emg = pspec.get("emergency_contact_phone", "")
            assert p_phone in ALLOWED_DEMO_PHONES, f"Invalid patient phone {p_phone}"
            if p_alt:
                assert p_alt in ALLOWED_DEMO_PHONES, f"Invalid alt_phone {p_alt}"
            if p_emg:
                assert p_emg in ALLOWED_DEMO_PHONES, f"Invalid emergency phone {p_emg}"

            existing = Patient.objects.filter(full_name=pspec["full_name"], phone=p_phone).first()
            if existing:
                patients[pspec["key"]] = existing
                continue

            family_head = patients.get(pspec.get("family_head_key")) if pspec.get("family_head_key") else None
            p = Patient.objects.create(
                full_name=pspec["full_name"],
                gender=pspec["gender"],
                age_years=pspec.get("age_years"),
                age_months=pspec.get("age_months"),
                phone=p_phone,
                alt_phone=p_alt,
                city=pspec.get("city", ""),
                address=pspec.get("address", ""),
                blood_group=pspec.get("blood_group", ""),
                emergency_contact_name=pspec.get("emergency_contact_name", ""),
                emergency_contact_phone=p_emg,
                family_head=family_head,
                family_relation=pspec.get("family_relation", "Self"),
                created_by=reception,
            )
            created_patients += 1
            patients[pspec["key"]] = p

            prof_data = pspec.get("profile") or {}
            if prof_data:
                mp = p.medical_profile
                for k, v in prof_data.items():
                    setattr(mp, k, v)
                mp.updated_by = reception
                mp.save()
                PatientMedicalHistoryLog.objects.create(
                    patient=p,
                    changed_by=reception,
                    section="Medical History",
                    summary="Baseline medical screening recorded during registration",
                    snapshot=mp.snapshot_dict(),
                )

            for al_name, al_cat, al_sev, al_notes in pspec.get("allergies", []):
                PatientAllergy.objects.create(
                    patient=p,
                    allergen_name=al_name,
                    category=al_cat,
                    severity=al_sev,
                    reaction_notes=al_notes,
                    is_active=True,
                    recorded_by=dr_dental,
                )

        # Only seed clinical/billing/appointment chain once for demo cohort
        if created_patients == 0 and Appointment.objects.filter(patient=patients["prashant"]).exists():
            self.stdout.write(
                self.style.SUCCESS(
                    f"Demo data already populated ({Patient.objects.count()} customers in DB). "
                    f"Phones verified strictly in {sorted(ALLOWED_DEMO_PHONES)}."
                )
            )
            return

        def _make_dt(d, t):
            return timezone.make_aware(datetime.combine(d, t), tz)

        def _tok(unit_obj, target_date):
            return BillingUnit.allocate_token_number(unit_obj.pk, target_date=target_date)

        # ------------------------------------------------------------------
        # APPOINTMENTS & VISITS (Today, Past Days, Tomorrow across Dental & Eye)
        # ------------------------------------------------------------------
        yesterday = today - timedelta(days=1)
        two_days_ago = today - timedelta(days=2)
        tomorrow = today + timedelta(days=1)

        # 1. Past 2 days Completed Eye Phaco Visit + Exam + Biometry + Completed Surgery + Optical & Med Rx + Paid Invoice
        apt_mohan_eye = Appointment.objects.create(
            patient=patients["mohanrao"],
            billing_unit=eye_unit,
            doctor=dr_eye,
            appointment_date=two_days_ago,
            slot_time=time(10, 0),
            appointment_type=Appointment.AppointmentType.PROCEDURE,
            source=Appointment.Source.PHONE,
            status=Appointment.Status.COMPLETED,
            token_number="E-01",
            chief_reason="Right eye mature cataract pre-op & phaco evaluation",
            checked_in_at=_make_dt(two_days_ago, time(9, 45)),
            precheck_started_at=_make_dt(two_days_ago, time(9, 52)),
            consult_started_at=_make_dt(two_days_ago, time(10, 5)),
            completed_at=_make_dt(two_days_ago, time(10, 35)),
            created_by=reception,
        )
        OptometryWorkup.objects.create(
            appointment=apt_mohan_eye,
            patient=patients["mohanrao"],
            recorded_by=optometrist,
            od_ucva="CF 2m",
            od_bcva="6/60",
            os_ucva="6/12",
            os_bcva="6/9",
            od_iop=Decimal("15.0"),
            os_iop=Decimal("14.0"),
            blood_pressure="132/82",
            rbs_mg_dl="118",
            notes="Pre-op cataract workup cleared for surgery",
        )
        exam_mohan = EyeClinicalExam.objects.create(
            appointment=apt_mohan_eye,
            patient=patients["mohanrao"],
            ophthalmologist=dr_eye,
            chief_complaint="Painless progressive diminution of vision OD x 1 year",
            od_lens="NS Grade III + PSC",
            os_lens="PCIOL In Situ (Clear)",
            od_fundus_disc="Hazy view, flat retina",
            os_fundus_disc="CDR 0.3, healthy neuroretinal rim",
            dilated=True,
            diagnosis="Immature Senile Cataract OD, Pseudophakia OS",
            advice_plan="Phacoemulsification + Monofocal IOL under topical anesthesia",
        )
        EyeDiagnosticReport.objects.create(
            patient=patients["mohanrao"],
            eye_exam=exam_mohan,
            test_type=EyeDiagnosticReport.TestType.BIOMETRY,
            eye_side=EyeDiagnosticReport.EyeSide.OD,
            k1="43.50 D @ 180",
            k2="44.00 D @ 90",
            axial_length="23.42 mm",
            iol_power="+21.50 D",
            summary="A-Scan Biometry OD satisfactory for PCIOL implantation",
            uploaded_by=optometrist,
        )
        EyeSurgeryRecord.objects.create(
            patient=patients["mohanrao"],
            eye_exam=exam_mohan,
            surgeon=dr_eye,
            service_item=srv.get("EYE-SUR-01"),
            procedure_type=EyeSurgeryRecord.ProcedureType.PHACO,
            procedure_name="Phacoemulsification + Foldable Monofocal IOL (OD)",
            eye_side=EyeDiagnosticReport.EyeSide.OD,
            scheduled_date=yesterday,
            surgery_date=yesterday,
            iol_brand_model="Alcon AcrySof IQ",
            iol_power="+21.50 D",
            iol_batch_no="ALC-26-9941",
            pre_op_fitness_cleared=True,
            consent_signed=True,
            surgery_notes="Uneventful temporal clear corneal phacoemulsification.",
            status=EyeSurgeryRecord.Status.COMPLETED,
        )

        # 2. Past day Completed Dental Visit (Prashant - Root Canal Sitting #1 + Tooth Chart + Lab Order)
        apt_prashant_den = Appointment.objects.create(
            patient=patients["prashant"],
            billing_unit=dental_unit,
            doctor=dr_dental,
            appointment_date=yesterday,
            slot_time=time(11, 0),
            appointment_type=Appointment.AppointmentType.PROCEDURE,
            source=Appointment.Source.WALK_IN,
            status=Appointment.Status.COMPLETED,
            token_number="D-02",
            chief_reason="Throbbing pain in lower left back tooth (#36)",
            checked_in_at=_make_dt(yesterday, time(10, 48)),
            consult_started_at=_make_dt(yesterday, time(11, 0)),
            completed_at=_make_dt(yesterday, time(11, 40)),
            created_by=reception,
        )
        cons_prashant = DentalConsultation.objects.create(
            appointment=apt_prashant_den,
            patient=patients["prashant"],
            dentist=dr_dental,
            chief_complaint="Severe pain on biting lower left molar since 4 days",
            intra_oral_exam="Deep disto-occlusal caries #36, tender to percussion; PFM crown intact #16",
            periodontal_status=DentalConsultation.PeriodontalStatus.CALCULUS,
            diagnosis="Irreversible Pulpitis with Apical Periodontitis #36",
            treatment_notes="LA given, access cavity prepared, BMP completed with NaOCl irrigation, Calcium Hydroxide dressing placed.",
            post_op_instructions="Avoid chewing hard on left side till crown cementation.",
            consent_signed=True,
        )
        ToothChartEntry.objects.create(
            patient=patients["prashant"],
            consultation=cons_prashant,
            tooth_number="36",
            surface="Disto-Occlusal",
            condition=ToothChartEntry.Condition.RCT,
            notes="RCT BMP in progress",
            updated_by=dr_dental,
        )
        ToothChartEntry.objects.create(
            patient=patients["prashant"],
            consultation=cons_prashant,
            tooth_number="16",
            surface="Full",
            condition=ToothChartEntry.Condition.CROWN,
            notes="Existing crown intact",
            updated_by=dr_dental,
        )
        plan_prashant_rct = DentalTreatmentPlan.objects.create(
            patient=patients["prashant"],
            consultation=cons_prashant,
            service_item=srv.get("DEN-RCT-01"),
            procedure_name="Root Canal Treatment #36",
            tooth_numbers="36",
            estimated_cost=Decimal("4500.00"),
            total_sittings=3,
            status=DentalTreatmentPlan.Status.IN_PROGRESS,
            notes="3-sitting rotary endodontics planned followed by Zirconia crown",
        )
        DentalTreatmentSitting.objects.create(
            treatment_plan=plan_prashant_rct,
            sitting_number=1,
            sitting_date=yesterday,
            stage_notes="Access opening & initial rotary BMP completed",
            performed_by=dr_dental,
            is_completed=True,
        )
        DentalTreatmentSitting.objects.create(
            treatment_plan=plan_prashant_rct,
            sitting_number=2,
            sitting_date=today,
            stage_notes="Master cone trial & Ca(OH)2 redressing",
            performed_by=dr_dental,
            is_completed=True,
        )
        DentalLabOrder.objects.create(
            patient=patients["prashant"],
            consultation=cons_prashant,
            tooth_numbers="36",
            prosthesis_type="Monolithic Zirconia Crown",
            shade="A2",
            lab_name="Precision Dental CAD Lab",
            sent_date=today,
            expected_trial_date=today + timedelta(days=4),
            status=DentalLabOrder.Status.SENT_TO_LAB,
            notes="Check occlusal clearance on lingual cusp",
        )

        # 3. Past day Ongoing Consultation (IN_CONSULT from yesterday - Pooja Ortho) -> shows in Consultation List!
        apt_pooja_den = Appointment.objects.create(
            patient=patients["pooja"],
            billing_unit=dental_unit,
            doctor=dr_dental,
            appointment_date=yesterday,
            slot_time=time(17, 15),
            appointment_type=Appointment.AppointmentType.PROCEDURE,
            source=Appointment.Source.PHONE,
            status=Appointment.Status.IN_CONSULT,
            token_number="D-05",
            chief_reason="Orthodontic archwire tightening & bracket check",
            checked_in_at=_make_dt(yesterday, time(17, 0)),
            consult_started_at=_make_dt(yesterday, time(17, 20)),
            created_by=reception,
        )
        cons_pooja = DentalConsultation.objects.create(
            appointment=apt_pooja_den,
            patient=patients["pooja"],
            dentist=dr_dental,
            chief_complaint="Monthly orthodontic alignment activation",
            intra_oral_exam="016x022 NiTi upper arch engaging well, mild crowding lower anterior",
            periodontal_status=DentalConsultation.PeriodontalStatus.GINGIVITIS,
            diagnosis="Angle's Class I Malocclusion on Fixed Orthodontic Therapy",
            treatment_notes="Archwire ligated, elastomeric chain placed 13-23.",
            consent_signed=True,
        )
        DentalTreatmentPlan.objects.create(
            patient=patients["pooja"],
            consultation=cons_pooja,
            service_item=srv.get("DEN-ORT-01"),
            procedure_name="Fixed Orthodontic Braces Package",
            tooth_numbers="Full Arch",
            estimated_cost=Decimal("28000.00"),
            total_sittings=12,
            completed_sittings=4,
            status=DentalTreatmentPlan.Status.IN_PROGRESS,
        )

        # 4. Today Completed Visits (Meenakshi Dental + Sneha Eye + Nikhil Eye Emergency)
        apt_meenakshi_den = Appointment.objects.create(
            patient=patients["meenakshi"],
            billing_unit=dental_unit,
            doctor=dr_dental,
            appointment_date=today,
            slot_time=time(10, 0),
            appointment_type=Appointment.AppointmentType.FOLLOW_UP,
            source=Appointment.Source.FOLLOW_UP,
            status=Appointment.Status.COMPLETED,
            token_number=_tok(dental_unit, today),
            chief_reason="Final Zirconia crown cementation #46",
            checked_in_at=now - timedelta(hours=4),
            consult_started_at=now - timedelta(hours=3, minutes=40),
            completed_at=now - timedelta(hours=3, minutes=10),
            created_by=reception,
        )
        cons_meenakshi = DentalConsultation.objects.create(
            appointment=apt_meenakshi_den,
            patient=patients["meenakshi"],
            dentist=dr_dental,
            chief_complaint="Crown delivery & occlusion check #46",
            diagnosis="Post-RCT Crown Rehabilitation #46 Completed",
            treatment_notes="Zirconia crown cemented permanently with GIC Type I.",
            consent_signed=True,
        )
        DentalLabOrder.objects.create(
            patient=patients["meenakshi"],
            consultation=cons_meenakshi,
            tooth_numbers="46",
            prosthesis_type="Zirconia Crown",
            shade="A3",
            lab_name="Precision Dental CAD Lab",
            sent_date=two_days_ago,
            expected_trial_date=yesterday,
            status=DentalLabOrder.Status.DELIVERED,
            notes="Margins & contact tight, delivered cleanly",
        )

        apt_sneha_eye = Appointment.objects.create(
            patient=patients["sneha"],
            billing_unit=eye_unit,
            doctor=dr_eye,
            appointment_date=today,
            slot_time=time(10, 30),
            appointment_type=Appointment.AppointmentType.NEW_CONSULT,
            source=Appointment.Source.PHONE,
            status=Appointment.Status.COMPLETED,
            token_number=_tok(eye_unit, today),
            chief_reason="Headache & eye strain for new glasses refraction",
            checked_in_at=now - timedelta(hours=3, minutes=30),
            precheck_started_at=now - timedelta(hours=3, minutes=20),
            consult_started_at=now - timedelta(hours=3),
            completed_at=now - timedelta(hours=2, minutes=35),
            created_by=reception,
        )
        OptometryWorkup.objects.create(
            appointment=apt_sneha_eye,
            patient=patients["sneha"],
            recorded_by=optometrist,
            od_ucva="6/24",
            od_bcva="6/6",
            os_ucva="6/18",
            os_bcva="6/6",
            od_ar_sph="-1.75",
            od_ar_cyl="-0.50",
            od_ar_axis="90",
            os_ar_sph="-1.50",
            os_ar_cyl="-0.25",
            os_ar_axis="85",
            od_iop=Decimal("13.0"),
            os_iop=Decimal("13.0"),
        )
        EyeClinicalExam.objects.create(
            appointment=apt_sneha_eye,
            patient=patients["sneha"],
            ophthalmologist=dr_eye,
            chief_complaint="Evening eye fatigue & blurred distant text",
            diagnosis="Simple Myopic Astigmatism OU + Computer Vision Syndrome",
            advice_plan="Prescribe Blue-Cut glasses + preservative-free tear drops",
        )

        apt_nikhil_eye = Appointment.objects.create(
            patient=patients["nikhil"],
            billing_unit=eye_unit,
            doctor=dr_eye,
            appointment_date=today,
            slot_time=None,
            appointment_type=Appointment.AppointmentType.WALK_IN,
            source=Appointment.Source.WALK_IN,
            status=Appointment.Status.COMPLETED,
            token_number=_tok(eye_unit, today),
            chief_reason="Metallic spark foreign body sensation OD since morning",
            checked_in_at=now - timedelta(hours=2, minutes=50),
            consult_started_at=now - timedelta(hours=2, minutes=40),
            completed_at=now - timedelta(hours=2, minutes=15),
            created_by=reception,
        )
        EyeClinicalExam.objects.create(
            appointment=apt_nikhil_eye,
            patient=patients["nikhil"],
            ophthalmologist=dr_eye,
            chief_complaint="Sudden foreign body pain & watering OD",
            od_cornea="Superficial metallic FB paracentral 7 o'clock — removed at slit lamp",
            od_lids_conjunctiva="Mild circumcorneal congestion",
            diagnosis="Corneal Foreign Body OD (Removed)",
            advice_plan="Topical antibiotic drops QID x 1 week; review in 48 hours",
        )

        # 5. Today IN_CONSULT & PROCEDURE Visits -> visible right away in Consultation List!
        apt_ananya_eye = Appointment.objects.create(
            patient=patients["ananya_sr"],
            billing_unit=eye_unit,
            doctor=dr_eye,
            appointment_date=today,
            slot_time=time(11, 30),
            appointment_type=Appointment.AppointmentType.DIAGNOSTIC,
            source=Appointment.Source.PHONE,
            status=Appointment.Status.IN_CONSULT,
            token_number=_tok(eye_unit, today),
            chief_reason="Scheduled Toric Phaco Cataract pre-op OCT & IOL discussion",
            checked_in_at=now - timedelta(minutes=55),
            precheck_started_at=now - timedelta(minutes=45),
            consult_started_at=now - timedelta(minutes=20),
            created_by=reception,
        )
        OptometryWorkup.objects.create(
            appointment=apt_ananya_eye,
            patient=patients["ananya_sr"],
            recorded_by=optometrist,
            od_ucva="6/36",
            od_bcva="6/24",
            os_ucva="6/18",
            os_bcva="6/12",
            od_iop=Decimal("16.0"),
            os_iop=Decimal("15.0"),
            blood_pressure="138/86",
            rbs_mg_dl="142",
        )
        exam_ananya = EyeClinicalExam.objects.create(
            appointment=apt_ananya_eye,
            patient=patients["ananya_sr"],
            ophthalmologist=dr_eye,
            chief_complaint="Difficulty reading road signs & glare at night",
            od_lens="NS Grade II-III Cataract",
            os_lens="NS Grade I",
            dilated=True,
            diagnosis="Senile Cataract OD with Corneal Astigmatism — Advised Toric IOL",
            advice_plan="OCT Macula & A-Scan Biometry reviewed; scheduled OT date",
        )
        EyeDiagnosticReport.objects.create(
            patient=patients["ananya_sr"],
            eye_exam=exam_ananya,
            test_type=EyeDiagnosticReport.TestType.OCT,
            eye_side=EyeDiagnosticReport.EyeSide.OU,
            summary="Foveal contour normal OU, no macular edema (cleared for Toric IOL)",
            uploaded_by=optometrist,
        )
        EyeSurgeryRecord.objects.create(
            patient=patients["ananya_sr"],
            eye_exam=exam_ananya,
            surgeon=dr_eye,
            service_item=srv.get("EYE-SUR-02"),
            procedure_type=EyeSurgeryRecord.ProcedureType.PHACO,
            procedure_name="Phacoemulsification + Toric IOL (OD)",
            eye_side=EyeDiagnosticReport.EyeSide.OD,
            scheduled_date=today + timedelta(days=3),
            iol_brand_model="Tecnis Toric II",
            iol_power="+20.00 D (T3)",
            pre_op_fitness_cleared=True,
            consent_signed=True,
            status=EyeSurgeryRecord.Status.SCHEDULED,
        )

        apt_siddharth_den = Appointment.objects.create(
            patient=patients["siddharth"],
            billing_unit=dental_unit,
            doctor=dr_dental,
            appointment_date=today,
            slot_time=time(12, 0),
            appointment_type=Appointment.AppointmentType.PROCEDURE,
            source=Appointment.Source.WALK_IN,
            status=Appointment.Status.IN_CONSULT,
            token_number=_tok(dental_unit, today),
            chief_reason="Impacted lower right wisdom tooth (#48) surgical evaluation",
            checked_in_at=now - timedelta(minutes=42),
            consult_started_at=now - timedelta(minutes=15),
            created_by=reception,
        )
        cons_siddharth = DentalConsultation.objects.create(
            appointment=apt_siddharth_den,
            patient=patients["siddharth"],
            dentist=dr_dental,
            chief_complaint="Recurrent pericoronitis and cheek biting #48",
            intra_oral_exam="Mesioangular partially erupted #48 with operculum inflammation",
            diagnosis="Mesioangular Impacted Mandibular Third Molar #48",
            treatment_notes="OPG reviewed; surgical disimpaction advised.",
            consent_signed=True,
        )
        ToothChartEntry.objects.create(
            patient=patients["siddharth"],
            consultation=cons_siddharth,
            tooth_number="48",
            condition=ToothChartEntry.Condition.IMPACTED,
            notes="Mesioangular impaction close to IAN canal",
            updated_by=dr_dental,
        )
        DentalTreatmentPlan.objects.create(
            patient=patients["siddharth"],
            consultation=cons_siddharth,
            service_item=srv.get("DEN-SUR-02"),
            procedure_name="Surgical Impaction / Wisdom Tooth Extraction #48",
            tooth_numbers="48",
            estimated_cost=Decimal("3500.00"),
            total_sittings=1,
            status=DentalTreatmentPlan.Status.PLANNED,
        )

        # 6. Today Waiting Room Queue Tokens (CHECKED_IN, OPTOMETRY, CALLED)
        Appointment.objects.create(
            patient=patients["aarav"],
            billing_unit=dental_unit,
            doctor=dr_dental,
            appointment_date=today,
            slot_time=None,
            appointment_type=Appointment.AppointmentType.NEW_CONSULT,
            source=Appointment.Source.WALK_IN,
            status=Appointment.Status.CALLED,
            token_number=_tok(dental_unit, today),
            chief_reason="Pediatric toothache in upper right molar (#55)",
            checked_in_at=now - timedelta(minutes=18),
            called_at=now - timedelta(minutes=2),
            created_by=reception,
        )
        Appointment.objects.create(
            patient=patients["kavita"],
            billing_unit=dental_unit,
            doctor=dr_dental,
            appointment_date=today,
            slot_time=time(12, 30),
            appointment_type=Appointment.AppointmentType.PROCEDURE,
            source=Appointment.Source.PHONE,
            status=Appointment.Status.CHECKED_IN,
            token_number=_tok(dental_unit, today),
            chief_reason="2nd Trimester Pregnancy gingivitis & ultrasonic scaling",
            checked_in_at=now - timedelta(minutes=10),
            created_by=reception,
        )
        Appointment.objects.create(
            patient=patients["rohan_s"],
            billing_unit=eye_unit,
            doctor=dr_eye,
            appointment_date=today,
            slot_time=None,
            appointment_type=Appointment.AppointmentType.NEW_CONSULT,
            source=Appointment.Source.WALK_IN,
            status=Appointment.Status.OPTOMETRY,
            token_number=_tok(eye_unit, today),
            chief_reason="Diabetic annual retinal screening & VA check",
            checked_in_at=now - timedelta(minutes=24),
            precheck_started_at=now - timedelta(minutes=8),
            created_by=reception,
        )
        Appointment.objects.create(
            patient=patients["sunita"],
            billing_unit=eye_unit,
            doctor=dr_eye,
            appointment_date=today,
            slot_time=time(13, 0),
            appointment_type=Appointment.AppointmentType.NEW_CONSULT,
            source=Appointment.Source.PHONE,
            status=Appointment.Status.CHECKED_IN,
            token_number=_tok(eye_unit, today),
            chief_reason="Nasal pterygium OS watering & excision planning",
            checked_in_at=now - timedelta(minutes=6),
            created_by=reception,
        )

        # 7. Upcoming Booked / Confirmed + Additional Lab Orders + Eye Surgeries
        Appointment.objects.create(
            patient=patients["vikram"],
            billing_unit=dental_unit,
            doctor=dr_dental,
            appointment_date=tomorrow,
            slot_time=time(10, 0),
            appointment_type=Appointment.AppointmentType.NEW_CONSULT,
            source=Appointment.Source.PHONE,
            status=Appointment.Status.CONFIRMED,
            chief_reason="Dental Implant consultation #36 (check physician clearance)",
            created_by=reception,
        )
        apt_priyanka_eye_tmw = Appointment.objects.create(
            patient=patients["priyanka"],
            billing_unit=eye_unit,
            doctor=dr_eye,
            appointment_date=tomorrow,
            slot_time=time(11, 15),
            appointment_type=Appointment.AppointmentType.FOLLOW_UP,
            source=Appointment.Source.FOLLOW_UP,
            status=Appointment.Status.BOOKED,
            chief_reason="Post-YAG laser IOP & vision review",
            created_by=reception,
        )
        Appointment.objects.create(
            patient=patients["pooja"],
            billing_unit=eye_unit,
            doctor=dr_eye,
            appointment_date=tomorrow,
            slot_time=time(17, 0),
            appointment_type=Appointment.AppointmentType.NEW_CONSULT,
            source=Appointment.Source.PHONE,
            status=Appointment.Status.BOOKED,
            chief_reason="Anti-glare glass check & dry eye workup",
            created_by=reception,
        )

        # Additional dental teeth & lab orders covering PENDING & TRIAL_READY
        ToothChartEntry.objects.create(
            patient=patients["aarav"],
            tooth_number="55",
            surface="Occlusal",
            condition=ToothChartEntry.Condition.CARIES,
            notes="Deep pit caries primary second molar",
            updated_by=dr_dental,
        )
        ToothChartEntry.objects.create(
            patient=patients["vikram"],
            tooth_number="36",
            condition=ToothChartEntry.Condition.MISSING,
            notes="Edentulous site planned for dental implant",
            updated_by=dr_dental,
        )
        DentalLabOrder.objects.create(
            patient=patients["mohanrao"],
            tooth_numbers="Upper Arch",
            prosthesis_type="Complete Acrylic Denture (Upper)",
            shade="B2",
            lab_name="SmileCraft Prosthetics Lab",
            sent_date=two_days_ago,
            expected_trial_date=today,
            status=DentalLabOrder.Status.TRIAL_READY,
            notes="Wax try-in received — schedule bite verification",
        )
        DentalLabOrder.objects.create(
            patient=patients["vikram"],
            tooth_numbers="35, 36, 37",
            prosthesis_type="3-Unit PFM Bridge (Provisional)",
            shade="A3",
            lab_name="Precision Dental CAD Lab",
            status=DentalLabOrder.Status.PENDING,
            notes="Alginate impression poured, awaiting dispatch",
        )

        # Additional Eye Diagnostic & Planned / Completed Surgeries
        EyeDiagnosticReport.objects.create(
            patient=patients["rohan_s"],
            test_type=EyeDiagnosticReport.TestType.PERIMETRY,
            eye_side=EyeDiagnosticReport.EyeSide.OU,
            summary="Reliable visual field indices; no glaucomatous scotoma",
            uploaded_by=optometrist,
        )
        EyeSurgeryRecord.objects.create(
            patient=patients["sunita"],
            surgeon=dr_eye,
            service_item=srv.get("EYE-SUR-03"),
            procedure_type=EyeSurgeryRecord.ProcedureType.PTERYGIUM,
            procedure_name="Pterygium Excision + Conjunctival Autograft (OS)",
            eye_side=EyeDiagnosticReport.EyeSide.OS,
            scheduled_date=today + timedelta(days=5),
            pre_op_fitness_cleared=False,
            consent_signed=False,
            surgery_notes="Pending routine CBC & blood sugar fitness.",
            status=EyeSurgeryRecord.Status.PLANNED,
        )
        EyeSurgeryRecord.objects.create(
            patient=patients["priyanka"],
            surgeon=dr_eye,
            service_item=srv.get("EYE-PRO-02"),
            procedure_type=EyeSurgeryRecord.ProcedureType.YAG,
            procedure_name="Nd:YAG Laser Posterior Capsulotomy (OD)",
            eye_side=EyeDiagnosticReport.EyeSide.OD,
            scheduled_date=two_days_ago,
            surgery_date=two_days_ago,
            pre_op_fitness_cleared=True,
            consent_signed=True,
            surgery_notes="Clear central visual axis restored.",
            status=EyeSurgeryRecord.Status.COMPLETED,
        )

        # ------------------------------------------------------------------
        # PRESCRIPTIONS (Medical Pharmacy Queue + Opticals Queue + Referrals)
        # ------------------------------------------------------------------
        rx_prashant = MedicinePrescription.objects.create(
            patient=patients["prashant"],
            source_unit=dental_unit,
            appointment=apt_prashant_den,
            prescribed_by=dr_dental,
            notes="Complete full 5-day course; soft warm diet.",
            dispense_status=MedicinePrescription.DispenseStatus.DISPENSED,
            dispensed_by=medical_staff,
            dispensed_at=yesterday_dt(yesterday, tz),
            dispense_notes="Counselling completed",
        )
        for mname, dose, site, freq, dur, inst in [
            ("Tab Amoxicillin 500mg", "500 mg", "Oral / Dental", "1-0-1", "5 Days", "After food"),
            ("Tab Metronidazole 400mg", "400 mg", "Oral / Dental", "1-0-1", "5 Days", "After food"),
            ("Tab Aceclofenac + Paracetamol", "1 Tab", "Oral / Dental", "1-0-1", "3 Days", "After food"),
            ("Cap Pantoprazole 40mg", "40 mg", "Oral / Dental", "1-0-0", "5 Days", "Before breakfast"),
        ]:
            MedicinePrescriptionItem.objects.create(
                prescription=rx_prashant,
                medicine_name=mname,
                dosage=dose,
                site_or_eye=site,
                frequency=freq,
                duration=dur,
                instructions=inst,
            )

        rx_siddharth = MedicinePrescription.objects.create(
            patient=patients["siddharth"],
            source_unit=dental_unit,
            appointment=apt_siddharth_den,
            prescribed_by=dr_dental,
            notes="Warm saline gargles TDS starting today.",
            dispense_status=MedicinePrescription.DispenseStatus.PENDING,
        )
        for mname, dose, site, freq, dur, inst in [
            ("Tab Amoxicillin 500mg", "500 mg", "Oral / Dental", "1-0-1", "5 Days", "After food"),
            ("Chlorhexidine 0.2% Mouthwash", "10 ml", "Oral / Dental", "1-0-1", "7 Days", "Swish 30s and spit"),
            ("Cap Pantoprazole 40mg", "40 mg", "Oral / Dental", "1-0-0", "5 Days", "Before breakfast"),
        ]:
            MedicinePrescriptionItem.objects.create(
                prescription=rx_siddharth,
                medicine_name=mname,
                dosage=dose,
                site_or_eye=site,
                frequency=freq,
                duration=dur,
                instructions=inst,
            )

        rx_mohan_eye = MedicinePrescription.objects.create(
            patient=patients["mohanrao"],
            source_unit=eye_unit,
            appointment=apt_mohan_eye,
            prescribed_by=dr_eye,
            notes="Wear black goggles outdoors; do not splash water into right eye.",
            dispense_status=MedicinePrescription.DispenseStatus.DISPENSED,
            dispensed_by=medical_staff,
            dispensed_at=now - timedelta(days=1),
            dispense_notes="Sterile dropper instructions given",
        )
        for mname, dose, site, freq, dur, inst in [
            ("Moxifloxacin 0.5% Eye Drops", "1 drop", "Right Eye (OD)", "QID", "2 Weeks", "5 min gap between drops"),
            ("Prednisolone Acetate 1% Eye Drops", "1 drop", "Right Eye (OD)", "QID Taper", "4 Weeks", "Shake bottle well"),
            ("Nepafenac 0.1% Eye Drops", "1 drop", "Right Eye (OD)", "TDS", "3 Weeks", "Post-op comfort"),
        ]:
            MedicinePrescriptionItem.objects.create(
                prescription=rx_mohan_eye,
                medicine_name=mname,
                dosage=dose,
                site_or_eye=site,
                frequency=freq,
                duration=dur,
                instructions=inst,
            )

        rx_nikhil_eye = MedicinePrescription.objects.create(
            patient=patients["nikhil"],
            source_unit=eye_unit,
            appointment=apt_nikhil_eye,
            prescribed_by=dr_eye,
            notes="Wear protective safety glasses at welding workshop.",
            dispense_status=MedicinePrescription.DispenseStatus.PENDING,
        )
        for mname, dose, site, freq, dur, inst in [
            ("Moxifloxacin 0.5% Eye Drops", "1 drop", "Right Eye (OD)", "QID", "7 Days", "Instill gently"),
            ("Carboxymethylcellulose 0.5% Eye Drops", "1 drop", "Both Eyes (OU)", "QID", "2 Weeks", "Lubricating drop"),
        ]:
            MedicinePrescriptionItem.objects.create(
                prescription=rx_nikhil_eye,
                medicine_name=mname,
                dosage=dose,
                site_or_eye=site,
                frequency=freq,
                duration=dur,
                instructions=inst,
            )

        rx_sneha_eye = MedicinePrescription.objects.create(
            patient=patients["sneha"],
            source_unit=eye_unit,
            appointment=apt_sneha_eye,
            prescribed_by=dr_eye,
            notes="20-20-20 screen break rule advised.",
            dispense_status=MedicinePrescription.DispenseStatus.PENDING,
        )
        MedicinePrescriptionItem.objects.create(
            prescription=rx_sneha_eye,
            medicine_name="Carboxymethylcellulose 0.5% Eye Drops",
            dosage="1 drop",
            site_or_eye="Both Eyes (OU)",
            frequency="QID",
            duration="1 Month",
            instructions="During office screen work",
        )

        # Optical Prescriptions (shared with Opticals portal)
        OpticalPrescription.objects.create(
            patient=patients["sneha"],
            appointment=apt_sneha_eye,
            prescribed_by=dr_eye,
            od_dist_sph="-1.75",
            od_dist_cyl="-0.50",
            od_dist_axis="90",
            od_dist_va="6/6",
            os_dist_sph="-1.50",
            os_dist_cyl="-0.25",
            os_dist_axis="85",
            os_dist_va="6/6",
            ipd_mm="62",
            lens_type=OpticalPrescription.LensType.BLUE_CUT,
            remarks="Constant wear + anti-reflective blue-filter coating",
            order_status=OpticalPrescription.OrderStatus.PENDING,
        )
        OpticalPrescription.objects.create(
            patient=patients["mohanrao"],
            appointment=apt_mohan_eye,
            prescribed_by=dr_eye,
            od_dist_sph="+0.25",
            od_dist_cyl="-0.50",
            od_dist_axis="180",
            od_dist_va="6/6",
            od_near_add="+2.50",
            od_near_va="N6",
            os_dist_sph="Plano",
            os_dist_cyl="-0.25",
            os_dist_axis="175",
            os_dist_va="6/6",
            os_near_add="+2.50",
            os_near_va="N6",
            ipd_mm="64",
            lens_type=OpticalPrescription.LensType.PROGRESSIVE,
            remarks="Post-cataract progressive prescription",
            order_status=OpticalPrescription.OrderStatus.READY,
            handled_by=optical_staff,
            optical_notes="Titanium rimless frame ready for fitting check",
        )
        OpticalPrescription.objects.create(
            patient=patients["ananya_sr"],
            appointment=apt_ananya_eye,
            prescribed_by=dr_eye,
            od_dist_sph="-0.75",
            od_dist_cyl="-1.00",
            od_dist_axis="75",
            od_dist_va="6/18",
            od_near_add="+2.50",
            os_dist_sph="-0.50",
            os_dist_cyl="-0.75",
            os_dist_axis="105",
            os_dist_va="6/12",
            os_near_add="+2.50",
            ipd_mm="61",
            lens_type=OpticalPrescription.LensType.BIFOCAL,
            remarks="Temporary update until post-phaco final refraction",
            order_status=OpticalPrescription.OrderStatus.ORDERED,
            handled_by=optical_staff,
            optical_notes="Kryptok bifocal sent for edging",
        )
        OpticalPrescription.objects.create(
            patient=patients["pooja"],
            prescribed_by=optometrist,
            od_dist_sph="-2.25",
            od_dist_cyl="-0.50",
            od_dist_axis="180",
            od_dist_va="6/6",
            os_dist_sph="-2.00",
            os_dist_cyl="-0.25",
            os_dist_axis="170",
            os_dist_va="6/6",
            ipd_mm="59",
            lens_type=OpticalPrescription.LensType.ANTI_GLARE,
            remarks="Student single vision high-index lens",
            order_status=OpticalPrescription.OrderStatus.DELIVERED,
            handled_by=optical_staff,
            optical_notes="Delivered to patient with hard case",
        )

        # Cross-Referrals between Dental & Eye Hospitals
        CrossReferral.objects.create(
            patient=patients["rohan_s"],
            from_unit=dental_unit,
            to_unit=eye_unit,
            referred_by=dr_dental,
            reason="Newly detected elevated HbA1c — please rule out diabetic retinopathy & baseline fundus check.",
            priority=CrossReferral.Priority.ROUTINE,
            status=CrossReferral.Status.BOOKED,
        )
        CrossReferral.objects.create(
            patient=patients["ananya_sr"],
            from_unit=eye_unit,
            to_unit=dental_unit,
            source_appointment=apt_ananya_eye,
            referred_by=dr_eye,
            reason="Pre-cataract OT clearance: rule out active oral/periodontal focal sepsis before Toric IOL surgery.",
            priority=CrossReferral.Priority.URGENT,
            status=CrossReferral.Status.PENDING,
        )

        # Follow-Up Recalls & Call Logs
        fu_overdue = FollowUpPlan.objects.create(
            patient=patients["vikram"],
            billing_unit=dental_unit,
            doctor=dr_dental,
            recommended_date=yesterday,
            purpose="Bring cardiologist blood-thinner clearance note",
            notes="Must review fitness before implant osteotomy",
            status=FollowUpPlan.Status.PENDING,
        )
        FollowUpPlan.objects.create(
            patient=patients["prashant"],
            billing_unit=dental_unit,
            doctor=dr_dental,
            source_appointment=apt_prashant_den,
            recommended_date=today + timedelta(days=4),
            purpose="RCT Sitting #3 Obturation & Zirconia Crown Trial",
            status=FollowUpPlan.Status.PENDING,
        )
        FollowUpPlan.objects.create(
            patient=patients["nikhil"],
            billing_unit=eye_unit,
            doctor=dr_eye,
            source_appointment=apt_nikhil_eye,
            recommended_date=today + timedelta(days=2),
            purpose="Corneal epithelial healing check (OD)",
            status=FollowUpPlan.Status.PENDING,
        )
        FollowUpPlan.objects.create(
            patient=patients["priyanka"],
            billing_unit=eye_unit,
            doctor=dr_eye,
            recommended_date=tomorrow,
            purpose="Post-YAG laser IOP & visual acuity review",
            status=FollowUpPlan.Status.BOOKED,
            linked_appointment=apt_priyanka_eye_tmw,
        )
        FollowUpPlan.objects.create(
            patient=patients["mohanrao"],
            billing_unit=eye_unit,
            doctor=dr_eye,
            source_appointment=apt_mohan_eye,
            recommended_date=today,
            purpose="Post-Op Day-1 Slit-Lamp & IOP Check (OD)",
            status=FollowUpPlan.Status.COMPLETED,
        )
        AppointmentReminderLog.objects.create(
            follow_up=fu_overdue,
            channel=AppointmentReminderLog.Channel.CALL,
            status=AppointmentReminderLog.Status.CONFIRMED,
            notes="Patient confirmed cardiology clearance visit tomorrow morning",
            logged_by=reception,
        )

        # ------------------------------------------------------------------
        # BILLING: PENDING BILLABLE ORDERS, INVOICES & RECEIPTS (Dental + Eye)
        # ------------------------------------------------------------------
        BillableOrder.objects.create(
            patient=patients["siddharth"],
            appointment=apt_siddharth_den,
            billing_unit=dental_unit,
            service_item=srv.get("DEN-XRY-02"),
            description="OPG Full Mouth X-Ray (Wisdom Tooth Evaluation)",
            quantity=1,
            unit_price=Decimal("700.00"),
            ordered_by=dr_dental,
            status=BillableOrder.Status.PENDING,
        )
        BillableOrder.objects.create(
            patient=patients["siddharth"],
            appointment=apt_siddharth_den,
            billing_unit=dental_unit,
            service_item=srv.get("DEN-SUR-02"),
            description="Surgical Impaction / Wisdom Tooth Extraction (#48)",
            quantity=1,
            unit_price=Decimal("3500.00"),
            ordered_by=dr_dental,
            status=BillableOrder.Status.PENDING,
        )
        BillableOrder.objects.create(
            patient=patients["rohan_s"],
            billing_unit=eye_unit,
            service_item=srv.get("EYE-CON-01"),
            description="Ophthalmology OPD Consultation (Dr. Vikram Patil)",
            quantity=1,
            unit_price=Decimal("400.00"),
            ordered_by=reception,
            status=BillableOrder.Status.PENDING,
        )
        BillableOrder.objects.create(
            patient=patients["ananya_sr"],
            appointment=apt_ananya_eye,
            billing_unit=eye_unit,
            service_item=srv.get("EYE-DIA-02"),
            description="OCT Macula / Disc Scan (OU Pre-Op)",
            quantity=1,
            unit_price=Decimal("1800.00"),
            ordered_by=dr_eye,
            status=BillableOrder.Status.PENDING,
        )

        def _create_invoice(
            *,
            unit_obj,
            patient_obj,
            doctor_obj,
            apt_obj,
            inv_date,
            items_data,
            discount_amt=Decimal("0.00"),
            discount_reason="",
            notes="",
            payments_data=None,
        ):
            inv = Invoice.objects.create(
                billing_unit=unit_obj,
                patient=patient_obj,
                appointment=apt_obj,
                doctor=doctor_obj,
                invoice_date=inv_date,
                discount_amount=discount_amt,
                discount_reason=discount_reason,
                notes=notes,
                created_by=cashier,
            )
            for s_code, desc, qty, price in items_data:
                s_item = srv.get(s_code)
                if s_item and s_item.billing_unit_id != unit_obj.pk:
                    s_item = None
                InvoiceItem.objects.create(
                    invoice=inv,
                    service_item=s_item,
                    description=desc,
                    quantity=qty,
                    unit_price=price,
                )
            inv.recalculate_totals()
            for tx_type, mode, amt, ref, tx_dt in payments_data or []:
                PaymentTransaction.objects.create(
                    invoice=inv,
                    transaction_type=tx_type,
                    payment_mode=mode,
                    amount=amt,
                    reference_no=ref,
                    received_by=cashier,
                    paid_at=tx_dt,
                )
            inv.refresh_from_db()
            return inv

        # Paid Eye Surgery Invoice (2 days ago)
        _create_invoice(
            unit_obj=eye_unit,
            patient_obj=patients["mohanrao"],
            doctor_obj=dr_eye,
            apt_obj=apt_mohan_eye,
            inv_date=two_days_ago,
            items_data=[
                ("EYE-DIA-01", "A-Scan / Biometry (IOL Power)", 1, Decimal("800.00")),
                ("EYE-SUR-01", "Phacoemulsification + Monofocal IOL Package (OD)", 1, Decimal("18000.00")),
            ],
            discount_amt=Decimal("800.00"),
            discount_reason="Senior Citizen Package Courtesy",
            notes="Pre-op + Surgery full package settled",
            payments_data=[
                ("PAYMENT", "BANK_TRANSFER", Decimal("18000.00"), "NEFT-884120", _make_dt(two_days_ago, time(10, 45))),
            ],
        )

        # Partial Paid Dental RCT Invoice (yesterday)
        _create_invoice(
            unit_obj=dental_unit,
            patient_obj=patients["prashant"],
            doctor_obj=dr_dental,
            apt_obj=apt_prashant_den,
            inv_date=yesterday,
            items_data=[
                ("DEN-XRY-01", "Digital RVG / IOPA X-Ray (#36)", 1, Decimal("250.00")),
                ("DEN-RCT-01", "Root Canal Treatment (#36)", 1, Decimal("4500.00")),
            ],
            notes="Balance payable on crown cementation",
            payments_data=[
                ("ADVANCE", "UPI", Decimal("2500.00"), "UPI-664218", _make_dt(yesterday, time(11, 50))),
            ],
        )

        # Partial Paid Ortho Package (yesterday)
        _create_invoice(
            unit_obj=dental_unit,
            patient_obj=patients["pooja"],
            doctor_obj=dr_dental,
            apt_obj=apt_pooja_den,
            inv_date=yesterday,
            items_data=[
                ("DEN-ORT-01", "Orthodontic Braces Package (Installment Phase)", 1, Decimal("28000.00")),
            ],
            notes="EMI Plan — ₹10,000 initial deposit paid",
            payments_data=[
                ("ADVANCE", "CARD", Decimal("10000.00"), "POS-91204", _make_dt(yesterday, time(17, 45))),
            ],
        )

        # Paid YAG Laser Invoice (2 days ago) with Part Balance Settled Today!
        _create_invoice(
            unit_obj=eye_unit,
            patient_obj=patients["priyanka"],
            doctor_obj=dr_eye,
            apt_obj=None,
            inv_date=two_days_ago,
            items_data=[
                ("EYE-PRO-02", "Nd:YAG Laser Capsulotomy (OD)", 1, Decimal("2500.00")),
            ],
            payments_data=[
                ("ADVANCE", "CASH", Decimal("1500.00"), "", _make_dt(two_days_ago, time(16, 15))),
                ("PAYMENT", "UPI", Decimal("1000.00"), "UPI-TODAY-312", now - timedelta(hours=1)),
            ],
        )

        # Today Paid Invoices (Dental + Eye)
        _create_invoice(
            unit_obj=dental_unit,
            patient_obj=patients["meenakshi"],
            doctor_obj=dr_dental,
            apt_obj=apt_meenakshi_den,
            inv_date=today,
            items_data=[
                ("DEN-CRN-01", "Zirconia Crown (#46 Cemented)", 1, Decimal("6500.00")),
            ],
            discount_amt=Decimal("500.00"),
            discount_reason="Repeat family patient concession",
            payments_data=[
                ("PAYMENT", "UPI", Decimal("6000.00"), "UPI-CRN-401", now - timedelta(hours=3)),
            ],
        )
        _create_invoice(
            unit_obj=eye_unit,
            patient_obj=patients["sneha"],
            doctor_obj=dr_eye,
            apt_obj=apt_sneha_eye,
            inv_date=today,
            items_data=[
                ("EYE-CON-01", "Ophthalmology OPD Consultation (Dr. Vikram Patil)", 1, Decimal("400.00")),
                ("EYE-OPT-01", "Optometry & Refraction Workup", 1, Decimal("200.00")),
            ],
            payments_data=[
                ("PAYMENT", "CASH", Decimal("600.00"), "", now - timedelta(hours=2, minutes=30)),
            ],
        )
        _create_invoice(
            unit_obj=eye_unit,
            patient_obj=patients["nikhil"],
            doctor_obj=dr_eye,
            apt_obj=apt_nikhil_eye,
            inv_date=today,
            items_data=[
                ("EYE-PRO-01", "Corneal Foreign Body Removal (OD)", 1, Decimal("900.00")),
            ],
            payments_data=[
                ("PAYMENT", "CASH", Decimal("900.00"), "", now - timedelta(hours=2)),
            ],
        )

        # Today Partial Paid Toric Cataract Advance + Unpaid Dental Consultation
        _create_invoice(
            unit_obj=eye_unit,
            patient_obj=patients["ananya_sr"],
            doctor_obj=dr_eye,
            apt_obj=apt_ananya_eye,
            inv_date=today,
            items_data=[
                ("EYE-DIA-01", "A-Scan / Biometry (IOL Power)", 1, Decimal("800.00")),
                ("EYE-SUR-02", "Phacoemulsification + Toric IOL Package (OD)", 1, Decimal("35000.00")),
            ],
            notes="Toric IOL Surgery OT booking advance received",
            payments_data=[
                ("ADVANCE", "CARD", Decimal("20000.00"), "CARD-OT-509", now - timedelta(minutes=30)),
            ],
        )
        _create_invoice(
            unit_obj=dental_unit,
            patient_obj=patients["kavita"],
            doctor_obj=dr_dental,
            apt_obj=None,
            inv_date=today,
            items_data=[
                ("DEN-CON-01", "Dental OPD Consultation", 1, Decimal("300.00")),
                ("DEN-PRO-01", "Ultrasonic Scaling & Polishing", 1, Decimal("1200.00")),
            ],
            notes="Unpaid — collect at billing desk post-scaling",
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded {created_patients} demo customers (total patients: {Patient.objects.count()}), "
                f"Dental/Eye appointments ({Appointment.objects.count()}), EMRs, Rx, Opticals, "
                f"Orders ({BillableOrder.objects.count()}), and Invoices ({Invoice.objects.count()}) "
                f"using strictly 7776824564 & 9373453785."
            )
        )


def yesterday_dt(d, tz):
    return timezone.make_aware(datetime.combine(d, time(12, 30)), tz)
